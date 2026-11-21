"""Chỉ số chuẩn: nhận ra CÙNG MỘT xét nghiệm dù mỗi nơi đặt tên / dùng đơn vị khác nhau.

Phiếu Việt Nam ghi cùng một chỉ số theo nhiều kiểu ("HEP B S AB", "HBsAb (Kháng thể VGSV B)", "Anti HBs",
"HBsAb định lượng"…), có nơi mmol/L có nơi mg/dL (nên mang hai mã LOINC khác nhau), nhiều dòng không có mã.
Gom theo `code or name` sẽ cắt một chuỗi theo dõi thành nhiều mảnh. Module này gán mỗi bản ghi một khoá chỉ số
chuẩn LÚC ĐỌC (không sửa dữ liệu đã lưu) và quy đổi đơn vị trong cùng một chuỗi.

Quy tắc:
- Mã LOINC có trong bảng → chỉ số đó. Không có mã → so tên đã chuẩn hoá (bỏ dấu, bỏ "Định lượng", "[Máu]"…;
  thử cả từng vế của tên ghép "PLT/ Tieu Cau", "AST (GOT)").
- Tên dùng chung giữa máu và nước tiểu (glucose, protein, bilirubin…) chỉ là nước tiểu khi có dấu hiệu nước tiểu
  (hậu tố -UA, "niệu", nhóm "Nước tiểu" trong ghi chú) hoặc kết quả là định tính (Negative, 1+…).
- Tên mơ hồ giữa % và số lượng tuyệt đối ("Monocyte", "Eosinophil") phân theo đơn vị.
- Không nhận ra → giữ nguyên khoá cũ (`code` hoặc tên), không đoán.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .compact import fold


@dataclass(frozen=True)
class Analyte:
    id: str
    name: str                                   # tên hiển thị tiếng Việt
    codes: frozenset = frozenset()              # mã LOINC chấp nhận (mọi đơn vị)
    aliases: tuple = ()                         # tên đã chuẩn hoá (xem norm())
    specimen: str = "blood"                     # blood | urine | other
    # hệ số đổi về đơn vị gốc: giá_trị_gốc = giá_trị × factor[đơn vị đã chuẩn hoá]
    factors: dict = field(default_factory=dict, hash=False, compare=False)
    # khoảng hợp lý của giá trị theo từng đơn vị — để đoán đơn vị khi phiếu không ghi
    plausible: dict = field(default_factory=dict, hash=False, compare=False)


COUNT = {"k/ul": 1, "k/cumm": 1, "x10^9/l": 1, "10^9/l": 1, "g/l": 1, "/nl": 1, "10^3/ul": 1, "x10^3/ul": 1}
RBC_U = {"m/ul": 1, "t/l": 1, "x10^12/l": 1, "10^12/l": 1, "10^6/ul": 1, "m/cumm": 1}
PCT = {"%": 1}
GLU = {"mmol/l": 1, "mg/dl": 0.0555}
CHOL = {"mmol/l": 1, "mg/dl": 0.02586}
TG = {"mmol/l": 1, "mg/dl": 0.01129}
URIC = {"umol/l": 1, "mg/dl": 59.48}
CREA = {"umol/l": 1, "mg/dl": 88.4}
ENZ = {"u/l": 1, "ui/l": 1, "iu/l": 1}
# tải lượng HBV: phiếu cũ ghi copies/mL. Đổi GẦN ĐÚNG theo 5,82 copies = 1 IU (Roche COBAS TaqMan — hệ số tuỳ máy)
HBV_COPIES_PER_IU = 5.82
VIRAL_HBV = {"iu/ml": 1, "ui/ml": 1, "copies/ml": 1 / HBV_COPIES_PER_IU, "cp/ml": 1 / HBV_COPIES_PER_IU}


def A(id, name, codes=(), aliases=(), specimen="blood", factors=None, plausible=None):
    return Analyte(id, name, frozenset(codes), tuple(aliases), specimen, factors or {}, plausible or {})


ANALYTES: list[Analyte] = [
    # ---- huyết học
    A("wbc", "Bạch cầu (WBC)", {"6690-2"}, ("wbc", "bach cau", "white blood cell", "white blood cell (wbc)", "so luong bach cau"), factors=COUNT),
    A("rbc", "Hồng cầu (RBC)", {"789-8"}, ("rbc", "hong cau", "red blood cell", "erythrocytes", "so luong hong cau"), factors=RBC_U),
    A("hgb", "Huyết sắc tố (HGB)", {"718-7"}, ("hgb", "hb", "hemoglobin", "huyet sac to"), factors={"g/dl": 1, "g/l": 0.1}),
    A("hct", "Hematocrit (HCT)", {"4544-3"}, ("hct", "hematocrit"), factors={"%": 1, "l/l": 100}),
    A("mcv", "MCV", {"787-2"}, ("mcv",)),
    A("mch", "MCH", {"785-6"}, ("mch",)),
    A("mchc", "MCHC", {"786-4"}, ("mchc",), factors={"g/dl": 1, "g/l": 0.1}),
    A("rdw-cv", "RDW-CV", {"788-0"}, ("rdw", "rdw-cv", "rdw cv", "do phan bo kich thuoc hong cau-cv")),
    A("rdw-sd", "RDW-SD", {"21000-5"}, ("rdw-sd", "rdw sd", "do phan bo kich thuoc hong cau-sd")),
    A("plt", "Tiểu cầu (PLT)", {"777-3"}, ("plt", "tieu cau", "platelet", "platelets", "so luong tieu cau"), factors=COUNT),
    A("mpv", "MPV", {"32623-1"}, ("mpv",)),
    A("pdw", "PDW", (), ("pdw",)),
    A("pct-plt", "PCT (Plateletcrit)", (), ("pct", "plateletcrit")),
    A("p-lcr", "P-LCR", (), ("p-lcr", "plcr")),
    A("neut-pct", "Bạch cầu trung tính %", {"770-8"}, ("neu%", "neut%", "%neu", "neutrophils %"), factors=PCT),
    A("lymph-pct", "Bạch cầu lympho %", {"736-9"}, ("lym%", "lymph%", "%lym", "lymphocytes %"), factors=PCT),
    A("mono-pct", "Bạch cầu mono %", {"5905-5"}, ("mono%", "%mono"), factors=PCT),
    A("eos-pct", "Bạch cầu ái toan %", {"713-8"}, ("eos%", "eosin%", "eo%"), factors=PCT),
    A("baso-pct", "Bạch cầu ái kiềm %", {"706-2"}, ("baso%",), factors=PCT),
    A("ig-pct", "Bạch cầu non (IG) %", (), ("ig%", "immature granulocytes %"), factors=PCT),
    A("nrbc-pct", "Hồng cầu có nhân (NRBC) %", (), ("nrbc%", "nucleated red blood cell %"), factors=PCT),
    A("neut-abs", "Bạch cầu trung tính #", {"751-8"}, ("neu#", "neut#"), factors=COUNT),
    A("lymph-abs", "Bạch cầu lympho #", {"731-0"}, ("lym#", "lymph#"), factors=COUNT),
    A("mono-abs", "Bạch cầu mono #", (), ("mono#",), factors=COUNT),
    A("eos-abs", "Bạch cầu ái toan #", (), ("eos#", "eosin#", "eo#"), factors=COUNT),
    A("baso-abs", "Bạch cầu ái kiềm #", (), ("baso#",), factors=COUNT),
    A("ig-abs", "Bạch cầu non (IG) #", (), ("ig#",), factors=COUNT),
    A("nrbc-abs", "Hồng cầu có nhân (NRBC) #", (), ("nrbc#", "nucleated red blood cell"), factors=COUNT),
    # ---- sinh hoá máu
    A("glucose", "Glucose máu (đường huyết)", {"14749-6", "2345-7", "14771-0", "1558-6", "2339-0"},
      ("glucose", "glu", "duong huyet", "duong mau", "duong huyet luc doi", "glucose luc doi", "fasting glucose"),
      factors=GLU, plausible={"mmol/l": (1, 35), "mg/dl": (35, 600)}),
    A("hba1c", "HbA1c", {"4548-4"}, ("hba1c", "hb a1c", "a1c", "hemoglobin a1c")),
    A("chol", "Cholesterol toàn phần", {"14647-2", "2093-3"},
      ("cholesterol", "cholesterol total", "total cholesterol", "cholesterol toan phan", "chol"),
      factors=CHOL, plausible={"mmol/l": (1, 15), "mg/dl": (50, 500)}),
    A("hdl", "HDL-Cholesterol", {"14646-4", "2085-9"}, ("hdl", "hdl-c", "hdl-cholesterol", "hdl cholesterol"),
      factors=CHOL, plausible={"mmol/l": (0.2, 4), "mg/dl": (10, 150)}),
    A("ldl", "LDL-Cholesterol", {"22748-8", "13457-7", "18262-6"}, ("ldl", "ldl-c", "ldl-cholesterol", "ldl cholesterol"),
      factors=CHOL, plausible={"mmol/l": (0.3, 12), "mg/dl": (15, 450)}),
    A("non-hdl", "Non-HDL Cholesterol", (), ("non-hdl", "non hdl", "non-hdl cholesterol", "non-hdl-c"),
      factors=CHOL, plausible={"mmol/l": (0.3, 12), "mg/dl": (15, 450)}),
    A("tg", "Triglycerid", {"14927-8", "2571-8"}, ("triglycerid", "triglyceride", "triglycerides", "tg"),
      factors=TG, plausible={"mmol/l": (0.1, 15), "mg/dl": (25, 1500)}),
    A("urea", "Ure / BUN", {"22664-7", "3094-0"}, ("ure", "urea", "bun", "bun/urea", "ure mau"),
      factors={"mmol/l": 1}),   # BUN mg/dL và urê mg/dL khác hệ số — xử lý riêng trong convert()
    A("creat", "Creatinin", {"14682-9", "2160-0"}, ("creatinin", "creatinine", "creat", "crea"),
      factors=CREA, plausible={"umol/l": (15, 2000), "mg/dl": (0.1, 20)}),
    A("egfr", "eGFR (độ lọc cầu thận ước tính)", (), ("egfr", "egfr-mdrd", "do loc cau than", "do loc cau than uoc tinh")),
    A("uric", "Acid uric", {"14933-6", "3084-1"}, ("acid uric", "axit uric", "uric acid", "a.uric"),
      factors=URIC, plausible={"umol/l": (60, 1200), "mg/dl": (1, 20)}),
    A("ast", "AST (GOT)", {"1920-8"}, ("ast", "got", "sgot", "asat"), factors=ENZ),
    A("alt", "ALT (GPT)", {"1742-6"}, ("alt", "gpt", "sgpt", "alat"), factors=ENZ),
    A("ggt", "GGT", {"2324-2"}, ("ggt", "gamma gt", "gamma-gt", "gama glutamyl transferase"), factors=ENZ),
    A("crp", "CRP", {"1988-5"}, ("crp", "c-reactive protein", "protein c phan ung"), factors={"mg/l": 1, "mg/dl": 10}),
    A("hs-crp", "CRP siêu nhạy", {"30522-7"}, ("hs-crp", "hscrp", "crp hs", "crp sieu nhay")),
    A("na", "Natri", {"2951-2"}, ("natri", "na", "na+", "sodium", "ion natri")),
    A("k", "Kali", {"2823-3"}, ("kali", "k", "k+", "potassium", "ion kali")),
    A("cl", "Clo", {"2075-0"}, ("clo", "cl", "cl-", "chloride", "ion clorua")),
    A("ca", "Calci toàn phần", {"2000-8", "17861-6"}, ("canxi", "calci", "calcium", "calci toan phan", "canxi toan phan")),
    # calci ion hoá (1,1–1,3 mmol/L) KHÁC calci toàn phần (2,1–2,6 mmol/L) — không vẽ chung
    A("ca-ion", "Calci ion hoá", {"1994-3", "17863-2"}, ("calci ion hoa", "canxi ion hoa", "calci ion", "canxi ion",
                                                        "ion calci", "ion canxi", "ca++", "ica", "ionized calcium")),
    A("tsh", "TSH", {"3016-3"}, ("tsh",)),
    A("ft4", "FT4", {"14920-3", "3024-7"}, ("ft4", "free t4", "t4 tu do")),
    A("ft3", "FT3", {"14928-6", "3051-0"}, ("ft3", "free t3", "t3 tu do")),
    A("vitd", "Vitamin D (25-OH)", {"1989-3"}, ("vitamin d", "vitamin d total", "25-oh vitamin d", "vitamin d toan phan")),
    A("psa", "PSA", {"2857-1"}, ("psa", "psa toan phan", "total psa")),
    A("afp", "AFP", {"1834-1"}, ("afp", "alpha fetoprotein", "alpha-fetoprotein", "afp tumor marker")),
    # ---- viêm gan
    A("hbsag", "HBsAg (kháng nguyên viêm gan B)", {"5196-1"},
      ("hbsag", "hbs ag", "hep b s ag", "khang nguyen vgsv b", "hbsag mien dich", "hbsag mien dich tu dong")),
    A("hbsab", "Anti-HBs (kháng thể viêm gan B)", (),
      ("hbsab", "anti hbs", "anti-hbs", "hep b s ab", "khang the vgsv b", "hbsab dinh luong")),
    A("hbeag", "HBeAg", (), ("hbeag", "hep b e ag", "hbeag mien dich tu dong")),
    A("hcv-ab", "Anti-HCV", {"16128-1"}, ("anti-hcv", "anti hcv", "hcv ab", "hcv antibody", "hep c ab", "hcv ab mien dich tu dong")),
    A("hbv-dna", "HBV DNA (tải lượng virus viêm gan B)", (),
      ("hbv dna", "hbv-dna", "hbv dna quant", "tai luong virus viem gan b", "hbv do tai luong", "hbv tai luong",
       "hbv tai luong real-time pcr", "tai luong hbv", "tai luong virus hbv"),
      factors=VIRAL_HBV),
    # ---- nước tiểu (que thử)
    A("u-sg", "Tỷ trọng nước tiểu", (), ("s.g", "sg", "ty trong", "sp grav", "specific gravity", "ty trong nuoc tieu"), "urine"),
    A("u-ph", "pH nước tiểu", (), ("ph", "ph nuoc tieu"), "urine"),
    A("u-pro", "Protein niệu", (), ("protein", "pro"), "urine"),
    A("u-glu", "Glucose niệu", (), ("glucose", "glu", "gluc"), "urine"),
    A("u-ket", "Ketone niệu", (), ("ketones", "ketone", "ket", "keton"), "urine"),
    A("u-bil", "Bilirubin niệu", (), ("bilirubin", "bil"), "urine"),
    A("u-blood", "Hồng cầu / máu niệu", (), ("blood", "ery", "hong cau", "erythrocytes"), "urine"),
    A("u-nit", "Nitrit niệu", (), ("nitrite", "nitrit", "nit"), "urine"),
    A("u-leu", "Bạch cầu niệu", (), ("leukocytes", "leu", "leuk est", "bach cau", "leukocyte esterase"), "urine"),
    A("u-ubg", "Urobilinogen niệu", (), ("urobilinogen", "ubg", "uro"), "urine"),
    A("u-asc", "Ascorbic acid niệu", (), ("ascorbic acid", "vitamin c"), "urine"),
    A("u-color", "Màu nước tiểu", (), ("color", "colour", "mau sac"), "urine"),
    A("u-clarity", "Độ trong nước tiểu", (), ("clarity", "do trong", "do duc"), "urine"),
    # ---- đông máu (tên đầy đủ trước: "tỷ lệ prothrombin (pt)" là %, không phải giây)
    A("pt", "PT (thời gian prothrombin)", {"5902-2"}, ("pt", "pt (giay)", "thoi gian prothrombin", "thoi gian prothrombin (pt)",
                                                      "prothrombin time", "tq", "pt-s")),
    A("pt-ctrl", "PT chứng", (), ("pt chung", "pt (chung)", "pt control")),
    A("pt-pct", "Tỷ lệ prothrombin (%)", {"5894-1"}, ("ty le prothrombin (pt)", "ty le prothrombin", "pt%", "pt %",
                                                      "prothrombin activity", "ty le pt")),
    A("pt-ratio", "PT bệnh / PT chứng", (), ("ty le pt benh/pt chung", "pt (bn)/pt (chung)", "pt benh/pt chung", "pt ratio")),
    A("inr", "INR", {"6301-6", "34714-6"}, ("inr", "pt-inr", "pt inr")),
    A("aptt", "APTT", {"3173-2", "14979-9"}, ("aptt", "aptt (giay)", "tck", "thoi gian thromboplastin tung phan hoat hoa (aptt)",
                                            "thoi gian thromboplastin mot phan hoat hoa (aptt)",
                                            "thoi gian thromboplastin tung phan hoat hoa", "activated partial thromboplastin time")),
    A("aptt-ctrl", "APTT chứng", (), ("aptt chung", "aptt (chung)", "aptt control")),
    A("aptt-ratio", "APTT bệnh / APTT chứng", (), ("aptt (bn)/aptt (chung)", "ty le aptt benh/aptt chung", "aptt benh/aptt chung",
                                                     "aptt ratio", "aptt bn/chung")),
    A("fibrinogen", "Fibrinogen", {"3255-7"}, ("fibrinogen",)),
    # ---- nhóm máu
    A("abo", "Nhóm máu ABO", {"883-9"}, ("nhom mau abo", "nhom mau he abo", "abo", "nhom mau")),
    A("rhd", "Nhóm máu Rh(D)", {"10331-7"}, ("nhom mau rh", "nhom mau rhd", "nhom mau rh (d)", "rh (d)", "rhd", "rh")),
    # ---- bệnh lây truyền
    A("hiv", "HIV Ag/Ab", (), ("hiv ag/ab", "hiv ag/ab combo", "hiv ag/ab mien dich tu dong", "hiv", "hiv 1/2", "hiv ab",
                               "hiv combo")),
    A("syphilis", "Giang mai (kháng thể Treponema)", (), ("syphilis", "giang mai", "treponema pallidum",
                                                           "treponema pallidum mien dich tu dong", "syphilis test nhanh", "tpha")),
    # ---- khác
    A("afb", "Soi đờm tìm AFB (nhuộm Ziehl)", (), ("afb truc tiep nhuom ziehl", "afb", "afb dam", "soi dam afb")),
    A("head-circ", "Vòng đầu", (), ("vong dau", "vong dau luc sinh", "head circumference")),
    # ---- mẫu sinh dục (chỉ nhận khi tên / nhóm có dấu hiệu soi tươi, dịch âm đạo, cổ tử cung — xem identify)
    A("vag-wbc", "Bạch cầu (soi tươi)", (), ("bach cau",), "genital"),
    A("vag-epi", "Tế bào biểu mô (soi tươi)", (), ("te bao", "te bao bieu mo", "te bao bieu mo am dao"), "genital"),
    A("vag-rbc", "Hồng cầu (soi tươi)", (), ("hong cau",), "genital"),
    A("vag-yeast", "Nấm (soi tươi)", (), ("nam", "nam men", "candida"), "genital"),
    A("vag-tricho", "Trichomonas vaginalis", (), ("trichomonas vaginalis", "trichomonas"), "genital"),
    A("vag-mixed", "Tạp trùng (soi tươi)", (), ("tap trung",), "genital"),
    A("vag-clue", "Clue cells", (), ("clue cells", "clue cell", "te bao clue"), "genital"),
    A("vag-lacto", "Lactobacillus (soi tươi)", (), ("lactobacillus",), "genital"),
    A("vag-gpr", "Trực khuẩn Gram (+)", (), ("truc khuan gram duong",), "genital"),
    A("vag-gnr", "Trực khuẩn Gram (−)", (), ("truc khuan gram am",), "genital"),
    A("vag-gpc", "Cầu khuẩn Gram (+)", (), ("cau khuan gram duong",), "genital"),
    A("vag-gnd", "Song cầu Gram (−)", (), ("song cau gram am",), "genital"),
    A("pap", "Pap smear (tế bào học cổ tử cung)", (), ("pap smear", "pap", "te bao hoc co tu cung", "thinprep",
                                                      "pap smear liqui-prep", "liqui-prep"), "genital"),
]

BY_ID = {a.id: a for a in ANALYTES}
_BY_CODE: dict[str, Analyte] = {c: a for a in ANALYTES for c in a.codes}
_ALIAS: dict[tuple[str, str], Analyte] = {}
for _a in ANALYTES:
    for _al in _a.aliases:
        _ALIAS.setdefault((_a.specimen, _al), _a)

# tên mơ hồ giữa % và số lượng: chọn theo đơn vị
_PCT_OR_ABS = {"neutrophil": ("neut-pct", "neut-abs"), "neutrophils": ("neut-pct", "neut-abs"),
               "lymphocyte": ("lymph-pct", "lymph-abs"), "lymphocytes": ("lymph-pct", "lymph-abs"),
               "monocyte": ("mono-pct", "mono-abs"), "monocytes": ("mono-pct", "mono-abs"),
               "eosinophil": ("eos-pct", "eos-abs"), "eosinophils": ("eos-pct", "eos-abs"),
               "basophil": ("baso-pct", "baso-abs"), "basophils": ("baso-pct", "baso-abs"),
               "immature granulocytes": ("ig-pct", "ig-abs"), "neu": ("neut-pct", "neut-abs"),
               "lym": ("lymph-pct", "lymph-abs"), "mono": ("mono-pct", "mono-abs"), "eos": ("eos-pct", "eos-abs"),
               "baso": ("baso-pct", "baso-abs"), "nrbc": ("nrbc-pct", "nrbc-abs")}

URINE_HINT = re.compile(r"(-ua\b|\bnieu\b|nuoc tieu|\burine\b|urinalysis)")
# mẫu không phải máu/nước tiểu (soi tươi dịch âm đạo, Pap…): "Bạch cầu +++", "Hồng cầu -" ở đây KHÔNG phải WBC/RBC
OTHER_SPECIMEN_HINT = re.compile(r"(soi tuoi|am dao|dich tiet|khi hu|huyet trang|vaginal|cervical|\bpap\b|co tu cung)")
QUALITATIVE = re.compile(r"^(neg|negative|pos|positive|am tinh|duong tinh|norm|normal|trace|vet|\d\+|\+{1,4}|binh thuong)", re.I)
PREFIX = re.compile(r"^(dinh luong|do hoat do|xet nghiem|xn|dinh tinh|test nhanh)\s+")
BRACKETS = re.compile(r"\[[^\]]*\]|\((?:mau|huyet thanh|huyet tuong|serum|plasma|blood|mau toan phan)\)")


def norm_unit(unit: str | None) -> str:
    u = (unit or "").replace("µ", "u").replace("μ", "u").replace(" ", "").lower()
    return {"umol/l": "umol/l", "mmol/l": "mmol/l", "mg/dl": "mg/dl", "k/µl": "k/ul"}.get(u, u)


def norm(name: str | None) -> str:
    n = fold(name)
    n = BRACKETS.sub(" ", n)
    n = PREFIX.sub("", n)
    n = re.sub(r"\s*-\s*ua\b", "", n)                       # BILIRUBIN-UA → bilirubin (đã ghi nhận là nước tiểu)
    n = re.sub(r"\s+(nieu|nuoc tieu)$", "", n)              # "Glucose niệu" → glucose
    n = re.sub(r"\s*-\s*", "-", n)
    n = re.sub(r"\s*/\s*", "/", n)
    n = re.sub(r"\s*\(\s*", " (", n).replace(" )", ")")
    n = re.sub(r"^([%#])\s*([a-z]+)$", r"\2\1", n)          # "%NEUT" / "#LYMPH" (BV Truyền máu Huyết học) → neut% / lymph#
    n = re.sub(r"^([a-z]+)\s+([%#])$", r"\1\2", n)          # "NEU %" → neu%
    n = re.sub(r"\s*\([^)]*$", "", n)                       # ngoặc mở bị cắt dòng: "ggt (gama" → ggt
    return re.sub(r"\s+", " ", n).strip(" :.*")


def _candidates(n: str) -> list[str]:
    """Tên nguyên, rồi từng vế: 'plt/tieu cau' → plt, tieu cau; 'ast (got)' → ast, got; 'hbsab (khang the vgsv b)' → …"""
    out = [n]
    base = re.sub(r"\s*\(.*?\)\s*", " ", n).strip()
    inner = re.findall(r"\((.*?)\)", n)
    for p in [base, *inner, *re.split(r"[/,;]| - ", n), *re.split(r"[/,;]", base)]:
        p = p.strip(" -:")
        if p and p not in out:
            out.append(p)
    for p in list(out):       # "hbv dna (tai luong ...)" → "hbv dna"; "egfr-mdrd (...)" đã có base
        w = p.split(" ")
        if len(w) > 2:
            for k in (2, 1):
                q = " ".join(w[:k])
                if q not in out:
                    out.append(q)
    return out


# tên nước tiểu trùng với tên xét nghiệm máu — chỉ là nước tiểu khi có dấu hiệu nước tiểu / kết quả định tính
URINE_AMBIGUOUS = {"protein", "pro", "glucose", "glu", "gluc", "bilirubin", "bil", "blood", "ery", "hong cau",
                   "erythrocytes", "bach cau", "leukocytes", "leu"}


def _urine_context(o: dict) -> tuple[bool, bool]:
    """(chắc chắn là nước tiểu, kết quả định tính kiểu que thử)."""
    strong = bool(URINE_HINT.search(fold(o.get("name"))) or URINE_HINT.search(fold(o.get("note"))))
    v = o.get("value")
    weak = isinstance(v, str) and bool(QUALITATIVE.match(fold(v)))
    return strong, weak


def identify(o: dict) -> Analyte | None:
    """Chỉ số chuẩn của một bản ghi đã rút gọn (compact.observation), hoặc None nếu không chắc."""
    if o.get("category") == "vital-signs":
        return None
    n = norm(o.get("name"))
    unit = norm_unit((o.get("value") or {}).get("unit") if isinstance(o.get("value"), dict) else None)
    code = o.get("code")
    # trước cả mã: phiếu đã nhập trước đây có thể mang nhầm mã máu (vd "Bạch cầu" soi tươi → 6690-2). Mẫu sinh dục
    # chỉ nhận chỉ số sinh dục (soi tươi, Pap), không bao giờ là bạch cầu / hồng cầu máu.
    if OTHER_SPECIMEN_HINT.search(fold(o.get("name"))) or OTHER_SPECIMEN_HINT.search(fold(o.get("note"))):
        return _genital(o.get("name"))
    if code and code in _BY_CODE:
        a = _BY_CODE[code]
        # dữ liệu cũ: RDW-SD (fL) từng bị gán nhầm mã RDW-CV 788-0
        if a.id == "rdw-cv" and (unit == "fl" or re.search(r"\bsd\b|rdw-sd", n)):
            return BY_ID["rdw-sd"]
        return a
    if not n:
        return None
    strong, weak = _urine_context(o)
    cands = _candidates(n)
    for i, c in enumerate(cands):
        whole = i == 0 or c == cands[0].split(" (")[0]
        if strong:                      # đã chắc là nước tiểu: chỉ nhận chỉ số nước tiểu
            if ("urine", c) in _ALIAS:
                return _ALIAS[("urine", c)]
            continue
        if c in _PCT_OR_ABS:
            pct, abs_ = _PCT_OR_ABS[c]
            return BY_ID[pct if unit == "%" or c.endswith("%") else abs_]
        if ("urine", c) in _ALIAS and (weak or (c not in URINE_AMBIGUOUS and ("blood", c) not in _ALIAS and whole)):
            return _ALIAS[("urine", c)]
        if ("blood", c) in _ALIAS:
            return _ALIAS[("blood", c)]
    return None


def _genital_core(name: str | None) -> str:
    """'Soi dịch âm đạo – Bạch cầu' / 'Bạch cầu (soi tươi)' → 'bach cau'; 'Trực khuẩn Gram (+)' → 'truc khuan gram duong'."""
    f = norm(name)
    f = re.sub(r"\(\s*\+\s*\)", " duong", f)
    f = re.sub(r"\(\s*-\s*\)", " am", f)
    f = re.sub(r"soi (dich am dao|tuoi)( dich am dao)?|xet nghiem dich am dao", " ", f)
    f = re.sub(r"[()–—:\-]", " ", f)
    return " ".join(f.split())


def _genital(name: str | None) -> Analyte | None:
    for c in [*_candidates(norm(name)), _genital_core(name)]:
        if ("genital", c) in _ALIAS:
            return _ALIAS[("genital", c)]
    return None


def key(o: dict) -> str:
    """Khoá gom nhóm: chỉ số chuẩn nếu nhận ra, không thì như cũ (mã hoặc tên bỏ dấu)."""
    a = identify(o)
    return a.id if a else (o.get("code") or fold(o.get("name")) or "?")


def display_name(o: dict) -> str | None:
    a = identify(o)
    return a.name if a else o.get("name")


def matches(o: dict, test: str) -> bool:
    """`test` (mã, khoá chuẩn, hoặc một phần tên) có trỏ tới bản ghi này không."""
    t = fold(test)
    if test == o.get("code") or t == key(o):
        return True
    a = identify(o)
    hay = [fold(o.get("name"))] + ([fold(a.name), *a.aliases, a.id] if a else [])
    return any(t and t in h for h in hay) or (a is not None and norm(test) in a.aliases)


def _guess_unit(a: Analyte, value: float) -> str | None:
    hits = [u for u, (lo, hi) in a.plausible.items() if lo <= value <= hi]
    return hits[0] if len(hits) == 1 else None


def unit_of(o: dict, a: Analyte | None = None) -> str | None:
    v = o.get("value")
    if not isinstance(v, dict):
        return None
    u = norm_unit(v.get("unit"))
    a = a or identify(o)
    if not u and a and isinstance(v.get("value"), (int, float)):
        u = _guess_unit(a, float(v["value"])) or ""
    return u or None


def convert(o: dict, to_unit: str | None) -> float | None:
    """Giá trị số của bản ghi, đổi sang `to_unit` (đơn vị đã chuẩn hoá). None nếu không đổi được."""
    v = o.get("value")
    if not isinstance(v, dict) or not isinstance(v.get("value"), (int, float)):
        return None
    x = float(v["value"])
    a = identify(o)
    src = unit_of(o, a)
    if not to_unit or src == to_unit or a is None:
        return x if (not to_unit or src == to_unit or src is None) else None
    if a.id == "urea":
        to_mmol = {"mmol/l": 1.0, "mg/dl": 0.357 if "bun" in fold(o.get("name")) and "ure" not in fold(o.get("name")) else 0.1665}
        f_src = to_mmol.get(src or "")
        f_dst = {"mmol/l": 1.0}.get(to_unit)
        if f_dst is None and to_unit == "mg/dl":
            f_dst = 0.1665
    else:
        f_src, f_dst = a.factors.get(src or ""), a.factors.get(to_unit)
    if f_src is None or f_dst is None:
        return None
    return x * f_src / f_dst


def series_unit(observations: list[dict]) -> str | None:
    """Đơn vị của lần đo mới nhất có đơn vị (danh sách mới → cũ) — cả chuỗi đổi về đơn vị này để ngưỡng tham
    chiếu của lần mới nhất vẫn đúng."""
    for o in observations:
        u = unit_of(o)
        if u:
            return u
    return None


# chỉ số trải nhiều bậc độ lớn (tải lượng virus: hàng triệu → không phát hiện) → biểu đồ trục log
LOG_SCALE = {"hbv-dna"}
UNDETECTED = re.compile(r"(duoi nguong|khong phat hien|undetect|not detected|target not|^am tinh|^negative|^neg\b)")


def undetected(o: dict) -> bool:
    """Kết quả định tính "dưới ngưỡng phát hiện / không phát hiện" của chỉ số định lượng (tải lượng virus)."""
    v = o.get("value")
    return isinstance(v, str) and bool(UNDETECTED.search(fold(v)))


def unit_label(o: dict) -> str | None:
    v = o.get("value")
    return v.get("unit") if isinstance(v, dict) else None
