"""Dựng dữ liệu hiển thị cho từng thành viên từ kho hồ sơ (chỉ số chính, xu hướng, thuốc, lần khám, lịch hẹn)."""
from __future__ import annotations

import asyncio
from collections import Counter
import re
from datetime import date

from .. import analyte_about, analytes, compact
from ..records import HealthRecords
from . import charts, fhir_view, watch

# chỉ số chính → chỉ số chuẩn (analytes) tương ứng: khớp cả bản ghi khác tên / khác đơn vị
METRIC_ANALYTE = {"Đường huyết": "glucose", "HbA1c": "hba1c", "LDL-C": "ldl", "Cholesterol": "chol",
                  "Triglycerid": "tg", "Creatinin": "creat"}

# Chỉ số chính: (nhãn, mã LOINC chấp nhận, từ khoá tên khi bản ghi không có mã)
KEY_METRICS = [
    ("Huyết áp", {"85354-9", "55284-4"}, ("huyet ap", "blood pressure")),
    ("Đường huyết", {"14749-6", "2345-7", "14771-0", "1558-6", "2339-0"}, ("glucose", "duong huyet")),
    ("HbA1c", {"4548-4"}, ("hba1c",)),
    ("LDL-C", {"22748-8", "13457-7", "18262-6"}, ("ldl",)),
    ("Cholesterol", {"14647-2", "2093-3"}, ("cholesterol toan phan",)),
    ("Triglycerid", {"14927-8", "2571-8"}, ("triglycerid",)),
    ("Creatinin", {"14682-9", "2160-0"}, ("creatinin",)),
    ("Cân nặng", {"29463-7"}, ("can nang", "body weight")),
    ("BMI", {"39156-5"}, ("bmi", "body mass index")),
]
MED_ACTIVE = {"active", "on-hold", "unknown"}
FLAGGED = {"High", "Low", "Cao", "Thấp", "Bất thường", "Abnormal", "H", "L", "HH", "LL", "A", "AA", "Rất cao", "Rất thấp",
           "Critical high", "Critical low"}


def is_flagged(o: dict) -> bool:
    """Ngoài ngưỡng: theo đánh giá ghi trên phiếu; phiếu KHÔNG có đánh giá thì so với khoảng tham chiếu trên phiếu
    (dữ liệu từ cổng bệnh viện / Synthea thường chỉ có khoảng tham chiếu). Dùng chung cho mọi trang."""
    if o.get("interpretation"):
        return o["interpretation"] in FLAGGED
    # "Positive" không đánh giá: bất thường khi phiếu coi âm tính là bình thường (HBsAg, HCV…), trừ kháng thể bảo vệ
    if (isinstance(o.get("value"), str) and POSITIVE_TEXT.search(compact.fold(o["value"]))
            and analytes.key(o) not in ("hbsab",) and re.search(r"neg|am tinh", compact.fold(o.get("reference_range")))):
        return True
    n = number(o.get("value"))
    lo, hi = parse_ref(o.get("reference_range"))
    return n is not None and ((hi is not None and n > hi) or (lo is not None and n < lo))


def is_systolic(name: str | None) -> bool:
    n = compact.fold(name or "")
    return "tam thu" in n or "systolic" in n


def value_text(v) -> str:
    if isinstance(v, dict):
        num = v.get("value")
        if isinstance(num, (int, float)) and abs(num) >= 10000 and float(num).is_integer():
            txt = f"{int(num):,}".replace(",", ".")          # 4722430 → 4.722.430 (không phải 4,72243e+06)
        else:
            txt = f"{num:g}".replace(".", ",") if isinstance(num, (int, float)) else str(num)
        return f"{txt} {v.get('unit') or ''}".strip()
    if isinstance(v, list):  # huyết áp: LUÔN tâm thu/tâm trương, số nguyên
        comps = [c for c in v if isinstance(c.get("value"), dict) and isinstance(c["value"].get("value"), (int, float))]
        comps.sort(key=lambda c: 0 if is_systolic(c.get("name")) else 1)
        unit = next((c["value"].get("unit") for c in comps if c["value"].get("unit")), "")
        return "/".join(str(round(c["value"]["value"])) for c in comps) + (f" {unit.replace('mm[Hg]', 'mmHg')}" if unit else "")
    return "" if v is None else str(v)


# kết quả định tính kèm chỉ số: "POSITIVE (S/CO=7657)", "Pos 8297", "NEG: 0.469", "0.544 Âm tính"
QUAL_WORD = re.compile(r"\b(pos|positive|neg|negative|duong tinh|am tinh|reactive|non-reactive)\b")
POSITIVE_TEXT = re.compile(r"^\s*(pos|positive|duong tinh|reactive)\b")
NUM_IN_TEXT = re.compile(r"\d+(?:[.,]\d+)?")


