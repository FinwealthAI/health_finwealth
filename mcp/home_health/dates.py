"""Ngày giờ dùng chung: dấu thời gian ghi sổ, kiểm tra / đọc ngày ISO, đếm ngày.

Quy ước toàn hệ thống: ngày lưu dạng ISO `YYYY-MM-DD` (có thể kèm giờ — chỉ 10 ký tự đầu là NGÀY); dấu thời gian ghi
sổ là UTC `YYYY-MM-DDTHH:MM:SS+00:00`. Hiển thị kiểu Việt Nam (dd/mm/yyyy) nằm ở fmt.py.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone

DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def now_iso() -> str:
    """Dấu thời gian ghi sổ (UTC, đến giây)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today_iso() -> str:
    return date.today().isoformat()


def is_day(value) -> bool:
    """Đúng dạng YYYY-MM-DD (đủ 10 ký tự, không kèm giờ) và là ngày có thật."""
    if not isinstance(value, str) or not DAY_RE.fullmatch(value):
        return False
    return parse_day(value) is not None


def parse_day(value) -> date | None:
    """Ngày của một giá trị ISO (10 ký tự đầu; '2026-11-12T08:00' → 12/11/2026). Sai dạng / không phải chuỗi → None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def days_between(start, end) -> int | None:
    """Số ngày từ `start` tới `end` (date hoặc chuỗi ISO); thiếu / sai dạng → None."""
    a = start if isinstance(start, date) else parse_day(start)
    b = end if isinstance(end, date) else parse_day(end)
    return (b - a).days if a and b else None


def check_day(value: str | None, label: str, required: bool = False) -> None:
    """Chặn ngày sai dạng trước khi ghi sổ: một ngày lạ lọt vào là mọi phép so chuỗi ngày phía sau ra kết quả sai."""
    if required and not value:
        raise ValueError(f"Thiếu {label[:1].lower() + label[1:]}.")
    if value and not is_day(value):
        raise ValueError(f"{label} không hợp lệ: '{value}' (cần dạng năm-tháng-ngày, vd 2026-11-18).")
