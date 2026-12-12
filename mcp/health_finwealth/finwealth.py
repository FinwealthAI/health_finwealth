"""Bảo hiểm (sức khoẻ, nhân thọ) và BHXH bên Finwealth / Ví (app tài chính gia đình) — CHỈ ĐỌC, CHỈ QUA API.

Quy tắc của cả hệ thống: mỗi thành phần chỉ nói chuyện với thành phần khác qua API / MCP của nó, KHÔNG mở database hay
file cấu hình của thành phần khác. Mọi ghi bảo hiểm (hợp đồng, sao kê, hồ sơ bồi thường) làm ở Ví; app này tự nhập lại
bằng MỘT lệnh MCP tools/call get_health_insurance_data (cách gọi như bản 22/11, b287e11), dùng cho trang Bồi thường,
MCP get_insurance_terms và get_social_insurance. Ví trả: hợp đồng bảo hiểm con người (bỏ xe), hồ sơ bồi thường, quyền lợi,
số duyệt phân bổ vào quyền lợi, giá trị tài khoản mới nhất, BHXH và tham số luật BHXH (social_config).

Token: token DỊCH VỤ của Ví (mcp-admin.js service), chỉ đọc, chỉ mở công cụ này; "Đăng xuất mọi thiết bị" bên Ví không
thu hồi nó (lý do bản 22/11 hỏng). Ví khởi động lại hay tạm lỗi thì app dùng bản đọc được gần nhất (tối đa STALE_MAX giây)
kèm lời nhắc; quá hạn thì báo lỗi rõ và trang Bồi thường dùng sổ của app (không hiện số sai).

Cấu hình (.env):
  WALLET_MCP_URL    MCP của Ví, mặc định http://127.0.0.1:8082/mcp (hai app cùng máy chủ).
  WALLET_MCP_TOKEN  tạo trên máy chủ Ví:
                       docker exec -it wallet_mcp node mcp-admin.js service --email <email-chủ> --label "Health Finwealth" \
                         --tools get_health_insurance_data
                       Không đặt → "off": trang Bồi thường chỉ dùng sổ của app.
  WALLET_OWNER      tài khoản duy nhất được đọc (mặc định MCP_OWNER).
  Tên cũ FINWEALTH_MCP_URL / FINWEALTH_MCP_TOKEN / FINWEALTH_OWNER vẫn đọc được nhưng ghi cảnh báo một lần; nên đổi.
"""
from __future__ import annotations

import asyncio
import calendar
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

from .compact import fold
from .config import env
from .dates import parse_day

log = logging.getLogger(__name__)

APPROVED = ("approved", "partial")
STATUS_LABEL = {"approved": "Đã duyệt", "partial": "Duyệt một phần", "pending": "Đang xét", "rejected": "Từ chối"}


class FinwealthError(Exception):
    pass


_OLD_NAMES = {"WALLET_MCP_URL": "FINWEALTH_MCP_URL", "WALLET_MCP_TOKEN": "FINWEALTH_MCP_TOKEN",
              "WALLET_OWNER": "FINWEALTH_OWNER"}
_warned: set[str] = set()


def wenv(name: str) -> str:
    """Biến cấu hình nối Ví (WALLET_*). Còn đặt tên cũ FINWEALTH_* thì vẫn dùng, kèm cảnh báo một lần."""
    value = env(name)
    if value:
        return value
    old = _OLD_NAMES.get(name)
    value = env(old) if old else ""
    if value and old not in _warned:
        _warned.add(old)
        log.warning("%s là tên cũ, hãy đổi thành %s trong .env (tên cũ sẽ bị bỏ).", old, name)
    return value


def allowed_for(user: str, fallback_owner: str = "", *, is_admin: bool = False) -> bool:
    """Chỉ ĐÚNG một tài khoản được đọc dữ liệu từ file Finwealth dùng chung của máy chủ: WALLET_OWNER, mặc định
    MCP_OWNER (hoặc fallback_owner từ Settings). Nếu chưa đặt chủ sở hữu nào, chỉ tài khoản admin mới được đọc —
    tài khoản kho riêng khác không bao giờ thấy hợp đồng / hồ sơ bồi thường của người khác."""
    if not user:
        return False
    target = wenv("WALLET_OWNER") or env("MCP_OWNER") or fallback_owner
    return user == target if target else is_admin