def qual_number(text: str) -> float | None:
    """Số trong kết quả định tính có kèm chỉ số (đúng MỘT số và có chữ dương/âm tính). '5-10', '2+' → None."""
    f = compact.fold(text)
    if not QUAL_WORD.search(f):
        return None
    nums = NUM_IN_TEXT.findall(f)
    return float(nums[0].replace(",", ".")) if len(nums) == 1 else None


def number(v) -> float | None:
    if isinstance(v, dict) and isinstance(v.get("value"), (int, float)):
        return float(v["value"])
    if isinstance(v, str):
        return qual_number(v)
    if isinstance(v, list):
        for c in v:
            if is_systolic(c.get("name")) and isinstance(c.get("value"), dict):
                return float(c["value"]["value"])
    return None


def sparkline_points(values: list[float], w: int = 96, h: int = 26) -> str:
    """Toạ độ polyline SVG (template tự vẽ). Rỗng nếu < 2 điểm."""
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    return " ".join(f"{i * w / (len(values) - 1):.1f},{h - 3 - (v - lo) / span * (h - 6):.1f}"
                    for i, v in enumerate(values))


URINE_WORDS = ("nieu", "nuoc tieu", "urine")


def metric_series(observations: list[dict], codes: set[str], words: tuple[str, ...], analyte: str | None = None) -> list[dict]:
    """Khớp theo mã LOINC hoặc chỉ số chuẩn; bản ghi KHÔNG nhận ra thì khớp theo tên — nhưng loại xét nghiệm nước
    tiểu (vd "Glucose niệu" không được nhập chung chuỗi với đường huyết)."""
    def by_name(o):
        n = compact.fold(o.get("name"))
        return any(w in n for w in words) and not any(u in n for u in URINE_WORDS)

    def hit(o):
        a = analytes.identify(o) if analyte else None
        if a is not None:
            return a.id == analyte
        return o.get("code") in codes or (not o.get("code") and by_name(o))
    return [o for o in observations if hit(o)]


def series_numbers(series: list[dict]) -> list[float | None]:
    """Giá trị số của chuỗi (mới → cũ), đổi về đơn vị của lần đo mới nhất — để xu hướng không so mg/dL với mmol/L."""
    unit = analytes.series_unit(series)
    out = []
    for o in series:
        x = analytes.convert(o, unit) if unit else None
        out.append(x if x is not None else (number(o.get("value")) if analytes.unit_of(o) in (None, unit) else None))
    return out


ALLERGY_ACTIVE = {None, "active"}


def allergy_list(rows: list[dict]) -> list[dict]:
    """Dị ứng, mỗi dị nguyên một dòng (bản ghi mới nhất thắng); đang có trước, nguy hiểm cao trước."""
    out: dict[str, dict] = {}
    for r in rows:  # mới → cũ
        a = compact.allergy(r)
        name = a.get("name") or "Dị ứng không rõ tên"
        k = compact.fold(name)
        if k in out:
            continue
        cats = [c.strip() for c in (a.get("category") or "").split(",") if c.strip()]
        out[k] = {"name": name, "date": a.get("date"), "criticality": a.get("criticality"), "categories": cats,
                  "category_labels": [fhir_view.ENUMS["category"].get(c, c) for c in cats],
                  "reactions": a.get("reactions") or [], "status": a.get("clinical_status"),
                  "active": a.get("clinical_status") in ALLERGY_ACTIVE, "sid": r["source_id"],
                  "rid": r["source_resource_id"]}
    items = list(out.values())
    items.sort(key=lambda a: a["criticality"] != "high")
    items.sort(key=lambda a: not a["active"])
    return items


def immunization_list(rows: list[dict]) -> list[dict]:
    """Tiêm chủng gom theo vắc-xin: số mũi, mũi gần nhất (bỏ mũi 'không tiêm' / nhập nhầm)."""
    out: dict[str, dict] = {}
    for r in rows:  # mới → cũ
        i = compact.immunization(r)
        if i.get("status") in ("not-done", "entered-in-error"):
            continue
        name = i.get("name") or "Vắc-xin"
        g = out.setdefault(compact.fold(name), {"name": name, "count": 0, "last": i.get("date"), "dates": [],
                                               "sid": r["source_id"], "rid": r["source_resource_id"]})
        g["count"] += 1
        if i.get("date"):
            g["dates"].append(i["date"])
    return sorted(out.values(), key=lambda g: g["last"] or "", reverse=True)


def _latest(observations: list[dict], code: str, words: tuple) -> dict | None:
    """Bản ghi mới nhất (danh sách mới → cũ) có giá trị số, theo mã LOINC hoặc tên."""
    for o in observations:
        n = compact.fold(o.get("name"))
        if (o.get("code") == code or n in words) and number(o.get("value")) is not None:
            return o
    return None


