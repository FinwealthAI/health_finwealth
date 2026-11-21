"""Chuẩn hoá + kiểm tra bản đọc trước khi cho người soát.

Không sửa số liệu của phiếu; chỉ diễn giải (5,6 → 5.6), tra mã và sinh CẢNH BÁO để người soát nhìn.
Cảnh báo `nghiem_trong` (vd tên/năm sinh trên phiếu khác thành viên được chọn) chặn commit trừ khi
người dùng xác nhận rõ (`force=True`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from datetime import date
from typing import Any

from ..compact import fold
from . import loinc_vn
from .schema import ExtractedDocument

NUM = re.compile(r"^\s*(<=|>=|≤|≥|<|>)?\s*(-?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?)\s*$")   # "9.2E+5" (tải lượng virus)
RANGE = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*(?:-|–|—|~|đến|den)\s*(-?\d+(?:[.,]\d+)?)\s*$")
BOUND = re.compile(r"^\s*(<=|>=|≤|≥|<|>)\s*(-?\d+(?:[.,]\d+)?)\s*$")
COMPARATOR = {"≤": "<=", "≥": ">=", "<": "<", ">": ">", "<=": "<=", ">=": ">="}


def lenient_name_check(member: dict, on_doc_birth: str | None) -> bool:
    """Có được bỏ qua lỗi chính tả/dấu của AI khi so tên không: có, trừ khi năm sinh đã biết ở cả phiếu lẫn thành viên
    mà lại khác nhau (hai người tên gần giống nhau, vd «Văn An» sinh 1980 và «Văn Anh» sinh 1975)."""
    mb = str(member.get("birth_date") or "")[:4]
    return not (on_doc_birth and mb and on_doc_birth[:4] != mb)


def _edit1(x: str, y: str) -> bool:
    """Hai từ khác nhau đúng một ký tự (thêm/bớt/đổi) — kiểu AI sót một dấu."""
    if abs(len(x) - len(y)) > 1:
        return False
    if len(x) > len(y):
        x, y = y, x
    i = 0
    while i < len(x) and x[i] == y[i]:
        i += 1
    return x[i:] == y[i + 1:] or x[i + 1:] == y[i + 1:]


def _token_close(x: str, y: str) -> bool:
    """Cùng một từ, hoặc gõ cụt (là phần đầu của từ kia), hoặc lệch một ký tự (từ dài từ 3 ký tự)."""
    return x == y or x.startswith(y) or y.startswith(x) or (min(len(x), len(y)) >= 2 and _edit1(x, y))


def names_match(doc_name: str, member_name: str, lenient: bool = False) -> bool:
    """Tên trên phiếu có là của thành viên đã chọn không (bỏ dấu, không phân biệt hoa thường, cho phép thiếu tên đệm).
    `lenient`: nới thêm cho AI đọc sót/sai một vài ký tự (vd «PHAN TN VINH» thay vì «PHAN TẤN VINH»)."""
    a, b = fold(doc_name), fold(member_name)
    if a == b or set(a.split()) <= set(b.split()) or set(b.split()) <= set(a.split()):
        return True
    if not lenient:
        return False
    ta, tb = a.split(), b.split()
    if len(ta) == len(tb) and all(_token_close(x, y) for x, y in zip(ta, tb)):
        return True
    return SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio() >= 0.85


def to_number(text: str) -> float | None:
    t = text.strip().replace(" ", "")
    if "," in t and "." in t:
        return None  # 1.234,5 hay 1,234.5 — mơ hồ, để người soát
    try:
        return float(t.replace(",", "."))
    except ValueError:
        return None


@dataclass
class Warning_:
    level: str  # "nghiem_trong" | "kiem_tra" | "thong_tin"
    message: str


@dataclass
class NormalizedLab:
    name: str
    raw_value: str
    unit: str | None
    number: float | None = None
    comparator: str | None = None
    text_value: str | None = None
    ref_low: float | None = None
    ref_high: float | None = None
    ref_text: str | None = None
    interpretation: str | None = None  # H | L | A | N
    loinc: str | None = None
    loinc_source: str | None = None  # "bang" | "ai"
    canonical_name: str | None = None
    group: str | None = None
    note: str | None = None


@dataclass
class Normalized:
    labs: list[NormalizedLab] = field(default_factory=list)
    warnings: list[Warning_] = field(default_factory=list)

    def warn(self, level: str, message: str) -> None:
        self.warnings.append(Warning_(level, message))

    @property
    def blocking(self) -> list[Warning_]:
        return [w for w in self.warnings if w.level == "nghiem_trong"]


def _iso(d: str | None) -> date | None:
    if not d:
        return None
    try:
        return date.fromisoformat(d[:10])
    except ValueError:
        return None


def parse_reference(text: str | None) -> tuple[float | None, float | None]:
    if not text:
        return None, None
    m = RANGE.match(text)
    if m:
        return to_number(m.group(1)), to_number(m.group(2))
    m = BOUND.match(text)
    if m:
        op, n = COMPARATOR[m.group(1)], to_number(m.group(2))
        return (None, n) if op.startswith("<") else (n, None)
    return None, None


FLAG_TO_INTERP = {"cao": "H", "thap": "L", "bat_thuong": "A", "binh_thuong": "N"}


def normalize(doc: ExtractedDocument, member: dict[str, Any], today: date | None = None) -> Normalized:
    today = today or date.today()
    out = Normalized()

    # --- có gì để nhập không
    if not any([doc.lab_results, doc.diagnoses, doc.medications, doc.vital_signs, doc.imaging_or_procedures,
                doc.immunizations, doc.conclusion, doc.billing]):
        out.warn("nghiem_trong", "Không đọc được nội dung nào (không có xét nghiệm, chẩn đoán, thuốc, viện phí…).")
    if doc.billing:
        from ..ledger import parse_money
        b = doc.billing
        total, ins, paid = (parse_money(x) for x in (b.total_amount, b.insurance_paid, b.patient_paid))
        if total is None and paid is None:
            out.warn("kiem_tra", "Hoá đơn không đọc được số tiền tổng hoặc số tiền người bệnh trả.")
        if total is not None and paid is not None and total != paid + (ins or 0):
            out.warn("kiem_tra", f"Tổng {total:,} ≠ BHYT trả {ins or 0:,} + người bệnh trả {paid:,} — kiểm tra lại số tiền."
                     .replace(",", "."))
        if doc.document_kind == "hoa_don" and b.invoice_date and doc.document_date and b.invoice_date != doc.document_date:
            out.warn("thong_tin", f"Ngày hoá đơn {b.invoice_date} khác ngày phiếu {doc.document_date}; "
                                  "hồ sơ bồi thường dùng ngày hoá đơn.")

    # --- người bệnh trên phiếu có đúng thành viên được chọn
    on_doc = doc.patient
    if on_doc.name and member.get("name"):
        if not names_match(on_doc.name, member["name"], lenient_name_check(member, on_doc.birth_date)):
            out.warn("nghiem_trong", f"Tên trên phiếu «{on_doc.name}» KHÁC thành viên đã chọn «{member['name']}».")
    elif not on_doc.name:
        out.warn("kiem_tra", "Phiếu không ghi (hoặc không đọc được) tên người bệnh — kiểm tra đúng người.")
    if on_doc.birth_date and member.get("birth_date"):
        if on_doc.birth_date[:4] != str(member["birth_date"])[:4]:
            out.warn("nghiem_trong",
                     f"Năm sinh trên phiếu {on_doc.birth_date[:4]} KHÁC thành viên đã chọn {str(member['birth_date'])[:4]}.")
    if on_doc.gender and member.get("gender") and on_doc.gender != member["gender"]:
        out.warn("nghiem_trong", f"Giới tính trên phiếu ({on_doc.gender}) khác thành viên đã chọn ({member['gender']}).")

    # --- ngày
    d = _iso(doc.document_date)
    if not doc.document_date:
        out.warn("kiem_tra", "Không có ngày của phiếu — hồ sơ sẽ không xếp được trên dòng thời gian.")
    elif d is None:
        out.warn("nghiem_trong", f"Ngày phiếu «{doc.document_date}» không đúng dạng YYYY-MM-DD.")
    else:
        if d > today:
            out.warn("nghiem_trong", f"Ngày phiếu {d} ở TƯƠNG LAI.")
        born = _iso(member.get("birth_date"))
        if born and d < born:
            out.warn("nghiem_trong", f"Ngày phiếu {d} trước ngày sinh {born}.")
    for label, value in (("tái khám", doc.follow_up_date),):
        if value and _iso(value) is None:
            out.warn("kiem_tra", f"Ngày {label} «{value}» không đúng dạng YYYY-MM-DD.")

    # --- xét nghiệm
    for lab in doc.lab_results:
        n = NormalizedLab(name=lab.name, raw_value=lab.value, unit=(lab.unit or None), ref_text=lab.reference_range,
                          group=lab.group, note=lab.method_or_note)
        m = NUM.match(lab.value or "")
        if m:
            n.number = to_number(m.group(2))
            n.comparator = COMPARATOR.get(m.group(1) or "", None)
            if n.number is None:
                out.warn("kiem_tra", f"{lab.name}: không chắc dấu thập phân của «{lab.value}».")
        else:
            n.text_value = (lab.value or "").strip() or None
            if n.text_value and re.search(r"\d", n.text_value) and not re.search(r"[A-Za-zÀ-ỹ]{3,}", n.text_value):
                out.warn("kiem_tra", f"{lab.name}: giá trị «{lab.value}» có số nhưng không đọc được thành số.")
        if n.number is not None and not n.unit and lab.name.upper() not in ("PH", "INR", "TỶ TRỌNG"):
            out.warn("kiem_tra", f"{lab.name}: thiếu đơn vị.")
        n.ref_low, n.ref_high = parse_reference(lab.reference_range)

        computed = None
        if n.number is not None and (n.ref_low is not None or n.ref_high is not None):
            if n.ref_high is not None and n.number > n.ref_high:
                computed = "H"
            elif n.ref_low is not None and n.number < n.ref_low:
                computed = "L"
            else:
                computed = "N"
        printed = FLAG_TO_INTERP.get(lab.flag) if lab.flag else None
        if printed and computed and printed in ("H", "L") and computed != printed:
            out.warn("kiem_tra", f"{lab.name}: phiếu đánh dấu «{lab.flag}» nhưng {lab.value} so với "
                                 f"ngưỡng «{lab.reference_range}» lại ra {computed} — kiểm tra lại số.")
        n.interpretation = printed or computed

        hit = loinc_vn.lookup(lab.name, lab.unit, lab.group)
        if hit:
            n.loinc, n.canonical_name = hit
            n.loinc_source = "bang"
        elif lab.loinc and loinc_vn.LOINC_PATTERN.match(lab.loinc.strip()):
            n.loinc, n.loinc_source = lab.loinc.strip(), "ai"
        out.labs.append(n)

    # --- trùng tên xét nghiệm trong cùng phiếu
    seen: dict[str, str] = {}
    for n in out.labs:
        key = n.loinc or fold(n.name)
        if key in seen and seen[key] != n.raw_value:
            out.warn("kiem_tra", f"{n.name} xuất hiện hai lần với giá trị khác nhau ({seen[key]} và {n.raw_value}).")
        seen[key] = n.raw_value

    if doc.unreadable_notes:
        out.warn("kiem_tra", f"Phần đọc không chắc: {doc.unreadable_notes}")
    return out
