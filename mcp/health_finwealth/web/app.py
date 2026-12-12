"""Health Finwealth — MỘT dịch vụ: giao diện web (/) + MCP (/mcp), dữ liệu trong kho riêng (health_finwealth/store).

  python -m health_finwealth.web            # nghe MCP_HOST:MCP_PORT (IP Tailscale)

Web: đăng nhập bằng tài khoản trong kho (xem auth.py). MCP: Bearer MCP_AUTH_TOKEN, đọc/ghi theo MCP_OWNER.

Quy ước của mọi trang (bọc bởi `page()`): bắt buộc đăng nhập, POST phải cùng nguồn, tài khoản chỉ xem chỉ vào được
các trang trong VIEWER_PAGES, lỗi người dùng (errors.USER_ERRORS) → trang lỗi 400 tiếng Việt, lỗi khác → 500 + ghi log. Thành viên lấy qua `ctx.member(...)`, khoá sổ qua `ctx.key(m)`,
chuyển hướng theo tham số `back`/`next` qua `safe_path()`.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit

from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .. import analytes, compact, finwealth, fmt, labvalues, ledger, nutrition, organs, sealed
from ..config import Settings, env_flag
from ..dates import days_between, is_day, today_iso
from ..errors import USER_ERRORS, ExtractionError, ImportFailed, StoreError
from ..names import best_name
from ..records import HealthRecords, member_id, resolve_member, visible_members
from ..store import users
from ..store.local import LocalStore
from ..vn_import import extract_ai, importer
from ..vn_import.fhir import KIND_LABEL, VISIT_LABEL
from ..vn_import.schema import ExtractedDocument, PatientOnDocument
from ..vn_import.validate import LEVELS
from . import (actions, auth, charts, costs, dashboard, fhir_view, forms, history, organ_view, practitioners, reminders,
               search_view, vaccines, watch)
from .health_view import (chart, find_panel, is_flagged, lab_history, lab_sections, member_followups, member_view,
                          original_files, qual_strip, timeline)
from .icons import icon

logger = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
APP_NAME = "Health Finwealth"
MAX_UPLOAD = importer.MAX_FILE_BYTES                # mỗi ảnh / PDF phiếu
MAX_BUNDLE = 3 * importer.MAX_FILE_BYTES            # mỗi file FHIR JSON
AI_COOKIE = "hf_ai"  # AI đã chọn lần trước (chỉ là tên lựa chọn, không phải dữ liệu nhạy cảm)
PAGE_CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
            "frame-src 'self'; object-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
# file trong hồ sơ là dữ liệu nhập từ ngoài: mọi loại trừ PDF trả kèm sandbox — HTML/SVG không chạy được script trên app
SANDBOX_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"


class VersionedStatic(StaticFiles):
    """/static/…?v=<phiên bản> (static_url): nội dung không bao giờ đổi dưới cùng URL → điện thoại giữ hẳn 1 năm, chuyển
    trang không phải hỏi lại server (qua Tailscale mỗi lần hỏi ~100–250ms). Đổi file là đổi ?v=, tự tải bản mới.
    Không có ?v= (icon trong manifest…) → như cũ."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code == 200 and b"v=" in (scope.get("query_string") or b""):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


def static_url(name: str) -> str:
    """/static/<name>?v=<mtime> — đổi file CSS/JS là đổi URL, trình duyệt không dùng bản cũ trong cache
    (StaticFiles không gửi Cache-Control nên trình duyệt tự đoán thời hạn cache và có thể giữ bản cũ nhiều giờ)."""
    try:
        v = format(os.stat(HERE / "static" / name).st_mtime_ns, "x")
    except OSError:
        v = "0"
    return f"/static/{name}?v={v}"


# ------------------------------------------------------------------ template: MỌI bộ lọc / biến chung ở đây
templates = Jinja2Templates(directory=str(HERE / "templates"))
templates.env.filters.update(
    dmy=fmt.dmy, wdmy=fmt.weekday_dmy, vnd=fmt.vnd, num=fmt.num, short_name=fmt.short_name, fold=compact.fold,
    days_until=lambda iso: days_between(date.today(), iso), when=actions.when,
    basename=lambda p: os.path.basename(str(p)),
    urlq=lambda s: quote(str(s), safe=""),
    qs=lambda d: urlencode({k: v for k, v in d.items() if v is not None}))
templates.env.globals.update(
    APP_NAME=APP_NAME, today=today_iso, icon=icon, static_url=static_url, vnd=fmt.vnd,
    # nhãn tiếng Việt — lấy từ đúng module giữ quy tắc, không chép lại
    KIND_LABEL=KIND_LABEL, VISIT_KINDS=VISIT_LABEL, VISIT_NOTE_LABEL=compact.VISIT_NOTE_LABEL,
    VITAL_KINDS=analytes.VITAL_LABEL, FLAGS=labvalues.FLAG_LABEL,
    CLAIM_STATUS=ledger.CLAIM_STATUS, TYPE_LABEL=fhir_view.TYPE_LABEL, WARN_LEVELS=LEVELS,
    ALLERGY_CAT=fhir_view.ENUMS["category"], CRITICALITY=fhir_view.ENUMS["criticality"],
    CLINICAL=fhir_view.ENUMS["clinicalStatus"], GENDER=fhir_view.ENUMS["gender"],
    WIDGETS=dashboard.WIDGETS, SERIES=charts.SERIES, ACTION_LEVELS=actions.LEVELS,
    ai_providers=extract_ai.providers, ai_default=extract_ai.default_choice)


# ------------------------------------------------------------------ tiện ích request / response
def ai_choice_of(form) -> str:
    """Lựa chọn AI trên form: 'local' | 'openrouter' | 'gemini' | 'none'. Form cũ (ô tick use_ai) → theo cấu hình."""
    choice = str(form.get("ai") or "").strip()
    if choice in (*extract_ai.IDS, "none"):
        return choice
    return (extract_ai.provider() or "none") if form.get("use_ai") else "none"


def is_https(request: Request | None) -> bool:
    """Đang chạy qua HTTPS (hoặc Tailscale Serve / reverse proxy gửi X-Forwarded-Proto: https), hoặc bật HF_SECURE_COOKIE."""
    if env_flag("HF_SECURE_COOKIE"):
        return True
    if request is None:
        return False
    proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def remember_ai(resp: Response, choice: str, request: Request | None = None) -> Response:
    resp.set_cookie(AI_COOKIE, choice, max_age=365 * 86400, httponly=True, samesite="strict", secure=is_https(request))
    return resp


def set_session(resp: Response, sid: str, remember: bool = True, request: Request | None = None) -> Response:
    """remember ("Duy trì đăng nhập 30 ngày") → cookie giữ 30 ngày; không → cookie phiên, mất khi đóng trình duyệt
    (server còn cắt phiên sau 12 giờ — auth.SHORT_SESSION_SECONDS)."""
    resp.set_cookie(auth.COOKIE, sid, max_age=auth.SESSION_SECONDS if remember else None, httponly=True,
                    samesite="strict", secure=is_https(request))
    return resp


def safe_path(target, default: str = "/") -> str:
    """Đường dẫn chuyển hướng lấy từ form / query (`back`, `next`): chỉ nhận đường dẫn TRONG app (chặn open redirect,
    kể cả kiểu `/\\evil.com` mà trình duyệt tự đổi `\\` thành `/`)."""
    t = str(target or "")
    if not t.startswith("/") or t.startswith("//") or "\\" in t or any(ord(c) < 32 for c in t):
        return default
    parts = urlsplit(t)
    return t if not parts.scheme and not parts.netloc else default


def redirect(target: str, default: str = "/") -> RedirectResponse:
    return RedirectResponse(safe_path(target, default), status_code=303)


def text_of(form, key: str) -> str | None:
    """Ô chữ trên form: bỏ khoảng trắng hai đầu; rỗng → None."""
    return str(form.get(key) or "").strip() or None


def content_disposition(kind: str, name: str) -> str:
    """Header Content-Disposition an toàn cho tên tiếng Việt: bản ASCII + filename* UTF-8 (RFC 6266).
    Header HTTP chỉ nhận latin-1 — đưa thẳng 'phiếu.jpg' vào sẽ làm Starlette lỗi."""
    clean = "".join(ch for ch in name if ch.isalnum() or ch in "._- ").strip() or "tep"
    ascii_name = "".join(ch for ch in unicodedata.normalize("NFKD", clean.replace("đ", "d").replace("Đ", "D"))
                         if ch.isascii() and (ch.isalnum() or ch in "._-")) or "tep"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(clean)}"


def file_headers(ctype: str) -> dict:
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    if ctype != "application/pdf":  # trình xem PDF của Chrome không chạy trong sandbox
        headers["Content-Security-Policy"] = SANDBOX_CSP
    return headers