def _blood_type(observations: list[dict]) -> dict | None:
    abo = rh = None
    for o in observations:  # mới → cũ: lần định nhóm gần nhất thắng
        n, v = compact.fold(o.get("name")), o.get("value")
        if not isinstance(v, str) or "nhom mau" not in n and "abo" not in n and "blood group" not in n and "rh" not in n:
            continue
        fv = compact.fold(v).strip()
        if "rh" in n and rh is None:
            rh = "+" if re.match(r"(duong|pos|\+)", fv) else ("−" if re.match(r"(am|neg|-)", fv) else None)
        elif "rh" not in n and abo is None and re.fullmatch(r"(a|b|ab|o)", fv):
            abo, date_abo = v.strip().upper(), o.get("date")
    if not abo:
        return None
    return {"label": "Nhóm máu", "value": abo + (f" Rh{rh}" if rh else ""), "date": date_abo}


def basics(observations: list[dict], age: int | None) -> list[dict]:
    """Chỉ số nền cho đầu trang người: chiều cao, cân nặng, BMI, nhóm máu, huyết áp — lần ghi mới nhất, kèm ngày."""
    out = []
    h = _latest(observations, "8302-2", ("chieu cao", "body height"))
    w = _latest(observations, "29463-7", ("can nang", "body weight"))
    if h:
        out.append({"label": "Chiều cao", "value": value_text(h["value"]), "date": h.get("date")})
    if w:
        out.append({"label": "Cân nặng", "value": value_text(w["value"]), "date": w.get("date")})
    bmi = _latest(observations, "39156-5", ("bmi", "body mass index"))
    if bmi and (not w or (bmi.get("date") or "") >= (w.get("date") or "")):
        out.append({"label": "BMI", "value": f"{number(bmi['value']):.1f}".replace(".", ","), "date": bmi.get("date")})
    elif w and h and (age is None or age >= 18):
        hm = number(h["value"]) / (100 if (h["value"].get("unit") or "cm").lower() == "cm" else 1)
        kg = number(w["value"]) / (1000 if (w["value"].get("unit") or "kg").lower() == "g" else 1)
        if hm > 0.5:
            out.append({"label": "BMI", "value": f"{kg / hm / hm:.1f}".replace(".", ","), "date": w.get("date"),
                        "note": "tính từ cân nặng và chiều cao gần nhất"})
    bt = _blood_type(observations)
    if bt:
        out.append(bt)
    bp = next((o for o in observations if o.get("code") in ("85354-9", "55284-4") or "huyet ap" in compact.fold(o.get("name"))), None)
    if bp and bp.get("value") is not None:
        out.append({"label": "Huyết áp", "value": value_text(bp["value"]), "date": bp.get("date")})
    return out


