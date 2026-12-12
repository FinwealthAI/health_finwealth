"""Bệnh cần theo dõi — MỘT nơi quyết định bệnh nào NGUY HIỂM CAO, bệnh nào CẦN THEO DÕI định kỳ.

Nhận theo mã ICD-10 (khi phiếu ghi sẵn) rồi theo tên trên phiếu (bỏ dấu, gồm cả chữ viết tắt quen dùng: THA, ĐTĐ,
RLLM, VGB, "K gan"…). Chẩn đoán kiểu tầm soát / loại trừ / tiền sử gia đình / tiêm phòng không phải là bệnh → bỏ qua.

  * danger — nguy hiểm cao: ung thư, bệnh mạch vành, suy tim, đột quỵ, rung nhĩ, xơ gan, viêm gan B/C, bệnh thận mạn,
    HIV, lao, thuyên tắc mạch.
  * watch  — cần theo dõi: tăng huyết áp, đái tháo đường (và tiền ĐTĐ), mỡ máu, gút, tuyến giáp, hen, COPD, gan nhiễm
    mỡ, loãng xương, rối loạn nhịp; cùng mọi bệnh khác mà phiếu ghi là bệnh mạn đang có (compact.condition_active).

Bệnh trong danh mục được coi là còn (không tự khỏi) trừ khi bản ghi mới nhất ghi đã khỏi / ngừng hoạt động. `recheck`:
quá chừng ấy ngày không có phiếu khám nào nhắc tới bệnh → nhắc tái khám định kỳ. Đây là phân loại để nhắc việc,
không phải chẩn đoán.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from . import compact


@dataclass(frozen=True)
class Group:
    key: str
    label: str
    tier: str                 # danger | watch
    icd: tuple[str, ...]      # tiền tố mã ICD-10 (bỏ dấu chấm)
    words: re.Pattern         # trên tên đã compact.fold
    recheck: int              # ngày


def _icd(*spec: str) -> tuple[str, ...]:
    """'I20-I25' → ('I20', …, 'I25'); 'K70.3' → ('K703',)."""
    out: list[str] = []
    for s in spec:
        if "-" in s:
            a, b = s.split("-")
            out += [f"{a[0]}{n:02d}" for n in range(int(a[1:]), int(b[1:]) + 1)]
        else:
            out.append(s.replace(".", ""))
    return tuple(out)


def _w(pattern: str) -> re.Pattern:
    return re.compile(pattern)


ORGANS = (r"gan|phoi|vu|da day|dai trang|truc trang|dai truc trang|tuyen giap|co tu cung|tu cung|thuc quan|tuy|"
          r"tuyen tuy|tien liet|tuyen tien liet|buong trung|xuong|vom|vom hong|thanh quan|luoi|than|bang quang|"
          r"noi mac|hach|ruot|tinh hoan|mui|hong|amidan|tuyen nuoc bot|tuyen mang tai|nao")
# Thứ tự quan trọng: nhóm đứng trước thắng (vd "thiếu máu cơ tim" là mạch vành; "tiền ĐTĐ" trước "ĐTĐ").
GROUPS: list[Group] = [
    Group("ung_thu", "Ung thư", "danger", _icd("C00-C97", "D00-D09"),
          _w(rf"ung thu|\bac tinh\b|carcinom|sarcom|lymphom|u lympho|bach cau cap|leukemi|\bdi can\b|\bk\s+({ORGANS})\b"
             r"|cancer|malignan"), 180),
    Group("mach_vanh", "Bệnh mạch vành", "danger", _icd("I20-I25"),
          _w(r"nhoi mau co tim|mach vanh|thieu mau (cuc bo )?co tim|dau that nguc|benh tim thieu mau|dat stent"
             r"|myocardial infarction|coronary|angina|ischemic heart"), 180),
    Group("suy_tim", "Suy tim", "danger", _icd("I50"), _w(r"suy tim|heart failure"), 180),
    Group("dot_quy", "Đột quỵ", "danger", _icd("I60-I64", "I69", "G45"),
          _w(r"dot quy|tai bien mach mau nao|\btbmmn\b|nhoi mau nao|xuat huyet nao|thieu mau nao|stroke"
             r"|cerebral infarction|cerebrovascular"), 180),
    Group("rung_nhi", "Rung nhĩ", "danger", _icd("I48"), _w(r"rung nhi|cuong nhi|atrial fibrillation"), 180),
    Group("xo_gan", "Xơ gan", "danger", _icd("K70.3", "K74", "K72"),
          _w(r"xo gan|suy gan|cirrhosis|liver failure|hepatic failure"), 180),
    Group("viem_gan_b", "Viêm gan B", "danger", _icd("B16", "B18.0", "B18.1"),
          _w(r"viem gan (do )?(virus |vi rut |sieu vi )?b\b|\bvgb\b|\bhbv\b|hepatitis b\b"), 180),
    Group("viem_gan_c", "Viêm gan C", "danger", _icd("B17.1", "B18.2"),
          _w(r"viem gan (do )?(virus |vi rut |sieu vi )?c\b|\bvgc\b|\bhcv\b|hepatitis c\b"), 180),
    Group("than_man", "Bệnh thận mạn", "danger", _icd("N17-N19"),
          _w(r"suy than|benh than man|than man|chay than|loc mau|chronic kidney|kidney failure|renal failure|\bckd\b"), 180),
    Group("hiv", "HIV", "danger", _icd("B20-B24", "Z21"), _w(r"\bhiv\b"), 180),
    Group("lao", "Lao", "danger", _icd("A15-A19"),
          _w(r"\blao (phoi|hach|mang|xuong|cot song|ruot|than|tiet nieu|khang thuoc|tien phat)\b|benh lao|^lao$"
             r"|tuberculosis"), 180),
    Group("huyet_khoi", "Thuyên tắc / huyết khối", "danger", _icd("I26", "I80", "I82"),
          _w(r"thuyen tac|tac mach phoi|huyet khoi|pulmonary embol|thrombosis"), 180),
    Group("tien_dtd", "Tiền đái tháo đường", "watch", _icd("R73"),
          _w(r"tien (dai thao duong|tieu duong|dtd)|prediabet|(roi loan|giam) dung nap (glucose|duong)"
             r"|roi loan duong huyet luc doi"), 365),
    Group("dtd", "Đái tháo đường", "watch", _icd("E10-E14"), _w(r"dai thao duong|tieu duong|\bdtd\b|diabet"), 180),
    Group("tha", "Tăng huyết áp", "watch", _icd("I10-I15"),
          _w(r"tang huyet ap|cao huyet ap|huyet ap cao|\btha\b|hypertensi"), 365),
    Group("mo_mau", "Rối loạn mỡ máu", "watch", _icd("E78"),
          _w(r"roi loan (chuyen hoa )?lipid|lipid mau|mo mau|tang cholesterol|tang triglycerid|\brllm\b|\brlcl\b"
             r"|hyperlipid|dyslipid|hypercholesterol|hypertriglycerid"), 365),
    Group("gut", "Gút", "watch", _icd("M10", "E79.0"), _w(r"\bgout\b|\bgut\b|tang acid uric|tang axit uric|hyperuric"), 365),
    Group("tuyen_giap", "Bệnh tuyến giáp", "watch", _icd("E00-E07"),
          _w(r"suy giap|cuong giap|basedow|graves|nhan (tuyen )?giap|buou giap|buou co|viem tuyen giap|hashimoto"
             r"|hypothyroid|hyperthyroid|thyroid nodule"), 365),
    Group("hen", "Hen phế quản", "watch", _icd("J45", "J46"), _w(r"hen phe quan|hen suyen|con hen|asthma"), 365),
    Group("copd", "Bệnh phổi tắc nghẽn mạn tính", "watch", _icd("J44"),
          _w(r"\bcopd\b|phoi tac nghen|\bbptnmt\b|chronic obstructive"), 365),
    Group("gan_mo", "Gan nhiễm mỡ", "watch", _icd("K76.0"), _w(r"gan nhiem mo|fatty liver|\bnafld\b|\bmasld\b|steatosis"), 365),
    Group("loang_xuong", "Loãng xương", "watch", _icd("M80-M81"), _w(r"loang xuong|osteoporo"), 365),
    Group("nhip_tim", "Rối loạn nhịp tim", "watch", _icd("I44-I47", "I49"),
          _w(r"roi loan nhip|ngoai tam thu|nhip nhanh|block nhi that|arrhythmi"), 365),
]
BY_KEY = {g.key: g for g in GROUPS}
TIERS = {"danger": "Nguy hiểm cao", "watch": "Cần theo dõi"}
OTHER_RECHECK = 365
# Không phải bệnh: tầm soát, loại trừ, tiền sử gia đình, tiêm phòng, xét nghiệm âm tính, lành tính, khám sức khoẻ.
# Lưu ý: KHÔNG loại "âm tính" hay "nguy cơ" đứng trong chẩn đoán xác định (vd "Viêm gan B mạn HBeAg âm tính",
# "Ung thư vú thụ thể nội tiết âm tính", "Lao phổi AFB âm tính", "Tăng huyết áp nguy cơ tim mạch cao").
NOT_DISEASE = re.compile(
    r"tam soat|sang loc|loai tru|tien su gia dinh|tiem chung|tiem phong|vac ?xin|vaccin"
    r"|xet nghiem|screening|kham suc khoe|lanh tinh|benign|khang the|chua co mien dich"
    r"|^nguy co\b|^(?:am tinh|negative)\b|^(?:ket qua )?(?:hbsag|hcv|hiv)\b.*\b(?:am tinh|negative)\b"
)
ICD_CODE_RE = re.compile(r"^[A-Z]\d{2}")
ENDED = {"resolved", "inactive", "remission"}


def classify(name: str | None, codes: list[str] | tuple = ()) -> Group | None:
    """Nhóm của một chẩn đoán (theo mã ICD-10 trước, rồi theo tên), hoặc None."""
    text = compact.fold(name)
    norm_codes = [c.upper().replace(".", "").strip() for c in codes if c]
    icd_codes = [c for c in norm_codes if ICD_CODE_RE.match(c)]
    for g in GROUPS:
        if any(c.startswith(p) for c in icd_codes for p in g.icd):
            return g
    if NOT_DISEASE.search(text):
        return None
    for g in GROUPS:
        if g.words.search(text):
            return g
    return None


def tracked(cond_rows: list[dict]) -> list[dict]:
    """Bệnh đang cần theo dõi của MỘT người, gộp theo nhóm (THA + "Tăng huyết áp vô căn" là một) →
    [{key, label, tier, tier_label, names, first, last, recheck, sid, rid}], nguy hiểm cao trước, rồi mới ghi nhận trước.
    cond_rows: bản ghi Condition của người đó (records.rows)."""
    groups: dict[str, dict] = {}
    for r in sorted(cond_rows, key=lambda r: r.get("sort_date") or "", reverse=True):   # mới → cũ
        c = compact.condition(r)
        name = c.get("name")
        if not name:
            continue
        g = classify(name, compact.concept_codes(r["resource_raw"].get("code")))
        if g is None and NOT_DISEASE.search(compact.fold(name)):
            continue
        key = g.key if g else "khac:" + compact.fold(name)
        item = groups.get(key)
        if item is None:   # bản ghi MỚI NHẤT của nhóm: ghi ngày khỏi bệnh → bệnh đã qua
            item = groups[key] = {"key": key, "label": g.label if g else name, "tier": g.tier if g else "watch",
                                  "catalog": g is not None, "recheck": g.recheck if g else OTHER_RECHECK, "names": [],
                                  "first": None, "last": None, "status": None, "ended": bool(c.get("resolved")),
                                  "sid": r.get("source_id"), "rid": r.get("source_resource_id")}
        if compact.fold(name) not in {compact.fold(n) for n in item["names"]}:
            item["names"].append(name)
        if item["status"] is None and c.get("clinical_status"):
            item["status"] = c["clinical_status"]              # bản ghi MỚI NHẤT có tình trạng quyết định
        for day in (c.get("onset"), c.get("date")):
            if day:
                item["first"] = min(item["first"] or day, day)
                item["last"] = max(item["last"] or day, day)
    out = []
    for item in groups.values():
        if item["catalog"]:     # bệnh trong danh mục không tự khỏi: còn, trừ khi phiếu ghi đã khỏi / ngừng
            current = item["status"] not in ENDED and not (item["ended"] and item["status"] not in compact.CONDITION_ACTIVE)
        else:                   # bệnh khác: chỉ khi phiếu ghi là bệnh (mạn) đang có
            current = compact.condition_active({"clinical_status": item["status"]}) and not item["ended"]
        if current:
            item["tier_label"] = TIERS[item["tier"]]
            out.append(item)
    out.sort(key=lambda x: x["last"] or "", reverse=True)
    out.sort(key=lambda x: x["tier"] != "danger")
    return out
