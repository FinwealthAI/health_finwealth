"""Đọc GIÁ TRỊ xét nghiệm — MỘT bộ quy tắc cho bước nhập phiếu (vn_import) lẫn mọi trang hiển thị, ô theo dõi và MCP:

- số kiểu Việt Nam ('8,4', '9.2E+5'; '1.234,5' mơ hồ → không đoán)
- khoảng tham chiếu ('3,9 - 6,4', '3.9–6.4 mmol/L', '< 5,2', '> 90')
- đánh giá ghi trên phiếu (H / L / Cao / Thấp / Bất thường…) → một trạng thái chuẩn high | low | abnormal | normal
- kết quả định tính (Âm tính / Dương tính / Vết / 2+ …), có kèm chỉ số ('POSITIVE (S/CO=7657)')
- huyết áp (thành phần tâm thu / tâm trương)

Mọi so khớp chữ đều trên dạng đã bỏ dấu (compact.fold).
"""
from __future__ import annotations

import re
from typing import Any

from .compact import fold

# ------------------------------------------------------------------ số
NUM_TEXT = re.compile(r"^\s*(<=|>=|≤|≥|<|>)?\s*(-?\d+(?:[.,]\d+)?(?:[eE][+-]?\d+)?)\s*$")   # "9.2E+5" (tải lượng virus)
COMPARATOR = {"≤": "<=", "≥": ">=", "<": "<", ">": ">", "<=": "<=", ">=": ">="}