async def member_view(records: HealthRecords, m: dict, encounters_limit: int = 6) -> dict:
    obs_rows, med_rows, enc_rows, cond_rows, appt_rows, alg_rows, imm_rows = await asyncio.gather(
        records._rows(m, "Observation"), records._rows(m, "MedicationRequest"), records._rows(m, "Encounter"),
        records._rows(m, "Condition"), records._rows(m, "Appointment"), records._rows(m, "AllergyIntolerance"),
        records._rows(m, "Immunization"))
    observations = [compact.observation(r) for r in obs_rows]  # mới → cũ
    today_d = date.today()
    metrics = []
    for label, codes, words in KEY_METRICS:
        series = metric_series(observations, codes, words, METRIC_ANALYTE.get(label))
        if not series:
            continue
        last = series[0]
        conv = series_numbers(series) if label != "Huyết áp" else [number(o.get("value")) for o in series]
        nums = [n for n in reversed(conv[:12]) if n is not None]
        trend = ""
        if len(nums) >= 2 and nums[-2] != 0:
            pct = (nums[-1] - nums[-2]) / abs(nums[-2]) * 100
            trend = "→" if abs(pct) < 3 else ("↑" if pct > 0 else "↓")
        num = number(last.get("value"))
        a = watch.assess(label, last, num, last.get("reference_range"), parse_ref)
        prev = next(((o, x) for o, x in zip(series[1:], conv[1:]) if x is not None), (None, None))
        unit = "mmHg" if label == "Huyết áp" else ((last.get("value") or {}).get("unit") or "" if isinstance(
            last.get("value"), dict) else "")
        age = watch.days_since(last.get("date"), today_d)
        level = watch.LEVEL.get(a["status"]) if a["status"] else None
        metrics.append({"label": label, "key": analytes.key(last), "about": analyte_about.about(last), "kind": "key",
                        "value": value_text(last.get("value")), "date": last.get("date"),
                        "ref": last.get("reference_range"), "trend": trend,
                        "flag": level == "out",
                        "spark": sparkline_points(nums), "count": len(series),
                        # theo dõi: trạng thái so với ngưỡng (ghi rõ ngưỡng lấy từ đâu), xu hướng, độ cũ
                        "status": a["status"], "status_label": watch.label_for(label, a["status"]), "level": level,
                        "basis": a["basis"], "basis_text": a["basis_text"],
                        "delta": watch.delta(num, prev[1], (prev[0] or {}).get("date"), a["lo"], a["hi"], unit),
                        "age_days": age, "stale": age is not None and age > watch.STALE_DAYS,
                        "sparkg": charts.spark(nums, a["lo"], a["hi"]),
                        "rangebar": charts.range_bar(num, a["lo"], a["hi"]) if len(nums) < 2 else None})
    notable = notable_labs(observations, {x["key"] for x in metrics}, today_d)
    meds =[x for x in (compact.medication(r) for r in med_rows) if x.get("status") in MED_ACTIVE]
    conds = [compact.condition(r) for r in cond_rows]
    today = date.today().isoformat()
    appts = []
    for r in appt_rows:
        a = r["resource_raw"]
        start = (a.get("start") or "")[:10]
        if start >= today and a.get("status") in ("booked", "proposed", "pending"):
            appts.append({"date": start, "what": a.get("description") or "Lịch hẹn"})
    appts.sort(key=lambda x: x["date"])
    # Một lần đi khám thường có nhiều phiếu (xét nghiệm, phiếu khám, đơn thuốc) → mỗi phiếu một Encounter.
    # Gộp theo (ngày, nơi khám) để dòng thời gian hiện ĐÚNG MỘT lần khám.
    visits: dict[tuple, dict] = {}
    all_visits: set[tuple] = set()
    for r in enc_rows:
        x = compact.encounter(r)
        key = (x.get("date"), compact.fold(x.get("facility")))
        all_visits.add(key)
        v = visits.get(key)
        if v is None:
            if len(visits) >= encounters_limit:
                continue
            x["diagnoses"] = _unique(c["name"] for c in conds if c.get("date") == x.get("date") and c.get("name"))[:4]
            x["sid"], x["rid"] = r.get("source_id"), r.get("source_resource_id")
            visits[key] = x
        elif not v.get("reason") and x.get("reason"):
            v["reason"] = x["reason"]
    encounters = list(visits.values())
    allergies = allergy_list(alg_rows)
    return {"member": m, "metrics": metrics, "basics": basics(observations, m.get("age")), "meds": meds[:10],
            "chronic": [{"name": n} for n in _unique(c["name"] for c in conds
                                                     if c.get("clinical_status") == "active" and c.get("name"))],
            "appointments": appts[:5], "encounters": encounters,
            "notable": notable,
            "abnormal": [x for x in metrics if x["flag"]] + [x for x in notable if not x["stale"]],
            "allergies": allergies, "active_allergies": [a for a in allergies if a["active"]],
            "immunizations": immunization_list(imm_rows),
            "visit_dates": sorted(d for d, _ in all_visits if d),
            "counts": {"Observation": len(obs_rows), "MedicationRequest": len(med_rows), "Encounter": len(all_visits),
                       "Condition": len(conds), "AllergyIntolerance": len(alg_rows), "Immunization": len(imm_rows)}}


# ---- chỉ số đáng chú ý NGOÀI nhóm chỉ số chính: lần đo gần nhất bị phiếu đánh dấu (H/L, ngoài khoảng tham chiếu)
# chỉ số phụ của công thức máu / que thử nước tiểu: lệch nhẹ thường không có ý nghĩa riêng → không đưa lên thẻ
MINOR = {"mpv", "pdw", "pct-plt", "p-lcr", "rdw-cv", "rdw-sd", "mch", "mchc", "mono-pct", "mono-abs", "baso-pct",
         "baso-abs", "ig-pct", "ig-abs", "nrbc-pct", "nrbc-abs", "u-sg", "u-ph", "u-ubg", "u-asc"}
GOOD_WHEN_HIGH = {"hbsab", "hdl", "egfr"}          # cao là tốt (kháng thể bảo vệ, HDL) → "Cao" không phải điều đáng lo
# quan trọng hơn → lên trước (cùng mức độ mới / cũ)
IMPORTANT = ["hbv-dna", "hbsag", "hcv-ab", "alt", "ast", "ggt", "plt", "hgb", "wbc", "neut-abs", "neut-pct", "egfr",
             "creat", "urea", "k", "na", "ca", "tsh", "ft4", "crp", "hs-crp", "afp", "psa", "uric", "vitd", "rbc", "hct"]
