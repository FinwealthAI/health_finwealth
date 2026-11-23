"""Chuẩn hoá chữ tiếng Việt để so khớp — module lá, không nhập gì của dự án (compact, dosage… đều dùng)."""
from __future__ import annotations

import unicodedata
from functools import lru_cache


@lru_cache(maxsize=65536)   # hàm thuần, gọi hàng chục nghìn lần mỗi trang với cùng vài trăm tên xét nghiệm
def fold(text: str | None) -> str:
    """Chuẩn hoá để so khớp: bỏ dấu tiếng Việt, chữ thường, gộp khoảng trắng."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text.replace("đ", "d").replace("Đ", "D"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(text.lower().split())