def off_result() -> dict:
    return {"status": "off", "error": None, "contracts": [], "claims": [], "at": None}


def configured() -> bool:
    return api_configured()


# ------------------------------------------------------------------ đường 1: MCP của Ví (get_health_insurance_data)
DEFAULT_MCP_URL = "http://127.0.0.1:8082/mcp"
MCP_TOOL = "get_health_insurance_data"
MCP_PROTOCOL = "2025-06-18"      # bản không cần phiên: mỗi lệnh tools/call tự mang token
MCP_TIMEOUT = 10.0
CACHE_TTL = 60                   # giây; Ví giới hạn 60 lượt gọi/phút mỗi kết nối
ERROR_TTL = 15                   # lỗi cũng giữ một lúc để không gọi dồn khi Ví đang tắt
RESULT_RE = re.compile(r"<ket_qua_cong_cu[^>]*>\s*(.*?)\s*</ket_qua_cong_cu>", re.S)
EXPORT_KEYS = ("contracts", "claims", "claim_nos", "benefits", "claim_lines", "values", "social_people", "social_salaries")
STALE_MAX = 6 * 3600              # Ví tạm lỗi: dùng bản đọc được gần nhất tối đa chừng này giây, kèm lời nhắc
_api_cache: dict = {"at": 0.0, "data": None, "error": None, "key": None}
_last_good: dict = {"at": 0.0, "data": None}
_api_lock = threading.Lock()


def api_configured() -> bool:
    return bool(wenv("WALLET_MCP_TOKEN"))


def _mcp_call() -> dict:
    """Một lệnh tools/call get_health_insurance_data → dữ liệu JSON trong khối <ket_qua_cong_cu>."""
    url = wenv("WALLET_MCP_URL") or DEFAULT_MCP_URL
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": MCP_TOOL, "arguments": {}}}).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {wenv('WALLET_MCP_TOKEN')}", "Content-Type": "application/json",
        "Accept": "application/json", "MCP-Protocol-Version": MCP_PROTOCOL})
    try:
        with urllib.request.urlopen(req, timeout=MCP_TIMEOUT) as r:     # noqa: S310 — URL do chủ máy chủ đặt trong .env
            raw = r.read()
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise FinwealthError("Token MCP của Ví không hợp lệ, đã hết hạn hoặc bị thu hồi — tạo token dịch vụ mới trên máy chủ "
                                 "Ví (mcp-admin.js service) rồi đặt WALLET_MCP_TOKEN.") from e
        if e.code == 403:
            raise FinwealthError("Ví từ chối địa chỉ này (Host/Origin) — kiểm tra WALLET_MCP_URL.") from e
        raise FinwealthError(f"Ví trả về HTTP {e.code}.") from e
    except (urllib.error.URLError, OSError) as e:
        raise FinwealthError("Không kết nối được MCP của Ví — kiểm tra dịch vụ wallet_mcp còn chạy và WALLET_MCP_URL.") from e
    try:
        msg = json.loads(raw)
    except ValueError as e:
        raise FinwealthError("MCP của Ví trả về dữ liệu lạ.") from e
    if msg.get("error"):
        raise FinwealthError(f"MCP của Ví báo lỗi: {str((msg['error'] or {}).get('message'))[:160]} (token cần mở công cụ "
                             f"{MCP_TOOL}; Ví đã cập nhật chưa?)")
    result = msg.get("result") or {}
    text = "".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text")
    if result.get("isError"):
        raise FinwealthError(f"Ví: {text[:200]} (cần token dịch vụ của email chủ tài khoản Ví, mở công cụ {MCP_TOOL}).")
    hit = RESULT_RE.search(text)
    try:
        data = json.loads(hit.group(1) if hit else text)
    except ValueError as e:
        raise FinwealthError("Không đọc được kết quả từ MCP của Ví.") from e
    if not isinstance(data, dict) or any(not isinstance(data.get(k), list) for k in EXPORT_KEYS):
        raise FinwealthError("Kết quả từ Ví thiếu bảng — có thể Ví đã đổi định dạng get_health_insurance_data.")
    return data