# xét nghiệm ngoài danh mục chuẩn (khoá = tên bỏ dấu): quan trọng → xếp ngay sau mục IMPORTANT có số thứ tự gần nhất
IMPORTANT_NAMES = {"m2bpgi": 6.5, "fev1/fvc": 11.5, "fev1 (": 11.6}
# phụ: bản đo lại sau thuốc giãn phế quản, chỉ số hô hấp ký phụ, creatinin niệu (chỉ là mẫu số để tính tỷ lệ)
MINOR_NAMES = re.compile(r"sau dan phe quan|^fef|^svc|^fvc|^pefr|fev1/svc|creatinin (nieu|nuoc tieu)")
POSITIVE = re.compile(r"^(pos|positive|duong tinh|reactive|phan ung)")


def _short(name: str | None) -> str:
    """'M2BPGi (Mac-2 Binding Protein …)' → 'M2BPGi' cho ô chỉ số nhỏ."""
    n = (name or "?").split(" — ")[0]
    return n.split(" (")[0] if len(n) > 24 and " (" in n else n


def notable_labs(observations: list[dict], skip_keys: set[str], today_d: date) -> list[dict]:
    """Ô chỉ số cho các xét nghiệm có lần đo GẦN NHẤT ngoài ngưỡng theo phiếu (không thuộc nhóm chỉ số chính),
    xếp: mới trước cũ, quan trọng trước, rồi theo ngày. Mỗi cặp %/số lượng (vd bạch cầu ái toan % và #) chỉ giữ một."""
    by_key: dict[str, list[dict]] = {}
    for o in observations:                                   # mới → cũ
        if o.get("category") != "vital-signs":
            by_key.setdefault(analytes.key(o), []).append(o)
    out = []
    for key, series in by_key.items():
        last = series[0]
        if key in skip_keys or key in MINOR or MINOR_NAMES.search(key) or not is_flagged(last):
            continue
        if key.endswith("-pct") and key[:-4] + "-abs" in by_key:     # phiếu có số lượng tuyệt đối → bỏ dạng %
            continue
        conv = series_numbers(series)
        num = conv[0]
        a = watch.assess(key, last, number(last.get("value")), last.get("reference_range"), parse_ref)
        if key in GOOD_WHEN_HIGH and a["status"] == "high":
            continue
        status = a["status"] or "abnormal"
        if num is None and isinstance(last.get("value"), str):
            status_label = "Dương tính" if POSITIVE.match(compact.fold(last["value"])) else "Bất thường"
        else:
            status_label = watch.label_for(key, status)
        nums = [n for n in reversed(conv[:12]) if n is not None]
        prev = next(((o, x) for o, x in zip(series[1:], conv[1:]) if x is not None), (None, None))
        unit = (last.get("value") or {}).get("unit") or "" if isinstance(last.get("value"), dict) else ""
        age = watch.days_since(last.get("date"), today_d)
        out.append({"label": _short(analytes.display_name(last)), "key": key, "kind": "lab",
                    "about": analyte_about.about(last), "value": value_text(last.get("value")), "date": last.get("date"),
                    "ref": last.get("reference_range"), "flag": True, "count": len(series),
                    "status": status, "status_label": status_label, "level": "out",
                    "basis": a["basis"] or "phieu", "basis_text": a["basis_text"] or "đánh giá trên phiếu",
                    "delta": watch.delta(num, prev[1], (prev[0] or {}).get("date"), a["lo"], a["hi"], unit),
                    "age_days": age, "stale": age is not None and age > watch.STALE_DAYS,
                    "sparkg": charts.spark(nums, a["lo"], a["hi"]),
                    "rangebar": charts.range_bar(num, a["lo"], a["hi"]) if len(nums) < 2 else None,
                    "spark": sparkline_points(nums), "trend": ""})
    rank: dict[str, float] = {k: i for i, k in enumerate(IMPORTANT)}

    def order(x: dict) -> tuple:
        k = x["key"]
        r = rank.get(k, next((v for p, v in IMPORTANT_NAMES.items() if k.startswith(p)), None))
        return x["stale"], 0 if r is not None else (1 if analytes.BY_ID.get(k) else 2), r or 0
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    out.sort(key=order)
    return out


def _unique(names) -> list[str]:
    seen, out = set(), []
    for n in names:
        k = compact.fold(n)
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out