def to_number(text: Any) -> float | None:
    """'8,4' → 8.4; '9.2E+5' → 920000. Có cả dấu chấm lẫn phẩy ('1.234,5' hay '1,234.5') → None: mơ hồ, để người soát."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text)
    t = str(text or "").strip().replace(" ", "")
    if "," in t and "." in t:
        return None
    try:
        return float(t.replace(",", "."))
    except ValueError:
        return None


def parse_number(text: str | None) -> tuple[str | None, float | None] | None:
    """Kết quả dạng số (có thể kèm dấu so sánh): '< 0,5' → ('<', 0.5); '8,4' → (None, 8.4). Không phải số → None.
    Đúng dạng số nhưng mơ hồ dấu thập phân → (dấu, None)."""
    m = NUM_TEXT.match(text or "")
    if not m:
        return None
    return COMPARATOR.get(m.group(1) or ""), to_number(m.group(2))


# ------------------------------------------------------------------ khoảng tham chiếu
_N = r"-?\d+(?:[.,]\d+)?"
RANGE = re.compile(rf"({_N})\s*(?:-|–|—|~|đến|den|to)\s*({_N})")
BOUND_START = ("<", "≤", ">", "≥")


def parse_range(text: str | None) -> tuple[float | None, float | None]:
    """'3,9 - 6,4' / '3.9–6.4 mmol/L' / '70-110' → (thấp, cao); '< 5,2' → (None, 5.2); '> 0,9' → (0.9, None).
    '3.9-6.4' viết liền (rất hay gặp trên phiếu VN): dấu gạch là DẤU NỐI, không phải dấu âm của số sau."""
    if not text:
        return None, None
    t = text.strip()
    if not t.startswith(BOUND_START):
        m = RANGE.search(t)
        if m:
            return to_number(m.group(1)), to_number(m.group(2))
        return None, None
    nums = re.findall(r"\d+(?:[.,]\d+)?", t)
    first = to_number(nums[0]) if nums else None
    return (None, first) if t.startswith(("<", "≤")) else (first, None)


def outside(value: float | None, lo: float | None, hi: float | None) -> str | None:
    """'high' | 'low' | 'normal' so với ngưỡng; thiếu số hoặc thiếu cả hai ngưỡng → None."""
    if value is None or (lo is None and hi is None):
        return None
    if hi is not None and value > hi:
        return "high"
    if lo is not None and value < lo:
        return "low"
    return "normal"


# ------------------------------------------------------------------ đánh giá ghi trên phiếu
# chữ (đã bỏ dấu, chữ thường) → trạng thái chuẩn. Mã v3 FHIR (H/L/A/N…), chữ tiếng Việt, tiếng Anh, mũi tên.
_STATUS_WORDS = {
    "high": {"h", "hh", "high", "cao", "rat cao", "critical high", "↑"},
    "low": {"l", "ll", "low", "thap", "rat thap", "critical low", "↓"},
    "abnormal": {"a", "aa", "abnormal", "bat thuong", "rat bat thuong"},
    "normal": {"n", "normal", "binh thuong"},
}
INTERP_STATUS = {w: s for s, words in _STATUS_WORDS.items() for w in words}
OUT_OF_RANGE = {"high", "low", "abnormal"}

# cờ trong lược đồ nhập phiếu (schema.Flag) ⇄ mã v3 ObservationInterpretation ⇄ nhãn tiếng Việt
FLAG_CODE = {"cao": "H", "thap": "L", "bat_thuong": "A", "binh_thuong": "N"}
CODE_LABEL = {"H": "Cao", "HH": "Rất cao", "L": "Thấp", "LL": "Rất thấp", "A": "Bất thường", "AA": "Rất bất thường",
              "N": "Bình thường", "POS": "Dương tính", "NEG": "Âm tính"}
FLAG_LABEL = {flag: CODE_LABEL[code] for flag, code in FLAG_CODE.items()}
STATUS_FLAG = {"high": "cao", "low": "thap", "abnormal": "bat_thuong", "normal": "binh_thuong"}


def interp_status(text: str | None) -> str | None:
    """Đánh giá ghi trên phiếu → 'high' | 'low' | 'abnormal' | 'normal'; chữ lạ / trống → None (không đoán)."""
    if not text:
        return None
    return INTERP_STATUS.get(fold(str(text)).strip()) or INTERP_STATUS.get(str(text).strip().lower())


def interp_label(text: str | None) -> str | None:
    """Nhãn tiếng Việt của một đánh giá (mã hoặc chữ): 'H' → 'Cao', 'high' → 'Cao', 'POS' → 'Dương tính'."""
    if not text:
        return None
    if text in CODE_LABEL:
        return CODE_LABEL[text]
    status = interp_status(text)
    return FLAG_LABEL[STATUS_FLAG[status]] if status else None


# ------------------------------------------------------------------ kết quả định tính
POSITIVE = re.compile(r"^\s*(pos|positive|duong tinh|reactive|phan ung)\b")
NEGATIVE_REF = re.compile(r"neg|am tinh")
NORMAL_TEXT = re.compile(r"^(neg|negative|am tinh|khong|norm|normal|binh thuong|non-reactive|khong phat hien|trong|vang)\b")
TRACE_TEXT = re.compile(r"^(trace|vet)\b")
# kiểu que thử nước tiểu (Negative, Trace, 1+, +++…) — để phân biệt chỉ số nước tiểu với chỉ số máu cùng tên
QUALITATIVE = re.compile(r"^(neg|negative|pos|positive|am tinh|duong tinh|norm|normal|trace|vet|\d\+|\+{1,4}|binh thuong)")
# "dưới ngưỡng phát hiện" của chỉ số định lượng (tải lượng virus)
UNDETECTED = re.compile(r"(duoi nguong|khong phat hien|undetect|not detected|target not|^am tinh|^negative|^neg\b)")
# kết quả định tính kèm chỉ số: "POSITIVE (S/CO=7657)", "Pos 8297", "NEG: 0.469", "0.544 Âm tính"
QUAL_WORD = re.compile(r"\b(pos|positive|neg|negative|duong tinh|am tinh|reactive|non-reactive)\b")
NUM_IN_TEXT = re.compile(r"\d+(?:[.,]\d+)?")


def is_positive(text: Any) -> bool:
    return isinstance(text, str) and bool(POSITIVE.match(fold(text)))


def qual_number(text: str) -> float | None:
    """Số trong kết quả định tính có kèm chỉ số (đúng MỘT số và có chữ dương/âm tính). '5-10', '2+' → None."""
    f = fold(text)
    if not QUAL_WORD.search(f):
        return None
    nums = NUM_IN_TEXT.findall(f)
    return to_number(nums[0]) if len(nums) == 1 else None


# ------------------------------------------------------------------ huyết áp
def is_systolic(name: str | None) -> bool:
    n = fold(name or "")
    return "tam thu" in n or "systolic" in n


def is_diastolic(name: str | None) -> bool:
    n = fold(name or "")
    return "tam truong" in n or "diastolic" in n


def bp_parts(value: Any) -> tuple[float | None, float | None]:
    """Huyết áp (danh sách thành phần {name, value:{value, unit}}) → (tâm thu, tâm trương)."""
    sys_, dia = None, None
    for c in value if isinstance(value, list) else []:
        v = c.get("value") if isinstance(c, dict) else None
        if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)):
            continue
        if is_systolic(c.get("name")):
            sys_ = float(v["value"])
        elif is_diastolic(c.get("name")):
            dia = float(v["value"])
    return sys_, dia


# ------------------------------------------------------------------ giá trị của một bản ghi rút gọn
def number(value: Any) -> float | None:
    """Giá trị số của compact.observation()['value']: lượng → số; huyết áp → tâm thu; chữ định tính kèm chỉ số → chỉ
    số đó; còn lại → None."""
    if isinstance(value, dict) and isinstance(value.get("value"), (int, float)):
        return float(value["value"])
    if isinstance(value, str):
        return qual_number(value)
    if isinstance(value, list):
        return bp_parts(value)[0]
    return None


def unit(value: Any) -> str | None:
    """Đơn vị ghi trên phiếu của compact.observation()['value'] (nguyên văn); huyết áp → mmHg."""
    if isinstance(value, dict):
        return value.get("unit") or None
    if isinstance(value, list):
        u = next((c["value"].get("unit") for c in value if isinstance(c, dict) and isinstance(c.get("value"), dict)
                  and c["value"].get("unit")), None)
        return u.replace("mm[Hg]", "mmHg") if u else None
    return None


def value_text(value: Any) -> str:
    """Giá trị để đọc: '5,6 mmol/L', '4.722.430 IU/mL', huyết áp '113/74 mmHg' (LUÔN tâm thu/tâm trương, số nguyên)."""
    from .fmt import num
    if isinstance(value, dict):
        v = value.get("value")
        txt = num(v) if isinstance(v, (int, float)) else str(v)
        return f"{txt} {value.get('unit') or ''}".strip()
    if isinstance(value, list):
        comps = [c for c in value if isinstance(c, dict) and isinstance(c.get("value"), dict)
                 and isinstance(c["value"].get("value"), (int, float))]
        comps.sort(key=lambda c: 0 if is_systolic(c.get("name")) else 1)
        u = unit(value)
        return "/".join(str(round(c["value"]["value"])) for c in comps) + (f" {u}" if u else "")
    return "" if value is None else str(value)