def api_export() -> tuple[dict | None, str | None]:
    """(dữ liệu, None) khi đọc được qua MCP; (None, lỗi) khi MCP lỗi; (None, None) khi chưa đặt token. Có bộ nhớ đệm."""
    if not api_configured():
        return None, None
    key = (wenv("WALLET_MCP_URL") or DEFAULT_MCP_URL, wenv("WALLET_MCP_TOKEN"))
    with _api_lock:
        age = time.monotonic() - _api_cache["at"]
        if _api_cache["key"] == key and (_api_cache["data"] is not None and age < CACHE_TTL
                                         or _api_cache["error"] is not None and age < ERROR_TTL):
            return _api_cache["data"], _api_cache["error"]
        try:
            data, error = _mcp_call(), None
        except FinwealthError as e:
            log.warning("finwealth: %s", e)
            data, error = None, str(e)
        _api_cache.update(at=time.monotonic(), data=data, error=error, key=key)
        if data is not None:
            _last_good.update(at=time.time(), data=data)
        return data, error


def clear_cache() -> None:
    with _api_lock:
        _api_cache.update(at=0.0, data=None, error=None, key=None)
        _last_good.update(at=0.0, data=None)


def _source() -> tuple[dict | None, str | None, str | None]:
    """(dữ liệu, lỗi, cảnh báo). Chưa đặt token → (None, None, None). MCP lỗi mà còn bản đọc được trong STALE_MAX giây
    → dùng bản đó kèm cảnh báo (Ví khởi động lại, tạm mất kết nối)."""
    data, error = api_export()
    if data is not None or error is None:
        return data, None, None
    with _api_lock:
        last, at = _last_good["data"], _last_good["at"]
    if last is not None and time.time() - at < STALE_MAX:
        when = datetime.fromtimestamp(at).strftime("%H:%M %d/%m")
        return last, None, f"{error} Đang dùng số đọc được lúc {when}."
    return None, error, None


def _age(birth: str | None, today: date) -> int | None:
    b = parse_day(birth)
    return None if b is None else today.year - b.year - ((today.month, today.day) < (b.month, b.day))


def _claim(contract: dict, r: dict) -> dict:
    status = r.get("status") or ""
    return {"source": "finwealth", "contract_id": contract["id"], "contract": contract.get("name"),
            "insurer": contract.get("insurer") or contract.get("name") or "Bảo hiểm tư nhân",
            "insured": contract.get("insured"), "insured_age": contract.get("insured_age"),
            "claim_no": r.get("claim_no") or None, "date": (r.get("treatment_date") or "")[:10] or None,
            "end": (r.get("end_date") or "")[:10] or None, "approved_date": (r.get("approved_date") or "")[:10] or None,
            "facility": r.get("facility"), "diagnosis": r.get("diagnosis"),
            "claimed": int(r.get("claimed") or 0), "approved": int(r.get("approved") or 0), "status": status,
            "status_label": STATUS_LABEL.get(status, status), "note": r.get("note")}


def _build(rows: list[dict], claim_rows: list[dict], today: date) -> dict:
    contracts = [{"id": r["id"], "name": r["name"], "insurer": r["insurer"], "insured": r["insured"],
                  "insured_birth": (r["insured_birth"] or "")[:10] or None, "insured_age": _age(r["insured_birth"], today),
                  "start": r["start_date"], "end": r["end_date"], "status": r["status"]} for r in rows]
    by_id = {c["id"]: c for c in contracts}
    claims = [_claim(by_id[r["contract_id"]], r) for r in claim_rows if r["contract_id"] in by_id]
    return {"status": "ok", "error": None, "contracts": contracts, "claims": claims, "at": time.time()}


def read(today: date | None = None) -> dict:
    """Hợp đồng sức khoẻ và hồ sơ bồi thường từ Ví (qua MCP) → {status: ok|off|error, error, contracts, claims, at[, via,
    warning]}."""
    data, error, warning = _source()
    if data is None:
        return {"status": "error", "error": error, "contracts": [], "claims": [], "at": time.time()} if error else off_result()
    try:
        health = [c for c in data["contracts"] if c.get("kind") == "health"]
        out = {**_build(health, data["claims"], today or date.today()), "via": "mcp"}
    except (KeyError, TypeError, AttributeError) as e:
        log.warning("finwealth: dữ liệu MCP thiếu cột (%s)", e)
        return {"status": "error", "error": "Dữ liệu bảo hiểm từ Ví thiếu cột — có thể Ví đã đổi định dạng "
                f"{MCP_TOOL}.", "contracts": [], "claims": [], "at": time.time()}
    return {**out, "warning": warning} if warning else out


