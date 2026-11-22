"""Nhắc uống thuốc theo đơn của lần khám (lần khám có chẩn đoán + đơn thuốc → gợi ý lập lịch).

Lịch nằm trong sổ SQLite (bảng med_reminder / med_dose), tách theo TÀI KHOẢN như sổ bảo hiểm. Kho hồ sơ giữ đơn
thuốc gốc; sổ này giữ giờ uống và các lần đã uống, nối với đơn thuốc bằng `source_ref` = "<source_id>/<resource_id>" của
MedicationRequest.

Báo trên điện thoại: xuất file lịch .ics (có chuông báo) để nhập vào ứng dụng Lịch. Web Push không dùng được vì
dịch vụ chạy http trong mạng Tailscale — trình duyệt chỉ cho thông báo đẩy trên https.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone

from .. import ledger
from ..compact import fold
from ..dates import check_day, days_between, is_day, now_iso, today_iso
from ..fmt import dmy, short_name

# Buổi uống — so trên chữ CÓ DẤU: bỏ dấu thì "tối" trùng "tới", "sáng" trùng "sang", "chiều" trùng "chiếu".
# Chữ gõ không dấu ("sang 1 vien, toi 1 vien") vẫn nhận, vì không phân biệt được thì đó là cách hiểu hợp lý nhất.
SLOT_WORDS = [("sáng", "07:00"), ("trưa", "12:00"), ("chiều", "17:00"), ("tối", "20:00")]
DEFAULT_TIMES = {1: ["08:00"], 2: ["07:00", "19:00"], 3: ["07:00", "12:00", "19:00"],
                 4: ["07:00", "11:00", "15:00", "20:00"], 5: ["06:00", "10:00", "14:00", "18:00", "22:00"],
                 6: ["06:00", "10:00", "14:00", "18:00", "22:00", "02:00"]}
PRN_WORDS = ("khi can", "khi dau", "khi sot", "khi co con", "neu dau", "neu sot", "luc dau", "luc sot", "prn")
PERIOD_LABEL = [("05:00", "11:00", "Sáng"), ("11:00", "14:00", "Trưa"), ("14:00", "18:30", "Chiều"), ("18:30", "29:00", "Tối")]
TIME_RE = re.compile(r"^([01]?\d|2[0-3])[:hg.]?([0-5]\d)?$")


# "tối đa 4 cử" là liều TỐI ĐA, không phải buổi tối
NOT_SLOT_RE = re.compile(r"\btối\s+đa\b|\btoi\s+da\b")


def _slot_text(text: str | None) -> str:
    """Chữ thường NFC, đã bỏ các cụm trông như tên buổi nhưng không phải ("tối đa")."""
    return NOT_SLOT_RE.sub(" ", unicodedata.normalize("NFC", (text or "").lower()))


def period_of(hhmm: str) -> str:
    h = hhmm if hhmm >= "05:00" else f"{int(hhmm[:2]) + 24:02d}{hhmm[2:]}"
    return next((label for a, b, label in PERIOD_LABEL if a <= h < b), "Tối")


def parse_times(text: str) -> list[str]:
    """'7:00, 19h, 21h30' → ['07:00', '19:00', '21:30'] (bỏ giá trị lạ, sắp xếp, không trùng)."""
    out = []
    for part in re.split(r"[,;\s]+", text or ""):
        m = TIME_RE.match(part.strip().lower())
        if m:
            out.append(f"{int(m.group(1)):02d}:{m.group(2) or '00'}")
    return sorted(set(out))


def _has_word(words: list[str], word: str, accented: bool) -> bool:
    """`word` (có dấu) có trong câu không. Câu viết có dấu → phải khớp đúng chữ có dấu ("Sang tuần…" không phải
    "sáng"); cả câu gõ không dấu → so theo dạng bỏ dấu."""
    plain = fold(word)
    return any(w == word or (not accented and w == plain) for w in words)


# Số lần mỗi ngày: "ngày 2 lần", "2 lần/ngày", "2 lần 1 ngày", "x 2 lần"
PER_DAY_RES = [re.compile(r"(?:ngay|moi ngay)\s*(\d+)\s*lan"),
               re.compile(r"(\d+)\s*lan\s*(?:/|mot|moi|trong)?\s*(?:1\s*)?ngay"),
               re.compile(r"\bx\s*(\d+)\s*lan")]


def _dose_amount(text: str) -> float | None:
    """Liều mỗi lần: '1 viên' → 1, '1/2 viên' → 0.5, '1,5 gói' → 1.5, 'nửa viên' → 0.5. Không rõ / ≤ 0 → None."""
    m = re.search(r"(\d+(?:[.,]\d+)?)(?:\s*/\s*(\d+))?\s*(?:vien|goi|ong|nang)", text)
    if m:
        amount = float(m.group(1).replace(",", "."))
        if m.group(2):
            den = int(m.group(2))
            amount = amount / den if den else 0
        return amount if amount > 0 else None
    if re.search(r"\bnua\s*(?:vien|goi|ong|nang)", text):
        return 0.5
    return None


def parse_schedule(text: str | None, raw: dict | None = None) -> dict:
    """Đọc liều trên đơn → {times, days, prn, note, unsure}. Chữ tiếng Việt trước, cấu trúc FHIR (timing) sau."""
    t = fold(text)
    words = re.findall(r"\w+", _slot_text(text))
    raw = raw or {}
    dosages = raw.get("dosageInstruction") or []
    prn = any(w in t for w in PRN_WORDS) or any(d.get("asNeededBoolean") for d in dosages)
    accented = not (text or "").isascii()
    times = [hhmm for word, hhmm in SLOT_WORDS if _has_word(words, word, accented)]
    if re.search(r"(truoc khi|luc|di|khi) ngu", t) and "20:00" not in times:
        times.append("21:30")
    per_day = None
    m = next((m for m in (r.search(t) for r in PER_DAY_RES) if m), None)
    if m:
        per_day = int(m.group(1))
    m = re.search(r"(?:moi|cach(?:\s*nhau)?)\s*(\d+)\s*(?:gio|tieng|h)\b", t)
    if m and 0 < int(m.group(1)) <= 24 and not times:
        step = int(m.group(1))  # "mỗi 8 giờ" → cách đều đúng 8 tiếng: 07:00, 15:00, 23:00
        first = 6 if step <= 6 else 7
        times = sorted({f"{(first + k * step) % 24:02d}:00" for k in range(24 // step)})
        per_day = len(times)
    if per_day is None:
        for d in dosages:
            rep = (d.get("timing") or {}).get("repeat") or {}
            freq, period, unit = rep.get("frequency"), rep.get("period") or 1, rep.get("periodUnit")
            if freq and unit in ("d", "h"):
                per_day = int(freq / period) if unit == "d" else max(1, int(24 * freq / period))
                break
    if not times and per_day:
        times = DEFAULT_TIMES.get(min(per_day, 6), ["08:00"])
    unsure = not times and not prn
    if not times:
        times = ["08:00"]
    days = None
    # bỏ cụm "số lần mỗi ngày" trước khi tìm số ngày: "2 lần 1 ngày" KHÔNG phải uống trong 1 ngày
    span = t
    for r in PER_DAY_RES:
        span = r.sub(" ", span)
    m = re.search(r"(?<![/\d])(\d+)\s*ngay(?!\s*\d+\s*lan)", span)
    if m and int(m.group(1)) > 0:
        days = int(m.group(1))
    if days is None:
        dur = (raw.get("dispenseRequest") or {}).get("expectedSupplyDuration") or {}
        if dur.get("value") and (dur.get("unit") or dur.get("code") or "d").lower().startswith("d"):
            days = int(dur["value"])
    if days is None:
        m = re.search(r"so luong:?\s*(\d+)", t)
        rest = re.sub(r"so luong:?\s*\d+\s*\w*", " ", t)  # số lượng cả đơn KHÔNG phải liều mỗi lần
        if m and int(m.group(1)) > 0 and times:
            dose = _dose_amount(rest) or 1.0
            days = max(1, int(int(m.group(1)) / (dose * len(times))))
    note = None
    if "sau an" in t or "sau bua" in t:
        note = "Sau ăn"
    elif "truoc an" in t or "truoc bua" in t or "luc doi" in t:
        note = "Trước ăn"
    elif "trong bua" in t or "trong khi an" in t:
        note = "Trong bữa ăn"
    return {"times": sorted(set(times)), "days": days, "prn": prn, "note": note, "unsure": unsure}


def propose(visit: dict, today: date | None = None) -> list[dict]:
    """Đề xuất lịch cho từng thuốc của một lần khám (visit lấy từ history.build_history, có meds[].raw)."""
    today = today or date.today()
    start = visit.get("date") or today.isoformat()
    out = []
    for med in visit.get("meds") or []:
        s = parse_schedule(med.get("dosage"), med.get("raw"))
        end = (date.fromisoformat(start[:10]) + timedelta(days=s["days"] - 1)).isoformat() if s["days"] else None
        finished = bool(end and end < today.isoformat())
        out.append({"name": med["text"], "dosage": med.get("dosage"), "times": s["times"], "start": start[:10],
                    "end": end, "days": s["days"], "prn": s["prn"], "note": s["note"], "unsure": s["unsure"],
                    "finished": finished, "source_ref": f"{med['sid']}/{med['rid']}",
                    "checked": not s["prn"] and not finished})
    return out


# ------------------------------------------------------------------ sổ SQLite (bảng med_reminder / med_dose trong ledger.SCHEMA)


def create(conn: sqlite3.Connection, *, owner: str, member: dict, med_name: str, times: list[str], start: str,
           end: str | None, dosage: str | None = None, visit_date: str | None = None, facility: str | None = None,
           conditions: str | None = None, source_ref: str | None = None, note: str | None = None) -> int:
    if not med_name.strip():
        raise ValueError("Thiếu tên thuốc.")
    if not times:
        raise ValueError(f"Chưa có giờ uống cho {med_name}.")
    # ngày sai lọt vào sổ thì mọi trang đọc lịch (/nhac-thuoc, trang thành viên, file .ics) đều vỡ → chặn ngay từ đầu
    check_day(start, f"Ngày bắt đầu của {med_name}", required=True)
    check_day(end, f"Ngày kết thúc của {med_name}")
    if end and end < start:
        raise ValueError(f"Ngày kết thúc của {med_name} trước ngày bắt đầu.")
    key = ledger.member_key(member["name"], member.get("birth_date"), owner)
    # RETURNING: khi trùng đơn (cập nhật), lastrowid KHÔNG phải id của dòng vừa cập nhật
    row = conn.execute(
        "INSERT INTO med_reminder (owner, member_key, member_name, member_id, med_name, dosage, times, start_date, "
        "end_date, visit_date, facility, conditions, source_ref, note, active, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?) "
        "ON CONFLICT (owner, source_ref) DO UPDATE SET times=excluded.times, start_date=excluded.start_date, "
        "end_date=excluded.end_date, note=excluded.note, active=1 RETURNING id",
        (owner, key, member["name"], member.get("id"), med_name.strip(), dosage, json.dumps(sorted(set(times))),
         start, end, visit_date, facility, conditions, source_ref, note, now_iso())).fetchone()
    return row[0]


def _row(r: sqlite3.Row, today: str) -> dict:
    d = dict(r)
    d["times"] = json.loads(d["times"])
    d["running"] = bool(d["active"]) and d["start_date"] <= today and (not d["end_date"] or d["end_date"] >= today)
    d["upcoming"] = bool(d["active"]) and d["start_date"] > today
    d["days_left"] = days_between(today, d["end_date"])
    return d


def list_for(conn: sqlite3.Connection, owner: str, member_id: str | None = None, today: str | None = None,
             member_ids: set[str] | None = None) -> list[dict]:
    """Lịch nhắc của tài khoản `owner`. member_ids (tài khoản CHỈ XEM): chỉ lịch của đúng những người được xem — lịch
    không gắn người (member_id trống) cũng bị loại."""
    today = today or today_iso()
    q = "SELECT * FROM med_reminder WHERE owner=?" + (" AND member_id=?" if member_id else "") + \
        " ORDER BY active DESC, COALESCE(end_date, '9999') DESC, member_name, med_name"
    rows = [_row(r, today) for r in conn.execute(q, (owner, member_id) if member_id else (owner,))]
    return rows if member_ids is None else [r for r in rows if r["member_id"] and r["member_id"] in member_ids]


def get(conn: sqlite3.Connection, rid: int, owner: str) -> dict:
    r = conn.execute("SELECT * FROM med_reminder WHERE id=? AND owner=?", (rid, owner)).fetchone()
    if not r:
        raise ValueError("Không tìm thấy lịch nhắc này.")
    return _row(r, today_iso())


def update(conn: sqlite3.Connection, rid: int, owner: str, *, times: list[str] | None = None,
           end: str | None = "", active: bool | None = None, note: str | None = None) -> None:
    cur = get(conn, rid, owner)
    sets, args = [], []
    if times is not None:
        if not times:
            raise ValueError("Cần ít nhất một giờ uống.")
        sets.append("times=?")
        args.append(json.dumps(sorted(set(times))))
    if end != "":
        check_day(end, "Ngày kết thúc")
        if end and end < cur["start_date"]:
            raise ValueError("Ngày kết thúc trước ngày bắt đầu.")
        sets.append("end_date=?")
        args.append(end)
    if active is not None:
        sets.append("active=?")
        args.append(1 if active else 0)
    if note is not None:
        sets.append("note=?")
        args.append(note or None)
    if sets:
        conn.execute(f"UPDATE med_reminder SET {', '.join(sets)} WHERE id=? AND owner=?", (*args, rid, owner))


def delete(conn: sqlite3.Connection, rid: int, owner: str) -> None:
    conn.execute("DELETE FROM med_reminder WHERE id=? AND owner=?", (rid, owner))


def set_taken(conn: sqlite3.Connection, rid: int, owner: str, day: str, slot: str, taken: bool,
              member_ids: set[str] | None = None) -> None:
    """Đánh dấu / bỏ đánh dấu một liều. member_ids (tài khoản chỉ xem): chỉ lịch của người được xem — lịch khác báo
    "không tìm thấy" như lịch không tồn tại."""
    r = get(conn, rid, owner)  # chặn đánh dấu lịch của tài khoản khác
    if member_ids is not None and not (r["member_id"] and r["member_id"] in member_ids):
        raise ValueError("Không tìm thấy lịch nhắc này.")
    if not is_day(day) or slot not in r["times"]:
        raise ValueError("Liều không hợp lệ.")
    if day > today_iso() or day < r["start_date"] or (r["end_date"] and day > r["end_date"]):
        raise ValueError("Ngày này nằm ngoài lịch uống thuốc (hoặc chưa tới).")
    if taken:
        conn.execute("INSERT OR IGNORE INTO med_dose VALUES (?,?,?,?)", (rid, day, slot, now_iso()))
    else:
        conn.execute("DELETE FROM med_dose WHERE reminder_id=? AND day=? AND slot=?", (rid, day, slot))


def doses_for_day(conn: sqlite3.Connection, owner: str, day: str | None = None, now_hhmm: str | None = None,
                  today: str | None = None, member_ids: set[str] | None = None) -> dict:
    """Các liều của một ngày, gom theo giờ: {slots:[{time, period, items:[…]}], total, taken, late, next, pct}.
    'Trễ' / 'tiếp theo' so với giờ hiện tại chỉ khi xem HÔM NAY; ngày đã qua: liều chưa uống đều trễ, không còn liều
    tiếp theo; ngày tới: chưa liều nào trễ, liều tiếp theo là liều đầu tiên chưa uống."""
    today = today or today_iso()
    day = day or today
    if day < today:
        now_hhmm = "24:00"
    elif day > today:
        now_hhmm = "00:00"
    else:
        now_hhmm = now_hhmm or datetime.now().strftime("%H:%M")
    rows = [r for r in list_for(conn, owner, today=day, member_ids=member_ids) if r["running"]]
    taken = {(r["reminder_id"], r["slot"]) for r in conn.execute(
        "SELECT reminder_id, slot FROM med_dose WHERE day=? AND reminder_id IN (SELECT id FROM med_reminder WHERE owner=?)",
        (day, owner))}
    slots: dict[str, list] = {}
    for r in rows:
        for t in r["times"]:
            slots.setdefault(t, []).append({**r, "slot": t, "taken": (r["id"], t) in taken,
                                            "late": t < now_hhmm and (r["id"], t) not in taken})
    out = [{"time": t, "period": period_of(t), "items": sorted(items, key=lambda x: (x["member_name"], x["med_name"]))}
           for t, items in sorted(slots.items())]
    total = sum(len(s["items"]) for s in out)
    done = sum(1 for s in out for x in s["items"] if x["taken"])
    late = sum(1 for s in out for x in s["items"] if x["late"])
    nxt = next((s for s in out if s["time"] >= now_hhmm and any(not x["taken"] for x in s["items"])), None)
    return {"day": day, "slots": out, "total": total, "taken": done, "late": late, "next": nxt,
            "pct": round(done / total * 100) if total else 0}


def covered_refs(conn: sqlite3.Connection, owner: str) -> set[str]:
    return {r[0] for r in conn.execute("SELECT source_ref FROM med_reminder WHERE owner=? AND source_ref IS NOT NULL", (owner,))}


def suggestions(history: dict, covered: set[str], today: date | None = None, within_days: int = 120) -> list[dict]:
    """Lần khám CÓ chẩn đoán VÀ đơn thuốc, gần đây, còn thuốc chưa lập lịch MÀ CHƯA HẾT ĐỢT (đơn đã uống xong thì
    không nhắc lập lịch nữa)."""
    today = today or date.today()
    cutoff = (today - timedelta(days=within_days)).isoformat()
    out = []
    for v in history.get("unassigned", []) + [v for p in history.get("problems", []) for v in p["visits"]]:
        if not v.get("diagnoses") or not v.get("meds") or (v.get("date") or "") < cutoff:
            continue
        start = (v.get("date") or today.isoformat())[:10]
        todo = [m for m in v["meds"] if f"{m['sid']}/{m['rid']}" not in covered
                and describe_med(m, start, today)["status"] != "het"]
        if todo and not any(s["key"] == v["key"] for s in out):
            out.append({**v, "todo": todo})
    out.sort(key=lambda v: v["date"] or "", reverse=True)
    return out


# ------------------------------------------------------------------ đơn thuốc theo lần khám (trang Uống thuốc)
SLOT_LABEL = {"sáng": "Sáng", "trưa": "Trưa", "chiều": "Chiều", "tối": "Tối"}
UNIT_RE = r"(viên nang|viên sủi|viên|gói|ống|hút|nhát|xịt|giọt|ml|thìa|muỗng|chai|tuýp|lọ|miếng)"
SLOT_DOSE_RE = re.compile(r"\b(sáng|trưa|chiều|tối)\b[^,;\d]{0,12}?(\d+(?:[.,]\d+)?)\s*" + UNIT_RE)
EACH_DOSE_RE = re.compile(r"mỗi lần\s*:?\s*(\d+(?:[.,]\d+)?)\s*" + UNIT_RE)


def _amount(num: str, unit: str) -> str:
    n = num.replace(",", ".")
    n = n.lstrip("0") or "0"
    n = ("0" + n) if n.startswith(".") else n
    return f"{n.rstrip('0').rstrip('.') if '.' in n else n} {unit}".replace(".", ",")


def slot_doses(text: str | None) -> list[str]:
    """Buổi uống ĐÚNG như chữ ghi trên đơn, kèm liều nếu có: "Sáng: 02 viên, Tối: 02 viên" → ["Sáng 2 viên", "Tối 2 viên"];
    "mỗi lần 1 gói (sáng, chiều)" → ["Sáng 1 gói", "Chiều 1 gói"]. Đơn không ghi buổi → [] (không đoán giờ ở đây)."""
    t = _slot_text(text)
    words = re.findall(r"\w+", t)
    accented = not t.isascii()
    slots = [w for w, _ in SLOT_WORDS if _has_word(words, w, accented)]
    flat = re.sub(r"\([^)]*\)", " ", t)          # "chiều (sau 17h) 1 viên": số trong ngoặc không phải liều
    amounts = {m.group(1): _amount(m.group(2), m.group(3)) for m in SLOT_DOSE_RE.finditer(flat)}
    each = EACH_DOSE_RE.search(t)
    out = [f"{SLOT_LABEL[w]} {amounts.get(w) or (_amount(each.group(1), each.group(2)) if each else '')}".strip() for w in slots]
    if re.search(r"(truoc khi|luc|di|khi) ngu", fold(text)) and "tối" not in slots:
        out.append("Trước khi ngủ")
    return out


def describe_med(med: dict, start: str, today: date | None = None) -> dict:
    """Một thuốc trên đơn → dòng gọn cho thẻ đơn thuốc: buổi uống + liều, số lần/ngày khi đơn không ghi buổi, số ngày,
    trước / sau ăn, và tình trạng so với hôm nay: "sap" (chưa tới ngày), "dang" (còn trong đợt), "het", "chua_ro"
    (đơn không ghi số ngày)."""
    today_s = (today or date.today()).isoformat()
    s = parse_schedule(med.get("dosage"), med.get("raw"))
    slots = slot_doses(med.get("dosage"))
    end = (date.fromisoformat(start[:10]) + timedelta(days=s["days"] - 1)).isoformat() if s["days"] else None
    status = "chua_ro" if not end else "sap" if start > today_s else "dang" if end >= today_s else "het"
    return {"name": med.get("text") or "Thuốc", "sid": med.get("sid"), "rid": med.get("rid"), "dosage": med.get("dosage"),
            "slots": slots, "per_day": None if slots or s["unsure"] or s["prn"] else len(s["times"]),
            "prn": s["prn"], "days": s["days"], "note": s["note"], "start": start[:10], "end": end, "status": status,
            "left": days_between(today_s, end) + 1 if status == "dang" else None}


def prescriptions(history: dict, covered: set[str], today: date | None = None) -> list[dict]:
    """Mỗi lần khám CÓ đơn thuốc → một thẻ: ngày, nơi khám, chẩn đoán, từng thuốc (describe_med) và tình trạng cả đơn.
    Mới nhất trước. `covered`: các thuốc đã có lịch nhắc (source_ref)."""
    out, seen = [], set()
    for v in history.get("unassigned", []) + [v for p in history.get("problems", []) for v in p["visits"]]:
        if not v.get("meds") or v["key"] in seen:
            continue
        seen.add(v["key"])
        start = (v.get("date") or (today or date.today()).isoformat())[:10]
        meds = [{**describe_med(m, start, today), "covered": f"{m['sid']}/{m['rid']}" in covered} for m in v["meds"]]
        ends = [m["end"] for m in meds]
        out.append({"key": v["key"], "date": v.get("date"), "facility": v.get("facility"),
                    "diagnoses": v.get("diagnoses") or [], "meds": meds,
                    "in_course": any(m["status"] in ("dang", "sap") for m in meds),
                    "end": max(ends) if ends and all(ends) else None,
                    "all_covered": all(m["covered"] for m in meds)})
    out.sort(key=lambda c: c["date"] or "", reverse=True)
    return out


# ------------------------------------------------------------------ file lịch .ics
def _ics_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Gập dòng ≤ 75 byte (RFC 5545), không cắt giữa ký tự UTF-8."""
    out, cur = [], ""
    for ch in line:
        if len((cur + ch).encode()) > 75:
            out.append(cur)
            cur = " " + ch
        else:
            cur += ch
    out.append(cur)
    return "\r\n".join(out)


