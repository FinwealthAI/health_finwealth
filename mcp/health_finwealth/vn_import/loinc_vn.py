"""Bảng tra tên xét nghiệm hay gặp trên phiếu Việt Nam → mã LOINC.

Chỉ chứa mã đã chắc; xét nghiệm ngoài bảng giữ tên tiếng Việt (vẫn vẽ được chuỗi theo tên),
mã AI đề xuất thì dùng nhưng đánh dấu "AI đoán" trong bản xem trước.

Mã phụ thuộc ĐƠN VỊ: phiếu VN thường ghi mol (mmol/L, µmol/L), phiếu Mỹ ghi khối lượng (mg/dL).
`(mol, mass)` = (mã cho đơn vị mol, mã cho đơn vị khối lượng).
"""
from __future__ import annotations

import re

from ..compact import fold

# mã → (tên chuẩn tiếng Việt, [alias đã bỏ dấu, chữ thường])
# Mục có 2 mã: chọn theo đơn vị (mol / khối lượng)
BLOOD: list[tuple[tuple[str, str | None], str, list[str]]] = [
    (("14749-6", "2345-7"), "Glucose máu", ["glucose", "glucose mau", "duong huyet", "duong mau", "glu", "glucose huyet tuong", "glucose (doi)", "glucose luc doi", "duong huyet luc doi"]),
    (("4548-4", None), "HbA1c", ["hba1c", "hb a1c", "a1c", "hemoglobin a1c", "hba1c (%)"]),
    (("14647-2", "2093-3"), "Cholesterol toàn phần", ["cholesterol", "cholesterol toan phan", "cholesterol tp", "chol", "total cholesterol", "cholesterol total"]),
    (("14927-8", "2571-8"), "Triglycerid", ["triglycerid", "triglyceride", "triglycerides", "tg", "triglycerid (tg)"]),
    (("14646-4", "2085-9"), "HDL-Cholesterol", ["hdl", "hdl-c", "hdl c", "hdl-cholesterol", "hdl cholesterol", "hdl-cho"]),
    (("22748-8", "13457-7"), "LDL-Cholesterol", ["ldl", "ldl-c", "ldl c", "ldl-cholesterol", "ldl cholesterol", "ldl-cho"]),
    (("22664-7", "3094-0"), "Ure", ["ure", "urea", "ure mau", "bun"]),
    (("14682-9", "2160-0"), "Creatinin", ["creatinin", "creatinine", "crea", "creatinin mau", "creatinine mau"]),
    (("14933-6", "3084-1"), "Acid uric", ["acid uric", "axit uric", "uric acid", "urate", "a.uric"]),
    (("1920-8", None), "AST (GOT)", ["ast", "got", "sgot", "ast (got)", "got (ast)", "asat"]),
    (("1742-6", None), "ALT (GPT)", ["alt", "gpt", "sgpt", "alt (gpt)", "gpt (alt)", "alat"]),
    (("2324-2", None), "GGT", ["ggt", "gamma gt", "gamma-gt", "g-gt"]),
    (("14631-6", "1975-2"), "Bilirubin toàn phần", ["bilirubin toan phan", "bilirubin tp", "bilirubin total", "total bilirubin"]),
    (("14629-0", "1968-7"), "Bilirubin trực tiếp", ["bilirubin truc tiep", "bilirubin tt", "bilirubin direct", "direct bilirubin"]),
    (("1751-7", None), "Albumin", ["albumin", "albumin mau"]),
    (("2885-2", None), "Protein toàn phần", ["protein toan phan", "protein tp", "total protein", "protein mau"]),
    (("2951-2", None), "Natri", ["natri", "na", "na+", "sodium"]),
    (("2823-3", None), "Kali", ["kali", "k", "k+", "potassium"]),
    (("2075-0", None), "Clo", ["clo", "cl", "cl-", "chloride"]),
    (("2000-8", "17861-6"), "Canxi toàn phần", ["canxi", "calci", "calcium", "canxi toan phan", "calci toan phan", "ca toan phan"]),
    (("1988-5", None), "CRP", ["crp", "c-reactive protein", "protein c phan ung"]),
    (("30522-7", None), "CRP siêu nhạy", ["hs-crp", "hscrp", "crp hs", "crp sieu nhay"]),
    (("2276-4", None), "Ferritin", ["ferritin"]),
    (("14798-3", "2498-4"), "Sắt huyết thanh", ["sat huyet thanh", "sat", "iron", "fe"]),
    (("3016-3", None), "TSH", ["tsh"]),
    (("14920-3", "3024-7"), "FT4", ["ft4", "free t4", "t4 tu do"]),
    (("14928-6", "3051-0"), "FT3", ["ft3", "free t3", "t3 tu do"]),
    (("1989-3", None), "Vitamin D (25-OH)", ["vitamin d", "25-oh vitamin d", "25(oh)d", "vitamin d3", "25 oh vitamin d", "vitamin d toan phan"]),
    (("2857-1", None), "PSA toàn phần", ["psa", "psa toan phan", "total psa", "tpsa"]),
    (("1834-1", None), "AFP", ["afp", "alpha fetoprotein", "alpha-fetoprotein"]),
    (("2039-6", None), "CEA", ["cea"]),
    (("5196-1", None), "HBsAg", ["hbsag", "hbs ag"]),
    (("16128-1", None), "Anti-HCV", ["anti-hcv", "anti hcv", "hcv ab"]),
    # Huyết học
    (("6690-2", None), "Bạch cầu (WBC)", ["wbc", "bach cau", "so luong bach cau", "white blood cell", "wbc (bach cau)"]),
    (("789-8", None), "Hồng cầu (RBC)", ["rbc", "hong cau", "so luong hong cau", "red blood cell", "rbc (hong cau)"]),
    (("718-7", None), "Huyết sắc tố (HGB)", ["hgb", "hb", "huyet sac to", "hemoglobin", "luong huyet sac to"]),
    (("4544-3", None), "Hematocrit (HCT)", ["hct", "hematocrit", "the tich khoi hong cau"]),
    (("787-2", None), "MCV", ["mcv", "the tich trung binh hong cau"]),
    (("785-6", None), "MCH", ["mch", "luong hst trung binh hong cau"]),
    (("786-4", None), "MCHC", ["mchc", "nong do hst trung binh hong cau"]),
    # RDW-CV (%) và RDW-SD (fL) là hai chỉ số khác nhau, không được gộp chung một mã
    (("788-0", None), "RDW-CV", ["rdw", "rdw-cv", "rdw cv"]),
    (("21000-5", None), "RDW-SD", ["rdw-sd", "rdw sd"]),
    (("777-3", None), "Tiểu cầu (PLT)", ["plt", "tieu cau", "so luong tieu cau", "platelet"]),
    (("32623-1", None), "MPV", ["mpv", "the tich trung binh tieu cau"]),
    (("770-8", None), "Bạch cầu trung tính %", ["neu%", "neut%", "%neu", "neu %", "trung tinh %", "bach cau trung tinh %"]),
    (("736-9", None), "Bạch cầu lympho %", ["lym%", "lymph%", "%lym", "lym %", "lympho %", "bach cau lympho %"]),
    (("5905-5", None), "Bạch cầu mono %", ["mono%", "%mono", "mono %"]),
    (("713-8", None), "Bạch cầu ái toan %", ["eos%", "%eos", "eos %"]),
    (("706-2", None), "Bạch cầu ái kiềm %", ["baso%", "%baso", "baso %"]),
    (("751-8", None), "Bạch cầu trung tính #", ["neu#", "neut#", "#neu", "neu #"]),
    (("731-0", None), "Bạch cầu lympho #", ["lym#", "lymph#", "#lym", "lym #"]),
]