async def health_claims() -> dict:
    """read() ngoài luồng chính (trang Bồi thường)."""
    return await asyncio.to_thread(read)


def person_name(insured: str | None) -> str:
    """'Nguyễn Văn An (ba)' → 'Nguyễn Văn An': Finwealth hay ghi vai vế / biệt danh trong ngoặc sau tên người được bảo hiểm."""
    return re.sub(r"\s*\([^)]*\)", " ", insured or "").strip()


def match_members(contracts: list[dict], members: list[dict]) -> dict:
    """Hợp đồng Finwealth → thành viên trong hồ sơ: theo họ tên bỏ dấu (bỏ ghi chú trong ngoặc); trùng tên thì theo
    ngày sinh, rồi theo tuổi. → {contract_id: member}"""
    out = {}
    for c in contracts:
        same = [m for m in members if fold(m.get("name")) == fold(person_name(c.get("insured")))]
        if len(same) > 1 and c.get("insured_birth"):
            same = [m for m in same if m.get("birth_date") == c["insured_birth"]] or same
        if len(same) > 1 and c.get("insured_age") is not None:
            same = [m for m in same if m.get("age") == c["insured_age"]] or same
        if len(same) == 1:
            out[c["id"]] = same[0]
    return out


# ------------------------------------------------------------------ điều khoản (bảng quyền lợi) — cho MCP get_insurance_terms
# Cùng quy ước với Finwealth (WalletUIClone/insurance.js: policyYear, limits, childFactor, describeBenefit) — đổi bên đó
# thì đổi theo ở đây.
CATEGORY_LABEL = {"death": "Tử vong", "accident": "Tai nạn", "critical": "Bệnh hiểm nghèo", "medical": "Chăm sóc y tế",
                  "investment": "Đầu tư", "bonus": "Thưởng", "support": "Hỗ trợ", "other": "Khác"}
LIMIT_LABEL = {"year": "hạn mức mỗi năm hợp đồng", "visit": "giới hạn mỗi lần khám", "day": "giới hạn mỗi ngày nằm viện",
               "event": "giới hạn mỗi sự kiện / ca", "pool": "hạn mức chung cho nhiều quyền lợi"}
BENEFIT_STATUS_LABEL = {"active": "Đang hiệu lực", "waiting": "Trong thời gian chờ", "exhausted": "Đã dùng hết",
                        "expired": "Hết hiệu lực", "inactive": "Hợp đồng không còn hiệu lực"}
HEALTH_CATEGORIES = ("medical", "critical", "accident")
KIND_LABEL = {"health": "Sức khoẻ", "life": "Nhân thọ", "other": "Khác"}
PERIOD_LABEL = {"month": "tháng", "quarter": "quý", "half": "nửa năm", "year": "năm", "single": "một lần"}
CHILD_FACTORS = (0.2, 0.4, 0.6, 0.8)


def _add_months(day: str, months: int) -> str:
    """Như addMonths của Finwealth: 31/01 + 1 tháng → 28 (29)/02."""
    y, m, d = (int(x) for x in day[:10].split("-"))
    ty, tm = divmod(y * 12 + m - 1 + months, 12)
    return date(ty, tm + 1, min(d, calendar.monthrange(ty, tm + 1)[1])).isoformat()


def policy_year(start: str | None, end: str | None, as_of: str) -> dict:
    """Năm hợp đồng chứa `as_of`, tính từ ngày hiệu lực (gia hạn nhiều năm vẫn làm mới hạn mức mỗi năm); ngoài kỳ thì
    lấy năm gần nhất trong kỳ; không có ngày hiệu lực → cả kỳ."""
    if not start:
        return {"from": None, "to": end}
    ref = max(as_of, start)
    if end and ref > end:
        ref = end
    years = 0
    while _add_months(start, 12 * (years + 1)) <= ref:
        years += 1
    to = (date.fromisoformat(_add_months(start, 12 * (years + 1))) - timedelta(days=1)).isoformat()
    return {"from": _add_months(start, 12 * years), "to": end if end and end < to else to}


