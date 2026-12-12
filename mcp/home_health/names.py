"""Đọc tên người từ FHIR HumanName — chịu được dữ liệu dị dạng (name là chuỗi, given là chuỗi…) và giữ đúng thứ tự
tên người Việt: {"family": "Trần", "given": ["Thị", "Hoa"]} → "Trần Thị Hoa" (họ TRƯỚC), còn tên phương Tây
{"family": "Blick895", "given": ["Britt177"]} → "Britt177 Blick895". Một bản ghi lạ không được làm vỡ cả trang."""
from __future__ import annotations

from typing import Any

from .compact import fold

VN_SURNAMES = {"nguyen", "tran", "le", "pham", "hoang", "huynh", "phan", "vu", "vo", "dang", "bui", "do", "ho", "ngo",
               "duong", "ly", "truong", "dinh", "trinh", "doan", "lam", "mai", "cao", "ta", "luong", "chau", "ha",
               "quach", "thai", "kieu", "luu", "ton", "trieu", "vuong", "la", "giang", "tang", "thach", "khuc"}


def _strs(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v] if v.strip() else []
    if isinstance(v, list):
        return [x for x in v if isinstance(x, str) and x.strip()]
    return []


def _vietnamese(family: str, given: list[str]) -> bool:
    has_marks = any(fold(x) != x.lower() for x in [family, *given] if x)
    return has_marks or fold(family) in VN_SURNAMES


def human_name(n: Any, with_titles: bool = False) -> str:
    """Một HumanName (dict) → chuỗi. Chuỗi → giữ nguyên. Kiểu khác → ''."""
    if isinstance(n, str):
        return n.strip()
    if not isinstance(n, dict):
        return ""
    if isinstance(n.get("text"), str) and n["text"].strip():
        return n["text"].strip()
    family = " ".join(_strs(n.get("family")))
    given = _strs(n.get("given"))
    core = [family, *given] if family and _vietnamese(family, given) else [*given, family]
    parts = (_strs(n.get("prefix")) if with_titles else []) + core + (_strs(n.get("suffix")) if with_titles else [])
    return " ".join(x for x in parts if x).strip()


def best_name(names: Any, with_titles: bool = False) -> str:
    """Patient.name / Practitioner.name (danh sách, hoặc dữ liệu lạ) → tên chính ('official' trước)."""
    if isinstance(names, (str, dict)):
        return human_name(names, with_titles)
    items = [n for n in names if isinstance(n, (dict, str))] if isinstance(names, list) else []
    official = next((n for n in items if isinstance(n, dict) and n.get("use") == "official"), None)
    for n in ([official] if official else []) + items:
        name = human_name(n, with_titles)
        if name:
            return name
    return ""