# Chỉ số sinh tồn: loại trong schema → (LOINC, tên, đơn vị UCUM mặc định)
VITALS: dict[str, tuple[str, str, str]] = {
    "huyet_ap": ("85354-9", "Huyết áp", "mm[Hg]"),
    "mach": ("8867-4", "Mạch", "/min"),
    "nhiet_do": ("8310-5", "Nhiệt độ", "Cel"),
    "can_nang": ("29463-7", "Cân nặng", "kg"),
    "chieu_cao": ("8302-2", "Chiều cao", "cm"),
    "bmi": ("39156-5", "BMI", "kg/m2"),
    "spo2": ("59408-5", "SpO2", "%"),
    "nhip_tho": ("9279-1", "Nhịp thở", "/min"),
    "vong_bung": ("8280-0", "Vòng bụng", "cm"),
}
BP_SYSTOLIC = ("8480-6", "Huyết áp tâm thu")
BP_DIASTOLIC = ("8462-4", "Huyết áp tâm trương")

URINE_HINTS = ("nuoc tieu", "nieu", "urine", "tong phan tich nuoc tieu", "10 thong so")
LOINC_PATTERN = re.compile(r"^\d{1,7}-\d$")

def _key(name: str) -> str:
    k = fold(name)
    k = re.sub(r"\s*\((?:mau|huyet thanh|huyet tuong|serum|plasma)\)\s*", " ", k)
    k = re.sub(r"\s*-\s*", "-", k)  # "RDW - SD" → "rdw-sd", để khớp alias trước khi cắt tên ở dấu gạch
    return re.sub(r"\s+", " ", k).strip(" :.-")  # "- WBC" trên phiếu (dòng con) → "wbc"