def redact_base64(value):
    """Bản sao resource để hiện 'dữ liệu gốc': thay base64 dài bằng chú thích độ dài."""
    if isinstance(value, dict):
        return {k: (f"<{len(v)} ký tự base64>" if k == "data" and isinstance(v, str) and len(v) > 120 else redact_base64(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_base64(v) for v in value]
    return value


class Ctx:
    """Phiên đăng nhập + kho dữ liệu người dùng được mở (mọi truy vấn giới hạn theo kho). Sống trong MỘT request.

    Tài khoản CHỈ XEM (`viewer`): mở kho của tài khoản `vault`, chỉ thấy các thành viên được cấp (records.visible_members),
    và page() chỉ cho vào các trang trong VIEWER_PAGES. Sổ bảo hiểm / nhắc thuốc / danh bạ vẫn tra theo `ctx.user` nên
    tài khoản chỉ xem không có gì ở đó — trừ Uống thuốc: đọc lịch nhắc của chủ kho nhưng CHỈ của người được xem
    (`meds_scope`) và đánh dấu "đã uống" cho họ (thao tác ghi DUY NHẤT của tài khoản chỉ xem); không sửa lịch."""

    def __init__(self, account: dict):
        self.account = account
        self.user = account["username"]
        self.viewer = bool(account.get("vault"))
        self.client = LocalStore(account["vault"] if self.viewer else self.user)
        self.records = HealthRecords(self.client)
        self._members: list[dict] | None = None
        self._skipped: dict[str, set[str]] | None = None

    async def members(self) -> list[dict]:
        if self._members is None:
            members = await self.records.members()
            self._members = visible_members(members, self.account["member_ids"]) if self.viewer else members
        return self._members

    async def meds_scope(self) -> tuple[str, set[str] | None]:
        """(chủ sổ nhắc thuốc, giới hạn người). Tài khoản chỉ xem: sổ của chủ kho, chỉ người được xem."""
        if self.viewer:
            return self.account["vault"], {m["id"] for m in await self.members()}
        return self.user, None

    def skipped(self) -> dict[str, set[str]]:
        """Việc cần làm đã "Bỏ qua" của kho đang mở ({member_id: khoá}) — của chủ kho, nên tài khoản chỉ xem cũng không
        thấy lại. Mọi trang dựng hồ sơ (member_view, member_followups) truyền vào để hẹn đã bỏ qua biến mất ở mọi nơi."""
        if self._skipped is None:
            with ledger.connect() as conn:
                self._skipped = actions.skipped(conn, self.client.owner)
        return self._skipped

    async def sources(self) -> set[str]:
        """Các lần nhập mở được: của mọi thành viên tài khoản này thấy."""
        return {sid for m in await self.members() for sid in m["source_ids"]}

    async def member(self, ref: str) -> dict:
        return resolve_member(await self.members(), ref)

    def key(self, m: dict) -> str:
        """Khoá thành viên trong sổ (bảo hiểm, bồi thường, nhắc thuốc)."""
        return self.records.ledger_key(m)

    async def close(self):
        await self.client.aclose()


TOP_PAGES = {"/", "/theo-doi", "/nhac-thuoc", "/khac"}   # 4 tab chính: không có nút quay lại


def back_of(path: str, member: dict | None = None) -> str | None:
    """Trang cha cho nút "Quay lại" khi KHÔNG có trang trước trong app (mở thẳng link; app.js ưu tiên về đúng trang vừa
    xem). None = tab chính. member: người của bản ghi (trang /ban-ghi)."""
    if path in TOP_PAGES or path == "/dang-nhap":
        return None
    parts = path.strip("/").split("/")
    if parts[0] == "thanh-vien" and len(parts) >= 2:
        if len(parts) == 2:
            return "/theo-doi"
        if parts[2] in ("xet-nghiem", "nhom-xet-nghiem") and len(parts) > 3:
            return f"/thanh-vien/{parts[1]}/xet-nghiem"
        return f"/thanh-vien/{parts[1]}"
    if parts[0] == "ban-ghi":
        return f"/thanh-vien/{member['id']}" if member and member.get("id") else "/theo-doi"
    if parts[0] == "nguon":
        return "/nhap-phieu"
    if parts[0] in ("nhap-phieu", "bac-si", "nhac-thuoc") and len(parts) > 1:
        return "/" + parts[0]
    return "/khac"   # /nhap-phieu, /boi-thuong, /bac-si, /nguoi-dung, /doi-mat-khau: trên điện thoại nằm trong Khác


def render(request: Request, name: str, ctx: Ctx | None = None, status: int = 200, **kw) -> Response:
    kw.setdefault("user", ctx.user if ctx else None)
    if kw["user"]:
        back = back_of(request.url.path, kw.get("member"))
        if back == "/theo-doi" and ctx and ctx.viewer and ctx._members is not None and len(ctx._members) == 1:
            back = "/"   # xem đúng một người: trang người đó là "trang chính", Hồ sơ chuyển thẳng về đây
        kw.setdefault("back", back)
    kw.setdefault("readonly", bool(ctx and ctx.viewer))   # template ẩn nút nhập / sửa / xoá với tài khoản chỉ xem
    kw.setdefault("path", request.url.path)
    resp = templates.TemplateResponse(request, name, kw, status_code=status)
    resp.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                         "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin",
                         "Content-Security-Policy": PAGE_CSP})
    return resp


