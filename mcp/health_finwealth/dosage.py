"""Đọc cách dùng thuốc trên đơn: buổi uống, số lần mỗi ngày, số ngày của đợt, uống khi cần.

Dùng chung cho trang Thuốc / nhắc uống thuốc (web/reminders.py) và quy ước "thuốc còn dùng" của MCP và các trang
(compact.medication) — một cách đọc số ngày duy nhất, để mọi nơi cùng biết đợt thuốc hết hôm nào.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta

from .text import fold

# Đơn ngoại trú kê tối đa 90 ngày (bệnh mạn trong danh mục của Thông tư 26/2025/TT-BYT; thường gặp nhất là 30 ngày):
# đơn không cho biết số ngày mà đã kê quá chừng này thì chắc chắn không còn trong đợt.
MAX_COURSE_DAYS = 90


def course_end(start: str | None, days: int | None) -> str | None:
    """Ngày uống cuối của đợt `days` ngày bắt đầu từ ngày kê `start` (ngày kê là ngày 1). Thiếu một trong hai → None."""
    if not start or not days:
        return None
    return (date.fromisoformat(start[:10]) + timedelta(days=days - 1)).isoformat()


# Buổi uống — so trên chữ CÓ DẤU: bỏ dấu thì "tối" trùng "tới", "sáng" trùng "sang", "chiều" trùng "chiếu".
# Chữ gõ không dấu ("sang 1 vien, toi 1 vien") vẫn nhận, vì không phân biệt được thì đó là cách hiểu hợp lý nhất.
SLOT_WORDS = [("sáng", "07:00"), ("trưa", "12:00"), ("chiều", "17:00"), ("tối", "20:00")]
DEFAULT_TIMES = {1: ["08:00"], 2: ["07:00", "19:00"], 3: ["07:00", "12:00", "19:00"],
                 4: ["07:00", "11:00", "15:00", "20:00"], 5: ["06:00", "10:00", "14:00", "18:00", "22:00"],
                 6: ["06:00", "10:00", "14:00", "18:00", "22:00", "02:00"]}
PRN_WORDS = ("khi can", "khi dau", "khi sot", "khi co con", "neu dau", "neu sot", "luc dau", "luc sot", "prn")


# "tối đa 4 cử" là liều TỐI ĐA, không phải buổi tối
NOT_SLOT_RE = re.compile(r"\btối\s+đa\b|\btoi\s+da\b")


def slot_text(text: str | None) -> str:
    """Chữ thường NFC, đã bỏ các cụm trông như tên buổi nhưng không phải ("tối đa")."""
    return NOT_SLOT_RE.sub(" ", unicodedata.normalize("NFC", (text or "").lower()))


def has_word(words: list[str], word: str, accented: bool) -> bool:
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
    words = re.findall(r"\w+", slot_text(text))
    raw = raw or {}
    dosages = raw.get("dosageInstruction") or []
    prn = any(w in t for w in PRN_WORDS) or any(d.get("asNeededBoolean") for d in dosages)
    accented = not (text or "").isascii()
    times = [hhmm for word, hhmm in SLOT_WORDS if has_word(words, word, accented)]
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