# ------------------------------------------------------------------ nhóm xét nghiệm (bảng)
# chỉ số chuẩn → nhóm cố định (thứ tự trong nhóm = thứ tự liệt kê); chỉ số lạ → tiền tố tên ("Tinh dịch đồ – Thể tích")
# hoặc "Nhóm: …" ghi trên phiếu. Nhóm chỉ hiện thành một thẻ khi có từ 2 chỉ số.
PANELS = [
    ("cong-thuc-mau", "Công thức máu", ["wbc", "neut-pct", "neut-abs", "lymph-pct", "lymph-abs", "mono-pct", "mono-abs",
                                         "eos-pct", "eos-abs", "baso-pct", "baso-abs", "ig-pct", "ig-abs", "rbc", "hgb", "hct",
                                         "mcv", "mch", "mchc", "rdw-cv", "rdw-sd", "nrbc-pct", "nrbc-abs", "plt", "mpv", "pdw",
                                         "pct-plt", "p-lcr"]),
    ("duong-huyet", "Đường huyết", ["glucose", "hba1c"]),
    ("mo-mau", "Mỡ máu", ["chol", "ldl", "hdl", "non-hdl", "tg"]),
    ("chuc-nang-than", "Chức năng thận", ["creat", "egfr", "urea", "uric"]),
    ("chuc-nang-gan", "Chức năng gan", ["ast", "alt", "ggt"]),
    ("dien-giai", "Điện giải", ["na", "k", "cl", "ca"]),
    ("tuyen-giap", "Tuyến giáp", ["tsh", "ft4", "ft3"]),
    ("viem-gan", "Viêm gan virus", ["hbsag", "hbsab", "hbeag", "hbv-dna", "hcv-ab"]),
    ("nuoc-tieu", "Tổng phân tích nước tiểu", ["u-sg", "u-ph", "u-pro", "u-glu", "u-ket", "u-bil", "u-blood", "u-nit",
                                                "u-leu", "u-ubg", "u-asc"]),
]
PANEL_OF = {aid: (k, name, i) for k, name, ids in PANELS for i, aid in enumerate(ids)}
NAME_PREFIX = re.compile(r"^(.{3,60}?)\s+[–—-]\s+(.+)$")
GROUP_NOTE = re.compile(r"Nhóm:\s*([^;]+)")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", compact.fold(text)).strip("-")[:60] or "nhom"


def _report_group(obs: list[dict]) -> str | None:
    """'Nhóm: …' hay gặp nhất trên các phiếu của chỉ số này (bỏ chú thích trong ngoặc)."""
    seen = [re.sub(r"\s*\(.*$", "", m.group(1)).strip() for o in obs if (m := GROUP_NOTE.search(o.get("note") or ""))]
    return Counter(seen).most_common(1)[0][0] if seen else None


def panel_of(g: dict) -> dict | None:
    if g.get("vital"):
        return None
    if g["key"] in PANEL_OF:
        k, name, i = PANEL_OF[g["key"]]
        return {"key": k, "name": name, "order": i, "short": g["name"]}
    m = NAME_PREFIX.match(g["name"] or "")
    if m:
        return {"key": slug(m.group(1)), "name": m.group(1).strip(), "order": 1000 + g["order"], "short": m.group(2).strip()}
    if g.get("report_group"):
        return {"key": slug(g["report_group"]), "name": g["report_group"], "order": 1000 + g["order"], "short": g["name"]}
    return None


def lab_sections(labs: list[dict]) -> list[dict]:
    """Danh sách thẻ cho trang xét nghiệm: nhóm (≥ 2 chỉ số cùng nhóm) gộp thành một thẻ, còn lại để riêng.
    Giữ thứ tự của lab_history (lần đo gần nhất trước; xét nghiệm trước sinh tồn)."""
    panels: dict[str, list[dict]] = {}
    for g in labs:
        if g.get("panel"):
            panels.setdefault(g["panel"]["key"], []).append(g)
    out, done = [], set()
    for g in labs:
        p = g.get("panel")
        if p and len(panels[p["key"]]) >= 2:
            if p["key"] in done:
                continue
            done.add(p["key"])
            items = sorted(panels[p["key"]], key=lambda x: x["panel"]["order"])
            last = max((x["last"]["date"] or "") for x in items)
            out.append({"type": "panel", "key": p["key"], "name": p["name"], "items": items, "last_date": last,
                        "vital": False, "flagged": [x for x in items if x["last"]["flag"]],
                        "n_recent": sum(1 for x in items if (x["last"]["date"] or "") == last)})
        else:
            out.append({"type": "single", "g": g, "vital": g.get("vital")})
    return out


def find_panel(labs: list[dict], key: str) -> dict | None:
    return next((s for s in lab_sections(labs) if s["type"] == "panel" and s["key"] == key), None)