def _calendar(name: str, events: list[list[str]]) -> str:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Health Finwealth//Nhac uong thuoc//VI", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{name}", "X-WR-TIMEZONE:Asia/Ho_Chi_Minh",
             "BEGIN:VTIMEZONE", "TZID:Asia/Ho_Chi_Minh", "BEGIN:STANDARD", "DTSTART:19700101T000000",
             "TZOFFSETFROM:+0700", "TZOFFSETTO:+0700", "TZNAME:+07", "END:STANDARD", "END:VTIMEZONE"]
    for e in events:
        lines += e
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def ics(rows: list[dict], today: date | None = None) -> str:
    today = today or date.today()
    stamp = _stamp()
    events = []
    for r in rows:
        if not r["active"] or (r["end_date"] and r["end_date"] < today.isoformat()):
            continue
        first = max(date.fromisoformat(r["start_date"]), today)
        count = (date.fromisoformat(r["end_date"]) - first).days + 1 if r["end_date"] else None
        who = short_name(r["member_name"])
        for t in r["times"]:
            hh, mm = t.split(":")
            start = f"{first:%Y%m%d}T{hh}{mm}00"
            end_dt = datetime(first.year, first.month, first.day, int(hh), int(mm)) + timedelta(minutes=10)
            desc = " · ".join(x for x in (r.get("dosage"), r.get("note"), r.get("conditions") and f"Điều trị: {r['conditions']}") if x)
            events.append(["BEGIN:VEVENT", f"UID:hf-thuoc-{r['id']}-{hh}{mm}@health-finwealth", f"DTSTAMP:{stamp}",
                           f"DTSTART;TZID=Asia/Ho_Chi_Minh:{start}",
                           f"DTEND;TZID=Asia/Ho_Chi_Minh:{end_dt:%Y%m%dT%H%M%S}",
                           "RRULE:FREQ=DAILY" + (f";COUNT={count}" if count else ""),
                           f"SUMMARY:{_ics_escape(f'Uống thuốc ({who}): {r['med_name']}')}",
                           f"DESCRIPTION:{_ics_escape(desc)}", "BEGIN:VALARM", "ACTION:DISPLAY",
                           f"DESCRIPTION:{_ics_escape(f'{who}: uống {r['med_name']}')}", "TRIGGER:PT0M", "END:VALARM",
                           "END:VEVENT"])
    return _calendar("Nhắc uống thuốc", events)


