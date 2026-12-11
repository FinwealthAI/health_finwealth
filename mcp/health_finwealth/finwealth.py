"""Hồ sơ bồi thường bảo hiểm sức khoẻ tư nhân bên Finwealth (app tài chính gia đình) — CHỈ ĐỌC.

Người dùng ghi hồ sơ bồi thường ở Finwealth (Tài khoản › Bảo hiểm › hợp đồng sức khoẻ). Hai app chạy trên CÙNG máy chủ,
CÙNG người dùng hệ thống, nên app này đọc thẳng file SQLite của Finwealth ở chế độ chỉ đọc (`mode=ro`): không token,
không gọi mạng — không hỏng vì token hết hạn / bị thu hồi ("Đăng xuất mọi thiết bị" bên Finwealth từng thu hồi token cũ)
hay vì container wallet_mcp đang khởi động lại. Không ghi gì sang Finwealth: SQLite từ chối mọi lệnh ghi trên kết nối
mode=ro; file ở chế độ WAL nên Finwealth vẫn ghi bình thường trong lúc app đọc. (Token cũng không che chắn thêm được gì:
app chạy bằng đúng người dùng sở hữu file đó.)

Chỉ đọc hai bảng: insurance_contracts (kind = 'health') và insurance_claims của các hợp đồng đó (CONTRACT_SQL,
CLAIM_SQL). Điều khoản (read_terms, cho tool MCP get_insurance_terms) đọc thêm insurance_benefits — bảng quyền lợi
người dùng chép từ hợp đồng — và insurance_claim_lines (số đã duyệt phân bổ vào từng quyền lợi) để tính hạn mức còn lại. Finwealth đổi tên bảng / cột → status "error" kèm lời nhắn, trang Bồi thường dùng sổ của app (không hiện số
sai); tests/test_finwealth_costs.py dựng đúng các cột đang đọc.

Cấu hình (.env):
  FINWEALTH_DB   file wallet-ui.db của Finwealth (thư mục /data/db của container wallet_ui / wallet_mcp được gắn từ đây).
                 Mặc định DEFAULT_DB; "off" = tắt. Không đặt và không có file ở chỗ mặc định → "off".
Đọc mỗi lần mở trang (vài mili giây) — không bộ nhớ đệm, số liệu luôn mới.
"""
from __future__ import annotations

import asyncio
import calendar
import logging
import re
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

from .compact import fold
from .config import env
from .dates import parse_day

log = logging.getLogger(__name__)

DEFAULT_DB = Path.home() / "private_finance" / "firefly-iii" / "import" / "db" / "wallet-ui.db"
APPROVED = ("approved", "partial")
STATUS_LABEL = {"approved": "Đã duyệt", "partial": "Duyệt một phần", "pending": "Đang xét", "rejected": "Từ chối"}
CONTRACT_SQL = ("SELECT id, name, insurer, insured, insured_birth, start_date, end_date, status FROM insurance_contracts "
                "WHERE kind = 'health' ORDER BY id")
CLAIM_SQL = ("SELECT contract_id, claim_no, treatment_date, end_date, approved_date, facility, diagnosis, claimed, approved, "
             "status, note FROM insurance_claims WHERE contract_id IN (SELECT id FROM insurance_contracts WHERE kind = 'health') "
             "ORDER BY contract_id, treatment_date DESC, id DESC")


class FinwealthError(Exception):
    pass


def allowed_for(user: str, fallback_owner: str = "", *, is_admin: bool = False) -> bool:
    """Chỉ ĐÚNG một tài khoản được đọc dữ liệu từ file Finwealth dùng chung của máy chủ: FINWEALTH_OWNER, mặc định
    MCP_OWNER (hoặc fallback_owner từ Settings). Nếu chưa đặt chủ sở hữu nào, chỉ tài khoản admin mới được đọc —
    tài khoản kho riêng khác không bao giờ thấy hợp đồng / hồ sơ bồi thường của người khác."""
    if not user:
        return False
    target = env("FINWEALTH_OWNER") or env("MCP_OWNER") or fallback_owner
    return user == target if target else is_admin


