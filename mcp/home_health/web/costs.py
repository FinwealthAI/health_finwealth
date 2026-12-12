"""Chi phí từng lần khám: tổng chi phí, BHYT trả, bảo hiểm tư nhân trả, tự trả — MỘT nơi ghép tiền theo lần khám.

Ghép theo NGƯỜI + NGÀY, cùng ngày nhiều nơi thì theo nơi khám (practitioners.hospital_key: chi nhánh cùng hệ thống là
một nơi):
  * lần khám       — Encounter trong hồ sơ, gộp theo compact.visit_key
  * hoá đơn        — sổ invoice (nhập từ phiếu): tổng chi phí, BHYT trả, người bệnh trả
  * bồi thường tư nhân — Home Wallet (homewallet.py: nơi người dùng ghi kết quả duyệt) trước; lần khám chưa có hồ sơ bên
    Home Wallet thì dùng sổ claim của app (tự mở khi nhập hoá đơn). Hồ sơ Home Wallet nằm viện nhiều ngày khớp lần khám
    đầu tiên trong khoảng ngày đó.
Tự trả = người bệnh trả − tư nhân đã duyệt (không âm). Hồ sơ đang chờ duyệt: tự trả còn có thể giảm (`pending`).
Người bệnh trả không có hoá đơn thì lấy số đã yêu cầu bồi thường.
"""
from __future__ import annotations

import asyncio
from datetime import date

from .. import compact, homewallet, ledger
from ..dates import is_day
from ..fmt import dmy
from ..records import HealthRecords
from .practitioners import hospital_key

LOCAL_DONE = {"da_tra": "approved", "tu_choi": "rejected", "khong_nop": "skipped"}
# Ngày khám trên hồ sơ bồi thường có thể lệch phiếu khám một vài ngày (cấp cứu đêm, phiếu ra hôm sau, ngày hoá đơn):
# cùng nơi khám trong chừng này ngày vẫn là một lần khám.
NEAR_DAYS = 3


def same_place(a: str | None, b: str | None) -> bool:
    """Cùng nơi khám? Thiếu tên một bên → coi như cùng (chỉ còn ngày để ghép)."""
    ka, kb = hospital_key(a), hospital_key(b)
    return not ka or not kb or ka == kb or ka in kb or kb in ka


async def member_visits(records: HealthRecords, members: list[dict]) -> dict[str, list[dict]]:
    """Các lần khám của từng người: {member_id: [{date, facility}]} (một lần đi khám nhiều phiếu = một lần)."""
    rows = await asyncio.gather(*[records.rows(m, "Encounter") for m in members])
    out = {}
    for m, enc in zip(members, rows):
        seen: dict[tuple, dict] = {}
        for r in enc:
            x = compact.encounter(r)
            if x.get("date"):
                seen.setdefault(compact.visit_key(x), {"date": x["date"][:10], "facility": x.get("facility")})
        out[m["id"]] = list(seen.values())
    return out


def _days_outside(day: str, start: str, end: str) -> int | None:
    """Số ngày `day` nằm ngoài [start, end] (0 nếu nằm trong); ngày sai dạng → None."""
    try:
        d, a, b = (date.fromisoformat(x[:10]) for x in (day, start, end))
    except ValueError:
        return None
    return (a - d).days if d < a else (d - b).days if d > b else 0


def _in_range(day: str | None, start: str | None, end: str | None) -> bool:
    d = (day or "")[:10]
    return bool(d) and (not start or d >= start) and (not end or d <= end)


