"""Xem hồ sơ THEO CƠ QUAN (gan, thận, tim mạch, phổi…) — MỘT nơi quyết định chỉ số, bệnh, phiếu nào thuộc cơ quan nào.

Vì sao bằng bảng cố định chứ không để AI chia mỗi lần mở: danh mục xét nghiệm đã có mã chuẩn (analytes), bệnh có mã
ICD-10 → gắn một lần, lần nào mở cũng ra giống nhau và kiểm lại được. AI trên máy chỉ GỢI Ý cho chỉ số lạ (ngoài danh
mục, không khớp từ khoá); gợi ý nằm ở trạng thái chờ, chủ kho bấm Duyệt mới dùng (bảng organ_map).

Một mục có thể thuộc nhiều cơ quan (vd "Siêu âm ổ bụng" → gan, thận, tiêu hoá; viêm gan B → gan và nhiễm trùng).
Chỉ số "chính" là chỉ số bác sĩ chuyên khoa đó hay xem; "liên quan" là chỉ số đọc kèm (vd tiểu cầu, INR với gan).
Đây là cách sắp xếp để tra cứu, không phải chẩn đoán.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import analytes, compact
from .config import env

log = logging.getLogger(__name__)


def _icd(*spec: str) -> tuple[str, ...]:
    """'K70-K77' → ('K70', …, 'K77'); 'K76.0' → ('K760',). Khoảng chỉ trong cùng một chữ cái."""
    out: list[str] = []
    for s in spec:
        if "-" in s:
            a, b = s.split("-")
            if a[0] != b[0]:
                raise ValueError(f"khoảng ICD khác chữ cái: {s}")
            out += [f"{a[0]}{n:02d}" for n in range(int(a[1:3]), int(b[1:3]) + 1)]
        else:
            out.append(s.replace(".", ""))
    return tuple(out)


ABDOMEN = r"o bung|bung tong quat|sieu am bung"


@dataclass(frozen=True)
class Organ:
    key: str
    label: str
    icon: str
    labs: tuple[str, ...] = ()            # chỉ số chuẩn (analytes.id) bác sĩ chuyên khoa hay xem
    related: tuple[str, ...] = ()         # đọc kèm
    vitals: tuple[str, ...] = ()          # analytes.VITALS kind
    icd: tuple[str, ...] = ()             # tiền tố ICD-10 (bỏ dấu chấm)
    words: str = ""                       # tên bệnh / phiếu / thủ thuật (đã compact.fold)
    lab_words: str = ""                   # tên chỉ số NGOÀI danh mục (đã compact.fold)
    hint: str = ""                        # một dòng: khi bác sĩ hỏi về cơ quan này thường xem gì
    _words: re.Pattern | None = field(default=None, compare=False, repr=False)
    _lab_words: re.Pattern | None = field(default=None, compare=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "_words", re.compile(self.words) if self.words else None)
        object.__setattr__(self, "_lab_words", re.compile(self.lab_words) if self.lab_words else None)


CBC = ("wbc", "rbc", "hgb", "hct", "mcv", "mch", "mchc", "rdw-cv", "rdw-sd", "plt", "mpv", "pdw", "pct-plt", "p-lcr",
       "neut-pct", "lymph-pct", "mono-pct", "eos-pct", "baso-pct", "ig-pct", "nrbc-pct", "neut-abs", "lymph-abs",
       "mono-abs", "eos-abs", "baso-abs", "ig-abs", "nrbc-abs")
COAG = ("pt", "pt-ctrl", "pt-pct", "pt-ratio", "inr", "aptt", "aptt-ctrl", "aptt-ratio", "fibrinogen")
URINE = ("u-pro", "u-blood", "u-sg", "u-ph", "u-glu", "u-ket", "u-bil", "u-nit", "u-leu", "u-ubg", "u-asc", "u-color",
         "u-clarity")
VAG = ("vag-wbc", "vag-epi", "vag-rbc", "vag-yeast", "vag-tricho", "vag-mixed", "vag-clue", "vag-lacto", "vag-gpr",
       "vag-gnr", "vag-gpc", "vag-gnd")

ORGANS: list[Organ] = [
    Organ("gan", "Gan, mật", "activity",
          labs=("alt", "ast", "ggt", "bili-t", "bili-d", "albumin", "protein-t", "hbsag", "hbsab", "hbeag", "hbv-dna",
                "hcv-ab", "afp"),
          related=("plt", "inr", "pt", "pt-pct"),
          icd=_icd("K70-K77", "K80-K83", "B15-B19", "C22", "C23", "C24", "R16", "R17"),
          words=r"\bgan\b|hepat|liver|tui mat|duong mat|soi mat|polyp mat|viem gan|\bvg[bc]\b|\bhbv\b|\bhcv\b"
                r"|fibroscan|" + ABDOMEN,
          lab_words=r"m2bpgi|\balp\b|phosphatase kiem|alkaline phosph|amoniac|ammonia|\bnh3\b|fibroscan|\bldh\b",
          hint="Men gan (ALT, AST, GGT), bilirubin, albumin, viêm gan B/C, siêu âm gan."),
    Organ("than", "Thận, tiết niệu", "activity",
          labs=("creat", "egfr", "urea", "uric") + URINE,
          related=("na", "k", "cl", "ca"),
          icd=_icd("N00-N39", "C64-C68", "R31", "R80"),
          words=r"\bthan\b(?! (kinh|nhiet|the|phien|minh|tinh|thien|thuoc))|tiet nieu|bang quang|nieu quan|nieu dao"
                r"|soi than|kidney|renal|nuoc tieu|\burin|" + ABDOMEN,
          lab_words=r"microalbumin|albumin nieu|\bacr\b|cystatin|protein nieu|creatinin nieu|dam nieu",
          hint="Creatinin, eGFR, ure, acid uric, tổng phân tích nước tiểu, siêu âm thận."),
    Organ("tim-mach", "Tim mạch, huyết áp", "heart",
          labs=("chol", "ldl", "hdl", "non-hdl", "tg", "hs-crp"),
          related=("glucose", "hba1c", "k"),
          vitals=("huyet_ap", "mach"),
          icd=_icd("I00-I99", "E78", "R00", "R01"),
          words=r"\btim\b|huyet ap|\btha\b|mach vanh|dien tim|\becg\b|\bekg\b|holter|cardi|coronary|mo mau|lipid"
                r"|cholesterol|xo vua|dong mach|tinh mach|suy tim|rung nhi|nhip tim|hypertens|dot quy|tai bien",
          lab_words=r"troponin|probnp|\bbnp\b|ck ?mb|homocystein|lp\(a\)|lipoprotein",
          hint="Huyết áp, mạch, mỡ máu (cholesterol, LDL, HDL, triglycerid), điện tim, siêu âm tim."),
    Organ("chuyen-hoa", "Đường huyết, chuyển hoá", "chart",
          labs=("glucose", "hba1c", "uric"),
          related=("chol", "ldl", "tg", "u-glu"),
          vitals=("can_nang", "bmi", "vong_bung"),
          icd=_icd("E10-E16", "E66", "E79", "R73"),
          words=r"dai thao duong|tieu duong|\bdtd\b|duong huyet|diabet|beo phi|thua can|chuyen hoa|\bgut\b|gout"
                r"|acid uric|axit uric|insulin",
          lab_words=r"insulin|c ?peptid|\bhoma\b|fructosamin",
          hint="Đường huyết đói, HbA1c, acid uric, cân nặng, BMI, vòng bụng."),
    Organ("tuyen-giap", "Tuyến giáp", "activity",
          labs=("tsh", "ft4", "ft3"),
          icd=_icd("E00-E07", "C73"),
          words=r"tuyen giap|\bgiap\b|basedow|graves|hashimoto|thyroid|buou co",
          lab_words=r"anti ?tpo|anti ?tg|\btrab\b|thyroglobulin|calcitonin|\bt3\b|\bt4\b",
          hint="TSH, FT4, FT3, siêu âm tuyến giáp."),
    Organ("phoi", "Phổi, hô hấp", "activity",
          labs=("afb",),
          vitals=("spo2", "nhip_tho"),
          icd=_icd("J00-J99", "A15", "A16", "C33", "C34", "R05", "R06", "R09"),
          words=r"\bphoi\b(?! hop)|ho hap|phe quan|\bhen\b|copd|\blao\b|lung|pulmon|x ?quang (tim )?phoi"
                r"|x ?quang nguc|ct (scan )?nguc|chuc nang ho hap|ho keo dai|viem hong|amidan|xoang|thanh quan",
          lab_words=r"fev1|\bfvc\b|\bpef\b|dlco|ho hap ky|spirometr",
          hint="X-quang/CT ngực, đo chức năng hô hấp, SpO2, nhịp thở, tìm vi khuẩn lao (AFB)."),
    Organ("mau", "Máu, đông máu", "flask",
          labs=CBC + ("iron", "ferritin") + COAG + ("abo", "rhd"),
          icd=_icd("D50-D89", "C81-C96"),
          words=r"thieu mau(?! (co tim|nao|cuc bo))|tieu cau|bach cau|dong mau|huyet hoc|thalass|anemi|cong thuc mau"
                r"|nhom mau|thieu sat|ferritin",
          lab_words=r"hong cau luoi|reticul|hemoglobin dien di|dien di huyet sac to|\bd ?dimer\b|vitamin b12|folat",
          hint="Công thức máu (hồng cầu, Hb, bạch cầu, tiểu cầu), sắt, ferritin, đông máu."),
    Organ("tieu-hoa", "Dạ dày, tiêu hoá", "activity",
          labs=("cea",),
          icd=_icd("K20-K67", "K85-K93", "C15-C21", "C25"),
          words=r"da day|ta trang|thuc quan|dai trang|truc trang|\bruot\b|tieu hoa|noi soi|trao nguoc|\bgerd\b"
                r"|pylori|\bhp\b|benh tri|(?<!dieu )\btri (noi|ngoai|hon hop)\b(?! (khoa|tru))|tao bon|tieu chay|\btuy\b|gastr|colon|polyp(?! mat)|"
                + ABDOMEN,
          lab_words=r"pylori|helicobacter|calprotectin|mau an trong phan|\bfob\b|\bfit\b|amylase|lipase",
          hint="Nội soi dạ dày/đại tràng, test HP, siêu âm bụng, CEA."),
    Organ("xuong-khop", "Xương, khớp", "activity",
          labs=("ca", "ca-ion", "vitd"),
          related=("uric",),
          icd=_icd("M00-M99", "E55"),
          words=r"xuong|khop|cot song|thoat vi dia dem|loang xuong|thoai hoa|\bgut\b|gout|osteo|arthr|gai cot song"
                r"|dau lung|vai gay|mat do xuong|dexa",
          lab_words=r"\brf\b|anti ?ccp|aso\b|phosphor|\bpth\b|mat do xuong",
          hint="Canxi, vitamin D, acid uric, X-quang khớp, đo mật độ xương."),
    Organ("sinh-san", "Sinh sản, tuyến vú", "activity",
          labs=VAG + ("pap", "psa"),
          icd=_icd("N40-N99", "O00-O99", "C50-C63", "D25-D27", "Z30-Z39"),
          words=r"tu cung|buong trung|phu khoa|am dao|co tu cung|\bthai (ky|nhi|san)|mang thai|co thai|sieu am thai"
                r"|san khoa|kinh nguyet|tuyen vu|sieu am vu|ung thu vu|nhu anh|\bvu (trai|phai)|tinh hoan|tinh dich"
                r"|tien liet|nam khoa|\bpap\b|\bhpv\b",
          lab_words=r"beta ?hcg|\bhcg\b|\bamh\b|prolactin|estradiol|progesteron|testosteron|\bfsh\b|\blh\b"
                    r"|ca ?125|ca ?15|tinh dich|\bhpv\b",
          hint="Phụ khoa: soi tươi, PAP, HPV, siêu âm; tuyến vú: siêu âm/nhũ ảnh; nam: PSA."),
    Organ("nhiem-trung", "Nhiễm trùng, miễn dịch", "shield",
          labs=("crp", "hiv", "syphilis"),
          related=("wbc", "neut-pct", "neut-abs"),
          icd=_icd("A00-A99", "B00-B99"),
          words=r"nhiem trung|nhiem khuan|virus|vi rut|vi khuan|\bhiv\b|giang mai|syphilis|\bcum\b|covid|sot xuat huyet"
                r"|\bsot\b|tay chan mieng|thuy dau|zona|lao",
          lab_words=r"dengue|\bns1\b|procalcitonin|covid|cum a|cum b|influenza|widal|ana\b",
          hint="CRP, bạch cầu, test virus / vi khuẩn theo bệnh."),
    Organ("than-kinh", "Thần kinh", "activity",
          icd=_icd("G00-G99", "I60-I69", "R51", "R42"),
          words=r"than kinh|dau dau|mat ngu|dong kinh|parkinson|sa sut tri tue|chong mat|tien dinh|dot quy|tai bien"
                r"|\bnao\b|dau nua dau|migraine",
          lab_words=r"\beeg\b|dien nao",
          hint="Khám thần kinh, chụp CT/MRI sọ não, điện não."),
]
BY_KEY = {o.key: o for o in ORGANS}
OTHER = "khac"      # AI gợi ý "không thuộc cơ quan nào" → duyệt = để riêng, không hỏi lại

_LAB_MAIN: dict[str, list[str]] = {}
_LAB_RELATED: dict[str, list[str]] = {}
for _o in ORGANS:
    for _a in _o.labs:
        _LAB_MAIN.setdefault(_a, []).append(_o.key)
    for _a in _o.related:
        _LAB_RELATED.setdefault(_a, []).append(_o.key)


def find(ref: str) -> Organ | None:
    """'gan', 'Gan, mật', 'tim mach', 'phổi'… → cơ quan (khoá, hoặc tên bỏ dấu bắt đầu bằng / chứa từ đó)."""
    t = compact.fold(ref).strip().replace("-", " ")
    if not t:
        return None
    for o in ORGANS:
        if t == o.key.replace("-", " ") or t == compact.fold(o.label):
            return o
    hits = [o for o in ORGANS if re.search(rf"\b{re.escape(t)}\b", compact.fold(o.label))]
    return hits[0] if len(hits) == 1 else None


def labs_of(key: str, name: str | None, vital_kind: str | None = None,
            extra: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Cơ quan của MỘT chỉ số → [(khoá cơ quan, 'main' | 'related')]. key: analytes.key; extra: map đã duyệt."""
    out: list[tuple[str, str]] = []
    if vital_kind:
        out += [(o.key, "main") for o in ORGANS if vital_kind in o.vitals]
        return out
    out += [(k, "main") for k in _LAB_MAIN.get(key, [])]
    out += [(k, "related") for k in _LAB_RELATED.get(key, []) if (k, "main") not in out]
    if out:
        return out
    if extra and key in extra:
        return [] if extra[key] == OTHER or extra[key] not in BY_KEY else [(extra[key], "main")]
    text = compact.fold(name)
    return [(o.key, "main") for o in ORGANS if o._lab_words and text and o._lab_words.search(text)]