def followups_ics(items: list[dict]) -> str:
    """Lịch tái khám sắp tới → file lịch: mỗi hẹn một sự kiện 1 giờ (giờ trên phiếu, mặc định 08:00), báo trước 1 ngày
    và trước 1 giờ. items: health_view.followups()["upcoming"] kèm member_name."""
    stamp = _stamp()
    events = []
    for a in items:
        who = short_name(a["member_name"])
        hh, mm = (a.get("time") or "08:00").split(":")
        start = datetime.fromisoformat(f"{a['date']}T{hh}:{mm}")
        uid = re.sub(r"[^A-Za-z0-9-]", "", f"{a.get('sid')}-{a.get('rid')}")[:60]
        desc = " · ".join(x for x in (a.get("for") and "Khám lại: " + ", ".join(a["for"]),
                                      a.get("from") and f"Hẹn từ lần khám {dmy(a['from'])}") if x)
        alarm = _ics_escape(f"{who}: tái khám {start:%d/%m} lúc {hh}:{mm}")
        events.append(["BEGIN:VEVENT", f"UID:hf-taikham-{uid}@health-finwealth", f"DTSTAMP:{stamp}",
                       f"DTSTART;TZID=Asia/Ho_Chi_Minh:{start:%Y%m%dT%H%M%S}",
                       f"DTEND;TZID=Asia/Ho_Chi_Minh:{start + timedelta(hours=1):%Y%m%dT%H%M%S}",
                       f"SUMMARY:{_ics_escape(f'Tái khám ({who})' + (': ' + a['facility'] if a.get('facility') else ''))}"]
                      + ([f"LOCATION:{_ics_escape(a['facility'])}"] if a.get("facility") else [])
                      + [f"DESCRIPTION:{_ics_escape(desc)}",
                         "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{alarm}", "TRIGGER:-P1D", "END:VALARM",
                         "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{alarm}", "TRIGGER:-PT1H", "END:VALARM",
                         "END:VEVENT"])
    return _calendar("Lịch tái khám", events)
