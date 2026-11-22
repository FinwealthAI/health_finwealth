"""Định dạng hiển thị kiểu Việt Nam — MỘT nơi cho mọi trang, MCP và bản xem trước:

- ngày dd/mm/yyyy (FHIR cho phép ngày thiếu: '2026-11' → 11/2026, '2026' → 2026), có giờ khác 00:00 thì thêm HH:MM
- số: dấu PHẨY thập phân, dấu CHẤM ngăn nghìn cho số nguyên lớn (4.722.430 — không phải 4,72243e+06)
- tiền: 1.250.000 đ
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any

_DATE = re.compile(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?(?:T(\d{2}):(\d{2}))?")


def dmy(value: Any, empty: str = "—", with_time: bool = False) -> str:
    """'2026-11-12' → 12/11/2026; '2026-11' → 11/2026; with_time: '2026-11-12T08:30' → 12/11/2026 08:30."""
    if not isinstance(value, str) or not value:
        return empty
    m = _DATE.match(value)
    if not m:
        return value
    y, mo, d, hh, mm = m.groups()
    if not d:
        return f"{mo}/{y}" if mo else y
    out = f"{d}/{mo}/{y}"
    if with_time and hh and (hh, mm) != ("00", "00"):
        out += f" {hh}:{mm}"
    return out


def dmy_short(value: str) -> str:
    """'2026-11-12' → 12/11/26 (nhãn trục biểu đồ)."""
    y, m, d = value[:10].split("-")
    return f"{d}/{m}/{y[2:]}"


WEEKDAYS = ["Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật"]


def weekday_dmy(value: str | None) -> str:
    """'2026-11-26' → 'Thứ Năm 26/11/2026' (lịch hẹn: người ta nhớ theo thứ); ngày thiếu / sai → như dmy."""
    try:
        return f"{WEEKDAYS[date.fromisoformat(str(value)[:10]).weekday()]} {dmy(value)}"
    except ValueError:
        return dmy(value)


def mmyy(value: str | None, empty: str = "lần trước") -> str:
    """'2026-11-12' → 11/2026."""
    return f"{value[5:7]}/{value[:4]}" if value and len(value) >= 7 else empty


def num(value: Any) -> str:
    """Một con số để đọc: 5.6 → '5,6'; 4722430 → '4.722.430'; 250.0 → '250'; True → 'Có'. Không phải số → str()."""
    if isinstance(value, bool):
        return "Có" if value else "Không"
    if not isinstance(value, (int, float)):
        return "" if value is None else str(value)
    if float(value).is_integer() and abs(value) >= 10000:
        return f"{int(value):,}".replace(",", ".")
    return f"{float(f'{value:.6g}'):g}".replace(".", ",")


def vnd(amount: int | float | None) -> str:
    """Tiền đồng: 1250000 → '1.250.000 đ' (tiền Việt không có phần lẻ)."""
    return "—" if amount is None else f"{int(round(amount)):,}".replace(",", ".") + " đ"


def short_name(name: str | None) -> str:
    """Tên gọi (từ cuối của họ tên Việt): 'Nguyễn Văn Bình' → 'Bình'."""
    return (str(name or "").split() or [""])[-1]