def _child_factor(birth: str | None, start: str | None, today: str) -> dict | None:
    """Trẻ dưới 4 tuổi bảo hiểm (tại ngày kỷ niệm năm hợp đồng gần nhất) chỉ được chi trả 20/40/60/80%."""
    if not birth or not start:
        return None
    years = 0
    for y in range(1, 200):
        if _add_months(start, 12 * y) > today:
            break
        years = y
    anniv = date.fromisoformat(_add_months(start, 12 * years))
    b = parse_day(birth)
    if b is None:
        return None
    age = max(0, anniv.year - b.year - ((anniv.month, anniv.day) < (b.month, b.day)))
    if age >= len(CHILD_FACTORS):
        return {"factor": 1.0, "insured_age": age}
    nxt = 1.0 if age + 1 >= len(CHILD_FACTORS) else CHILD_FACTORS[age + 1]
    return {"factor": CHILD_FACTORS[age], "insured_age": age, "next_date": _add_months(start, 12 * (years + 1)),
            "next_factor": nxt}


def _num(v) -> int | None:
    return None if v is None or v == "" else int(round(float(v)))


def _benefit_terms(b: dict, contract: dict, lines: list[dict], all_benefits: list[dict], year: dict, today: str) -> dict:
    """Một quyền lợi: điều kiện, thời gian chờ, giới hạn, đã dùng / còn lại trong năm hợp đồng hiện tại."""
    pool_members = [x["id"] for x in all_benefits if x.get("pool_id") == b["id"]]

    def used(ids: list[int]) -> dict:
        rows = [ln for ln in lines if ln["benefit_id"] in ids and ln["contract_id"] == contract["id"]
                and (not year["from"] or (ln["treatment_date"] or "") >= year["from"])
                and (not year["to"] or (ln["treatment_date"] or "") <= year["to"])]
        return {"amount": sum(_num(r["amount"]) or 0 for r in rows), "days": sum(_num(r["days"]) or 0 for r in rows),
                "claims": len(rows)}

    def limit_of(x: dict) -> dict:
        u = used([x["id"], *[y["id"] for y in all_benefits if y.get("pool_id") == x["id"]]])
        out = {"used": u}
        if x.get("limit_type") in ("year", "pool") and x.get("amount") is not None:
            out["remaining"] = max(0, _num(x["amount"]) - u["amount"])
        if x.get("limit_type") and x.get("max_count") is not None:
            out["remaining_days"] = max(0, int(x["max_count"]) - u["days"])
        return out

    own = limit_of(b)
    pool = next((x for x in all_benefits if x["id"] == b.get("pool_id")), None)
    pool_lim = limit_of(pool) if pool else {}

    def smallest(*vals):
        vals = [v for v in vals if v is not None]
        return min(vals) if vals else None

    birth = b.get("insured_birth") or (contract.get("insured_birth") if (b.get("insured") or contract.get("insured"))
                                       == contract.get("insured") else None)
    child = _child_factor(birth, contract.get("start_date"), today) if b.get("child_adjust") else None
    amount = _num(b.get("amount"))
    wait_until = (date.fromisoformat(contract["start_date"][:10]) + timedelta(days=int(b["waiting_days"]))).isoformat() \
        if b.get("waiting_days") and contract.get("start_date") else None
    max_count = b.get("max_count")
    tracked = own["used"]["claims"] > 0 and max_count is not None
    used_count = own["used"]["days"] if tracked else int(b.get("used_count") or 0)
    remaining_count = None if max_count is None else int(max_count) - used_count
    end = b.get("end_date")
    status = ("expired" if end and end < today else "inactive" if contract.get("status") != "active"
              else "waiting" if wait_until and wait_until > today
              else "exhausted" if remaining_count is not None and remaining_count <= 0 else "active")
    out = {
        "benefit_id": b["id"], "product": b.get("product") or None, "name": b["name"],
        "insured": b.get("insured") or contract.get("insured"),
        "category": b.get("category") or "other", "category_label": CATEGORY_LABEL.get(b.get("category") or "other", "Khác"),
        "amount": amount, "basis": b.get("basis") or None, "conditions": b.get("conditions") or None,
        "limit_type": b.get("limit_type") or None, "limit_label": LIMIT_LABEL.get(b.get("limit_type") or ""),
        "max_count": max_count, "used_count": used_count, "remaining_count": remaining_count,
        "waiting_days": b.get("waiting_days"), "waiting_until": wait_until, "benefit_end": end or None,
        "headline": bool(b.get("headline")), "status": status, "status_label": BENEFIT_STATUS_LABEL[status],
        "notes": b.get("notes") or None,
    }
    if child:
        out["child_adjust"] = child
        if amount is not None:
            out["amount_now"] = round(amount * child["factor"])
    if pool:
        out["in_pool"] = pool["name"]
    if pool_members:
        out["pool_of"] = [x["name"] for x in all_benefits if x["id"] in pool_members]
    if own["used"]["claims"] or "remaining" in own or "remaining_days" in own:
        out["used_this_policy_year"] = own["used"]
    for k in ("remaining", "remaining_days"):
        if k in own:
            out[k] = own[k]
    avail = smallest(own.get("remaining"), pool_lim.get("remaining"))
    avail_days = smallest(own.get("remaining_days"), pool_lim.get("remaining_days"))
    if avail is not None:
        out["available"] = avail          # thực dùng được = nhỏ nhất giữa hạn mức riêng và hạn mức chung chứa nó
    if avail_days is not None:
        out["available_days"] = avail_days
    return {k: v for k, v in out.items() if v is not None}