def text_of(name: str | None, codes: list[str] | tuple = ()) -> list[str]:
    """Cơ quan của một bệnh / phiếu kết quả / thủ thuật / tài liệu: theo mã ICD-10 rồi theo tên."""
    norm = [c.upper().replace(".", "").strip() for c in codes if c]
    icd = [c for c in norm if re.match(r"^[A-Z]\d{2}", c)]
    text = compact.fold(name)
    out = []
    for o in ORGANS:
        if any(c.startswith(p) for c in icd for p in o.icd) or (o._words and text and o._words.search(text)):
            out.append(o.key)
    return out


# ------------------------------------------------------------------ sổ organ_map: chỉ số lạ đã xếp / AI gợi ý
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def approved(conn, owner: str) -> dict[str, str]:
    """Chỉ số lạ đã xếp (chủ kho chọn tay hoặc duyệt gợi ý AI): analytes.key → khoá cơ quan (hoặc 'khac')."""
    return {k: o for k, o in conn.execute(
        "SELECT analyte_key, organ FROM organ_map WHERE owner=? AND status='approved'", (owner,))}


def pending(conn, owner: str) -> dict[str, dict]:
    return {k: {"organ": o, "name": n, "reason": r} for k, o, n, r in conn.execute(
        "SELECT analyte_key, organ, name, reason FROM organ_map WHERE owner=? AND status='pending'", (owner,))}