# ------------------------------------------------------------------ kỳ xem (bộ lọc thời gian của trang Bồi thường)
def _month_start(d: date, back: int) -> date:
    """Ngày 1 của tháng cách `d` `back` tháng về trước."""
    m = d.year * 12 + d.month - 1 - back
    return date(m // 12, m % 12 + 1, 1)


def presets(today: date) -> list[dict]:
    """Các kỳ chọn nhanh: {key, label, start, end} (ISO, None = không giới hạn)."""
    y = today.year
    return [{"key": "thang", "label": "Tháng này", "start": _month_start(today, 0).isoformat(), "end": today.isoformat()},
            {"key": "3thang", "label": "3 tháng gần đây", "start": _month_start(today, 2).isoformat(), "end": today.isoformat()},
            {"key": "12thang", "label": "12 tháng qua", "start": _month_start(today, 11).isoformat(), "end": today.isoformat()},
            {"key": "nam", "label": f"Năm {y}", "start": f"{y}-01-01", "end": f"{y}-12-31"},
            {"key": "namtruoc", "label": f"Năm {y - 1}", "start": f"{y - 1}-01-01", "end": f"{y - 1}-12-31"},
            {"key": "tatca", "label": "Tất cả", "start": None, "end": None}]


def period(params, today: date) -> dict:
    """Kỳ xem từ query: ?tu=&den= (ngày tự chọn, thiếu một đầu = không giới hạn đầu đó) → ?nam=YYYY → ?ky=<preset> →
    mặc định năm nay. → {key, label, start, end, query} — query: tham số để giữ kỳ này trên các liên kết khác."""
    tu, den = params.get("tu") or "", params.get("den") or ""
    tu, den = (tu if is_day(tu) else ""), (den if is_day(den) else "")
    if tu or den:
        if tu and den and tu > den:
            tu, den = den, tu
        label = f"{dmy(tu)} – {dmy(den)}" if tu and den else f"Từ {dmy(tu)}" if tu else f"Đến {dmy(den)}"
        return {"key": "tuy-chon", "label": label, "start": tu or None, "end": den or None,
                "query": {"tu": tu or None, "den": den or None}}
    nam = params.get("nam") or ""
    if nam.isdigit() and 1900 <= int(nam) <= 2100:
        return {"key": f"nam-{nam}", "label": f"Năm {nam}", "start": f"{nam}-01-01", "end": f"{nam}-12-31",
                "query": {"nam": nam}}
    opts = presets(today)
    p = next((o for o in opts if o["key"] == params.get("ky")), opts[3])
    return {**p, "query": {"ky": p["key"]}}


def _sum(xs) -> int | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) if xs else None


def build(members: list[dict], keys: dict[str, str], visits: dict[str, list[dict]], invoices: list[dict],
          local_claims: list[dict], fw: dict | None, start: str | None = None, end: str | None = None,
          who: str | None = None) -> dict:
    """Lần khám trong [start, end] (ISO, None = không giới hạn).
    → {rows, costed (có hoá đơn / hồ sơ bồi thường), bare (chưa có chi phí), totals, people, superseded, unmatched}. keys: {member_id: khoá sổ (ctx.key)}; fw: homewallet.read().
    superseded: id hồ sơ trong sổ của app đã có kết quả bên Home Wallet (không nhắc nộp nữa)."""
    by_key = {keys[m["id"]]: m for m in members}
    order = {m["id"]: i for i, m in enumerate(members)}
    fw = fw or {}
    owners = homewallet.match_members(fw.get("contracts") or [], members)
    by_id = {m["id"]: m for m in members}
    rows: list[dict] = []

    def find(mid: str, start: str, end: str | None, facility: str | None, near: int = 0) -> dict:
        """Lần khám của người đó trong [start, end] cùng nơi khám (sớm nhất). near > 0: không có thì lấy lần khám CÙNG NƠI
        (biết rõ tên cả hai bên) gần nhất trong vòng `near` ngày quanh khoảng đó. Vẫn không có thì thêm một dòng."""
        mine = sorted((r for r in rows if r["member"]["id"] == mid), key=lambda r: r["date"])
        for r in mine:
            if start <= r["date"] <= (end or start) and same_place(r["facility"], facility):
                return r
        if near and facility:
            gap = {id(r): _days_outside(r["date"], start, end or start) for r in mine
                   if r["facility"] and same_place(r["facility"], facility)}
            best = min((r for r in mine if gap.get(id(r)) is not None and gap[id(r)] <= near),
                       key=lambda r: gap[id(r)], default=None)
            if best:
                return best
        r = {"member": by_id[mid], "date": start, "facility": facility, "visit": False, "invoices": [], "fw": [],
             "local": []}
        rows.append(r)
        return r

    for m in members:
        for v in visits.get(m["id"]) or []:
            if _in_range(v["date"], start, end):
                find(m["id"], v["date"], None, v["facility"])["visit"] = True
    for i in invoices:
        m = by_key.get(i["member_key"])
        if m and i.get("visit_date") and _in_range(i["visit_date"], start, end):
            r = find(m["id"], i["visit_date"][:10], None, i.get("facility"))
            r["invoices"].append(i)
            r["facility"] = r["facility"] or i.get("facility")
    for c in fw.get("claims") or []:
        m = owners.get(c["contract_id"])
        if m and c.get("date") and _in_range(c["date"], start, end):
            r = find(m["id"], c["date"], c.get("end"), c.get("facility"), near=NEAR_DAYS)
            r["fw"].append(c)
            r["facility"] = r["facility"] or c.get("facility")
    for c in local_claims:
        m = by_key.get(c["member_key"])
        if m and c.get("visit_date") and _in_range(c["visit_date"], start, end):
            find(m["id"], c["visit_date"][:10], None, c.get("facility"))["local"].append(c)

    for r in rows:
        _money(r, fw.get("contracts") or [], owners)
    if who:
        rows = [r for r in rows if r["member"]["id"] == who]
    rows.sort(key=lambda r: order[r["member"]["id"]])
    rows.sort(key=lambda r: r["date"], reverse=True)
    costed = [r for r in rows if r["paid"] is not None or r["total"] is not None or r["claim_level"]]
    people = []
    for m in members:
        mine = [r for r in rows if r["member"]["id"] == m["id"]]
        if any(r in costed for r in mine):          # người chưa có hoá đơn / hồ sơ nào: không có gì để cộng
            people.append({"member": m, "visits": len(mine), **_totals(mine)})
    contracts = fw.get("contracts") or []
    return {"rows": rows, "costed": costed, "bare": [r for r in rows if r not in costed], "totals": _totals(rows),
            "people": people, "superseded": superseded(members, keys, local_claims, fw),
            "unmatched": [c for c in contracts if c["id"] not in owners]}