def _build_terms(contracts: list[dict], benefits: list[dict], lines: list[dict], values: dict, claim_nos: list,
                 today: date) -> dict:
    today_s = today.isoformat()
    out, secrets = [], {str(n).strip() for n in claim_nos}
    for c in contracts:
        for k in ("policy_no", "policyholder", "beneficiary"):
            if c.get(k):
                secrets.add(str(c[k]).strip())
        own = [b for b in benefits if b["contract_id"] == c["id"]]
        year = policy_year(c.get("start_date"), c.get("end_date"), today_s)
        out.append({
            "contract_id": c["id"], "name": c.get("name"), "kind": c.get("kind"), "insurer": c.get("insurer"),
            "insured": c.get("insured"), "insured_birth": (c.get("insured_birth") or "")[:10] or None,
            "start": c.get("start_date"), "end": c.get("end_date"), "status": c.get("status"),
            "kind_label": KIND_LABEL.get(c.get("kind"), c.get("kind")),
            "sum_assured": _num(c.get("sum_assured")) or None,
            "premium": ({"amount": _num(c["premium_amount"]), "period": c.get("premium_period"),
                         "period_label": PERIOD_LABEL.get(c.get("premium_period"), c.get("premium_period"))}
                        if _num(c.get("premium_amount")) else None),
            "account_value": ({"as_of": values[c["id"]]["as_of"], "value": _num(values[c["id"]]["value"])}
                              if c["id"] in values else None),
            "mandatory_years": c.get("mandatory_years"),
            "summary": c.get("benefits") or None, "notes": c.get("notes") or None,
            "policy_year": year,
            "benefits": [{**_benefit_terms(b, c, lines, own, year, today_s),
                          "insured_birth": (b.get("insured_birth") or "")[:10] or None} for b in own],
        })
    return {"status": "ok", "error": None, "contracts": out, "secrets": sorted(s for s in secrets if len(s) >= 3)}


def read_terms(today: date | None = None) -> dict:
    """Điều khoản bảo hiểm từ Ví (qua MCP) → {status: ok|off|error, error, contracts, secrets[, via, warning]}.
    `secrets` (số hợp đồng, số hồ sơ bồi thường, tên bên mua / thụ hưởng) KHÔNG trả ra ngoài — nơi gọi dùng để che trong ghi chú tự do."""
    data, error, warning = _source()
    if data is None:
        return {"status": "error" if error else "off", "error": error, "contracts": [], "secrets": []}
    try:
        values = {v["contract_id"]: v for v in data["values"]}
        out = {**_build_terms(data["contracts"], data["benefits"], data["claim_lines"], values, data["claim_nos"],
                              today or date.today()), "via": "mcp"}
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        log.warning("finwealth: dữ liệu quyền lợi từ MCP thiếu cột (%s)", e)
        return {"status": "error", "error": "Dữ liệu quyền lợi bảo hiểm từ Ví thiếu cột — có thể Ví đã đổi định dạng "
                f"{MCP_TOOL}.", "contracts": [], "secrets": []}
    return {**out, "warning": warning} if warning else out