def save(conn, owner: str, analyte_key: str, name: str, organ: str, *, status: str, source: str, reason: str = "") -> None:
    if organ != OTHER and organ not in BY_KEY:
        raise ValueError("Cơ quan không có trong danh sách.")
    if status not in ("pending", "approved"):
        raise ValueError("Trạng thái không hợp lệ.")
    conn.execute(
        "INSERT INTO organ_map (owner, analyte_key, name, organ, status, source, reason, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (owner, analyte_key) DO UPDATE SET name=excluded.name, "
        "organ=excluded.organ, status=excluded.status, source=excluded.source, reason=excluded.reason, "
        "updated_at=excluded.updated_at",
        (owner, analyte_key, name[:200], organ, status, source, reason[:300], _now()))


def approve(conn, owner: str, analyte_key: str) -> bool:
    cur = conn.execute("UPDATE organ_map SET status='approved', updated_at=? WHERE owner=? AND analyte_key=? "
                       "AND status='pending'", (_now(), owner, analyte_key))
    return cur.rowcount > 0


def forget(conn, owner: str, analyte_key: str) -> None:
    """Bỏ gợi ý / bỏ cách xếp đã lưu → chỉ số quay lại "Chưa xếp nhóm"."""
    conn.execute("DELETE FROM organ_map WHERE owner=? AND analyte_key=?", (owner, analyte_key))