def _expected_scheme(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    return proto if proto in ("http", "https") else request.url.scheme


def same_origin(request: Request) -> bool:
    """Chặn POST từ trang khác (bổ sung cho cookie SameSite=Strict): kiểm tra Sec-Fetch-Site, Origin (cả scheme + host)
    và fallback Referer khi thiếu Origin."""
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False
    host = request.headers.get("host") or ""
    scheme = _expected_scheme(request)
    origin = request.headers.get("origin")
    if origin is not None:
        p = urlsplit(origin)
        return bool(p.scheme and p.netloc) and p.scheme.lower() == scheme and p.netloc == host
    referer = request.headers.get("referer")
    if referer is not None:
        p = urlsplit(referer)
        return bool(p.scheme and p.netloc) and p.scheme.lower() == scheme and p.netloc == host
    return True


async def form_of(request: Request):
    try:
        return await request.form(max_files=importer.MAX_UPLOAD_FILES, max_fields=4000, max_part_size=MAX_BUNDLE)
    except (MultiPartException, HTTPException) as exc:
        raise ValueError(
            f"Tệp tải lên vượt quá giới hạn cho phép (tối đa {importer.MAX_UPLOAD_FILES} tệp; "
            f"mỗi ảnh/PDF ≤ {MAX_UPLOAD // 1024 // 1024} MB, file FHIR ≤ {MAX_BUNDLE // 1024 // 1024} MB)."
        ) from exc


# ------------------------------------------------------------------ tài khoản chỉ xem & quản lý tài khoản
# Tài khoản CHỈ XEM vào được ĐÚNG các trang này, với đúng các phương thức này. Trang khác — kể cả trang thêm sau này —
# bị chặn cho tới khi được ghi vào đây. Trang có {sid} còn phải thuộc lần nhập của người được xem (page()).
VIEWER_PAGES: dict[str, tuple[str, ...]] = {
    "/": ("GET",),                                   # chuyển thẳng tới hồ sơ được xem
    "/theo-doi": ("GET",),
    "/thanh-vien/{mid}": ("GET",),
    "/thanh-vien/{mid}/tien-su": ("GET",),
    "/thanh-vien/{mid}/xet-nghiem": ("GET",),
    "/thanh-vien/{mid}/xet-nghiem/{key:path}": ("GET",),
    "/thanh-vien/{mid}/nhom-xet-nghiem/{pkey}": ("GET",),
    "/thanh-vien/{mid}/co-quan": ("GET",),           # xem; xếp chỉ số lạ / nhờ AI gợi ý (POST) là việc của chủ kho
    "/thanh-vien/{mid}/co-quan/{okey}": ("GET",),
    "/thanh-vien/{mid}/co-quan/{okey}/in": ("GET",),
    "/thanh-vien/{mid}/tim": ("GET",),
    "/thanh-vien/{mid}/dong-thoi-gian": ("GET",),
    "/thanh-vien/{mid}/tai-lieu": ("GET",),
    "/thanh-vien/{mid}/tiem-chung": ("GET",),
    "/thanh-vien/{mid}/dinh-duong": ("GET",),        # xem; khai / sửa là việc của chủ kho
    "/ban-ghi/{sid}/{rid}": ("GET",),
    "/ban-ghi/{sid}/{rid}/tep/{idx:int}": ("GET",),
    "/khac": ("GET",),
    "/nhac-thuoc": ("GET",),                         # chỉ thuốc của người được xem (Ctx.meds_scope), không sửa được
    "/nhac-thuoc/lich.ics": ("GET",),
    "/tai-kham.ics": ("GET",),                       # lịch tái khám của người được xem
    "/nhac-thuoc/uong": ("POST",),                   # đánh dấu "đã uống" — thao tác ghi duy nhất, chỉ liều của người được xem
    "/doi-mat-khau": ("GET", "POST"),
}
VIEWER_BLOCKED = "Tài khoản chỉ xem không mở được trang này — tài khoản chỉ dùng để xem hồ sơ được chia sẻ."

# Kết quả thao tác trên trang Người dùng (?xong=…)
MEDS_RECENT_DAYS = 120   # trang Uống thuốc: mặc định hiện đơn của các lần khám trong 120 ngày qua

ACCOUNT_DONE = {
    "tao": "Đã tạo tài khoản",
    "quyen": "Đã lưu quyền xem (có hiệu lực ngay)",
    "matkhau": "Đã đặt lại mật khẩu — tài khoản bị đăng xuất khỏi mọi thiết bị",
    "khoa": "Đã khoá — tài khoản bị đăng xuất khỏi mọi thiết bị",
    "mokhoa": "Đã mở khoá",
}


def manage_account(form, admin: str, members: list[dict]) -> tuple[str, str]:
    """Một thao tác của quản trị viên `admin` trên trang Người dùng → (mã kết quả ACCOUNT_DONE, tên tài khoản).
    `members`: thành viên trong kho của `admin` — chỉ cấp được quyền xem những người này. Nhập sai → ValueError."""
    action = str(form.get("action") or "create")
    known = {m["id"] for m in members}
    picked = [i for i in (str(x) for x in form.getlist("member_ids")) if i in known]

    def new_password() -> str:
        pw = str(form.get("password") or "")
        if pw != str(form.get("password2") or ""):
            raise ValueError("Hai lần nhập mật khẩu không khớp.")
        return pw

    with ledger.connect() as conn:   # lỗi giữa chừng → không ghi gì (không commit)
        if action == "create":
            name = text_of(form, "username") or ""
            # form cũ chỉ có ô "role" (thành viên / quản trị) → tài khoản kho riêng như trước
            kind = str(form.get("kind") or ("admin" if form.get("role") == "admin" else "user"))
            if kind not in ("viewer", "user", "admin"):
                raise ValueError("Loại tài khoản không hợp lệ.")
            if kind == "viewer" and not picked:
                raise ValueError("Chọn ít nhất một người mà tài khoản chỉ xem này được xem hồ sơ.")
            users.create(conn, name, new_password(), full_name=text_of(form, "full_name") or "",
                         role="admin" if kind == "admin" else "user")
            if kind == "viewer":
                users.set_access(conn, name, admin, picked)
            return "tao", name
        name = str(form.get("username") or "")
        target = users.get(conn, name)
        if not target:
            raise ValueError(f"Không có tài khoản '{name}'.")
        if name == admin:
            raise ValueError("Không tự khoá hay đặt lại mật khẩu cho chính mình ở đây — đổi mật khẩu ở trang Đổi mật khẩu.")
        if action == "access":
            if target["vault"] != admin:
                raise ValueError("Chỉ sửa được quyền xem của tài khoản chỉ xem kho của bạn.")
            users.set_access(conn, name, admin, picked)
            return "quyen", name
        if action == "password":
            users.set_password(conn, name, new_password())   # kiểm độ dài + huỷ mọi phiên của tài khoản đó
            return "matkhau", name
        if action in ("lock", "unlock"):
            users.set_locked(conn, name, action == "lock")
            return ("khoa" if action == "lock" else "mokhoa"), name
    raise ValueError("Thao tác không hợp lệ.")


# ------------------------------------------------------------------ ứng dụng
def build(settings: Settings):
    from ..server import HEALTHZ_PATH, TokenAuth, healthz, http_app, merge_lifespan

    def page(handler, viewer_methods: tuple[str, ...] = ()):
        """Bọc handler: bắt buộc đăng nhập, mở/đóng client dữ liệu, đổi lỗi thành trang lỗi tiếng Việt.
        Tài khoản chỉ xem: chỉ các phương thức `viewer_methods` (VIEWER_PAGES) và chỉ lần nhập của người được xem."""
        async def wrapped(request: Request) -> Response:
            account = auth.session(request.cookies.get(auth.COOKIE))
            if not account:  # hết hạn, tài khoản không còn hoặc bị khoá
                if request.headers.get("x-requested-with") == "fetch":
                    return Response("Phiên đăng nhập đã hết hạn", status_code=401)
                return RedirectResponse(f"/dang-nhap?next={quote(request.url.path)}", status_code=303)
            if request.method == "POST" and not same_origin(request):
                return Response("Yêu cầu không hợp lệ", status_code=403, media_type="text/plain; charset=utf-8")
            ctx = Ctx(account)
            try:
                if ctx.viewer:
                    if request.method not in viewer_methods:
                        return render(request, "error.html", ctx, status=403, message=VIEWER_BLOCKED)
                    sid = request.path_params.get("sid")
                    if sid is not None and sid not in await ctx.sources():
                        return render(request, "error.html", ctx, status=404, message="Không tìm thấy bản ghi.")
                return await handler(request, ctx)
            except USER_ERRORS as exc:
                return render(request, "error.html", ctx, status=400, message=str(exc))
            except Exception:  # noqa: BLE001 — dữ liệu hồ sơ do bên ngoài nhập, đừng để một bản ghi lạ ngắt cả trang
                logger.exception("[web] lỗi không lường trước ở %s %s", request.method, request.url.path)
                return render(request, "error.html", ctx, status=500,
                              message="Có lỗi không mong đợi khi mở trang này (đã ghi vào log). Thử lại, hoặc quay về tổng quan.")
            finally:
                await ctx.close()
        return wrapped

    def _allow_finwealth(ctx: Ctx) -> bool:
        return (not ctx.viewer) and finwealth.allowed_for(
            ctx.user, settings.mcp_owner, is_admin=ctx.account["role"] == "admin")

    # ---------------------------------------------------------- đăng nhập
    async def login_page(request: Request) -> Response:
        error, username, remember = None, "", True          # lần đầu mở: ô "Duy trì đăng nhập" tick sẵn
        if request.method == "POST":
            if not same_origin(request):
                return Response("Yêu cầu không hợp lệ", status_code=403, media_type="text/plain; charset=utf-8")
            form = await request.form()
            username, remember = str(form.get("username", "")).strip(), form.get("remember") == "1"
            try:
                sid, _ = await auth.login(username, str(form.get("password", "")), remember)
            except auth.LoginError as exc:
                error = str(exc)                              # gõ lại: giữ tên đăng nhập + lựa chọn, KHÔNG giữ mật khẩu
            else:
                return set_session(redirect(form.get("next")), sid, remember, request)
        return render(request, "login.html", error=error, username=username, remember=remember,
                      next=request.query_params.get("next", "/"))

    async def logout_page(request: Request) -> Response:
        if not same_origin(request):
            return Response("Yêu cầu không hợp lệ", status_code=403, media_type="text/plain; charset=utf-8")
        await auth.logout(request.cookies.get(auth.COOKIE))
        resp = RedirectResponse("/dang-nhap", status_code=303)
        resp.delete_cookie(auth.COOKIE, httponly=True, samesite="strict", secure=is_https(request))
        return resp

    # ---------------------------------------------------------- tổng quan
    async def home(request: Request, ctx: Ctx) -> Response:
        members = await ctx.members()
        if ctx.viewer:   # bảng cố định dựng từ hồ sơ người được xem; không tuỳ chỉnh, không đọc sổ của chủ kho
            widgets = await dashboard.build(ctx.records, dashboard.viewer_layout(), ctx.user, members,
                                            meds=await ctx.meds_scope(), readonly=True, skipped=ctx.skipped())
            return render(request, "home.html", ctx, widgets=widgets, members=members, open_claims=[], drafts=[],
                          edit=False)
        with ledger.connect() as conn:
            layout = dashboard.load(conn, ctx.user)
            open_claims = ledger.claims(conn, owner=ctx.user, open_only=True)
        drafts = importer.list_drafts(ctx.user)
        widgets = await dashboard.build(ctx.records, layout, ctx.user, members, drafts=len(drafts),
                                        skipped=ctx.skipped(), allow_finwealth=_allow_finwealth(ctx))
        return render(request, "home.html", ctx, widgets=widgets, members=members, open_claims=open_claims,
                      drafts=drafts, edit=request.query_params.get("sua") == "1",
                      just_skipped=request.query_params.get("bo-qua") == "1")

    async def tracking_page(request: Request, ctx: Ctx) -> Response:
        """Theo dõi từng người: trạng thái mỗi thành viên, lý do, chỉ số đáng chú ý lên đầu (tách khỏi Tổng quan).
        Tài khoản chỉ xem đúng MỘT người (vd. các con): vào thẳng hồ sơ người đó, bỏ bước danh sách."""
        members = await ctx.members()
        if ctx.viewer and len(members) == 1:
            return RedirectResponse(f"/thanh-vien/{members[0]['id']}", status_code=303)
        widgets = await dashboard.build(ctx.records, dashboard.tracking_layout(), ctx.user, members,
                                        meds=await ctx.meds_scope(), skipped=ctx.skipped())
        return render(request, "tracking.html", ctx, widgets=widgets, members=members)

    async def dashboard_post(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        form = {k: str(v) for k, v in f.items()}
        action = form.get("action", "")
        if action == "add" and dashboard.WIDGETS.get(form.get("kind", "")) and \
                dashboard.WIDGETS[form["kind"]].scope == "member" and not form.get("member"):
            members = await ctx.members()
            form["member"] = members[0]["id"] if members else ""
        with ledger.connect() as conn:
            if action == "reset":
                dashboard.reset(conn, ctx.user)
            else:
                layout = dashboard.apply(dashboard.load(conn, ctx.user), action, form)
                dashboard.save(conn, ctx.user, layout)
        if request.headers.get("x-requested-with") == "fetch":
            return Response(status_code=204)
        anchor = f"#w-{form['wid']}" if form.get("wid") and action != "remove" else ""
        return RedirectResponse("/?sua=1" + anchor, status_code=303)

    async def action_skip(request: Request, ctx: Ctx) -> Response:
        """Nút "Bỏ qua" trên một việc cần làm (đã biết, không làm → không nhắc nữa) và "Nhắc lại" để hoàn tác. Chỉ chủ
        kho (không có trong VIEWER_PAGES). Người phải là thành viên tài khoản này thấy; khoá phải đúng dạng (actions)."""
        f = await request.form()
        m = await ctx.member(str(f.get("member") or ""))
        keys = [str(k) for k in f.getlist("key")]
        with ledger.connect() as conn:
            if f.get("action") == "restore":
                actions.unskip(conn, ctx.user, m["id"], keys)
            else:
                actions.skip(conn, ctx.user, m["id"], keys, str(f.get("title") or ""))
        return redirect(f.get("back"), "/")

    # ---------------------------------------------------------- thành viên
    async def member_page(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        with ledger.connect() as conn:
            extra = organs.approved(conn, ctx.client.owner)
        view, data = await asyncio.gather(member_view(ctx.records, m, encounters_limit=10,
                                                      skipped=ctx.skipped().get(m["id"], frozenset())),
                                          organ_view.collect(ctx.records, m, extra))
        hist = data["history"]
        key = ctx.key(m)
        owner, only = await ctx.meds_scope()   # lịch thuốc: tài khoản chỉ xem đọc của chủ kho, chỉ người được xem
        with ledger.connect() as conn:
            if ctx.viewer:                     # sổ bảo hiểm là tài chính của chủ kho — tài khoản chỉ xem không thấy
                covs, limits, claims, money = [], {}, [], {}
            else:
                covs = ledger.coverages(conn, key)
                limits = {x["coverage_id"]: x for x in ledger.private_limit_left(conn, key)}
                claims = ledger.claims(conn, owner=ctx.user, key=key)
                money = ledger.money_summary(conn, key=key, owner=ctx.user)
            meds_plan = [r for r in reminders.list_for(conn, owner, member_id=m["id"], member_ids=only)
                         if r["running"] or r["upcoming"]]
            # gợi ý "tạo lịch nhắc" là việc của người quản lý hồ sơ — tài khoản chỉ xem không lập lịch được
            sugg = [] if ctx.viewer else reminders.suggestions(hist, reminders.covered_refs(conn, ctx.user))
            doses = reminders.doses_for_day(conn, owner, member_ids=only)
        return render(request, "member.html", ctx, v=view, m=m, covs=covs, limits=limits, claims=claims, money=money,
                      meds_plan=meds_plan, sugg=sugg, problems=[p for p in hist["problems"] if p["active"]],
                      w=watch.member_status(view, doses),
                      organ_cards=organ_view.with_data(organ_view.index(data)), n_unassigned=len(data["unassigned"]))

    async def member_history(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        hist = await history.medical_history(ctx.records, m)
        sugg = []
        if not ctx.viewer:
            with ledger.connect() as conn:
                sugg = reminders.suggestions(hist, reminders.covered_refs(conn, ctx.user))
        return render(request, "history.html", ctx, m=m, h=hist, sugg_keys={s["key"] for s in sugg})

    async def member_labs(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        labs = await lab_history(ctx.records, m)
        return render(request, "labs.html", ctx, m=m, labs=labs, sections=lab_sections(labs))

    async def member_lab_panel(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        labs, originals = await asyncio.gather(lab_history(ctx.records, m), original_files(ctx.records, m))
        p = find_panel(labs, request.path_params["pkey"])
        if p is None:
            raise ValueError("Không tìm thấy nhóm xét nghiệm này.")
        cards = [{"g": g, "c": chart(g["points"], g["ref"], w=440, h=190, log=g.get("log", False)),
                  "qs": qual_strip(g["points"])} for g in p["items"]]
        return render(request, "lab_panel.html", ctx, m=m, p=p, cards=cards, originals=originals)

    # ---------------------------------------------------------- xem theo cơ quan (organs.py, organ_view.py)
    ORGAN_DONE = {"ai": "AI trên máy đã gợi ý — bấm Duyệt cho gợi ý đúng", "ai0": "AI trên máy không gợi ý được chỉ số nào",
                  "luu": "Đã lưu", "bo": "Đã bỏ — chỉ số quay lại mục chưa xếp"}

    async def member_organs(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        owner = ctx.client.owner
        if request.method == "POST":
            if ctx.viewer:
                raise ValueError(VIEWER_BLOCKED)
            f = await form_of(request)
            action, key = str(f.get("action") or ""), text_of(f, "key") or ""
            done = "luu"
            if action == "ai":
                with ledger.connect() as conn:
                    extra, pend = organs.approved(conn, owner), organs.pending(conn, owner)
                data = await organ_view.collect(ctx.records, m, extra)
                todo = {g["name"]: g["key"] for g in data["unassigned"] if g["key"] not in pend and g.get("name")}
                try:
                    got = await asyncio.to_thread(organs.suggest, list(todo))
                except ValueError as exc:
                    return render(request, "organs.html", ctx, **(await organ_page_ctx(ctx, m)), error=str(exc))
                with ledger.connect() as conn:
                    for name, (organ, reason) in got.items():
                        organs.save(conn, owner, todo[name], name, organ, status="pending", source="ai", reason=reason)
                done = "ai" if got else "ai0"
            elif action == "set" and key:
                with ledger.connect() as conn:
                    organs.save(conn, owner, key, text_of(f, "name") or key, str(f.get("organ") or ""),
                                status="approved", source="user")
            elif action == "approve" and key:
                with ledger.connect() as conn:
                    organs.approve(conn, owner, key)
            elif action == "forget" and key:
                with ledger.connect() as conn:
                    organs.forget(conn, owner, key)
                done = "bo"
            else:
                raise ValueError("Thao tác không hợp lệ.")
            return RedirectResponse(f"/thanh-vien/{m['id']}/co-quan?xong={done}#chua-xep", status_code=303)
        return render(request, "organs.html", ctx, **(await organ_page_ctx(ctx, m)),
                      done=ORGAN_DONE.get(request.query_params.get("xong") or ""))

    async def organ_page_ctx(ctx: Ctx, m: dict) -> dict:
        with ledger.connect() as conn:
            extra, pend = organs.approved(conn, ctx.client.owner), organs.pending(conn, ctx.client.owner)
        data = await organ_view.collect(ctx.records, m, extra)
        names = {g["key"]: g["name"] for g in data["labs"]}
        placed = [{"key": k, "name": names.get(k, k), "organ": organs.BY_KEY.get(v), "other": v == organs.OTHER}
                  for k, v in extra.items() if k in names]
        return {"m": m, "cards": organ_view.index(data), "unassigned": data["unassigned"], "pending": pend,
                "placed": placed, "organ_list": organs.ORGANS, "OTHER": organs.OTHER}

    async def member_organ(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        with ledger.connect() as conn:
            extra = organs.approved(conn, ctx.client.owner)
        data, originals = await asyncio.gather(organ_view.collect(ctx.records, m, extra), original_files(ctx.records, m))
        p = organ_view.page(data, request.path_params["okey"])
        if p is None:
            raise ValueError("Không có cơ quan này.")

        def card(g):
            return {"g": g, "c": chart(g["points"], g["ref"], w=440, h=190, log=g.get("log", False)),
                    "qs": qual_strip(g["points"])}
        return render(request, "organ.html", ctx, m=m, p=p, main=[card(g) for g in p["main"]],
                      related=[card(g) for g in p["related"]], originals=originals)

    async def member_search(request: Request, ctx: Ctx) -> Response:
        """Ô tìm trong hồ sơ một người: cơ quan, chỉ số, bệnh, phiếu kết quả, thuốc khớp với chữ gõ vào."""
        m = await ctx.member(request.path_params["mid"])
        with ledger.connect() as conn:
            extra = organs.approved(conn, ctx.client.owner)
        data = await organ_view.collect(ctx.records, m, extra)
        res = search_view.search(data, str(request.query_params.get("q") or "")[:80])
        return render(request, "search.html", ctx, m=m, r=res)

    async def member_organ_print(request: Request, ctx: Ctx) -> Response:
        """Bản tóm tắt một cơ quan để đưa bác sĩ (in hoặc lưu PDF): dị ứng, bệnh, chỉ số gần nhất, phiếu kết quả, thuốc."""
        m = await ctx.member(request.path_params["mid"])
        with ledger.connect() as conn:
            extra = organs.approved(conn, ctx.client.owner)
        view, data = await asyncio.gather(member_view(ctx.records, m), organ_view.collect(ctx.records, m, extra))
        p = organ_view.page(data, request.path_params["okey"])
        if p is None:
            raise ValueError("Không có cơ quan này.")
        return render(request, "organ_print.html", ctx, m=m, p=p, v=view, today=date.today().isoformat())

    async def member_insurance(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        f = await request.form()

        def number(k):
            return ledger.parse_money(text_of(f, k))
        with ledger.connect() as conn:
            if f.get("delete_id"):
                ledger.delete_coverage(conn, int(number("delete_id") or 0), ctx.key(m))
            else:
                ledger.upsert_coverage(conn, owner=ctx.user, member_name=m["name"], birth_date=m.get("birth_date"),
                                       kind=str(f.get("kind")), insurer=text_of(f, "insurer") or "",
                                       card_number=text_of(f, "card_number"), benefit_percent=number("benefit_percent"),
                                       primary_facility=text_of(f, "primary_facility"),
                                       annual_limit=number("annual_limit"), claim_deadline_days=number("claim_deadline_days"),
                                       valid_from=text_of(f, "valid_from"), valid_to=text_of(f, "valid_to"),
                                       note=text_of(f, "note"))
        return RedirectResponse(f"/thanh-vien/{m['id']}#bao-hiem", status_code=303)

    # ---------------------------------------------------------- nhập phiếu
    async def source_items(ctx: Ctx) -> list[dict]:
        """Các lần đã nhập vào hồ sơ (mới nhất trước), kèm số bản ghi theo loại."""
        sources = await ctx.client.list_sources()
        summaries = await asyncio.gather(*[ctx.client.source_summary(s["id"]) for s in sources])
        dates = await asyncio.gather(*[ctx.client.source_date(s["id"]) for s in sources])
        items = []
        for s, sm, d in zip(sources, summaries, dates):
            counts = {c["resource_type"]: c["count"] for c in sm.get("resource_type_counts") or []}
            pat = (sm.get("patient") or {}).get("resource_raw") or {}
            items.append({"id": s["id"], "kind": {"manual": "Tải lên"}.get(s.get("platform_type"), "Cổng bệnh viện"),
                          "created": (s.get("created_at") or "")[:10],
                          "patient": best_name(pat.get("name")),
                          "doc_date": d["date"], "editable": bool(d["draft_id"]),
                          "total": sum(counts.values()),
                          "counts": sorted(counts.items(), key=lambda kv: -kv[1])})
        items.sort(key=lambda x: x["created"], reverse=True)
        return items

    async def import_new(request: Request, ctx: Ctx) -> Response:
        members = await ctx.members()
        if request.method == "GET":
            opts = await asyncio.to_thread(extract_ai.providers)
            return render(request, "import_new.html", ctx, members=members, drafts=importer.list_drafts(ctx.user),
                          sources=await source_items(ctx),
                          ai_opts=opts, ai_choice=extract_ai.default_choice(opts, request.cookies.get(AI_COOKIE)),
                          preset=request.query_params.get("member"))
        f = await form_of(request)
        uploads = [u for u in f.getlist("files") if getattr(u, "filename", "")]
        is_fhir = [os.path.splitext(u.filename)[1].lower() in (".json", ".xml") for u in uploads]
        if any(is_fhir):  # file hồ sơ chuẩn FHIR: ghi thẳng, người bệnh nằm trong file nên không cần chọn người, không qua AI
            if not all(is_fhir):
                raise ValueError("Mỗi lần chỉ nhập một loại: hoặc ảnh/PDF phiếu khám, hoặc file hồ sơ FHIR (JSON/XML).")
            for up in uploads:
                data = await up.read()
                if len(data) > MAX_BUNDLE:
                    raise ValueError(f"File {up.filename} lớn hơn {MAX_BUNDLE // 1024 // 1024} MB.")
                await ctx.client.upload_bundle(data, filename=os.path.basename(up.filename))
            return RedirectResponse("/nhap-phieu#da-luu", status_code=303)
        manual = bool(f.get("manual"))   # «Nhập tay»: không ảnh hoặc không cần AI (vd mũi tiêm chỉ có tên + ngày)
        if not uploads and not manual:
            raise ValueError("Chọn ảnh/PDF phiếu, hoặc bấm «Nhập tay» nếu không có ảnh.")
        kind = f.get("kind") if f.get("kind") in KIND_LABEL else "khac"
        auto = f.get("member") == "__auto__"   # tự nhận người bệnh theo tên + năm sinh AI đọc trên phiếu
        if auto and (manual or not uploads or ai_choice_of(f) == "none"):
            raise ValueError("Tự nhận người bệnh cần ảnh/PDF và một AI để đọc phiếu — hoặc chọn thẳng thành viên.")
        new_member = None
        if f.get("member") == "__new__":
            new_member = {"name": (f.get("new_name") or "").strip(), "birth_date": (f.get("new_birth") or "").strip() or None,
                          "gender": f.get("new_gender") or None}
        member = None if auto else await importer.resolve_target_member(
            ctx.records, None if new_member else f.get("member"), new_member)
        saved = importer.save_uploads([(up.filename, await up.read()) for up in uploads])   # cùng kiểm tra với MCP
        choice = "none" if manual else ai_choice_of(f)
        mode, meta, doc = "tay", {}, None
        if saved and choice != "none":
            try:
                doc, meta = await asyncio.to_thread(extract_ai.extract, saved, None, choice)
                mode = "api"
            except ExtractionError as exc:  # AI lỗi: VẪN giữ ảnh + tạo bản nháp, báo lỗi trên trang soát
                meta = {"ai_error": str(exc), "via": choice}
        notes, cands = [], []
        if auto:
            if doc is None:   # AI lỗi → chưa nhận ra người; vẫn giữ ảnh trong bản nháp để đọc lại hoặc nhập tay
                doc = ExtractedDocument(document_kind="khac", patient=PatientOnDocument())
            member, cands, notes = importer.guess_member(members, doc)
        if doc is None:
            doc = ExtractedDocument(document_kind=kind, patient=PatientOnDocument(name=member["name"]))
        draft = importer.create_draft(doc, member, saved, mode=mode, meta=meta, owner=ctx.user,
                                      notes=notes, candidates=cands)
        resp = RedirectResponse(f"/nhap-phieu/{draft['id']}", status_code=303)
        return resp if manual else remember_ai(resp, choice, request)   # nhập tay không đè AI quen dùng

    async def import_review(request: Request, ctx: Ctx) -> Response:
        did = request.path_params["did"]

        def review(error: str | None = None, draft: dict | None = None) -> Response:
            draft = draft or importer.load_draft(did, ctx.user)
            return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"], error=error)

        if request.method == "POST":
            f = await form_of(request)
            action = f.get("action")
            if action == "discard":
                importer.discard_draft(did, ctx.user)
                return RedirectResponse("/nhap-phieu", status_code=303)
            if action == "ai":  # đọc (lại) bằng AI đã chọn — phiếu nhập tay, AI trước lỗi, hoặc muốn so AI khác
                draft = importer.load_draft(did, ctx.user)
                files = [Path(x) for x in draft["files"] if os.path.isfile(x)]
                if not files:
                    raise ValueError("Bản nháp không còn file ảnh/PDF để AI đọc.")
                choice = ai_choice_of(f)
                if choice == "none":
                    return review("Chọn một AI để đọc phiếu (hoặc nhập tay ngay trên trang này).", draft)
                try:
                    doc, meta = await asyncio.to_thread(extract_ai.extract, files, None, choice)
                except ExtractionError as exc:
                    return review(str(exc), draft)
                member, notes = None, None
                if draft["member"].get("auto"):
                    member, _, notes = importer.guess_member(await ctx.members(), doc)
                importer.update_draft(did, forms.keep_told(doc, f), ctx.user, mode="api", meta=meta, member=member,
                                      notes=notes)
                return remember_ai(RedirectResponse(f"/nhap-phieu/{did}", status_code=303), choice, request)
            try:
                doc = forms.parse(f)
            except ValueError as exc:
                return review(str(exc))
            target = None
            if (f.get("member.name") or "").strip():   # người được ghi hồ sơ sửa được; trùng tên + năm sinh với thành viên có sẵn thì gộp vào
                try:
                    target = await importer.resolve_target_member(
                        ctx.records, None, {"name": f.get("member.name"), "birth_date": f.get("member.birth_date"),
                                            "gender": f.get("member.gender") or None})
                except ImportFailed as exc:
                    return review(str(exc))
            importer.update_draft(did, doc, ctx.user, member=target)
            if action == "commit":
                target = importer.load_draft(did, ctx.user)["member"]
                try:
                    result = await importer.commit(ctx.client, did, force=bool(f.get("force")), owner=ctx.user)
                except importer.BlockedByWarnings as exc:
                    return review(exc.explain("sửa lại cho đúng, hoặc chắc chắn đúng thì tick ô «vẫn ghi» rồi ghi lại."))
                except ImportFailed as exc:
                    return review(str(exc))
                med_cta = None
                if doc.medications and doc.diagnoses:  # có bệnh + toa thuốc → mời lập lịch nhắc uống thuốc
                    med_cta = {"member": member_id(target["name"], target.get("birth_date")),
                               "ngay": doc.document_date, "count": len(doc.medications)}
                return render(request, "import_done.html", ctx, result=result, med_cta=med_cta)
            return RedirectResponse(f"/nhap-phieu/{did}#luu", status_code=303)
        return review()

    async def import_file(request: Request, ctx: Ctx) -> Response:
        draft = importer.load_draft(request.path_params["did"], ctx.user)
        return _serve(draft["files"], request.path_params["idx"])

    # ---------------------------------------------------------- bồi thường
    async def claims_page(request: Request, ctx: Ctx) -> Response:
        """Chi phí từng lần khám (tổng, BHYT, tư nhân, tự trả) + hồ sơ bồi thường. Kết quả duyệt bảo hiểm tư nhân đọc từ
        Finwealth (finwealth.py, chỉ đọc); hồ sơ trong sổ của app đã có kết quả bên đó thì không nhắc nộp nữa."""
        per = costs.period(request.query_params, date.today())
        members = await ctx.members()
        who = request.query_params.get("nguoi")
        who = who if who in {m["id"] for m in members} else None
        if _allow_finwealth(ctx):
            fw, visits = await asyncio.gather(finwealth.health_claims(), costs.member_visits(ctx.records, members))
        else:
            fw, visits = finwealth.off_result(), await costs.member_visits(ctx.records, members)
        with ledger.connect() as conn:
            all_claims = ledger.claims(conn, owner=ctx.user)
            invoices = ledger.invoices(conn, owner=ctx.user, start=per["start"], end=per["end"])
        table = costs.build(members, {m["id"]: ctx.key(m) for m in members}, visits, invoices, all_claims, fw,
                            per["start"], per["end"], who)
        open_claims = [c for c in all_claims if c["status"] in ledger.OPEN_STATUSES and c["id"] not in table["superseded"]]
        done = [c for c in all_claims if c["status"] not in ledger.OPEN_STATUSES]
        return render(request, "claims.html", ctx, open_claims=open_claims, done=done, per=per,
                      presets=costs.presets(date.today()), who=who, members=members, table=table, fw=fw,
                      settled=sum(1 for c in all_claims if c["id"] in table["superseded"] and c["status"] in ledger.OPEN_STATUSES))

    async def claim_update(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        with ledger.connect() as conn:
            ledger.update_claim(conn, request.path_params["cid"], owner=ctx.user, status=text_of(f, "status"),
                                amount_paid=ledger.parse_money(text_of(f, "amount_paid")),
                                claim_number=text_of(f, "claim_number"), note=text_of(f, "note"))
        return redirect(f.get("back"), "/boi-thuong")

    async def claim_file(request: Request, ctx: Ctx) -> Response:
        with ledger.connect() as conn:
            files = ledger.get_claim(conn, request.path_params["cid"], owner=ctx.user)["files"]
        return _serve(files, request.path_params["idx"])


    # ---------------------------------------------------------- bước 4: dòng thời gian, xét nghiệm, tài liệu, bản ghi
    async def member_timeline(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        days = await timeline(ctx.records, m)
        years = sorted({d["date"][:4] for d in days}, reverse=True)
        year = request.query_params.get("nam") or ("all" if len(days) <= 40 else (years[0] if years else "all"))
        shown = days if year == "all" else [d for d in days if d["date"].startswith(year)]
        return render(request, "timeline.html", ctx, m=m, days=shown, years=years, year=year, total=len(days))

    async def member_lab_detail(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        key = request.path_params["key"]
        labs, originals = await asyncio.gather(lab_history(ctx.records, m), original_files(ctx.records, m))
        g = next((x for x in labs if x["key"] == key), None)
        if g is None:   # đường dẫn cũ theo mã LOINC (trước khi gom theo chỉ số chuẩn) → nhóm chứa mã đó
            a = analytes.identify({"code": key})
            g = next((x for x in labs if x["code"] == key or (a and x["key"] == a.id)), None)
        if g is None:
            raise ValueError("Không tìm thấy xét nghiệm này.")
        return render(request, "lab_detail.html", ctx, m=m, g=g, c=chart(g["points"], g["ref"], w=720, h=270, log=g.get("log", False)),
                      qs=qual_strip(g["points"]), originals=originals)

    async def member_vaccines(request: Request, ctx: Ctx) -> Response:
        """Tiêm chủng: lộ trình đã tiêm (theo tuổi), mũi cần tiêm tiếp theo, từng bệnh đủ mũi chưa (web/vaccines.py)."""
        m = await ctx.member(request.path_params["mid"])
        imm, appt, enc = await asyncio.gather(ctx.records.rows(m, "Immunization"), ctx.records.rows(m, "Appointment"),
                                              ctx.records.rows(m, "Encounter"))
        return render(request, "vaccines.html", ctx, m=m,
                      p=vaccines.plan(imm, appt, enc, m.get("birth_date"), date.today()))

    async def member_nutrition(request: Request, ctx: Ctx) -> Response:
        """Dinh dưỡng: sữa, bữa ăn, món thường ăn theo từng thời kỳ (nutrition.py) + đánh giá với đường cân nặng.
        Tài khoản chỉ xem: chỉ xem (POST bị page() chặn). Sổ của chủ kho (ctx.client.owner) — người xem cũng thấy."""
        m = await ctx.member(request.path_params["mid"])
        owner, error, values = ctx.client.owner, None, None
        if request.method == "POST":
            f = await request.form()
            try:
                with ledger.connect() as conn:
                    if f.get("action") == "delete":
                        nutrition.delete(conn, owner, m["id"], int(f.get("plan_id") or 0))
                    else:
                        since, data = nutrition.from_form(f)
                        nutrition.save(conn, owner, m["id"], since, data)
                return redirect(f"/thanh-vien/{m['id']}/dinh-duong#danh-gia")
            except ValueError as exc:
                error, values = str(exc), nutrition.echo_form(f)
        with ledger.connect() as conn:
            hist = nutrition.history(conn, owner, m["id"])
        obs = [compact.observation(r) for r in await ctx.records.rows(m, "Observation")]
        latest = hist[0] if hist else None
        a = nutrition.assess(latest["data"] if latest else None, m, obs)
        return render(request, "nutrition.html", ctx, m=m, hist=hist, latest=latest, a=a, error=error,
                      fv=values or nutrition.to_form(latest["data"] if latest else None, date.today().isoformat()),
                      GROUPS=nutrition.GROUPS, MILK_KINDS=nutrition.MILK_KINDS, summary=nutrition.summary,
                      status=400 if error else 200)

    async def member_documents(request: Request, ctx: Ctx) -> Response:
        m = await ctx.member(request.path_params["mid"])
        rows = await ctx.records.rows(m, "DocumentReference")
        docs = []
        for r in rows:
            raw = r["resource_raw"]
            atts = [c.get("attachment") or {} for c in raw.get("content") or []]
            docs.append({"sid": r["source_id"], "rid": r["source_resource_id"], "date": (r.get("sort_date") or "")[:10],
                         "type": (raw.get("type") or {}).get("text") or r.get("sort_title") or "Tài liệu",
                         "description": raw.get("description"),
                         "files": [{"i": i, "title": a.get("title") or f"Tệp {i + 1}", "type": a.get("contentType") or "",
                                    "has": bool(a.get("data") or a.get("url"))} for i, a in enumerate(atts)]})
        return render(request, "documents.html", ctx, m=m, docs=docs)

    async def _safe_get(sid: str, rid: str | None, client) -> dict | None:
        if not rid:
            return None
        try:
            return await client.get_resource(sid, rid) or None
        except USER_ERRORS:
            return None

    RELATED_TYPES = ["Condition", "Observation", "MedicationRequest", "Procedure", "DiagnosticReport",
                     "DocumentReference", "Immunization", "ServiceRequest", "CarePlan", "Claim", "ExplanationOfBenefit"]

    async def record_page(request: Request, ctx: Ctx) -> Response:
        sid, rid = request.path_params["sid"], request.path_params["rid"]
        row = await ctx.client.get_resource(sid, rid)
        if not row:
            raise ValueError("Không tìm thấy bản ghi.")
        raw = row["resource_raw"]
        rtype = raw.get("resourceType", "")
        # Kết quả của phiếu (DiagnosticReport.result) — tra từng chỉ số để hiện bảng
        result_ids = [fhir_view.ref_id(x) for x in raw.get("result") or []][:150] if rtype == "DiagnosticReport" else []
        # Tham chiếu không kèm tên → tra bản ghi đích để có nhãn dễ đọc
        need = list(dict.fromkeys(i for i in (fhir_view.ref_id(r) for r in fhir_view.iter_refs(raw) if not r.get("display"))
                                  if i and i != rid and i not in result_ids))[:30]
        fetched = await asyncio.gather(*[_safe_get(sid, i, ctx.client) for i in result_ids + need])
        found = {i: r for i, r in zip(result_ids + need, fetched) if r}
        labels = {i: fhir_view.ref_label(r) for i, r in found.items()}
        results = []
        for i in result_ids:
            r = found.get(i)
            if r and (r.get("resource_raw") or {}).get("resourceType") == "Observation":
                o = compact.observation(r)
                results.append({"rid": i, "name": o.get("name"), "value": labvalues.value_text(o.get("value")),
                                "ref": o.get("reference_range"), "flag": is_flagged(o),
                                "interp": o.get("interpretation")})
        related = []
        if rtype == "Encounter":  # mọi thứ trỏ về lần khám này trong cùng nguồn
            batches = await asyncio.gather(*[ctx.client.query_all(t, {"source_id": sid}) for t in RELATED_TYPES])
            for t, rows in zip(RELATED_TYPES, batches):
                items = []
                for r in rows:
                    if history.encounter_ref(r["resource_raw"]) != rid:
                        continue
                    text = fhir_view.title_of(r["resource_raw"], r)
                    flag = False
                    if t == "Observation":
                        o = compact.observation(r)
                        text = f"{o.get('name') or text}: {labvalues.value_text(o.get('value'))}"
                        flag = is_flagged(o)
                    items.append({"text": text, "rid": r["source_resource_id"], "flag": flag})
                if items:
                    related.append({"type": t, "label": fhir_view.TYPE_LABEL.get(t, t), "items": items})
        files = fhir_view.file_entries(raw, sid, rid)
        # phiếu gốc (ảnh/PDF) của CÙNG lần nhập — để đối chiếu số trên trang này với giấy (AI có thể đọc sai)
        originals = []
        if rtype not in ("DocumentReference", "Binary", "Patient", "Practitioner", "Organization", "Location"):
            for d in await ctx.client.query_all("DocumentReference", {"source_id": sid}, max_rows=50):
                originals += [f for f in fhir_view.file_entries(d["resource_raw"], sid, d["source_resource_id"])
                              if f["src"] and f["src"] != "external"]
        member = None
        if rtype not in ("Practitioner", "Organization", "Location"):
            member = next((m for m in await ctx.members() if sid in m["source_ids"]), None)
        rows = fhir_view.describe(raw, sid, labels)
        if ctx.viewer:   # danh bạ bác sĩ không mở cho tài khoản chỉ xem → tên bác sĩ hiện như chữ thường
            for r in rows:
                for p in r["parts"]:
                    if str(p.get("href") or "").startswith("/bac-si"):
                        p.pop("href")
        return render(request, "record.html", ctx, row=row, raw=raw, rtype=rtype, sid=sid, rid=rid,
                      title=fhir_view.title_of(raw, row), rows=rows,
                      results=results, related=related, files=files, originals=originals, member=member,
                      raw_json=json.dumps(redact_base64(raw), ensure_ascii=False, indent=2))

    async def record_attachment(request: Request, ctx: Ctx) -> Response:
        """File đính kèm lấy TỪ KHO HỒ SƠ (theo tài khoản) — còn nguyên kể cả khi file gốc trên máy đã mất.
        Nội dung là dữ liệu nhập từ ngoài → mọi loại trừ PDF trả kèm CSP sandbox (HTML/SVG trong hồ sơ không chạy
        được script trên origin của app)."""
        sid, rid = request.path_params["sid"], request.path_params["rid"]
        row = await ctx.client.get_resource(sid, rid)
        atts = fhir_view.attachments((row or {}).get("resource_raw") or {})
        idx = request.path_params["idx"]
        if idx >= len(atts):
            return Response("Không có tệp.", status_code=404)
        att = atts[idx]
        src = fhir_view.attachment_source(att)
        ctype = fhir_view.media_type(att)
        if src == "data":
            data = base64.b64decode(att["data"])
        elif src and src.startswith("binary:"):
            b = await _safe_get(sid, src[7:], ctx.client)
            braw = (b or {}).get("resource_raw") or {}
            if not braw.get("data"):
                return Response("Không tìm thấy tệp trong hồ sơ.", status_code=404)
            data = base64.b64decode(braw["data"])
            ctype = ctype or (braw.get("contentType") or "").split(";")[0].strip().lower()
        else:
            return Response("Tệp không lưu kèm trong hồ sơ.", status_code=404)
        ctype = ctype or "application/octet-stream"
        kind = fhir_view.view_kind({"contentType": ctype})
        disp = "attachment" if request.query_params.get("tai") == "1" or kind == "download" else "inline"
        headers = {**file_headers(ctype), "Content-Disposition": content_disposition(disp, att.get("title") or f"tep-{idx + 1}")}
        return Response(data, media_type=ctype, headers=headers)

    # ---------------------------------------------------------- bước 5: nguồn hồ sơ, người dùng, khác
    async def sources_page(request: Request, ctx: Ctx) -> Response:
        return RedirectResponse("/nhap-phieu#da-luu", status_code=303)   # đường dẫn cũ: nay gộp vào trang Nhập hồ sơ

    async def source_detail(request: Request, ctx: Ctx, error: str | None = None) -> Response:
        sid = request.path_params["sid"]
        sm, doc = await asyncio.gather(ctx.client.source_summary(sid), ctx.client.source_date(sid))
        counts = sorted(((c["resource_type"], c["count"]) for c in sm.get("resource_type_counts") or []),
                        key=lambda kv: -kv[1])
        rtype = request.query_params.get("loai") or (counts[0][0] if counts else None)
        rows = await ctx.client.query(rtype, {"source_id": sid}, limit=200) if rtype else []
        return render(request, "source_detail.html", ctx, sid=sid, counts=counts, rtype=rtype, doc=doc, error=error,
                      saved=request.query_params.get("da-sua") == "1", today=date.today().isoformat(),
                      rows=[{"rid": r["source_resource_id"], "date": (r.get("sort_date") or "")[:10],
                             "title": r.get("sort_title") or rtype} for r in rows])

    async def source_set_date(request: Request, ctx: Ctx) -> Response:
        """Sửa / bổ sung ngày của phiếu đã lưu (AI đọc thiếu hoặc sai ngày) — khỏi phải xoá rồi nhập lại."""
        sid = request.path_params["sid"]
        f = await request.form()
        try:
            res = await ctx.client.set_source_date(sid, text_of(f, "date") or "")
        except StoreError as exc:
            return await source_detail(request, ctx, error=str(exc))
        importer.set_committed_date(res["draft_id"], res["new_date"], ctx.user)
        return RedirectResponse(f"/nguon/{sid}?da-sua=1", status_code=303)

    async def source_delete(request: Request, ctx: Ctx) -> Response:
        await ctx.client.delete_source(request.path_params["sid"])
        return RedirectResponse("/nhap-phieu#da-luu", status_code=303)

    async def users_page(request: Request, ctx: Ctx) -> Response:
        me = ctx.account   # tài khoản ĐĂNG NHẬP (ctx.client.me() là chủ kho đang mở — với tài khoản chỉ xem là người khác)
        is_admin = me["role"] == "admin"
        members = await ctx.members() if is_admin else []
        error = None
        draft = None
        if request.method == "POST":
            if not is_admin:
                raise ValueError("Chỉ quản trị viên mới tạo và quản lý được tài khoản.")
            form = await request.form()
            try:
                done, who = manage_account(form, me["username"], members)
            except USER_ERRORS as exc:
                error = str(exc)
                if str(form.get("action") or "create") == "create":   # tạo lỗi: giữ chữ đã gõ + ô đã tick, KHÔNG giữ mật khẩu
                    draft = {"full_name": text_of(form, "full_name") or "", "username": text_of(form, "username") or "",
                             "kind": str(form.get("kind") or "viewer"), "member_ids": form.getlist("member_ids")}
            else:
                return RedirectResponse(f"/nguoi-dung?{urlencode({'xong': done, 'u': who})}", status_code=303)
        if is_admin:
            with ledger.connect() as conn:
                accounts = users.list_all(conn)
        else:
            accounts = [me]
        q = request.query_params
        done = f"{ACCOUNT_DONE[q['xong']]}: @{q.get('u', '')}" if q.get("xong") in ACCOUNT_DONE else None
        return render(request, "users.html", ctx, status=400 if error else 200, users=accounts, me=me, is_admin=is_admin,
                      members=members, names={m["id"]: m["name"] for m in members}, error=error, done=done,
                      draft=draft)

    async def password_page(request: Request, ctx: Ctx) -> Response:
        if request.method == "POST":
            f = await request.form()
            remember = auth.remembered(request.cookies.get(auth.COOKIE))   # phiên mới giữ lựa chọn lúc đăng nhập
            try:
                sid = await auth.change_password(ctx.user, str(f.get("current") or ""), str(f.get("password") or ""),
                                                 str(f.get("password2") or ""), remember)
            except USER_ERRORS as exc:
                return render(request, "password.html", ctx, status=400, error=str(exc))
            return set_session(RedirectResponse("/doi-mat-khau?xong=1", status_code=303), sid, remember, request)
        return render(request, "password.html", ctx, done=request.query_params.get("xong") == "1")

    async def more_page(request: Request, ctx: Ctx) -> Response:
        return render(request, "more.html", ctx, me=ctx.account, shared=await ctx.members() if ctx.viewer else [],
                      mcp_url=f"http://{settings.http_host}:{settings.http_port}/mcp")

    # ---------------------------------------------------------- bác sĩ / nhân viên y tế
    async def _directory(ctx: Ctx) -> list[dict]:
        members = await ctx.members()
        prac_rows, encs = await asyncio.gather(
            ctx.client.query_all("Practitioner"), asyncio.gather(*[ctx.records.rows(m, "Encounter") for m in members]))
        with ledger.connect() as conn:
            cards = practitioners.load_cards(conn, ctx.user)
        return practitioners.build_directory(prac_rows, cards, list(zip(members, encs)))

    async def practitioners_page(request: Request, ctx: Ctx) -> Response:
        if request.method == "POST":
            with ledger.connect() as conn:
                key = practitioners.save_card(conn, ctx.user, dict(await request.form()))
            return RedirectResponse(f"/bac-si/{practitioners.group_id(key)}", status_code=303)
        groups = await _directory(ctx)
        q = compact.fold(request.query_params.get("q"))
        if q:
            groups = [g for g in groups if q in compact.fold(" ".join(filter(None, [
                g["name"], g["info"].get("specialty"), g["facility"], *g["members"], *g["display_names"]])))]
        return render(request, "practitioners.html", ctx, groups=groups, sections=practitioners.by_hospital(groups),
                      q=request.query_params.get("q") or "",
                      prefill=request.query_params.get("ten") or "")

    async def practitioner_page(request: Request, ctx: Ctx) -> Response:
        groups = await _directory(ctx)
        g = practitioners.find_group(groups, gid=request.path_params["gid"])
        if not g:
            raise ValueError("Không tìm thấy bác sĩ này trong danh bạ.")
        if request.method == "POST":
            f = await request.form()
            action = f.get("action")
            with ledger.connect() as conn:
                if action == "save":
                    key = practitioners.save_card(conn, ctx.user, dict(f), old_key=g["key"],
                                                  keep_key=bool(g["records"] or g["visits"]))
                    return RedirectResponse(f"/bac-si/{practitioners.group_id(key)}", status_code=303)
                if action == "delete":
                    if not g["card"]:
                        raise ValueError("Chưa có thông tin nào do bạn nhập cho bác sĩ này.")
                    practitioners.delete_card(conn, ctx.user, g["key"])
                    # còn hồ sơ gốc / lịch sử khám thì vẫn hiện trong danh bạ, chỉ mất phần bạn đã nhập
                    return RedirectResponse("/bac-si" if not (g["records"] or g["visits"]) else f"/bac-si/{g['id']}", status_code=303)
                if action == "favorite":
                    practitioners.set_favorite(conn, ctx.user, g["key"], g["name"], not g["favorite"])
                    return redirect(f.get("back") or f"/bac-si/{g['id']}", "/bac-si")
            raise ValueError("Thao tác không hợp lệ.")
        return render(request, "practitioner.html", ctx, g=g)

    async def practitioner_from_record(request: Request, ctx: Ctx) -> Response:
        sid, rid = request.path_params["sid"], request.path_params["rid"]
        g = practitioners.find_group(await _directory(ctx), sid=sid, rid=rid)
        return RedirectResponse(f"/bac-si/{g['id']}" if g else f"/ban-ghi/{sid}/{rid}", status_code=303)

    # ---------------------------------------------------------- nhắc uống thuốc
    def _all_visits(h: dict) -> list[dict]:
        seen, out = set(), []
        for v in h["unassigned"] + [v for p in h["problems"] for v in p["visits"]]:
            if v["key"] not in seen:
                seen.add(v["key"])
                out.append(v)
        return out

    async def meds_page(request: Request, ctx: Ctx) -> Response:
        members = await ctx.members()
        hists = await asyncio.gather(*[history.medical_history(ctx.records, m) for m in members])
        day = request.query_params.get("ngay") or ""
        day = day if is_day(day) else today_iso()
        owner, only = await ctx.meds_scope()
        with ledger.connect() as conn:
            doses = reminders.doses_for_day(conn, owner, day, member_ids=only)
            rows = reminders.list_for(conn, owner, member_ids=only)
            covered = reminders.covered_refs(conn, owner)
        # Đơn thuốc theo lần khám, mỗi lần một thẻ. Đơn CÒN TRONG ĐỢT mà chưa đặt nhắc hết → lên đầu (mục Đang uống).
        color = {m["id"]: charts.SERIES[i] if i < len(charts.SERIES) else "other" for i, m in enumerate(members)}
        cards = sorted(({**c, "member": m, "color": color[m["id"]]} for m, h in zip(members, hists)
                        for c in reminders.prescriptions(h, covered)), key=lambda c: c["date"] or "", reverse=True)
        current = [c for c in cards if c["in_course"] and not c["all_covered"]]
        past = [c for c in cards if c not in current]
        people = [{"m": m, "n": n} for m in members if (n := sum(c["member"]["id"] == m["id"] for c in past))]
        who = request.query_params.get("nguoi")
        if who in {p["m"]["id"] for p in people}:          # lọc một người: mọi đơn của người đó
            shown = [c for c in past if c["member"]["id"] == who]
        else:                                              # mặc định: đơn gần đây của cả nhà (không có thì vài đơn mới nhất)
            who, cutoff = None, (date.fromisoformat(today_iso()) - timedelta(days=MEDS_RECENT_DAYS)).isoformat()
            shown = [c for c in past if (c["date"] or "") >= cutoff] or past[:6]
        running = [r for r in rows if r["running"] or r["upcoming"]]
        ics_ids = {r["member_id"] for r in running}
        return render(request, "meds.html", ctx, doses=doses, members=members, running=running,
                      ics_people=[m for m in members if m["id"] in ics_ids],
                      ended=[r for r in rows if not (r["running"] or r["upcoming"])][:20],
                      current=current, shown=shown, people=people, who=who, older=len(past) - len(shown))

    async def meds_new(request: Request, ctx: Ctx) -> Response:
        members = await ctx.members()
        if request.method == "POST":
            f = await request.form()
            m = resolve_member(members, str(f.get("member") or ""))
            n_rows = int(f.get("n") or 0)
            made = 0
            with ledger.connect() as conn:
                for i in range(min(n_rows, 40)):
                    p = f"rows.{i}."
                    if not f.get(p + "on"):
                        continue
                    name = str(f.get(p + "name") or "").strip()
                    times = reminders.parse_times(str(f.get(p + "times") or ""))
                    reminders.create(conn, owner=ctx.user, member=m, med_name=name, times=times,
                                     start=text_of(f, p + "start") or today_iso(), end=text_of(f, p + "end"),
                                     dosage=text_of(f, p + "dosage"), visit_date=text_of(f, "visit_date"),
                                     facility=text_of(f, "facility"), conditions=text_of(f, "conditions"),
                                     source_ref=text_of(f, p + "ref"), note=text_of(f, p + "note"))
                    made += 1
            if not made:
                raise ValueError("Chưa chọn thuốc nào để nhắc.")
            return RedirectResponse("/nhac-thuoc", status_code=303)
        mid = request.query_params.get("member")
        m = resolve_member(members, mid) if mid else (members[0] if members else None)
        if not m:
            raise ValueError("Chưa có thành viên nào.")
        visit, rows = None, []
        if request.query_params.get("ngay"):
            day, noi = request.query_params["ngay"], request.query_params.get("noi")
            visits = _all_visits(await history.medical_history(ctx.records, m))
            visit = next((v for v in visits if v["date"] == day and v["meds"] and (noi is None or v["key"][1] == noi)), None)
            if visit:
                with ledger.connect() as conn:
                    covered = reminders.covered_refs(conn, ctx.user)
                rows = [{**r, "covered": r["source_ref"] in covered} for r in reminders.propose(visit)]
        if not rows:  # tự nhập một thuốc
            rows = [{"name": "", "dosage": "", "times": ["08:00"], "start": today_iso(), "end": None,
                     "prn": False, "note": None, "unsure": False, "finished": False, "source_ref": "", "checked": True,
                     "covered": False, "days": None}]
        return render(request, "meds_new.html", ctx, m=m, members=members, visit=visit, rows=rows)

    async def meds_dose(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        owner, only = await ctx.meds_scope()   # tài khoản chỉ xem: chỉ liều của người được xem
        with ledger.connect() as conn:
            reminders.set_taken(conn, int(f.get("rid") or 0), owner, str(f.get("day") or ""), str(f.get("slot") or ""),
                                taken=f.get("on") == "1", member_ids=only)
        if request.headers.get("x-requested-with") == "fetch":
            return Response(status_code=204)
        return redirect(f.get("back"), "/nhac-thuoc")

    async def meds_update(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        rid, action = request.path_params["rid"], f.get("action")
        with ledger.connect() as conn:
            if action == "delete":
                reminders.delete(conn, rid, ctx.user)
            elif action in ("stop", "resume"):
                reminders.update(conn, rid, ctx.user, active=action == "resume")
            elif action == "save":
                reminders.update(conn, rid, ctx.user, times=reminders.parse_times(str(f.get("times") or "")),
                                 end=str(f.get("end") or "") or None, note=str(f.get("note") or ""))
            else:
                raise ValueError("Thao tác không hợp lệ.")
        return RedirectResponse("/nhac-thuoc#lich", status_code=303)

    async def meds_ics(request: Request, ctx: Ctx) -> Response:
        mid = request.query_params.get("member")
        owner, only = await ctx.meds_scope()
        with ledger.connect() as conn:
            rows = [r for r in reminders.list_for(conn, owner, member_id=mid or None, member_ids=only)
                    if r["running"] or r["upcoming"]]
        if not rows:   # file lịch rỗng: iPhone chỉ báo "Safari không thể tải tệp này về" → nói rõ lý do
            return render(request, "error.html", ctx, status=404, message="Chưa có lịch nhắc nào đang chạy để tải về. " + (
                "Nhờ người quản trị lập lịch nhắc từ đơn thuốc." if ctx.viewer else "Lập lịch nhắc từ đơn thuốc trước (nút «Lập lịch nhắc»)."))
        name = f"nhac-uong-thuoc-{mid}.ics" if mid else "nhac-uong-thuoc.ics"
        # inline: iPhone mở thẳng bảng "Thêm vào Lịch"; tải dạng attachment trong app cài màn hình chính hay bị từ chối
        return Response(reminders.ics(rows), media_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition": content_disposition("inline", name), "Cache-Control": "no-store"})

    async def followups_ics(request: Request, ctx: Ctx) -> Response:
        """Lịch tái khám sắp tới của những người tài khoản này được xem → file lịch (điện thoại tự nhắc trước 1 ngày)."""
        members = await ctx.members()
        skipped = ctx.skipped()
        fus = await asyncio.gather(*[member_followups(ctx.records, m, skipped=skipped.get(m["id"], frozenset()))
                                     for m in members])
        items = sorted(({**a, "member_name": m["name"]} for m, f in zip(members, fus) for a in f["upcoming"]),
                       key=lambda a: a["date"])
        if not items:
            return render(request, "error.html", ctx, status=404,
                          message="Chưa có lịch tái khám nào sắp tới — ngày hẹn được lấy từ phiếu khám đã nhập.")
        return Response(reminders.followups_ics(items), media_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition": content_disposition("inline", "lich-tai-kham.ics"),
                                 "Cache-Control": "no-store"})

    def _serve(files: list[str], idx: int) -> Response:
        """Chỉ phục vụ file nằm trong danh sách của bản nháp/hồ sơ — không nhận đường dẫn tự do. Loại file theo NỘI DUNG;
        ảnh/PDF xem tại chỗ, loại khác tải về; CSP sandbox + nosniff để file HTML/SVG không chạy script trên app."""
        if idx >= len(files) or not os.path.isfile(files[idx]):
            return Response("Không còn file trên máy.", status_code=404)
        data = sealed.read(files[idx])                    # file gốc mã hoá trên đĩa (sealed.py) → giải mã khi xem
        kind = importer.sniff_kind(data[:16])
        return Response(data, media_type=kind or "application/octet-stream", headers={
            **file_headers(kind or ""),
            "Content-Disposition": content_disposition("inline" if kind else "attachment", os.path.basename(files[idx]))})

    async def service_worker(request: Request) -> Response:
        """App cài lên màn hình chính: service worker phải nằm ở gốc để có phạm vi cả app. Không chứa dữ liệu nào."""
        return FileResponse(HERE / "static" / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"})

    routes = [
        Route("/dang-nhap", login_page, methods=["GET", "POST"]),
        Route("/dang-xuat", logout_page, methods=["POST"]),
        Route("/sw.js", service_worker, methods=["GET"]),
        Mount("/static", app=VersionedStatic(directory=str(HERE / "static")), name="static"),
    ]
    for path, handler, methods in [
        ("/", home, ("GET",)),
        ("/bang-dieu-khien", dashboard_post, ("POST",)),
        ("/viec-can-lam/bo-qua", action_skip, ("POST",)),
        ("/theo-doi", tracking_page, ("GET",)),
        ("/thanh-vien/{mid}", member_page, ("GET",)),
        ("/thanh-vien/{mid}/tien-su", member_history, ("GET",)),
        ("/bac-si", practitioners_page, ("GET", "POST")),
        ("/bac-si/ban-ghi/{sid}/{rid}", practitioner_from_record, ("GET",)),
        ("/bac-si/{gid}", practitioner_page, ("GET", "POST")),
        ("/nhac-thuoc", meds_page, ("GET",)),
        ("/nhac-thuoc/tao", meds_new, ("GET", "POST")),
        ("/nhac-thuoc/uong", meds_dose, ("POST",)),
        ("/nhac-thuoc/lich.ics", meds_ics, ("GET",)),
        ("/tai-kham.ics", followups_ics, ("GET",)),
        ("/nhac-thuoc/{rid:int}", meds_update, ("POST",)),
        ("/thanh-vien/{mid}/xet-nghiem", member_labs, ("GET",)),
        ("/thanh-vien/{mid}/bao-hiem", member_insurance, ("POST",)),
        ("/nhap-phieu", import_new, ("GET", "POST")),
        ("/nhap-phieu/{did}", import_review, ("GET", "POST")),
        ("/nhap-phieu/{did}/tep/{idx:int}", import_file, ("GET",)),
        ("/boi-thuong", claims_page, ("GET",)),
        ("/boi-thuong/{cid:int}", claim_update, ("POST",)),
        ("/boi-thuong/{cid:int}/tep/{idx:int}", claim_file, ("GET",)),
        ("/thanh-vien/{mid}/dong-thoi-gian", member_timeline, ("GET",)),
        ("/thanh-vien/{mid}/nhom-xet-nghiem/{pkey}", member_lab_panel, ("GET",)),
        ("/thanh-vien/{mid}/co-quan", member_organs, ("GET", "POST")),
        ("/thanh-vien/{mid}/co-quan/{okey}", member_organ, ("GET",)),
        ("/thanh-vien/{mid}/co-quan/{okey}/in", member_organ_print, ("GET",)),
        ("/thanh-vien/{mid}/tim", member_search, ("GET",)),
        ("/thanh-vien/{mid}/xet-nghiem/{key:path}", member_lab_detail, ("GET",)),
        ("/thanh-vien/{mid}/tai-lieu", member_documents, ("GET",)),
        ("/thanh-vien/{mid}/tiem-chung", member_vaccines, ("GET",)),
        ("/thanh-vien/{mid}/dinh-duong", member_nutrition, ("GET", "POST")),
        ("/ban-ghi/{sid}/{rid}", record_page, ("GET",)),
        ("/ban-ghi/{sid}/{rid}/tep/{idx:int}", record_attachment, ("GET",)),
        ("/nguon", sources_page, ("GET",)),
        ("/nguon/{sid}", source_detail, ("GET",)),
        ("/nguon/{sid}/xoa", source_delete, ("POST",)),
        ("/nguon/{sid}/ngay", source_set_date, ("POST",)),
        ("/nguoi-dung", users_page, ("GET", "POST")),
        ("/doi-mat-khau", password_page, ("GET", "POST")),
        ("/khac", more_page, ("GET",)),
    ]:
        routes.append(Route(path, page(handler, VIEWER_PAGES.get(path, ())), methods=list(methods)))
    unknown = set(VIEWER_PAGES) - {r.path for r in routes}
    if unknown:   # gõ sai đường dẫn = lặng lẽ chặn nhầm cả trang với tài khoản chỉ xem
        raise RuntimeError(f"VIEWER_PAGES có trang không tồn tại: {sorted(unknown)}")

    # ---------------------------------------------------------- MCP cùng tiến trình, cùng cổng
    app = http_app(settings)
    app.router.routes.extend(routes)
    # token chỉ đọc (MCP_READ_TOKEN) → server MCP thứ hai chỉ có tool đọc; lifespan chạy chung với app chính
    read_app = None
    if settings.mcp_read_token:
        read_app = http_app(settings, read_only=True)
        merge_lifespan(app, read_app)
    mcp_auth = TokenAuth(app, settings.mcp_auth_token, read_app, settings.mcp_read_token)
    token = settings.mcp_auth_token or settings.mcp_read_token
    # Nén trang web (HTML có biểu đồ SVG tới ~300KB → ~30KB). /mcp đi riêng, không qua lớp nén; Starlette cũng không
    # nén luồng text/event-stream.
    web = GZipMiddleware(app, minimum_size=1000)

    async def asgi(scope, receive, send):
        path = scope.get("path") or ""
        if scope["type"] == "http" and path == HEALTHZ_PATH and scope.get("method") in ("GET", "HEAD"):
            return await healthz(scope, send)   # trước cả đăng nhập: chỉ trả "ok", không đụng dữ liệu
        if scope["type"] == "http" and (path == "/mcp" or path.startswith("/mcp/")):
            if env_flag("HF_WEB_DISABLE_MCP"):
                await _plain(send, 404, b"Not Found")
                return
            if not token:
                await _plain(send, 503, b"MCP chua bat: dat MCP_AUTH_TOKEN / MCP_READ_TOKEN")
                return
            return await mcp_auth(scope, receive, send)
        return await web(scope, receive, send)

    async def _plain(send, status, body):
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": body})

    asgi.routes = routes   # test duyệt mọi trang: trang nào ngoài VIEWER_PAGES cũng phải chặn tài khoản chỉ xem
    return asgi


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = Settings.from_env()
    import uvicorn
    logger.info("[health_finwealth] http://%s:%d  (web: /  ·  MCP: /mcp)", settings.http_host, settings.http_port)
    uvicorn.run(build(settings), host=settings.http_host, port=settings.http_port, log_level="warning")


if __name__ == "__main__":
    main()