def terms_for_kind(contract: dict, kind: str) -> list[dict] | None:
    """Quyền lợi của hợp đồng cần trả theo loại hỏi; None = bỏ hợp đồng.
    suc_khoe: hợp đồng sức khoẻ + quyền lợi y tế / bệnh hiểm nghèo / tai nạn gắn trong hợp đồng khác (sản phẩm bổ trợ).
    nhan_tho: hợp đồng nhân thọ (mọi quyền lợi). tat_ca: mọi hợp đồng con người."""
    if kind == "tat_ca":
        return contract["benefits"]
    if kind == "nhan_tho":
        return contract["benefits"] if contract["kind"] == "life" else None
    if contract["kind"] == "health":
        return contract["benefits"]
    riders = [b for b in contract["benefits"] if b["category"] in HEALTH_CATEGORIES]
    return riders or None


# ------------------------------------------------------------------ BHXH bắt buộc — cho MCP get_social_insurance
# Bản Python của WalletUIClone/social.js compute(); tham số luật là mục socialInsurance trong health-config.json của
# Ví, Ví gửi kèm qua MCP (social_config) — KHÔNG chép số luật vào đây, để hai app luôn cùng một bộ tham số.
def _mi(month: str) -> int:
    return int(month[:4]) * 12 + int(month[5:7]) - 1


def _mo(index: int) -> str:
    return f"{index // 12}-{index % 12 + 1:02d}"


def _add_years(day: str, years: int) -> str:
    y, m, d = (int(x) for x in day.split("-"))
    return date(y + years, m, min(d, calendar.monthrange(y + years, m)[1])).isoformat()


def _counted_years(months: int) -> float:
    rest = months % 12
    return months // 12 + (0 if rest == 0 else 0.5 if rest <= 6 else 1)


def _pension_rate(rule: dict, years: float, cap: float) -> float | None:
    pts = rule["points"]
    if years < pts[0][0]:
        return None
    i = max(k for k, (frm, _) in enumerate(pts) if years >= frm)
    frm, rate = pts[i]
    nxt = pts[i + 1] if i + 1 < len(pts) else None
    v = rate + (nxt[1] - rate) * (years - frm) / (nxt[0] - frm) if nxt else rate + float(rule.get("perYearAfter") or 0) * (years - frm)
    return min(cap, round(v * 10000) / 10000)