# ------------------------------------------------------------------ AI trên máy gợi ý (chỉ TÊN chỉ số, không giá trị)
MAX_SUGGEST = 40


def _prompt(names: list[str]) -> str:
    organs = "\n".join(f"- {o.key}: {o.label} (thường xem: {o.hint})" for o in ORGANS)
    items = "\n".join(f"- {n}" for n in names)
    return ("Bạn xếp tên xét nghiệm / chỉ số y khoa (tiếng Việt hoặc tiếng Anh, có thể viết tắt) vào cơ quan mà bác sĩ "
            "chuyên khoa hay xem chỉ số đó. Danh sách cơ quan (khoá: tên):\n" + organs +
            f"\n- {OTHER}: không thuộc cơ quan nào ở trên, hoặc không chắc\n\n"
            "Chỉ dùng các khoá trên. Không chắc thì chọn " + OTHER + ". Trả về DUY NHẤT JSON dạng "
            '{"items": [{"name": "<tên y nguyên>", "organ": "<khoá>", "reason": "<tối đa 12 từ>"}]}.\n\n'
            "Tên cần xếp:\n" + items)


def parse_suggestions(text: str, names: list[str]) -> dict[str, tuple[str, str]]:
    """Văn bản model trả về → {tên: (khoá cơ quan, lý do)}; bỏ tên lạ và khoá ngoài danh sách."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return {}
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return {}
    wanted = {compact.fold(n): n for n in names}
    out: dict[str, tuple[str, str]] = {}
    for it in data.get("items") or []:
        if not isinstance(it, dict):
            continue
        name = wanted.get(compact.fold(str(it.get("name") or "")))
        organ = str(it.get("organ") or "").strip().lower()
        if name and (organ in BY_KEY or organ == OTHER):
            out[name] = (organ, str(it.get("reason") or "").strip()[:300])
    return out


def suggest(names: list[str], transport=None) -> dict[str, tuple[str, str]]:
    """Hỏi model TRÊN MÁY (LOCAL_LLM_URL, chuẩn OpenAI; LM Studio, Ollama…) — chỉ gửi tên chỉ số, không gửi giá trị,
    ngày hay tên người. Không dùng AI đám mây. Lỗi kết nối → ValueError có lời hướng dẫn."""
    import httpx

    from .vn_import import extract_local
    names = list(dict.fromkeys(n for n in names if n))[:MAX_SUGGEST]
    if not names:
        return {}
    url = extract_local.base_url()
    timeout = float(env("ORGAN_AI_TIMEOUT") or 180)
    try:
        with httpx.Client(timeout=timeout, transport=transport) as c:
            model = env("ORGAN_AI_MODEL") or extract_local.configured_model()
            if not model:
                ids = [x.get("id") for x in c.get(f"{url}/models").json().get("data") or [] if x.get("id")]
                if not ids:
                    raise ValueError("Model trên máy chưa nạp model nào — mở LM Studio / Ollama và nạp một model.")
                model = ids[0]
            resp = c.post(f"{url}/chat/completions",
                          headers={"Authorization": f"Bearer {env('LOCAL_LLM_KEY') or 'lm-studio'}"},
                          json={"model": model, "temperature": 0,
                                "messages": [{"role": "user", "content": _prompt(names)}]})
    except httpx.HTTPError as exc:
        raise ValueError(f"Không kết nối được model trên máy ở {url} — mở LM Studio (Developer → Start Server) "
                         "hoặc Ollama, rồi thử lại. Bạn vẫn xếp tay được.") from exc
    if resp.status_code >= 400:
        raise ValueError(f"Model trên máy lỗi HTTP {resp.status_code}. Bạn vẫn xếp tay được.")
    text = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    out = parse_suggestions(text, names)
    log.info("AI trên máy gợi ý cơ quan: %d/%d chỉ số", len(out), len(names))
    return out


def vital_kind(code: str | None, name: str | None) -> str | None:
    v = analytes.vital_of({"code": code, "name": name})
    return v.kind if v else None
