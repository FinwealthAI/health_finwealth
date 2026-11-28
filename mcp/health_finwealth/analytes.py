"""Chỉ số chuẩn: nhận ra CÙNG MỘT xét nghiệm dù mỗi nơi đặt tên / dùng đơn vị khác nhau.

Phiếu Việt Nam ghi cùng một chỉ số theo nhiều kiểu ("HEP B S AB", "HBsAb (Kháng thể VGSV B)", "Anti HBs",
"HBsAb định lượng"…), có nơi mmol/L có nơi mg/dL (nên mang hai mã LOINC khác nhau), nhiều dòng không có mã.
Gom theo `code or name` sẽ cắt một chuỗi theo dõi thành nhiều mảnh. Module này gán mỗi bản ghi một khoá chỉ số
chuẩn LÚC ĐỌC (không sửa dữ liệu đã lưu) và quy đổi đơn vị trong cùng một chuỗi.

Đây là danh mục DUY NHẤT của hệ thống: bước nhập phiếu gán mã LOINC theo đúng danh mục này (`loinc_for`), mọi trang,
ô theo dõi và MCP gom chuỗi theo nó (`key`). Chỉ số sinh tồn (huyết áp, cân nặng…) ở `VITALS`.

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
from functools import lru_cache

from . import labvalues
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
    # mã gán LÚC NHẬP PHIẾU: (mã cho đơn vị mol / mặc định, mã cho đơn vị khối lượng hoặc None). None = không gán mã
    loinc: tuple | None = None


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


def A(id, name, codes=(), aliases=(), specimen="blood", factors=None, plausible=None, loinc=None):
    codes = frozenset(codes) | frozenset(c for c in (loinc or ()) if c)
    return Analyte(id, name, codes, tuple(aliases), specimen, factors or {}, plausible or {}, loinc)


ANALYTES: list[Analyte] = [
    # ---- huyết học
    A("wbc", "Bạch cầu (WBC)", (), ("wbc", "bach cau", "white blood cell", "white blood cell (wbc)", "so luong bach cau"), factors=COUNT,
      loinc=("6690-2", None)),
    A("rbc", "Hồng cầu (RBC)", (), ("rbc", "hong cau", "red blood cell", "erythrocytes", "so luong hong cau"), factors=RBC_U,
      loinc=("789-8", None)),
    A("hgb", "Huyết sắc tố (HGB)", (), ("hgb", "hb", "hemoglobin", "huyet sac to", "luong huyet sac to"),
      factors={"g/dl": 1, "g/l": 0.1}, loinc=("718-7", None)),
    A("hct", "Hematocrit (HCT)", (), ("hct", "hematocrit", "the tich khoi hong cau"), factors={"%": 1, "l/l": 100},
      loinc=("4544-3", None)),
    A("mcv", "MCV", (), ("mcv", "the tich trung binh hong cau"), loinc=("787-2", None)),
    A("mch", "MCH", (), ("mch", "luong hst trung binh hong cau"), loinc=("785-6", None)),
    A("mchc", "MCHC", (), ("mchc", "nong do hst trung binh hong cau"), factors={"g/dl": 1, "g/l": 0.1}, loinc=("786-4", None)),
    A("rdw-cv", "RDW-CV", (), ("rdw", "rdw-cv", "rdw cv", "do phan bo kich thuoc hong cau-cv"), loinc=("788-0", None)),
    A("rdw-sd", "RDW-SD", (), ("rdw-sd", "rdw sd", "do phan bo kich thuoc hong cau-sd"), loinc=("21000-5", None)),
    A("plt", "Tiểu cầu (PLT)", (), ("plt", "tieu cau", "platelet", "platelets", "so luong tieu cau"), factors=COUNT,
      loinc=("777-3", None)),
    A("mpv", "MPV", (), ("mpv", "the tich trung binh tieu cau"), loinc=("32623-1", None)),
    A("pdw", "PDW", (), ("pdw",)),
    A("pct-plt", "PCT (Plateletcrit)", (), ("pct", "plateletcrit")),
    A("p-lcr", "P-LCR", (), ("p-lcr", "plcr")),
    A("neut-pct", "Bạch cầu trung tính %", (), ("neu%", "neut%", "%neu", "neutrophils %", "trung tinh %", "bach cau trung tinh %"),
      factors=PCT, loinc=("770-8", None)),
    A("lymph-pct", "Bạch cầu lympho %", (), ("lym%", "lymph%", "%lym", "lymphocytes %", "lympho %", "bach cau lympho %"),
      factors=PCT, loinc=("736-9", None)),
    A("mono-pct", "Bạch cầu mono %", (), ("mono%", "%mono"), factors=PCT, loinc=("5905-5", None)),
    A("eos-pct", "Bạch cầu ái toan %", (), ("eos%", "eosin%", "eo%"), factors=PCT, loinc=("713-8", None)),
    A("baso-pct", "Bạch cầu ái kiềm %", (), ("baso%",), factors=PCT, loinc=("706-2", None)),
    A("ig-pct", "Bạch cầu non (IG) %", (), ("ig%", "immature granulocytes %"), factors=PCT),
    A("nrbc-pct", "Hồng cầu có nhân (NRBC) %", (), ("nrbc%", "nucleated red blood cell %"), factors=PCT),
    A("neut-abs", "Bạch cầu trung tính #", (), ("neu#", "neut#"), factors=COUNT, loinc=("751-8", None)),
    A("lymph-abs", "Bạch cầu lympho #", (), ("lym#", "lymph#"), factors=COUNT, loinc=("731-0", None)),
    A("mono-abs", "Bạch cầu mono #", (), ("mono#",), factors=COUNT),
    A("eos-abs", "Bạch cầu ái toan #", (), ("eos#", "eosin#", "eo#"), factors=COUNT),
    A("baso-abs", "Bạch cầu ái kiềm #", (), ("baso#",), factors=COUNT),
    A("ig-abs", "Bạch cầu non (IG) #", (), ("ig#",), factors=COUNT),
    A("nrbc-abs", "Hồng cầu có nhân (NRBC) #", (), ("nrbc#", "nucleated red blood cell"), factors=COUNT),
    # ---- sinh hoá máu
    A("glucose", "Glucose máu (đường huyết)", {"14749-6", "2345-7", "14771-0", "1558-6", "2339-0"},
      ("glucose", "glu", "duong huyet", "duong mau", "duong huyet luc doi", "glucose luc doi", "fasting glucose",
       "glucose mau", "glucose huyet tuong"),
      factors=GLU, plausible={"mmol/l": (1, 35), "mg/dl": (35, 600)}, loinc=("14749-6", "2345-7")),
    A("hba1c", "HbA1c", (), ("hba1c", "hb a1c", "a1c", "hemoglobin a1c"), loinc=("4548-4", None)),
    A("chol", "Cholesterol toàn phần", {"14647-2", "2093-3"},
      ("cholesterol", "cholesterol total", "total cholesterol", "cholesterol toan phan", "chol", "cholesterol tp"),
      factors=CHOL, plausible={"mmol/l": (1, 15), "mg/dl": (50, 500)}, loinc=("14647-2", "2093-3")),
    A("hdl", "HDL-Cholesterol", (), ("hdl", "hdl-c", "hdl-cholesterol", "hdl cholesterol", "hdl c", "hdl-cho"),
      factors=CHOL, plausible={"mmol/l": (0.2, 4), "mg/dl": (10, 150)}, loinc=("14646-4", "2085-9")),
    A("ldl", "LDL-Cholesterol", {"18262-6"}, ("ldl", "ldl-c", "ldl-cholesterol", "ldl cholesterol", "ldl c", "ldl-cho"),
      factors=CHOL, plausible={"mmol/l": (0.3, 12), "mg/dl": (15, 450)}, loinc=("22748-8", "13457-7")),
    A("non-hdl", "Non-HDL Cholesterol", (), ("non-hdl", "non hdl", "non-hdl cholesterol", "non-hdl-c"),
      factors=CHOL, plausible={"mmol/l": (0.3, 12), "mg/dl": (15, 450)}),
    A("tg", "Triglycerid", (), ("triglycerid", "triglyceride", "triglycerides", "tg"),
      factors=TG, plausible={"mmol/l": (0.1, 15), "mg/dl": (25, 1500)}, loinc=("14927-8", "2571-8")),
    A("urea", "Ure / BUN", (), ("ure", "urea", "bun", "bun/urea", "ure mau"),
      factors={"mmol/l": 1}, loinc=("22664-7", "3094-0")),   # BUN mg/dL và urê mg/dL khác hệ số — xử lý riêng trong convert()
    A("creat", "Creatinin", (), ("creatinin", "creatinine", "creat", "crea", "creatinin mau", "creatinine mau"),
      factors=CREA, plausible={"umol/l": (15, 2000), "mg/dl": (0.1, 20)}, loinc=("14682-9", "2160-0")),
    A("egfr", "eGFR (độ lọc cầu thận ước tính)", (), ("egfr", "egfr-mdrd", "do loc cau than", "do loc cau than uoc tinh")),
    A("uric", "Acid uric", (), ("acid uric", "axit uric", "uric acid", "a.uric", "urate"),
      factors=URIC, plausible={"umol/l": (60, 1200), "mg/dl": (1, 20)}, loinc=("14933-6", "3084-1")),
    A("ast", "AST (GOT)", (), ("ast", "got", "sgot", "asat"), factors=ENZ, loinc=("1920-8", None)),
    A("alt", "ALT (GPT)", (), ("alt", "gpt", "sgpt", "alat"), factors=ENZ, loinc=("1742-6", None)),
    A("ggt", "GGT", (), ("ggt", "gamma gt", "gamma-gt", "gama glutamyl transferase", "g-gt"), factors=ENZ,
      loinc=("2324-2", None)),
    A("bili-t", "Bilirubin toàn phần", (), ("bilirubin toan phan", "bilirubin tp", "bilirubin total", "total bilirubin"),
      loinc=("14631-6", "1975-2")),
    A("bili-d", "Bilirubin trực tiếp", (), ("bilirubin truc tiep", "bilirubin tt", "bilirubin direct", "direct bilirubin"),
      loinc=("14629-0", "1968-7")),
    A("albumin", "Albumin", (), ("albumin", "albumin mau"), loinc=("1751-7", None)),
    A("protein-t", "Protein toàn phần", (), ("protein toan phan", "protein tp", "total protein", "protein mau"),
      loinc=("2885-2", None)),
    A("crp", "CRP", (), ("crp", "c-reactive protein", "protein c phan ung"), factors={"mg/l": 1, "mg/dl": 10},
      loinc=("1988-5", None)),
    A("hs-crp", "CRP siêu nhạy", (), ("hs-crp", "hscrp", "crp hs", "crp sieu nhay"), loinc=("30522-7", None)),
    A("na", "Natri", (), ("natri", "na", "na+", "sodium", "ion natri"), loinc=("2951-2", None)),
    A("k", "Kali", (), ("kali", "k", "k+", "potassium", "ion kali"), loinc=("2823-3", None)),
    A("cl", "Clo", (), ("clo", "cl", "cl-", "chloride", "ion clorua"), loinc=("2075-0", None)),
    A("ca", "Calci toàn phần", (), ("canxi", "calci", "calcium", "calci toan phan", "canxi toan phan", "ca toan phan"),
      loinc=("2000-8", "17861-6")),
    # calci ion hoá (1,1–1,3 mmol/L) KHÁC calci toàn phần (2,1–2,6 mmol/L) — không vẽ chung
    A("ca-ion", "Calci ion hoá", {"1994-3", "17863-2"}, ("calci ion hoa", "canxi ion hoa", "calci ion", "canxi ion",
                                                        "ion calci", "ion canxi", "ca++", "ica", "ionized calcium")),
    A("tsh", "TSH", (), ("tsh",), loinc=("3016-3", None)),
    A("ft4", "FT4", (), ("ft4", "free t4", "t4 tu do"), loinc=("14920-3", "3024-7")),
    A("ft3", "FT3", (), ("ft3", "free t3", "t3 tu do"), loinc=("14928-6", "3051-0")),
    A("vitd", "Vitamin D (25-OH)", (), ("vitamin d", "vitamin d total", "25-oh vitamin d", "vitamin d toan phan", "25(oh)d",
                                          "vitamin d3", "25 oh vitamin d"), loinc=("1989-3", None)),
    A("psa", "PSA", (), ("psa", "psa toan phan", "total psa", "tpsa"), loinc=("2857-1", None)),
    A("afp", "AFP", (), ("afp", "alpha fetoprotein", "alpha-fetoprotein", "afp tumor marker"), loinc=("1834-1", None)),
    A("cea", "CEA", (), ("cea",), loinc=("2039-6", None)),
    A("ferritin", "Ferritin", (), ("ferritin",), loinc=("2276-4", None)),
    A("iron", "Sắt huyết thanh", (), ("sat huyet thanh", "sat", "iron", "fe"), loinc=("14798-3", "2498-4")),
    # ---- viêm gan
    A("hbsag", "HBsAg (kháng nguyên viêm gan B)", (),
      ("hbsag", "hbs ag", "hep b s ag", "khang nguyen vgsv b", "hbsag mien dich", "hbsag mien dich tu dong"),
      loinc=("5196-1", None)),
    A("hbsab", "Anti-HBs (kháng thể viêm gan B)", (),
      ("hbsab", "anti hbs", "anti-hbs", "hep b s ab", "khang the vgsv b", "hbsab dinh luong")),
    A("hbeag", "HBeAg", (), ("hbeag", "hep b e ag", "hbeag mien dich tu dong")),
    A("hcv-ab", "Anti-HCV", (), ("anti-hcv", "anti hcv", "hcv ab", "hcv antibody", "hep c ab", "hcv ab mien dich tu dong"),
      loinc=("16128-1", None)),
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
    A("abo", "Nhóm máu ABO", {"883-9"}, ("nhom mau abo", "nhom mau he abo", "abo", "nhom mau", "blood group", "blood type",
                                         "abo group")),
    A("rhd", "Nhóm máu Rh(D)", {"10331-7"}, ("nhom mau rh", "nhom mau rhd", "nhom mau rh (d)", "rh (d)", "rhd", "rh",
                                             "rh factor", "rh type")),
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
_ALIAS: dict[tuple[str, str], Analyte] = {}   # (mẫu, tên đã chuẩn hoá bằng norm()) → chỉ số; tên được chuẩn hoá cùng cách

# tên mơ hồ giữa % và số lượng: chọn theo đơn vị
_PCT_OR_ABS = {"neutrophil": ("neut-pct", "neut-abs"), "neutrophils": ("neut-pct", "neut-abs"),
               "lymphocyte": ("lymph-pct", "lymph-abs"), "lymphocytes": ("lymph-pct", "lymph-abs"),
               "monocyte": ("mono-pct", "mono-abs"), "monocytes": ("mono-pct", "mono-abs"),
               "eosinophil": ("eos-pct", "eos-abs"), "eosinophils": ("eos-pct", "eos-abs"),
               "basophil": ("baso-pct", "baso-abs"), "basophils": ("baso-pct", "baso-abs"),
               "immature granulocytes": ("ig-pct", "ig-abs"), "neu": ("neut-pct", "neut-abs"),
               "lym": ("lymph-pct", "lymph-abs"), "mono": ("mono-pct", "mono-abs"), "eos": ("eos-pct", "eos-abs"),
               "baso": ("baso-pct", "baso-abs"), "nrbc": ("nrbc-pct", "nrbc-abs")}

URINE_HINT = re.compile(r"(-ua\b|\bnieu\b|nuoc tieu|\burine\b|urinalysis|10 thong so)")
# mẫu không phải máu/nước tiểu (soi tươi dịch âm đạo, Pap…): "Bạch cầu +++", "Hồng cầu -" ở đây KHÔNG phải WBC/RBC
OTHER_SPECIMEN_HINT = re.compile(r"(soi tuoi|am dao|dich tiet|khi hu|huyet trang|vaginal|cervical|\bpap\b|co tu cung)")
PREFIX = re.compile(r"^(dinh luong|do hoat do|xet nghiem|xn|dinh tinh|test nhanh)\s+")
BRACKETS = re.compile(r"\[[^\]]*\]|\((?:mau|huyet thanh|huyet tuong|serum|plasma|blood|mau toan phan)\)")


def norm_unit(unit: str | None) -> str:
    u = (unit or "").replace("µ", "u").replace("μ", "u").replace(" ", "").lower()
    return {"umol/l": "umol/l", "mmol/l": "mmol/l", "mg/dl": "mg/dl", "k/µl": "k/ul"}.get(u, u)


@lru_cache(maxsize=16384)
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


for _a in ANALYTES:
    for _al in _a.aliases:
        _ALIAS.setdefault((_a.specimen, norm(_al)), _a)


def _candidates(n: str) -> list[str]:
    """Tên nguyên, rồi từng vế: 'plt/tieu cau' → plt, tieu cau; 'ast (got)' → ast, got; 'hbsab (khang the vgsv b)' → …"""
    out = [n]
    base = re.sub(r"\s*\(.*?\)\s*", " ", n).strip()
    inner = re.findall(r"\((.*?)\)", n)
    for p in [base, *inner, *re.split(r"[/,;:]| - ", n), *re.split(r"[/,;:]", base)]:
        p = p.strip(" -:")
        if p and p not in out:
            out.append(p)
    # "hba1c-mau toan phan", "glucose-luc doi": phần sau gạch là CHÚ THÍCH (có khoảng trắng, hoặc là chữ dài không số)
    # → thử phần trước gạch. Gạch dính liền mã ("afp-l3", "rdw-sd", "non-hdl") là một phần của TÊN, không cắt.
    head, sep, tail = re.split(r"[(:]", n)[0].partition("-")
    tail = tail.strip()
    if sep and head.strip() and (" " in tail or (len(tail) >= 4 and not re.search(r"\d", tail))) \
            and head.strip() not in out:
        out.append(head.strip())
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
    weak = isinstance(v, str) and bool(labvalues.QUALITATIVE.match(fold(v)))
    return strong, weak


def identify(o: dict) -> Analyte | None:
    """Chỉ số chuẩn của một bản ghi đã rút gọn (compact.observation), hoặc None nếu không chắc.

    Ghi nhớ theo ĐÚNG những gì việc nhận diện đọc (loại, tên, mã, ghi chú, đơn vị / chữ kết quả): một trang gọi hàng chục
    nghìn lần với vài trăm bộ khác nhau. Kết quả (Analyte) bất biến nên dùng chung an toàn; khoá lạ → tính như cũ."""
    v = o.get("value")
    vk = ("d", v.get("unit")) if isinstance(v, dict) else ("s", v) if isinstance(v, str) else ("o", None)
    try:
        return _identify_key(o.get("category"), o.get("name"), o.get("code"), o.get("note"), vk)
    except TypeError:   # giá trị không băm được (dữ liệu lạ) → không ghi nhớ
        return _identify(o)


@lru_cache(maxsize=16384)
def _identify_key(category, name, code, note, vk) -> Analyte | None:
    value = {"unit": vk[1]} if vk[0] == "d" else vk[1] if vk[0] == "s" else None
    return _identify({"category": category, "name": name, "code": code, "note": note, "value": value})


def _identify(o: dict) -> Analyte | None:
    if o.get("category") == "vital-signs":
        return None
    n = norm(o.get("name"))
    unit = norm_unit((o.get("value") or {}).get("unit") if isinstance(o.get("value"), dict) else None)
    code = o.get("code")
    # trước cả mã: phiếu đã nhập trước đây có thể mang nhầm mã máu (vd "Bạch cầu" soi tươi → 6690-2). Mẫu sinh dục
    # chỉ nhận chỉ số sinh dục (soi tươi, Pap), không bao giờ là bạch cầu / hồng cầu máu.
    if OTHER_SPECIMEN_HINT.search(fold(o.get("name"))) or OTHER_SPECIMEN_HINT.search(fold(o.get("note"))):
        return _genital(o.get("name"))
    a = _BY_CODE.get(code) if code else None
    if a is None and n:
        a = _by_name(o, n, unit)
    # RDW-SD (fL) hay bị ghi chung tên "RDW" / gán nhầm mã RDW-CV 788-0 (dữ liệu cũ)
    if a is not None and a.id == "rdw-cv" and (unit == "fl" or re.search(r"\bsd\b|rdw-sd", n)):
        return BY_ID["rdw-sd"]
    return a


def _by_name(o: dict, n: str, unit: str) -> Analyte | None:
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
    return any(t and t in h for h in hay) or (a is not None and _ALIAS.get((a.specimen, norm(test))) is a)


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


def undetected(o: dict) -> bool:
    """Kết quả "dưới ngưỡng phát hiện / không phát hiện" của chỉ số định lượng (tải lượng virus): dạng chữ
    ("Dưới ngưỡng phát hiện", "Âm tính"…) hoặc dạng số có dấu `<` / `≤` (vd `< 20 IU/mL`)."""
    v = o.get("value")
    if isinstance(v, str):
        return bool(labvalues.UNDETECTED.search(fold(v)))
    return isinstance(v, dict) and v.get("comparator") in ("<", "<=")


def unit_label(o: dict) -> str | None:
    """Đơn vị nguyên văn trên phiếu (khác unit_of: đã chuẩn hoá để so sánh / quy đổi)."""
    return labvalues.unit(o.get("value"))


# ------------------------------------------------------------------ gán mã lúc nhập phiếu
def is_mol_unit(unit: str | None) -> bool:
    return "mol" in fold(unit or "")


def loinc_for(name: str, unit: str | None = None, group: str | None = None,
              value: str | None = None) -> tuple[str, str] | None:
    """(mã LOINC, tên chuẩn) cho một dòng xét nghiệm trên phiếu — nhận ra theo ĐÚNG quy tắc lúc đọc (identify), nên
    phiếu nhập vào và trang hiển thị không bao giờ hiểu một tên theo hai cách. Chỉ gán cho chỉ số MÁU có mã đã chắc
    (`Analyte.loinc`); nước tiểu, mẫu sinh dục, chỉ số lạ → None. Mã theo đơn vị: mol → mã thứ nhất, khối lượng → mã thứ hai."""
    parsed = labvalues.parse_number(value) if isinstance(value, str) else None
    if parsed is not None or not (isinstance(value, str) and value.strip()):
        v: object = {"value": parsed[1] if parsed else None, "unit": unit}
    else:
        v = value   # định tính (Negative, 1+…): dấu hiệu que thử nước tiểu
    a = identify({"name": name, "value": v, "note": f"Nhóm: {group}" if group else None})
    if a is None or a.specimen != "blood" or not a.loinc:
        return None
    mol_code, mass_code = a.loinc
    if mass_code and unit and not is_mol_unit(unit) and "%" not in unit:
        return mass_code, a.name
    return mol_code, a.name


LOINC_PATTERN = re.compile(r"^\d{1,7}-\d$")


# ------------------------------------------------------------------ chỉ số sinh tồn
@dataclass(frozen=True)
class Vital:
    kind: str                 # loại trong lược đồ nhập phiếu (schema.VitalSign.kind)
    label: str
    code: str                 # LOINC ghi khi nhập phiếu
    unit: str                 # đơn vị UCUM mặc định
    codes: frozenset          # mọi mã chấp nhận lúc đọc (vd bảng huyết áp của Synthea 55284-4)
    pattern: str              # tên (đã bỏ dấu) khi bản ghi không có mã


VITALS: dict[str, Vital] = {v.kind: v for v in [
    Vital("huyet_ap", "Huyết áp", "85354-9", "mm[Hg]", frozenset({"85354-9", "55284-4"}), r"huyet ap|blood pressure"),
    Vital("mach", "Mạch", "8867-4", "/min", frozenset({"8867-4"}), r"^mach\b|nhip tim|heart rate|pulse"),
    Vital("nhiet_do", "Nhiệt độ", "8310-5", "Cel", frozenset({"8310-5"}), r"nhiet do|temperature"),
    Vital("can_nang", "Cân nặng", "29463-7", "kg", frozenset({"29463-7"}), r"can nang|body weight"),
    Vital("chieu_cao", "Chiều cao", "8302-2", "cm", frozenset({"8302-2"}), r"chieu cao|body height"),
    Vital("bmi", "BMI", "39156-5", "kg/m2", frozenset({"39156-5"}), r"\bbmi\b|body mass"),
    Vital("spo2", "SpO2", "59408-5", "%", frozenset({"59408-5", "2708-6"}), r"spo2|bao hoa oxy"),
    Vital("nhip_tho", "Nhịp thở", "9279-1", "/min", frozenset({"9279-1"}), r"nhip tho|respiratory rate"),
    Vital("vong_bung", "Vòng bụng", "8280-0", "cm", frozenset({"8280-0"}), r"vong bung|vong eo|waist"),
]}
VITAL_LABEL = {k: v.label for k, v in VITALS.items()}
BP_SYSTOLIC = ("8480-6", "Huyết áp tâm thu")
BP_DIASTOLIC = ("8462-4", "Huyết áp tâm trương")


def vital_of(o: dict) -> Vital | None:
    """Chỉ số sinh tồn của một bản ghi đã rút gọn: theo mã, không có mã thì theo tên."""
    code = o.get("code")
    for v in VITALS.values():
        if code in v.codes:
            return v
    if code:
        return None
    name = fold(o.get("name"))
    return next((v for v in VITALS.values() if re.search(v.pattern, name)), None)