async def lab_history(records: HealthRecords, m: dict) -> list[dict]:
    """Mọi xét nghiệm của một người, gom theo loại, kèm chuỗi theo thời gian (cũ → mới)."""
    by_key: dict[str, list[dict]] = {}
    for r in await records._rows(m, "Observation"):  # mới → cũ
        o = compact.observation(r)
        by_key.setdefault(analytes.key(o), []).append(o)
    groups: dict[str, dict] = {}
    for order, (key, obs) in enumerate(by_key.items()):
        first = obs[0]
        nums = series_numbers(obs) if first.get("category") != "vital-signs" else [number(o.get("value")) for o in obs]
        names = list(dict.fromkeys(o.get("name") for o in obs if o.get("name")))
        g = groups[key] = {"key": key, "name": analytes.display_name(first), "code": next((o["code"] for o in obs if o.get("code")), None),
                           "points": [], "ref": next((o["reference_range"] for o in obs if o.get("reference_range")), None),
                           "vital": first.get("category") == "vital-signs", "about": analyte_about.about(first),
                           "log": key in analytes.LOG_SCALE,
                           "names_on_reports": names if names != [analytes.display_name(first)] else [],
                           "order": order, "report_group": _report_group(obs)}
        g["panel"] = panel_of(g)
        for o, x in zip(obs, nums):
            g["points"].append({"date": o.get("date"), "value": value_text(o.get("value")), "num": x, "flag": is_flagged(o),
                                "name": o.get("name"),
                                "below": x is None and key in analytes.LOG_SCALE and analytes.undetected(o),
                                "converted": x is not None and analytes.unit_of(o) not in (None, analytes.series_unit(obs))})
    out = []
    for g in groups.values():
        g["points"].sort(key=lambda p: p["date"] or "")
        g["spark"] = sparkline_points([p["num"] for p in g["points"] if p["num"] is not None])
        g["last"] = g["points"][-1]
        out.append(g)
    out.sort(key=lambda g: g["last"]["date"] or "", reverse=True)
    out.sort(key=lambda g: g["vital"])  # xét nghiệm trước, chỉ số sinh tồn sau (sort ổn định giữ thứ tự ngày)
    return out


# ------------------------------------------------------------------ bước 4: dòng thời gian, biểu đồ, bản ghi
TYPE_LABEL = {
    "Encounter": "Lần khám", "Condition": "Chẩn đoán", "Observation": "Chỉ số / xét nghiệm",
    "MedicationRequest": "Đơn thuốc", "MedicationStatement": "Thuốc đang dùng", "DiagnosticReport": "Phiếu kết quả",
    "Procedure": "Thủ thuật", "Immunization": "Tiêm chủng", "DocumentReference": "Tài liệu", "Media": "Hình ảnh",
    "AllergyIntolerance": "Dị ứng", "Patient": "Người bệnh", "Organization": "Cơ sở y tế",
    "Practitioner": "Nhân viên y tế", "Appointment": "Lịch hẹn", "CarePlan": "Kế hoạch điều trị",
    "CareTeam": "Nhóm điều trị", "Goal": "Mục tiêu", "Coverage": "Bảo hiểm",
    "Claim": "Hồ sơ bảo hiểm (kiểu Mỹ)", "ExplanationOfBenefit": "Giải trình bảo hiểm (kiểu Mỹ)",
    "Provenance": "Nguồn gốc dữ liệu", "Device": "Thiết bị", "ImagingStudy": "Ảnh chẩn đoán", "Location": "Địa điểm",
    "ServiceRequest": "Chỉ định", "Binary": "Tệp", "Composition": "Văn bản tổng hợp",
}
TIMELINE_TYPES = ["Encounter", "Condition", "Observation", "MedicationRequest", "DiagnosticReport", "Procedure",
                  "Immunization", "DocumentReference", "AllergyIntolerance"]


def _summary(rtype: str, row: dict) -> str:
    fn = next((f for t, f in compact.RECORD_TYPES.values() if t == rtype), None)
    item = fn(row) if fn else {}
    if rtype == "Encounter":
        return " · ".join(x for x in (item.get("type"), item.get("reason")) if x) or "Lần khám"
    if rtype == "DiagnosticReport":
        return " — ".join(x for x in (item.get("name"), (item.get("conclusion") or "")[:120]) if x)
    if rtype == "DocumentReference":
        att = ((row["resource_raw"].get("content") or [{}])[0].get("attachment") or {})
        return " — ".join(x for x in (item.get("type"), att.get("title")) if x) or "Tài liệu"
    return item.get("name") or row.get("sort_title") or rtype