_ALIAS_INDEX: dict[str, tuple[tuple[str, str | None], str]] = {}
for _codes, _canonical, _aliases in BLOOD:
    for _alias in [*_aliases, _canonical]:
        _ALIAS_INDEX[_key(_alias)] = (_codes, _canonical)


def is_mol_unit(unit: str | None) -> bool:
    u = fold(unit or "")
    return "mol" in u


# soi tươi dịch âm đạo / Pap: "Bạch cầu +++", "Hồng cầu -" không phải WBC/RBC máu → không gán mã máu
OTHER_SPECIMEN_HINTS = ("soi tuoi", "am dao", "dich tiet", "khi hu", "huyet trang", "vaginal", "cervical", "pap smear")


def lookup(name: str, unit: str | None = None, group: str | None = None) -> tuple[str, str] | None:
    """(mã LOINC, tên chuẩn) nếu tên khớp bảng; None nếu không chắc (kể cả xét nghiệm nước tiểu)."""
    if any(h in fold(f"{group or ''} {name}") for h in URINE_HINTS + OTHER_SPECIMEN_HINTS):
        return None
    hit = _ALIAS_INDEX.get(_key(name))
    if not hit:
        # "Glucose (đói)", "HbA1c - máu toàn phần": thử bỏ phần sau ngoặc / gạch. Gạch dính liền ("AFP-L3", "RDW-SD")
        # là một phần của TÊN xét nghiệm khác, không phải chú thích → không cắt (AFP-L3 ≠ AFP).
        base = re.split(r"[(:]", _key(name))[0].strip()
        hit = _ALIAS_INDEX.get(base)
    if not hit:
        head, sep, tail = re.split(r"[(:]", _key(name))[0].partition("-")
        if sep and (" " in tail.strip() or (len(tail.strip()) >= 4 and not re.search(r"\d", tail))):
            hit = _ALIAS_INDEX.get(head.strip())
    if not hit:
        return None
    (mol_code, mass_code), canonical = hit
    if mass_code and unit and not is_mol_unit(unit) and "%" not in unit:
        return mass_code, canonical
    return mol_code, canonical