def _span(months: int) -> dict:
    return {"years": months // 12, "months": months % 12}


def social_compute(person: dict, salaries: list[dict], today: str, cfg: dict) -> dict:
    """person {birth, sex}; salaries [{from_month, salary}] → điều kiện hưởng lương hưu, ước tính, mức đóng hiện tại."""
    rows = sorted(salaries, key=lambda r: r["from_month"])
    if not rows:
        return {"configured": False, "needs": "Chưa khai mức lương đóng BHXH trong Finwealth."}
    t_idx, first = _mi(today[:7]), _mi(rows[0]["from_month"])

    def salary_at(i):
        cur = rows[0]
        for r in rows:
            if _mi(r["from_month"]) <= i:
                cur = r
        return cur["salary"]

    def cap_at(i):
        base = None
        for frm, v in cfg["luongCoSo"]:
            if i >= _mi(frm):
                base = v
        return float("inf") if base is None else base * cfg["capTimes"]

    factors = {int(k): v for k, v in cfg["adjustFactors"].items()}
    notes, missing = [], set()

    def factor(y):
        if y in factors:
            return factors[y]
        if y > max(factors):
            return 1
        missing.add(y)
        return factors[min(factors)]

    min_years, sex = cfg["minYears"], person["sex"]
    paid = max(0, t_idx - first)
    retire_age = cfg["retirementAge"][sex]
    reach_day = _add_years(person["birth"], retire_age)
    reach_idx, reached = _mi(reach_day[:7]), reach_day <= today
    transition = (cfg.get("roadmapCompleteBirth") or {}).get(sex)
    if transition and person["birth"][:7] < transition:
        notes.append(f"Người sinh trước {transition[5:]}/{transition[:4]} áp dụng lộ trình tuổi nghỉ hưu chuyển tiếp, "
                     f"{retire_age} tuổi chỉ là ước tính.")
    end_idx = min(reach_idx, t_idx - 1) if reached else reach_idx
    total = max(0, end_idx - first + 1)
    enough = total >= min_years * 12
    start_idx = max(reach_idx + (1 if cfg.get("pensionStartsNextMonth") else 0), first + min_years * 12 if enough else 0)
    acc, capped = 0.0, set()
    for i in range(first, end_idx + 1):
        sal, cap = salary_at(i), cap_at(i)
        if cap < sal:
            capped.add(_mo(i)[:4])
        acc += min(sal, cap) * factor(int(_mo(i)[:4]))
    average = acc / total if total else 0
    counted = _counted_years(total)
    rate = _pension_rate(cfg["pensionRate"][sex], counted, cfg["maxRate"]) if enough else None
    if missing:
        notes.append(f"Chưa có hệ số trượt giá cho năm {', '.join(map(str, sorted(missing)))}; tạm dùng hệ số năm đầu bảng.")
    if capped:
        notes.append(f"Lương đóng vượt trần {cfg['capTimes']} lần lương cơ sở ở năm {', '.join(sorted(capped))}: phần vượt không tính.")
    base = min(salary_at(t_idx), cap_at(t_idx))

    def parts(lst):
        items = [{"label": x["label"], "rate": x["rate"], "amount": round(base * x["rate"])} for x in lst]
        return {"items": items, "total": sum(x["amount"] for x in items)}

    emp, empr = parts(cfg["rates"]["employee"]), parts(cfg["rates"]["employer"])
    b = date.fromisoformat(person["birth"])
    td = date.fromisoformat(today)
    age = td.year - b.year - ((td.month, td.day) < (b.month, b.day))
    years_ok = paid >= min_years * 12
    return {
        "configured": True, "as_of": today,
        "paid": {**_span(paid), "first_month": rows[0]["from_month"]},
        "conditions": {
            "eligible_now": reached and years_ok,
            "age": {"ok": reached, "required": retire_age, "current": age, "retire_day": reach_day},
            "years": {"ok": years_ok, "required": min_years, "missing_months": max(0, min_years * 12 - paid),
                      "projected_at_retirement": _span(total)},
        },
        "pension_estimate": {
            "start": f"{_mo(start_idx)}-01", "contribution_years_counted": counted, "average_salary": round(average),
            "rate": rate, "max_rate": cfg["maxRate"], "monthly": None if rate is None else round(average * rate),
            "reason": None if rate is not None else
            f"Đến tuổi nghỉ hưu mới đóng {_span(total)['years']} năm {_span(total)['months']} tháng, chưa đủ {min_years} năm.",
        },
        "contribution_now": {"salary": salary_at(t_idx), "base": base, "employee": emp, "employer": empr,
                             "includes_bhyt": any("BHYT" in x["label"] for x in cfg["rates"]["employee"])},
        "params": {"checked_at": cfg.get("checkedAt"), "adjust_note": cfg.get("adjustNote"),
                   "sources": cfg.get("sources") or []},
        "notes": notes,
    }


def _build_social(people: list[dict], sal: list[dict], cfg: dict, today: date) -> dict:
    today_s = today.isoformat()
    out = []
    for p in people:
        try:
            res = social_compute(p, [s for s in sal if s["profile_id"] == p["profile_id"]], today_s, cfg)
        except (KeyError, ValueError, TypeError) as e:
            log.warning("finwealth: tham số BHXH không hợp lệ (%s)", e)
            return {"status": "error", "error": "Tham số BHXH trong health-config.json không đúng dạng.", "people": []}
        out.append({"birth": p["birth"], "sex": p["sex"], "result": res})
    return {"status": "ok", "error": None, "people": out}


def read_social(today: date | None = None) -> dict:
    """BHXH của mọi người đã khai trong Ví (qua MCP) → {status, error, people: [{birth, sex, result}][, via, warning]}.
    Tham số luật là mục socialInsurance trong health-config.json của Ví, Ví gửi kèm (social_config)."""
    data, error, warning = _source()
    if data is None:
        return {"status": "error" if error else "off", "error": error, "people": []}
    cfg = data.get("social_config")
    if not isinstance(cfg, dict) or not cfg:
        return {"status": "error", "error": "Ví chưa gửi tham số BHXH (mục socialInsurance của health-config.json).",
                "people": []}
    try:
        out = _build_social(data["social_people"], data["social_salaries"], cfg, today or date.today())
    except (KeyError, TypeError, AttributeError) as e:
        log.warning("finwealth: dữ liệu BHXH từ MCP thiếu cột (%s)", e)
        return {"status": "error", "error": f"Dữ liệu BHXH từ Ví thiếu cột — có thể Ví đã đổi định dạng {MCP_TOOL}.",
                "people": []}
    if out["status"] != "ok":
        return out
    out = {**out, "via": "mcp"}
    return {**out, "warning": warning} if warning else out