async def timeline(records: HealthRecords, m: dict) -> list[dict]:
    """Mỗi NGÀY một mốc: nơi khám, chẩn đoán, chỉ số (gom, nêu chỉ số ngoài ngưỡng), thuốc, phiếu, tài liệu…"""
    batches = await asyncio.gather(*[records._rows(m, t) for t in TIMELINE_TYPES])
    days: dict[str, dict] = {}
    for rtype, rows in zip(TIMELINE_TYPES, batches):
        for r in rows:
            day = (r.get("sort_date") or "")[:10]
            if not day:
                continue
            d = days.setdefault(day, {"date": day, "facilities": [], "groups": {}, "labs": [], "vitals": [],
                                      "abnormal": []})
            ref = {"sid": r["source_id"], "rid": r["source_resource_id"]}
            if rtype == "Observation":
                o = compact.observation(r)
                entry = {**ref, "name": o.get("name"), "value": value_text(o.get("value")),
                         "flag": is_flagged(o)}
                (d["vitals"] if o.get("category") == "vital-signs" else d["labs"]).append(entry)
                if entry["flag"]:
                    d["abnormal"].append(entry)
                continue
            if rtype == "Encounter":
                fac = compact.encounter(r).get("facility")
                if fac and fac not in d["facilities"]:
                    d["facilities"].append(fac)
            text = _summary(rtype, r)
            group = d["groups"].setdefault(rtype, [])
            if rtype in ("Condition", "MedicationRequest") and any(compact.fold(x["text"]) == compact.fold(text) for x in group):
                continue  # cùng chẩn đoán/thuốc ghi lại trên nhiều phiếu của một lần khám → hiện một lần
            group.append({**ref, "text": text})
    out = []
    for day in sorted(days, reverse=True):
        d = days[day]
        d["groups"] = [{"label": TYPE_LABEL.get(t, t), "type": t, "items": d["groups"][t]}
                       for t in TIMELINE_TYPES if t in d["groups"]]
        out.append(d)
    return out


def parse_ref(text: str | None) -> tuple[float | None, float | None]:
    """'3,9 - 6,4' / '3.9–6.4 mmol/L' / '< 5,2' / '> 0,9' → (thấp, cao)."""
    if not text:
        return None, None
    t = text.strip().replace(",", ".")
    # "3.9-6.4" / "70-110" (viết liền, rất hay gặp trên phiếu VN): dấu gạch là DẤU NỐI, không phải dấu âm của số sau
    m = re.search(r"(-?\d+(?:\.\d+)?)\s*(?:-|–|—|~|đến|to)\s*(\d+(?:\.\d+)?)", t)
    if m and not t.startswith(("<", "≤", ">", "≥")):
        return float(m.group(1)), float(m.group(2))
    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", t)]
    if not nums:
        return None, None
    if t.startswith(("<", "≤")):
        return None, nums[0]
    if t.startswith((">", "≥")):
        return nums[0], None
    return None, None


NORMAL_TEXT = re.compile(r"^(neg|negative|am tinh|khong|norm|normal|binh thuong|non-reactive|khong phat hien|trong|vang)\b")
TRACE_TEXT = re.compile(r"^(trace|vet)\b")


def qual_strip(points: list[dict]) -> dict | None:
    """Kết quả định tính (Negative / Trace / 1+ / Positive…) không vẽ được đường xu hướng → dải mốc theo thời gian,
    tô màu theo bình thường / vết / bất thường, kèm tóm tắt. None nếu chuỗi chủ yếu là số."""
    texts = [p for p in points if p.get("num") is None and p.get("value")]
    if len(texts) < max(1, len(points) // 2):
        return None
    items, n_norm, last_abn = [], 0, None
    for p in points:  # cũ → mới
        f = compact.fold(str(p.get("value"))).strip()
        if p.get("flag"):
            level = "abn"
        elif NORMAL_TEXT.match(f):
            level = "ok"
        elif TRACE_TEXT.match(f):
            level = "trace"
        else:
            level = "other"
        n_norm += level == "ok"
        if level in ("abn", "trace"):
            last_abn = p.get("date")
        items.append({"date": p.get("date"), "value": p.get("value"), "level": level})
    return {"items": items, "n": len(items), "n_ok": n_norm, "last_abn": last_abn,
            "all_ok": n_norm == len(items)}


def chart(points: list[dict], ref: str | None, w: int = 640, h: int = 230, log: bool = False) -> dict | None:
    """Biểu đồ xu hướng một chỉ số (đường + vùng + dải tham chiếu + lớp hover). None nếu < 2 điểm vẽ được.
    log=True (tải lượng virus): trục log, kết quả "dưới ngưỡng phát hiện" nằm ở đáy trục, không vẽ dải tham chiếu
    (ngưỡng trên phiếu mỗi nơi một đơn vị / kỹ thuật)."""
    if log:
        return charts.trend(points, None, None, w=w, h=h, log=True)
    lo_ref, hi_ref = parse_ref(ref)
    return charts.trend(points, lo_ref, hi_ref, w=w, h=h)