def off_result() -> dict:
    return {"status": "off", "error": None, "contracts": [], "claims": [], "at": None}


def db_path() -> Path | None:
    """File DB của Finwealth; None = tắt (FINWEALTH_DB=off, hoặc không đặt và không có file ở chỗ mặc định)."""
    raw = env("FINWEALTH_DB")
    if raw.lower() in ("off", "0", "false", "no"):
        return None
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_DB if DEFAULT_DB.is_file() else None


def configured() -> bool:
    return db_path() is not None


def _age(birth: str | None, today: date) -> int | None:
    b = parse_day(birth)
    return None if b is None else today.year - b.year - ((today.month, today.day) < (b.month, b.day))


def _query(path: Path) -> tuple[list[dict], list[dict]]:
    if not path.is_file():
        log.warning("finwealth: không thấy file %s", path)
        raise FinwealthError("Không thấy file dữ liệu Finwealth — kiểm tra biến môi trường FINWEALTH_DB.")
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        log.warning("finwealth: không mở được %s (%s)", path, e)
        raise FinwealthError("Không mở được file dữ liệu Finwealth — kiểm tra quyền đọc file DB.") from e
    try:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(CONTRACT_SQL)], [dict(r) for r in conn.execute(CLAIM_SQL)]
    except sqlite3.Error as e:
        log.warning("finwealth: lỗi đọc bảng từ %s (%s)", path, e)
        raise FinwealthError("Không đọc được dữ liệu bảo hiểm của Finwealth — có thể Finwealth đã đổi cấu trúc bảng.") from e
    finally:
        conn.close()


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


def read(today: date | None = None) -> dict:
    """Đọc ngay từ file của Finwealth → {status: ok|off|error, error, contracts, claims, at}."""
    path = db_path()
    if path is None:
        return off_result()
    try:
        rows, claim_rows = _query(path)
    except FinwealthError as e:
        log.warning("finwealth: %s", e)
        return {"status": "error", "error": str(e), "contracts": [], "claims": [], "at": time.time()}
    today = today or date.today()
    contracts = [{"id": r["id"], "name": r["name"], "insurer": r["insurer"], "insured": r["insured"],
                  "insured_birth": (r["insured_birth"] or "")[:10] or None, "insured_age": _age(r["insured_birth"], today),
                  "start": r["start_date"], "end": r["end_date"], "status": r["status"]} for r in rows]
    by_id = {c["id"]: c for c in contracts}
    claims = [_claim(by_id[r["contract_id"]], r) for r in claim_rows if r["contract_id"] in by_id]
    return {"status": "ok", "error": None, "contracts": contracts, "claims": claims, "at": time.time()}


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
# Bảo hiểm con người (sức khoẻ, nhân thọ, khác) — bỏ bảo hiểm xe. Nơi gọi lọc theo loại bằng terms_for_kind().
TERMS_CONTRACT_SQL = "SELECT * FROM insurance_contracts WHERE kind <> 'vehicle' ORDER BY id"
TERMS_VALUE_SQL = ("SELECT contract_id, as_of, value FROM insurance_values v WHERE as_of = "
                   "(SELECT MAX(as_of) FROM insurance_values w WHERE w.contract_id = v.contract_id)")
TERMS_BENEFIT_SQL = "SELECT * FROM insurance_benefits ORDER BY contract_id, sort, id"
TERMS_LINE_SQL = ("SELECT l.benefit_id, l.amount, l.days, c.contract_id, c.treatment_date FROM insurance_claim_lines l "
                  "JOIN insurance_claims c ON c.id = l.claim_id WHERE c.status IN ('approved', 'partial')")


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


