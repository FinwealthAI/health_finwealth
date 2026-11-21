"""Health Finwealth — MỘT dịch vụ: giao diện web (/) + MCP (/mcp), dữ liệu trong kho riêng (health_finwealth/store).

  python -m health_finwealth.web            # nghe MCP_HOST:MCP_PORT (IP Tailscale)

Web: đăng nhập bằng tài khoản trong kho (xem auth.py). MCP: Bearer MCP_AUTH_TOKEN, đọc/ghi theo MCP_OWNER.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import sys
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlencode

from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .. import analytes, compact, ledger
from ..errors import StoreError
from ..config import Settings
from ..names import best_name
from ..store.local import LocalStore
from ..records import HealthRecords, MemberNotFound, member_id, resolve_member
from ..vn_import import extract_ai, importer
from ..vn_import.fhir import KIND_LABEL
from ..vn_import.schema import ExtractedDocument, PatientOnDocument
from . import auth, charts, dashboard, fhir_view, forms, history, practitioners, reminders, watch
from .health_view import TYPE_LABEL, chart, find_panel, is_flagged, lab_history, lab_sections, member_view, qual_strip, timeline
from .health_view import value_text as health_value
from .icons import icon

logger = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
APP_NAME = "Health Finwealth"
MAX_UPLOAD = 15 * 1024 * 1024

templates = Jinja2Templates(directory=str(HERE / "templates"))


def _dmy(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        return date.fromisoformat(str(iso)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(iso)


def _days_until(iso: str | None) -> int | None:
    try:
        return (date.fromisoformat(str(iso)[:10]) - date.today()).days
    except (TypeError, ValueError):
        return None


templates.env.filters.update(dmy=_dmy, vnd=ledger.vnd, days_until=_days_until,
                             basename=lambda p: os.path.basename(str(p)))
templates.env.globals.update(APP_NAME=APP_NAME, KIND_LABEL=KIND_LABEL, CLAIM_STATUS=ledger.CLAIM_STATUS,
                             today=lambda: date.today().isoformat())

VITAL_KINDS = {"huyet_ap": "Huyết áp", "mach": "Mạch", "nhiet_do": "Nhiệt độ", "can_nang": "Cân nặng",
               "chieu_cao": "Chiều cao", "bmi": "BMI", "spo2": "SpO2", "nhip_tho": "Nhịp thở", "vong_bung": "Vòng bụng"}
VISIT_KINDS = {"ngoai_tru": "Ngoại trú", "noi_tru": "Nội trú", "cap_cuu": "Cấp cứu",
               "kham_suc_khoe": "Khám sức khoẻ", "tu_xa": "Khám từ xa"}
FLAGS = {"cao": "Cao", "thap": "Thấp", "bat_thuong": "Bất thường", "binh_thuong": "Bình thường"}
templates.env.globals.update(VITAL_KINDS=VITAL_KINDS, VISIT_KINDS=VISIT_KINDS, FLAGS=FLAGS, TYPE_LABEL=TYPE_LABEL)
templates.env.filters.update(urlq=lambda s: quote(str(s), safe=''))
templates.env.globals.update(
    icon=icon, WIDGETS=dashboard.WIDGETS, TYPE_NAME=fhir_view.TYPE_NAME, SERIES=charts.SERIES, vnd=ledger.vnd,
    ALLERGY_CAT=fhir_view.ENUMS["category"], CRITICALITY=fhir_view.ENUMS["criticality"],
    CLINICAL=fhir_view.ENUMS["clinicalStatus"], GENDER=fhir_view.ENUMS["gender"])
def static_url(name: str) -> str:
    """/static/<name>?v=<mtime> — đổi file CSS/JS là đổi URL, trình duyệt không dùng bản cũ trong cache
    (StaticFiles không gửi Cache-Control nên trình duyệt tự đoán thời hạn cache và có thể giữ bản cũ nhiều giờ)."""
    try:
        v = format(os.stat(HERE / "static" / name).st_mtime_ns, "x")
    except OSError:
        v = "0"
    return f"/static/{name}?v={v}"


templates.env.globals.update(static_url=static_url, ai_providers=extract_ai.providers, ai_default=extract_ai.default_choice)
AI_COOKIE = "hf_ai"  # AI đã chọn lần trước (chỉ là tên lựa chọn, không phải dữ liệu nhạy cảm)


def ai_choice_of(form) -> str:
    """Lựa chọn AI trên form: 'local' | 'openrouter' | 'gemini' | 'none'. Form cũ (ô tick use_ai) → theo cấu hình."""
    choice = str(form.get("ai") or "").strip()
    if choice in (*extract_ai.IDS, "none"):
        return choice
    return (extract_ai.provider() or "none") if form.get("use_ai") else "none"


def remember_ai(resp: Response, choice: str) -> Response:
    resp.set_cookie(AI_COOKIE, choice, max_age=365 * 86400, httponly=True, samesite="strict")
    return resp
templates.env.filters.update(
    fold=compact.fold, short_name=lambda n: (str(n or "").split() or [""])[-1],
    qs=lambda d: urlencode({k: v for k, v in d.items() if v is not None}),
    num=lambda v: f"{v:,}".replace(",", ".") if isinstance(v, int) else v)


def content_disposition(kind: str, name: str) -> str:
    """Header Content-Disposition an toàn cho tên tiếng Việt: bản ASCII + filename* UTF-8 (RFC 6266).
    Header HTTP chỉ nhận latin-1 — đưa thẳng 'phiếu.jpg' vào sẽ làm Starlette lỗi."""
    clean = "".join(ch for ch in name if ch.isalnum() or ch in "._- ").strip() or "tep"
    ascii_name = "".join(ch for ch in unicodedata.normalize("NFKD", clean.replace("đ", "d").replace("Đ", "D"))
                         if ch.isascii() and (ch.isalnum() or ch in "._-")) or "tep"
    return f"{kind}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(clean)}"


def redact_base64(value):
    """Bản sao resource để hiện 'dữ liệu gốc': thay base64 dài bằng chú thích độ dài."""
    if isinstance(value, dict):
        return {k: (f"<{len(v)} ký tự base64>" if k == "data" and isinstance(v, str) and len(v) > 120 else redact_base64(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_base64(v) for v in value]
    return value


# ------------------------------------------------------------------ tiện ích request
class Ctx:
    """Phiên đăng nhập + kho dữ liệu CỦA NGƯỜI DÙNG (mọi truy vấn giới hạn theo tài khoản)."""

    def __init__(self, settings: Settings, sess: dict):
        self.user = sess["username"]
        self.client = LocalStore(self.user)
        self.records = HealthRecords(self.client)

    async def close(self):
        await self.client.aclose()


def render(request: Request, name: str, ctx: Ctx | None = None, status: int = 200, **kw) -> Response:
    kw.setdefault("user", ctx.user if ctx else None)
    kw.setdefault("path", request.url.path)
    resp = templates.TemplateResponse(request, name, kw, status_code=status)
    resp.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                         "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                                                    "script-src 'self'; frame-src 'self'; object-src 'self'"})
    return resp


def same_origin(request: Request) -> bool:
    """Chặn POST từ trang khác (bổ sung cho cookie SameSite=Strict)."""
    origin = request.headers.get("origin")
    return origin is None or origin.split("://", 1)[-1] == request.headers.get("host")


async def form_of(request: Request):
    return await request.form(max_files=12, max_fields=4000, max_part_size=MAX_UPLOAD)


def member_key_of(m: dict, owner: str) -> str:
    return ledger.member_key(m["name"], m.get("birth_date"), owner)


# ------------------------------------------------------------------ ứng dụng
def build(settings: Settings):
    from ..server import BearerAuth, build_server
    from mcp.server.transport_security import TransportSecuritySettings

    def page(handler, methods=("GET",)):
        """Bọc handler: bắt buộc đăng nhập, mở/đóng client dữ liệu, đổi lỗi thành trang lỗi tiếng Việt."""
        async def wrapped(request: Request) -> Response:
            sess = auth.session(request.cookies.get(auth.COOKIE))
            if not sess:  # hết hạn hoặc tài khoản không còn
                return RedirectResponse(f"/dang-nhap?next={request.url.path}", status_code=303)
            if request.method == "POST" and not same_origin(request):
                return Response("Yêu cầu không hợp lệ", status_code=403)
            ctx = Ctx(settings, sess)
            try:
                return await handler(request, ctx)
            except (StoreError, MemberNotFound, importer.ImportError_, ValueError) as exc:
                return render(request, "error.html", ctx, status=400, message=str(exc))
            except Exception:  # noqa: BLE001 — dữ liệu hồ sơ do bên ngoài nhập, đừng để một bản ghi lạ ngắt cả trang
                logger.exception("[web] lỗi không lường trước ở %s %s", request.method, request.url.path)
                return render(request, "error.html", ctx, status=500,
                              message="Có lỗi không mong đợi khi mở trang này (đã ghi vào log). Thử lại, hoặc quay về tổng quan.")
            finally:
                await ctx.close()
        return Route, wrapped, list(methods)

    # ---------------------------------------------------------- đăng nhập
    async def login_page(request: Request) -> Response:
        error = None
        if request.method == "POST":
            form = await request.form()
            try:
                sid, _ = await auth.login(settings, str(form.get("username", "")).strip(), str(form.get("password", "")))
            except auth.LoginError as exc:
                error = str(exc)
            else:
                nxt = str(form.get("next") or "/")
                resp = RedirectResponse(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/", status_code=303)
                resp.set_cookie(auth.COOKIE, sid, max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="strict")
                return resp
        return render(request, "login.html", error=error, next=request.query_params.get("next", "/"))

    async def logout_page(request: Request) -> Response:
        if same_origin(request):
            await auth.logout(settings, request.cookies.get(auth.COOKIE))
        resp = RedirectResponse("/dang-nhap", status_code=303)
        resp.delete_cookie(auth.COOKIE)
        return resp

    # ---------------------------------------------------------- tổng quan
    async def home(request: Request, ctx: Ctx) -> Response:
        members = await ctx.records.members()
        with ledger.connect() as conn:
            layout = dashboard.load(conn, ctx.user)
            open_claims = ledger.claims(conn, owner=ctx.user, open_only=True)
        widgets = await dashboard.build(ctx.records, layout, ctx.user, members)
        return render(request, "home.html", ctx, widgets=widgets, members=members, open_claims=open_claims,
                      drafts=importer.list_drafts(ctx.user), edit=request.query_params.get("sua") == "1")

    async def tracking_page(request: Request, ctx: Ctx) -> Response:
        """Theo dõi từng người: trạng thái mỗi thành viên, lý do, chỉ số đáng chú ý lên đầu (tách khỏi Tổng quan)."""
        members = await ctx.records.members()
        widgets = await dashboard.build(ctx.records, dashboard.tracking_layout(), ctx.user, members)
        return render(request, "tracking.html", ctx, widgets=widgets, members=members)

    async def dashboard_post(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        form = {k: str(v) for k, v in f.items()}
        action = form.get("action", "")
        if action == "add" and dashboard.WIDGETS.get(form.get("kind", "")) and \
                dashboard.WIDGETS[form["kind"]].scope == "member" and not form.get("member"):
            members = await ctx.records.members()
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

    # ---------------------------------------------------------- thành viên
    async def member_page(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        view, hist = await asyncio.gather(member_view(ctx.records, m, encounters_limit=10),
                                          history.medical_history(ctx.records, m))
        key = member_key_of(m, ctx.user)
        with ledger.connect() as conn:
            covs = ledger.coverages(conn, key)
            limits = {x["coverage_id"]: x for x in ledger.private_limit_left(conn, key)}
            claims = ledger.claims(conn, owner=ctx.user, key=key)
            money = ledger.money_summary(conn, key=key, owner=ctx.user)
            meds_plan = [r for r in reminders.list_for(conn, ctx.user, member_id=m["id"]) if r["running"] or r["upcoming"]]
            sugg = reminders.suggestions(hist, reminders.covered_refs(conn, ctx.user))
            doses = reminders.doses_for_day(conn, ctx.user)
        return render(request, "member.html", ctx, v=view, m=m, covs=covs, limits=limits, claims=claims, money=money,
                      meds_plan=meds_plan, sugg=sugg, problems=[p for p in hist["problems"] if p["active"]],
                      w=watch.member_status(view, doses))

    async def member_history(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        hist = await history.medical_history(ctx.records, m)
        with ledger.connect() as conn:
            sugg = reminders.suggestions(hist, reminders.covered_refs(conn, ctx.user))
        return render(request, "history.html", ctx, m=m, h=hist, sugg_keys={s["key"] for s in sugg})

    async def member_labs(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        labs = await lab_history(ctx.records, m)
        return render(request, "labs.html", ctx, m=m, labs=labs, sections=lab_sections(labs))

    async def member_lab_panel(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        p = find_panel(await lab_history(ctx.records, m), request.path_params["pkey"])
        if p is None:
            raise ValueError("Không tìm thấy nhóm xét nghiệm này.")
        cards = [{"g": g, "c": chart(g["points"], g["ref"], w=440, h=190, log=g.get("log", False)),
                  "qs": qual_strip(g["points"])} for g in p["items"]]
        return render(request, "lab_panel.html", ctx, m=m, p=p, cards=cards)

    async def member_insurance(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        f = await request.form()

        def text(k):
            return (str(f.get(k) or "")).strip() or None
        with ledger.connect() as conn:
            if f.get("delete_id"):
                conn.execute("DELETE FROM coverage WHERE id=? AND member_key=? AND id NOT IN "
                             "(SELECT coverage_id FROM claim WHERE coverage_id IS NOT NULL)",
                             (int(f.get("delete_id")), member_key_of(m, ctx.user)))
            else:
                ledger.upsert_coverage(conn, owner=ctx.user, member_name=m["name"], birth_date=m.get("birth_date"),
                                       kind=str(f.get("kind")), insurer=text("insurer") or "",
                                       card_number=text("card_number"),
                                       benefit_percent=ledger.parse_money(text("benefit_percent")),
                                       primary_facility=text("primary_facility"),
                                       annual_limit=ledger.parse_money(text("annual_limit")),
                                       claim_deadline_days=ledger.parse_money(text("claim_deadline_days")),
                                       valid_from=text("valid_from"), valid_to=text("valid_to"), note=text("note"))
        return RedirectResponse(f"/thanh-vien/{m['id']}#bao-hiem", status_code=303)

    # ---------------------------------------------------------- nhập phiếu
    async def source_items(ctx: Ctx) -> list[dict]:
        """Các lần đã nhập vào hồ sơ (mới nhất trước), kèm số bản ghi theo loại."""
        sources = await ctx.client.list_sources()
        summaries = await asyncio.gather(*[ctx.client.source_summary(s["id"]) for s in sources])
        items = []
        for s, sm in zip(sources, summaries):
            counts = {c["resource_type"]: c["count"] for c in sm.get("resource_type_counts") or []}
            pat = (sm.get("patient") or {}).get("resource_raw") or {}
            items.append({"id": s["id"], "kind": {"manual": "Tải lên"}.get(s.get("platform_type"), "Cổng bệnh viện"),
                          "created": (s.get("created_at") or "")[:10],
                          "patient": best_name(pat.get("name")),
                          "total": sum(counts.values()),
                          "counts": sorted(counts.items(), key=lambda kv: -kv[1])})
        items.sort(key=lambda x: x["created"], reverse=True)
        return items

    async def import_new(request: Request, ctx: Ctx) -> Response:
        members = await ctx.records.members()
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
                if len(data) > MAX_UPLOAD * 3:
                    raise ValueError(f"File {up.filename} lớn hơn 45 MB.")
                await ctx.client.upload_bundle(data, filename=os.path.basename(up.filename))
            return RedirectResponse("/nhap-phieu#da-luu", status_code=303)
        auto = f.get("member") == "__auto__"   # tự nhận người bệnh theo tên + năm sinh AI đọc trên phiếu
        if auto and (not uploads or ai_choice_of(f) == "none"):
            raise ValueError("Tự nhận người bệnh cần ảnh/PDF và một AI để đọc phiếu — hoặc chọn thẳng thành viên.")
        new_member = None
        if f.get("member") == "__new__":
            new_member = {"name": (f.get("new_name") or "").strip(), "birth_date": (f.get("new_birth") or "").strip() or None,
                          "gender": f.get("new_gender") or None}
        member = None if auto else await importer.resolve_target_member(
            ctx.records, None if new_member else f.get("member"), new_member)
        folder = ledger.DB_PATH.parent / "files" / f"upload-{secrets.token_hex(6)}"
        saved = []
        if uploads:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(folder.parent, 0o700)
            for i, up in enumerate(uploads):
                data = await up.read()
                if len(data) > MAX_UPLOAD:
                    raise ValueError(f"File {up.filename} lớn hơn 15 MB")
                if not importer.sniff_kind(data[:16]):
                    raise ValueError(f"File {up.filename} không phải ảnh hoặc PDF — chỉ nhận JPG/PNG/WEBP/HEIC/PDF.")
                name = f"{i + 1:02d}-" + "".join(ch for ch in os.path.basename(up.filename) if ch.isalnum() or ch in "._-")[-80:]
                dst = folder / name
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                saved.append(dst)
        choice = ai_choice_of(f)
        mode, meta, doc = "tay", {}, None
        if saved and choice != "none":
            try:
                doc, meta = await asyncio.to_thread(extract_ai.extract, saved, None, choice)
                mode = "api"
            except extract_ai.ExtractionError as exc:  # AI lỗi: VẪN giữ ảnh + tạo bản nháp, báo lỗi trên trang soát
                meta = {"ai_error": str(exc), "via": choice}
        notes, cands = [], []
        if auto:
            if doc is None:   # AI lỗi → chưa nhận ra người; vẫn giữ ảnh trong bản nháp để đọc lại hoặc nhập tay
                doc = ExtractedDocument(document_kind="khac", patient=PatientOnDocument())
            member, cands, notes = importer.guess_member(members, doc)
        if doc is None:
            doc = ExtractedDocument(document_kind="khac", patient=PatientOnDocument(name=member["name"]))
        draft = importer.create_draft(doc, member, saved, mode=mode, meta=meta, owner=ctx.user,
                                      notes=notes, candidates=cands)
        return remember_ai(RedirectResponse(f"/nhap-phieu/{draft['id']}", status_code=303), choice)

    async def import_review(request: Request, ctx: Ctx) -> Response:
        did = request.path_params["did"]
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
                    return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"],
                                  error="Chọn một AI để đọc phiếu (hoặc nhập tay ngay trên trang này).")
                try:
                    doc, meta = await asyncio.to_thread(extract_ai.extract, files, None, choice)
                except extract_ai.ExtractionError as exc:
                    return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"], error=str(exc))
                member, notes = None, None
                if draft["member"].get("auto"):
                    member, _, notes = importer.guess_member(await ctx.records.members(), doc)
                importer.update_draft(did, doc, ctx.user, mode="api", meta=meta, member=member, notes=notes)
                return remember_ai(RedirectResponse(f"/nhap-phieu/{did}", status_code=303), choice)
            try:
                doc = forms.parse(f)
            except ValueError as exc:
                draft = importer.load_draft(did, ctx.user)
                return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"], error=str(exc))
            target = None
            if (f.get("member.name") or "").strip():   # người được ghi hồ sơ sửa được; trùng tên + năm sinh với thành viên có sẵn thì gộp vào
                try:
                    target = await importer.resolve_target_member(
                        ctx.records, None, {"name": f.get("member.name"), "birth_date": f.get("member.birth_date"),
                                            "gender": f.get("member.gender") or None})
                except importer.ImportError_ as exc:
                    draft = importer.load_draft(did, ctx.user)
                    return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"], error=str(exc))
            importer.update_draft(did, doc, ctx.user, member=target)
            if action == "commit":
                target = importer.load_draft(did, ctx.user)["member"]
                try:
                    result = await importer.commit(ctx.client, did, force=bool(f.get("force")), owner=ctx.user)
                except importer.ImportError_ as exc:
                    draft = importer.load_draft(did, ctx.user)
                    msg = str(exc).replace("chắc chắn đúng thì commit với force=true.",
                                           "sửa lại cho đúng, hoặc chắc chắn đúng thì tick ô «vẫn ghi» rồi ghi lại.")
                    return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"], error=msg)
                med_cta = None
                if doc.medications and doc.diagnoses:  # có bệnh + toa thuốc → mời lập lịch nhắc uống thuốc
                    med_cta = {"member": member_id(target["name"], target.get("birth_date")),
                               "ngay": doc.document_date, "count": len(doc.medications)}
                return render(request, "import_done.html", ctx, result=result, med_cta=med_cta)
            return RedirectResponse(f"/nhap-phieu/{did}#luu", status_code=303)
        draft = importer.load_draft(did, ctx.user)
        return render(request, "import_review.html", ctx, draft=draft, doc=draft["document"], error=None)

    async def import_file(request: Request, ctx: Ctx) -> Response:
        draft = importer.load_draft(request.path_params["did"], ctx.user)
        return _serve(draft["files"], request.path_params["idx"])

    # ---------------------------------------------------------- bồi thường
    async def claims_page(request: Request, ctx: Ctx) -> Response:
        nam = request.query_params.get("nam") or ""
        year = int(nam) if nam.isdigit() and 1900 <= int(nam) <= 2100 else date.today().year
        with ledger.connect() as conn:
            open_claims = ledger.claims(conn, owner=ctx.user, open_only=True)
            done = [c for c in ledger.claims(conn, owner=ctx.user) if c["status"] not in ledger.OPEN_STATUSES]
            money = ledger.money_summary(conn, year, owner=ctx.user)
        return render(request, "claims.html", ctx, open_claims=open_claims, done=done, money=money, year=year)

    async def claim_update(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        with ledger.connect() as conn:
            ledger.update_claim(conn, request.path_params["cid"], owner=ctx.user, status=f.get("status") or None,
                                amount_paid=ledger.parse_money(f.get("amount_paid") or None),
                                claim_number=(f.get("claim_number") or "").strip() or None,
                                note=(f.get("note") or "").strip() or None)
        back = str(f.get("back") or "/boi-thuong")
        return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/boi-thuong", status_code=303)

    async def claim_file(request: Request, ctx: Ctx) -> Response:
        with ledger.connect() as conn:
            files = ledger.get_claim(conn, request.path_params["cid"], owner=ctx.user)["files"]
        return _serve(files, request.path_params["idx"])


    # ---------------------------------------------------------- bước 4: dòng thời gian, xét nghiệm, tài liệu, bản ghi
    async def member_timeline(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        days = await timeline(ctx.records, m)
        years = sorted({d["date"][:4] for d in days}, reverse=True)
        year = request.query_params.get("nam") or ("all" if len(days) <= 40 else (years[0] if years else "all"))
        shown = days if year == "all" else [d for d in days if d["date"].startswith(year)]
        return render(request, "timeline.html", ctx, m=m, days=shown, years=years, year=year, total=len(days))

    async def member_lab_detail(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        key = request.path_params["key"]
        labs = await lab_history(ctx.records, m)
        g = next((x for x in labs if x["key"] == key), None)
        if g is None:   # đường dẫn cũ theo mã LOINC (trước khi gom theo chỉ số chuẩn) → nhóm chứa mã đó
            a = analytes.identify({"code": key})
            g = next((x for x in labs if x["code"] == key or (a and x["key"] == a.id)), None)
        if g is None:
            raise ValueError("Không tìm thấy xét nghiệm này.")
        return render(request, "lab_detail.html", ctx, m=m, g=g, c=chart(g["points"], g["ref"], w=720, h=270, log=g.get("log", False)),
                      qs=qual_strip(g["points"]))

    async def member_documents(request: Request, ctx: Ctx) -> Response:
        m = resolve_member(await ctx.records.members(), request.path_params["mid"])
        rows = await ctx.records._rows(m, "DocumentReference")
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
        except StoreError:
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
                results.append({"rid": i, "name": o.get("name"), "value": health_value(o.get("value")),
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
                        text = f"{o.get('name') or text}: {health_value(o.get('value'))}"
                        flag = is_flagged(o)
                    items.append({"text": text, "rid": r["source_resource_id"], "flag": flag})
                if items:
                    related.append({"type": t, "label": TYPE_LABEL.get(t, t), "items": items})
        files = []
        for i, att in enumerate(fhir_view.attachments(raw)):
            src, kind = fhir_view.attachment_source(att), fhir_view.view_kind(att)
            text = None
            if kind == "text" and src == "data":
                text = fhir_view.decode_text(att["data"])
            files.append({"i": i, "title": att.get("title") or f"Tệp {i + 1}", "type": fhir_view.media_type(att),
                          "kind": kind, "src": src, "url": f"/ban-ghi/{sid}/{rid}/tep/{i}", "text": text,
                          "external": att.get("url") if src == "external" else None, "size": att.get("size")})
        member = None
        if rtype not in ("Practitioner", "Organization", "Location"):
            member = next((m for m in await ctx.records.members() if sid in m["source_ids"]), None)
        return render(request, "record.html", ctx, row=row, raw=raw, rtype=rtype, sid=sid, rid=rid,
                      title=fhir_view.title_of(raw, row), rows=fhir_view.describe(raw, sid, labels),
                      results=results, related=related, files=files, member=member,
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
        headers = {"Content-Disposition": content_disposition(disp, att.get("title") or f"tep-{idx + 1}"),
                   "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if ctype != "application/pdf":  # trình xem PDF của Chrome không chạy trong sandbox
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
        return Response(data, media_type=ctype, headers=headers)

    # ---------------------------------------------------------- bước 5: nguồn hồ sơ, người dùng, khác
    async def sources_page(request: Request, ctx: Ctx) -> Response:
        return RedirectResponse("/nhap-phieu#da-luu", status_code=303)   # đường dẫn cũ: nay gộp vào trang Nhập hồ sơ

    async def source_detail(request: Request, ctx: Ctx) -> Response:
        sid = request.path_params["sid"]
        sm = await ctx.client.source_summary(sid)
        counts = sorted(((c["resource_type"], c["count"]) for c in sm.get("resource_type_counts") or []),
                        key=lambda kv: -kv[1])
        rtype = request.query_params.get("loai") or (counts[0][0] if counts else None)
        rows = await ctx.client.query(rtype, {"source_id": sid}, limit=200) if rtype else []
        return render(request, "source_detail.html", ctx, sid=sid, counts=counts, rtype=rtype,
                      rows=[{"rid": r["source_resource_id"], "date": (r.get("sort_date") or "")[:10],
                             "title": r.get("sort_title") or rtype} for r in rows])

    async def source_delete(request: Request, ctx: Ctx) -> Response:
        await ctx.client.delete_source(request.path_params["sid"])
        return RedirectResponse("/nhap-phieu#da-luu", status_code=303)

    async def users_page(request: Request, ctx: Ctx) -> Response:
        me = await ctx.client.me()
        is_admin = me.get("role") == "admin"
        error = None
        if request.method == "POST":
            if not is_admin:
                raise ValueError("Chỉ quản trị viên mới tạo được tài khoản.")
            f = await request.form()
            pw = str(f.get("password") or "")
            if len(pw) < 8:
                error = "Mật khẩu phải có ít nhất 8 ký tự."
            elif pw != str(f.get("password2") or ""):
                error = "Hai lần nhập mật khẩu không khớp."
            else:
                try:
                    await ctx.client.create_user(username=str(f.get("username") or "").strip(), password=pw,
                                                 full_name=str(f.get("full_name") or "").strip(),
                                                 role="admin" if f.get("role") == "admin" else "user")
                    return RedirectResponse("/nguoi-dung", status_code=303)
                except StoreError as exc:
                    error = str(exc)
        users = await ctx.client.list_users() if is_admin else [me]
        return render(request, "users.html", ctx, users=users, me=me, is_admin=is_admin, error=error)

    async def password_page(request: Request, ctx: Ctx) -> Response:
        if request.method == "POST":
            f = await request.form()
            try:
                sid = await auth.change_password(ctx.user, str(f.get("current") or ""), str(f.get("password") or ""),
                                                 str(f.get("password2") or ""))
            except (auth.LoginError, ValueError) as exc:
                return render(request, "password.html", ctx, status=400, error=str(exc))
            resp = RedirectResponse("/doi-mat-khau?xong=1", status_code=303)
            resp.set_cookie(auth.COOKIE, sid, max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="strict")
            return resp
        return render(request, "password.html", ctx, done=request.query_params.get("xong") == "1")

    async def more_page(request: Request, ctx: Ctx) -> Response:
        me = await ctx.client.me()
        return render(request, "more.html", ctx, me=me,
                      mcp_url=f"http://{settings.http_host}:{settings.http_port}/mcp")

    # ---------------------------------------------------------- bác sĩ / nhân viên y tế
    async def _directory(ctx: Ctx) -> list[dict]:
        members = await ctx.records.members()
        prac_rows, encs = await asyncio.gather(
            ctx.client.query_all("Practitioner"), asyncio.gather(*[ctx.records._rows(m, "Encounter") for m in members]))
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
                    back = str(f.get("back") or f"/bac-si/{g['id']}")
                    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/bac-si", status_code=303)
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
        members = await ctx.records.members()
        hists = await asyncio.gather(*[history.medical_history(ctx.records, m) for m in members])
        day = request.query_params.get("ngay") or ""
        day = day if reminders.is_day(day) else date.today().isoformat()
        with ledger.connect() as conn:
            doses = reminders.doses_for_day(conn, ctx.user, day)
            rows = reminders.list_for(conn, ctx.user)
            covered = reminders.covered_refs(conn, ctx.user)
        sugg = [{"member": m, **s} for m, h in zip(members, hists) for s in reminders.suggestions(h, covered)]
        return render(request, "meds.html", ctx, doses=doses, rows=rows, sugg=sugg, members=members,
                      running=[r for r in rows if r["running"] or r["upcoming"]],
                      ended=[r for r in rows if not (r["running"] or r["upcoming"])][:20])

    async def meds_new(request: Request, ctx: Ctx) -> Response:
        members = await ctx.records.members()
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
                    start = str(f.get(p + "start") or date.today().isoformat())
                    end = str(f.get(p + "end") or "") or None
                    reminders.create(conn, owner=ctx.user, member=m, med_name=name, times=times, start=start, end=end,
                                     dosage=str(f.get(p + "dosage") or "") or None,
                                     visit_date=str(f.get("visit_date") or "") or None,
                                     facility=str(f.get("facility") or "") or None,
                                     conditions=str(f.get("conditions") or "") or None,
                                     source_ref=str(f.get(p + "ref") or "") or None,
                                     note=str(f.get(p + "note") or "") or None)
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
            rows = [{"name": "", "dosage": "", "times": ["08:00"], "start": date.today().isoformat(), "end": None,
                     "prn": False, "note": None, "unsure": False, "finished": False, "source_ref": "", "checked": True,
                     "covered": False, "days": None}]
        return render(request, "meds_new.html", ctx, m=m, members=members, visit=visit, rows=rows)

    async def meds_dose(request: Request, ctx: Ctx) -> Response:
        f = await request.form()
        with ledger.connect() as conn:
            reminders.set_taken(conn, int(f.get("rid") or 0), ctx.user, str(f.get("day") or ""), str(f.get("slot") or ""),
                                taken=f.get("on") == "1")
        if request.headers.get("x-requested-with") == "fetch":
            return Response(status_code=204)
        back = str(f.get("back") or "/nhac-thuoc")
        return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/nhac-thuoc", status_code=303)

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
        with ledger.connect() as conn:
            rows = reminders.list_for(conn, ctx.user, member_id=mid or None)
        name = f"nhac-uong-thuoc-{mid}.ics" if mid else "nhac-uong-thuoc.ics"
        return Response(reminders.ics(rows), media_type="text/calendar; charset=utf-8",
                        headers={"Content-Disposition": content_disposition("attachment", name), "Cache-Control": "no-store"})

    def _serve(files: list[str], idx: int) -> Response:
        """Chỉ phục vụ file nằm trong danh sách của bản nháp/hồ sơ — không nhận đường dẫn tự do. Loại file theo NỘI DUNG;
        ảnh/PDF xem tại chỗ, loại khác tải về; CSP sandbox + nosniff để file HTML/SVG không chạy script trên app."""
        if idx >= len(files) or not os.path.isfile(files[idx]):
            return Response("Không còn file trên máy.", status_code=404)
        with open(files[idx], "rb") as fh:
            kind = importer.sniff_kind(fh.read(16))
        headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
        if kind != "application/pdf":
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"
        return FileResponse(files[idx], media_type=kind or "application/octet-stream", headers=headers,
                            filename=os.path.basename(files[idx]), content_disposition_type="inline" if kind else "attachment")

    routes = [
        Route("/dang-nhap", login_page, methods=["GET", "POST"]),
        Route("/dang-xuat", logout_page, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(HERE / "static")), name="static"),
    ]
    for path, handler, methods in [
        ("/", home, ("GET",)),
        ("/bang-dieu-khien", dashboard_post, ("POST",)),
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
        ("/thanh-vien/{mid}/xet-nghiem/{key:path}", member_lab_detail, ("GET",)),
        ("/thanh-vien/{mid}/tai-lieu", member_documents, ("GET",)),
        ("/ban-ghi/{sid}/{rid}", record_page, ("GET",)),
        ("/ban-ghi/{sid}/{rid}/tep/{idx:int}", record_attachment, ("GET",)),
        ("/nguon", sources_page, ("GET",)),
        ("/nguon/{sid}", source_detail, ("GET",)),
        ("/nguon/{sid}/xoa", source_delete, ("POST",)),
        ("/nguoi-dung", users_page, ("GET", "POST")),
        ("/doi-mat-khau", password_page, ("GET", "POST")),
        ("/khac", more_page, ("GET",)),
    ]:
        _, wrapped, meth = page(handler, methods)
        routes.append(Route(path, wrapped, methods=meth))

    # ---------------------------------------------------------- MCP cùng tiến trình, cùng cổng
    mcp = build_server(settings)
    hosts = settings.allowed_hosts or [f"{settings.http_host}:{settings.http_port}"]
    app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, host=settings.http_host,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=hosts),
        max_request_body_size=importer.MCP_MAX_REQUEST_BYTES)
    app.router.routes.extend(routes)

    token = settings.mcp_auth_token

    async def asgi(scope, receive, send):
        if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
            if not token:
                await _plain(send, 503, b"MCP chua bat: dat MCP_AUTH_TOKEN")
                return
            return await BearerAuth(app, token)(scope, receive, send)
        return await app(scope, receive, send)

    async def _plain(send, status, body):
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": body})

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