def _money(r: dict, contracts: list[dict], owners: dict) -> None:
    inv = r["invoices"]
    r["total"] = _sum(i.get("total_amount") for i in inv)
    r["bhyt"] = _sum(i.get("insurance_paid") for i in inv)
    paid = _sum(i.get("patient_paid") for i in inv)
    if r["fw"]:
        claims = r["fw"]
        r["claimed"] = sum(c["claimed"] for c in claims)
        r["private"] = sum(c["approved"] for c in claims if c["status"] in homewallet.APPROVED)
        r["pending"] = sum(c["claimed"] for c in claims if c["status"] == "pending")
        r["claim_status"] = " · ".join(dict.fromkeys(c["status_label"] for c in claims))
        r["claim_level"] = "pending" if r["pending"] else "rejected" if not r["private"] else "approved"
        r["claim_source"] = "Home Wallet"
        r["insurer"] = claims[0]["insurer"]
    elif r["local"]:
        claims = r["local"]
        r["claimed"] = _sum(c.get("amount_claimed") for c in claims)
        r["private"] = sum(c.get("amount_paid") or 0 for c in claims if c["status"] == "da_tra")
        r["pending"] = sum(c.get("amount_claimed") or 0 for c in claims if c["status"] in ledger.OPEN_STATUSES)
        r["claim_status"] = " · ".join(dict.fromkeys(c["status_label"] for c in claims))
        r["claim_level"] = "pending" if r["pending"] else LOCAL_DONE.get(claims[0]["status"], "approved")
        r["claim_source"] = "Sổ của app"
        r["insurer"] = claims[0].get("insurer")
    else:
        r["claimed"], r["private"], r["pending"] = None, 0, 0
        covered = next((c for c in contracts if owners.get(c["id"]) is r["member"]
                        and (c.get("start") or "") <= r["date"] <= (c.get("end") or "9999")), None)
        r["claim_status"] = "Chưa có hồ sơ bồi thường" if covered and (paid or 0) > 0 else None
        r["claim_level"] = "missing" if r["claim_status"] else None
        r["claim_source"], r["insurer"] = None, covered and covered.get("insurer")
    r["paid"] = paid if paid is not None else r["claimed"]
    r["self"] = None if r["paid"] is None else max(0, r["paid"] - r["private"])


def _totals(rows: list[dict]) -> dict:
    def s(k):
        return sum(r.get(k) or 0 for r in rows)
    return {"total": s("total"), "bhyt": s("bhyt"), "paid": s("paid"), "private": s("private"), "pending": s("pending"),
            "self": s("self"), "with_cost": sum(1 for r in rows if r.get("paid") is not None or r.get("total") is not None)}


def superseded(members: list[dict], keys: dict[str, str], local_claims: list[dict], fw: dict | None) -> set[int]:
    """Hồ sơ trong sổ của app mà bên Home Wallet đã có hồ sơ cho cùng người, cùng lần khám (ngày trong khoảng điều trị —
    hoặc lệch ≤ NEAR_DAYS ngày khi biết rõ cùng nơi) → đã nộp / đã có kết quả: không nhắc nộp nữa."""
    fw = fw or {}
    owners = homewallet.match_members(fw.get("contracts") or [], members)
    by_key = {keys[m["id"]]: m for m in members}
    out = set()
    for c in local_claims:
        m, day = by_key.get(c["member_key"]), (c.get("visit_date") or "")[:10]
        if m and day and any(owners.get(x["contract_id"]) is m and x.get("date") and same_place(x.get("facility"), c.get("facility"))
                             and (_days_outside(day, x["date"], x.get("end") or x["date"]) or 0)
                             <= (NEAR_DAYS if x.get("facility") and c.get("facility") else 0)
                             for x in fw.get("claims") or []):
            out.add(c["id"])
    return out