def read_terms(today: date | None = None) -> dict:
    """Điều khoản bảo hiểm sức khoẻ từ Finwealth → {status: ok|off|error, error, contracts, secrets}.
    `secrets` (số hợp đồng, số hồ sơ bồi thường, tên bên mua / thụ hưởng) KHÔNG trả ra ngoài — nơi gọi dùng để che trong ghi chú tự do."""
    path = db_path()
    if path is None:
        return {"status": "off", "error": None, "contracts": [], "secrets": []}
    if not path.is_file():
        return {"status": "error", "error": "Không thấy file dữ liệu Finwealth — kiểm tra biến môi trường FINWEALTH_DB.",
                "contracts": [], "secrets": []}
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        log.warning("finwealth: không mở được %s (%s)", path, e)
        return {"status": "error", "error": "Không mở được file dữ liệu Finwealth — kiểm tra quyền đọc file DB.",
                "contracts": [], "secrets": []}
    try:
        conn.row_factory = sqlite3.Row
        contracts = [dict(r) for r in conn.execute(TERMS_CONTRACT_SQL)]
        benefits = [dict(r) for r in conn.execute(TERMS_BENEFIT_SQL)]
        lines = [dict(r) for r in conn.execute(TERMS_LINE_SQL)]
        values = {r["contract_id"]: dict(r) for r in conn.execute(TERMS_VALUE_SQL)}
        claim_nos = [r[0] for r in conn.execute("SELECT claim_no FROM insurance_claims WHERE claim_no <> ''")]
    except sqlite3.Error as e:
        log.warning("finwealth: lỗi đọc bảng quyền lợi từ %s (%s)", path, e)
        return {"status": "error", "error": "Không đọc được bảng quyền lợi bảo hiểm của Finwealth — có thể Finwealth đã đổi "
                "cấu trúc bảng.", "contracts": [], "secrets": []}
    finally:
        conn.close()
    today_s = (today or date.today()).isoformat()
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
# Bản Python của WalletUIClone/social.js compute(); tham số luật đọc từ health-config.json của Finwealth (mục
# socialInsurance) — KHÔNG chép số luật vào đây, để hai app luôn cùng một bộ tham số.
def config_path() -> Path | None:
    raw = env("FINWEALTH_CONFIG")
    if raw:
        return Path(raw).expanduser()
    db = db_path()
    return db.parents[3] / "WalletUIClone" / "health-config.json" if db and len(db.parents) > 3 else None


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


def read_social(today: date | None = None) -> dict:
    """BHXH của mọi người đã khai trong Finwealth → {status, error, people: [{birth, sex, result}]}. CHỈ ĐỌC."""
    import json
    path, cpath = db_path(), config_path()
    if path is None:
        return {"status": "off", "error": None, "people": []}
    if not path.is_file():
        return {"status": "error", "error": "Không thấy file dữ liệu Finwealth — kiểm tra biến môi trường FINWEALTH_DB.",
                "people": []}
    try:
        cfg = json.loads(cpath.read_text(encoding="utf-8"))["socialInsurance"] if cpath else None
        if not cfg:
            raise KeyError
    except (OSError, ValueError, KeyError, TypeError):
        return {"status": "error", "error": "Không đọc được tham số BHXH (health-config.json của Finwealth, biến "
                "FINWEALTH_CONFIG).", "people": []}
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return {"status": "error", "error": "Không mở được file dữ liệu Finwealth — kiểm tra quyền đọc file DB.", "people": []}
    try:
        conn.row_factory = sqlite3.Row
        people = [dict(r) for r in conn.execute("SELECT profile_id, birth, sex FROM social_people")]
        sal = [dict(r) for r in conn.execute("SELECT profile_id, from_month, salary FROM social_salaries")]
    except sqlite3.Error as e:
        log.warning("finwealth: lỗi đọc bảng BHXH từ %s (%s)", path, e)
        return {"status": "error", "error": "Không đọc được dữ liệu BHXH của Finwealth — có thể Finwealth đã đổi cấu "
                "trúc bảng.", "people": []}
    finally:
        conn.close()
    today_s = (today or date.today()).isoformat()
    out = []
    for p in people:
        try:
            res = social_compute(p, [s for s in sal if s["profile_id"] == p["profile_id"]], today_s, cfg)
        except (KeyError, ValueError, TypeError) as e:
            log.warning("finwealth: tham số BHXH không hợp lệ (%s)", e)
            return {"status": "error", "error": "Tham số BHXH trong health-config.json không đúng dạng.", "people": []}
        out.append({"birth": p["birth"], "sex": p["sex"], "result": res})
    return {"status": "ok", "error": None, "people": out}
