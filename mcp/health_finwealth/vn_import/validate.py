"""Chuẩn hoá + kiểm tra bản đọc trước khi cho người soát.

Không sửa số liệu của phiếu; chỉ diễn giải (5,6 → 5.6), tra mã và sinh CẢNH BÁO để người soát nhìn. Đọc số, khoảng
tham chiếu, cờ cao/thấp theo labvalues; tra mã theo danh mục analytes — đúng các quy tắc mà trang hiển thị dùng.
Cảnh báo BLOCKING (vd tên/năm sinh trên phiếu khác thành viên được chọn) chặn commit trừ khi người dùng xác nhận rõ
(`force=True`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from datetime import date
from typing import Any

from .. import analytes, labvalues
from ..compact import TOLD_FIELDS, fold
from ..dates import parse_day
from ..fmt import num
from ..ledger import parse_money
from .schema import ExtractedDocument

# Mức cảnh báo (lưu nguyên chuỗi trong bản nháp JSON)
BLOCKING, CHECK, INFO = "nghiem_trong", "kiem_tra", "thong_tin"
LEVELS = {BLOCKING: ("⛔", "var(--warn)"), CHECK: ("⚠️", "var(--amber)"), INFO: ("ℹ️", "var(--muted)")}
DUPLICATE_FILE = "duplicate_file"   # mã cảnh báo "file đã nhập rồi" — tính lúc tạo bản nháp, giữ qua các lần sửa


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


def _token_close(x: str, y: str, *, is_given: bool = False) -> bool:
    """Cùng một từ, hoặc viết tắt 1 chữ cái (vd 'V' cho 'Vinh'), hoặc lệch nhẹ do AI sót dấu.
    Với tên gọi (từ cuối): KHÔNG cho khớp prefix nhiều ký tự hay đổi chữ cái ở tên ngắn — tránh trộn hai người khác tên
    trong gia đình (An/Anh, Hà/Hải, Lan/Lam, Hùng/Dũng, Minh/Mạnh)."""
    if x == y:
        return True
    if (len(x) == 1 and y.startswith(x)) or (len(y) == 1 and x.startswith(y)):
        return True
    if is_given:
        return min(len(x), len(y)) >= 3 and abs(len(x) - len(y)) == 1 and x[0] == y[0] and _edit1(x, y)
    return x.startswith(y) or y.startswith(x) or (min(len(x), len(y)) >= 2 and _edit1(x, y))


def names_match(doc_name: str, member_name: str, lenient: bool = False) -> bool:
    """Tên trên phiếu có là của thành viên đã chọn không (bỏ dấu, không phân biệt hoa thường, cho phép thiếu tên đệm
    khi cùng ít nhất 2 từ và trùng TÊN GỌI). `lenient`: nới thêm cho AI đọc sót dấu (vd «PHAN TN VINH» → «PHAN TẤN VINH»)."""
    a, b = fold(doc_name), fold(member_name)
    if not a or not b:
        return False
    if a == b:
        return True
    ta, tb = a.split(), b.split()
    if len(ta) >= 2 and len(tb) >= 2 and ta[-1] == tb[-1] and (set(ta) <= set(tb) or set(tb) <= set(ta)):
        return True
    if not lenient:
        return False
    if len(ta) == len(tb) and all(_token_close(x, y, is_given=(i == len(ta) - 1)) for i, (x, y) in enumerate(zip(ta, tb))):
        return True
    if _token_close(ta[-1], tb[-1], is_given=True) and SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio() >= 0.85:
        return True
    return False


@dataclass
class Warning_:
    level: str              # BLOCKING | CHECK | INFO
    message: str
    code: str | None = None  # cảnh báo cần nhận ra về sau (vd DUPLICATE_FILE)


def is_blocking(w: Any) -> bool:
    return (w.level if isinstance(w, Warning_) else w.get("level")) == BLOCKING


def is_duplicate_file(w: dict) -> bool:
    # bản nháp tạo trước khi có `code` chỉ có câu chữ
    return w.get("code") == DUPLICATE_FILE or w.get("message", "").startswith("File này ĐÃ được nhập")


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

    def warn(self, level: str, message: str, code: str | None = None) -> None:
        self.warnings.append(Warning_(level, message, code))

    @property
    def blocking(self) -> list[Warning_]:
        return [w for w in self.warnings if is_blocking(w)]


def normalize(doc: ExtractedDocument, member: dict[str, Any], today: date | None = None) -> Normalized:
    today = today or date.today()
    out = Normalized()

    # --- có gì để nhập không
    if not any([doc.lab_results, doc.diagnoses, doc.medications, doc.vital_signs, doc.imaging_or_procedures,
                doc.immunizations, doc.conclusion, doc.billing, *(getattr(doc, k) for k in TOLD_FIELDS)]):
        out.warn(BLOCKING, "Không đọc được nội dung nào (không có xét nghiệm, chẩn đoán, thuốc, viện phí…).")
    if doc.billing:
        b = doc.billing
        total, ins, paid = (parse_money(x) for x in (b.total_amount, b.insurance_paid, b.patient_paid))
        if total is None and paid is None:
            out.warn(CHECK, "Hoá đơn không đọc được số tiền tổng hoặc số tiền người bệnh trả.")
        if total is not None and paid is not None and total != paid + (ins or 0):
            out.warn(CHECK, f"Tổng {num(total)} ≠ BHYT trả {num(ins or 0)} + người bệnh trả {num(paid)} — kiểm tra lại số tiền.")
        if doc.document_kind == "hoa_don" and b.invoice_date and doc.document_date and b.invoice_date != doc.document_date:
            out.warn(INFO, f"Ngày hoá đơn {b.invoice_date} khác ngày phiếu {doc.document_date}; "
                                  "hồ sơ bồi thường dùng ngày hoá đơn.")

    # --- người bệnh trên phiếu có đúng thành viên được chọn
    on_doc = doc.patient
    if on_doc.name and member.get("name"):
        if not names_match(on_doc.name, member["name"], lenient_name_check(member, on_doc.birth_date)):
            out.warn(BLOCKING, f"Tên trên phiếu «{on_doc.name}» KHÁC thành viên đã chọn «{member['name']}».")
    elif not on_doc.name:
        out.warn(CHECK, "Phiếu không ghi (hoặc không đọc được) tên người bệnh — kiểm tra đúng người.")
    if on_doc.birth_date and member.get("birth_date"):
        if on_doc.birth_date[:4] != str(member["birth_date"])[:4]:
            out.warn(BLOCKING,
                     f"Năm sinh trên phiếu {on_doc.birth_date[:4]} KHÁC thành viên đã chọn {str(member['birth_date'])[:4]}.")
    if on_doc.gender and member.get("gender") and on_doc.gender != member["gender"]:
        out.warn(BLOCKING, f"Giới tính trên phiếu ({on_doc.gender}) khác thành viên đã chọn ({member['gender']}).")

    # --- ngày
    d = parse_day(doc.document_date)
    if not doc.document_date:
        out.warn(CHECK, "Không có ngày của phiếu — hồ sơ sẽ không xếp được trên dòng thời gian.")
    elif d is None:
        out.warn(BLOCKING, f"Ngày phiếu «{doc.document_date}» không đúng dạng YYYY-MM-DD.")
    else:
        if d > today:
            out.warn(BLOCKING, f"Ngày phiếu {d} ở TƯƠNG LAI.")
        born = parse_day(str(member.get("birth_date") or ""))
        if born and d < born:
            out.warn(BLOCKING, f"Ngày phiếu {d} trước ngày sinh {born}.")
    for label, value in (("tái khám", doc.follow_up_date),):
        if value and parse_day(value) is None:
            out.warn(CHECK, f"Ngày {label} «{value}» không đúng dạng YYYY-MM-DD.")

    # --- xét nghiệm
    patient_gender = member.get("gender") or on_doc.gender
    for lab in doc.lab_results:
        n = NormalizedLab(name=lab.name, raw_value=lab.value, unit=(lab.unit or None), ref_text=lab.reference_range,
                          group=lab.group, note=lab.method_or_note)
        parsed = labvalues.parse_number(lab.value)
        if parsed:
            n.comparator, n.number = parsed
            if n.number is None:
                out.warn(CHECK, f"{lab.name}: không chắc dấu thập phân của «{lab.value}».")
        else:
            n.text_value = (lab.value or "").strip() or None
            if n.text_value and re.search(r"\d", n.text_value) and not re.search(r"[A-Za-zÀ-ỹ]{3,}", n.text_value):
                out.warn(CHECK, f"{lab.name}: giá trị «{lab.value}» có số nhưng không đọc được thành số.")
        if n.number is not None and not n.unit and lab.name.upper() not in ("PH", "INR", "TỶ TRỌNG"):
            out.warn(CHECK, f"{lab.name}: thiếu đơn vị.")
        n.ref_low, n.ref_high = labvalues.parse_range(lab.reference_range, gender=patient_gender)

        computed = {"high": "H", "low": "L", "normal": "N"}.get(
            labvalues.outside(n.number, n.ref_low, n.ref_high, n.comparator) or "")
        printed = labvalues.FLAG_CODE.get(lab.flag) if lab.flag else None
        if printed and computed and printed in ("H", "L") and computed != printed:
            out.warn(CHECK, f"{lab.name}: phiếu đánh dấu «{lab.flag}» nhưng {lab.value} so với "
                                 f"ngưỡng «{lab.reference_range}» lại ra {computed} — kiểm tra lại số.")
        n.interpretation = printed or computed

        hit = analytes.loinc_for(lab.name, lab.unit, lab.group, lab.value)
        if hit:
            n.loinc, n.canonical_name = hit
            n.loinc_source = "bang"
        elif lab.loinc and analytes.LOINC_PATTERN.match(lab.loinc.strip()):
            n.loinc, n.loinc_source = lab.loinc.strip(), "ai"
        out.labs.append(n)

    # --- trùng tên xét nghiệm trong cùng phiếu
    seen: dict[str, str] = {}
    for n in out.labs:
        key = n.loinc or fold(n.name)
        if key in seen and seen[key] != n.raw_value:
            out.warn(CHECK, f"{n.name} xuất hiện hai lần với giá trị khác nhau ({seen[key]} và {n.raw_value}).")
        seen[key] = n.raw_value

    if doc.unreadable_notes:
        out.warn(CHECK, f"Phần đọc không chắc: {doc.unreadable_notes}")
    return out
