"""Dựng dữ liệu hiển thị cho từng thành viên từ kho hồ sơ (chỉ số chính, xu hướng, thuốc, lần khám, lịch hẹn).

Đọc giá trị / ngưỡng / cờ theo labvalues, nhận chỉ số theo analytes, trạng thái bệnh / thuốc / dị ứng và cách gộp lần
khám theo compact — trang này chỉ GHÉP lại, không tự đặt quy tắc riêng."""
from __future__ import annotations

import asyncio
import re
from datetime import date

from .. import analyte_about, analytes, compact, conditions, labvalues
from ..dates import days_between
from ..labvalues import number, value_text
from ..records import HealthRecords
from . import charts, fhir_view, practitioners, reminders, watch
from .fhir_view import TYPE_LABEL
from .panels import obs_panel, panel_groups, panel_of, report_group, series_panel
from .vaccines import NEXT_DOSE_RE, slip_vaccine, vaccines_due  # noqa: F401 (tên cũ, module khác nhập từ đây)

# Chỉ số chính (thứ tự hiện trên thẻ): (nhãn, chỉ số chuẩn analytes | None, chỉ số sinh tồn analytes.VITALS | None,
# từ khoá tên cho bản ghi KHÔNG nhận ra được). Mã LOINC chấp nhận lấy từ danh mục, không chép lại ở đây.
KEY_METRICS = [
    ("Huyết áp", None, "huyet_ap", ("huyet ap", "blood pressure")),
    ("Đường huyết", "glucose", None, ("glucose", "duong huyet")),
    ("HbA1c", "hba1c", None, ("hba1c",)),
    ("LDL-C", "ldl", None, ("ldl",)),
    ("Cholesterol", "chol", None, ("cholesterol toan phan",)),
    ("Triglycerid", "tg", None, ("triglycerid",)),
    ("Creatinin", "creat", None, ("creatinin",)),
    ("Cân nặng", None, "can_nang", ("can nang", "body weight")),
    ("BMI", None, "bmi", ("bmi", "body mass index")),
]
# cao là tốt (kháng thể bảo vệ, HDL, độ lọc cầu thận) → "Cao" / "Dương tính" không phải điều đáng lo
GOOD_WHEN_HIGH = {"hbsab", "hdl", "egfr"}


def metric_codes(analyte: str | None, vital: str | None) -> frozenset:
    return analytes.BY_ID[analyte].codes if analyte else analytes.VITALS[vital].codes


def is_flagged(o: dict, gender: str | None = None) -> bool:
    """Ngoài ngưỡng: theo đánh giá ghi trên phiếu; phiếu KHÔNG có đánh giá (hoặc ghi chữ lạ) thì so với khoảng tham
    chiếu trên phiếu (dữ liệu từ cổng bệnh viện / Synthea thường chỉ có khoảng tham chiếu). Dùng chung cho mọi trang."""
    status = labvalues.interp_status(o.get("interpretation"))
    if status:
        return status in labvalues.OUT_OF_RANGE
    # "Positive" không đánh giá: bất thường khi phiếu coi âm tính là bình thường (HBsAg, HCV…), trừ kháng thể bảo vệ
    if labvalues.is_positive(o.get("value")) and analytes.key(o) not in GOOD_WHEN_HIGH \
            and labvalues.NEGATIVE_REF.search(compact.fold(o.get("reference_range"))):
        return True
    lo, hi = labvalues.parse_range(o.get("reference_range"), gender=gender)
    return labvalues.outside(number(o.get("value")), lo, hi, labvalues.comparator(o.get("value"))) in ("high", "low")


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
    """Giá trị số của chuỗi (mới → cũ), đổi về đơn vị của lần đo mới nhất — để xu hướng không so mg/dL với mmol/L.
    Lần đo khác đơn vị mà không đổi được → None (không vẽ lẫn). Huyết áp → tâm thu."""
    unit = analytes.series_unit(series)
    out = []
    for o in series:
        x = analytes.convert(o, unit) if unit else None
        out.append(x if x is not None else (number(o.get("value")) if analytes.unit_of(o) in (None, unit) else None))
    return out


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
                  "active": a.get("clinical_status") in compact.ALLERGY_ACTIVE, "sid": r["source_id"],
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


def _latest_vital(observations: list[dict], kind: str, numeric: bool = True) -> dict | None:
    """Lần ghi mới nhất (danh sách mới → cũ) của một chỉ số sinh tồn, có giá trị (số nếu numeric)."""
    vital = analytes.VITALS[kind]
    for o in observations:
        if analytes.vital_of(o) is vital and o.get("value") is not None and (not numeric or number(o["value"]) is not None):
            return o
    return None


def _blood_type(observations: list[dict]) -> dict | None:
    abo = rh = date_abo = None
    for o in observations:  # mới → cũ: lần định nhóm gần nhất thắng
        a, v = analytes.identify(o), o.get("value")
        if not isinstance(v, str) or a is None or a.id not in ("abo", "rhd"):
            continue
        fv = compact.fold(v).strip()
        if a.id == "rhd" and rh is None:
            rh = "+" if re.match(r"(duong|pos|\+)", fv) else ("−" if re.match(r"(am|neg|-)", fv) else None)
        elif a.id == "abo" and abo is None and re.fullmatch(r"(a|b|ab|o)", fv):
            abo, date_abo = v.strip().upper(), o.get("date")
    if not abo:
        return None
    return {"label": "Nhóm máu", "value": abo + (f" Rh{rh}" if rh else ""), "date": date_abo}


def basics(observations: list[dict], age: int | None) -> list[dict]:
    """Chỉ số nền cho đầu trang người: chiều cao, cân nặng, BMI, nhóm máu, huyết áp — lần ghi mới nhất, kèm ngày."""
    out = []
    h = _latest_vital(observations, "chieu_cao")
    w = _latest_vital(observations, "can_nang")
    if h:
        out.append({"label": "Chiều cao", "value": value_text(h["value"]), "date": h.get("date")})
    if w:
        out.append({"label": "Cân nặng", "value": value_text(w["value"]), "date": w.get("date")})
    bmi = _latest_vital(observations, "bmi")
    if bmi and (not w or (bmi.get("date") or "") >= (w.get("date") or "")):
        out.append({"label": "BMI", "value": _one_decimal(number(bmi["value"])), "date": bmi.get("date")})
    elif w and h and (age is None or age >= 18):
        hm = number(h["value"]) / (100 if (labvalues.unit(h["value"]) or "cm").lower() == "cm" else 1)
        kg = number(w["value"]) / (1000 if (labvalues.unit(w["value"]) or "kg").lower() == "g" else 1)
        if hm > 0.5:
            out.append({"label": "BMI", "value": _one_decimal(kg / hm / hm), "date": w.get("date"),
                        "note": "tính từ cân nặng và chiều cao gần nhất"})
    bt = _blood_type(observations)
    if bt:
        out.append(bt)
    bp = _latest_vital(observations, "huyet_ap", numeric=False)
    if bp:
        out.append({"label": "Huyết áp", "value": value_text(bp["value"]), "date": bp.get("date")})
    return out


def _one_decimal(x: float) -> str:
    return f"{x:.1f}".replace(".", ",")


def _tile(label: str, key: str, kind: str, series: list[dict], conv: list[float | None], a: dict, today_d: date,
          **extra) -> dict:
    """MỘT ô chỉ số (thẻ chỉ số chính / xét nghiệm đáng chú ý): giá trị gần nhất, trạng thái so với ngưỡng (ghi rõ
    ngưỡng lấy từ đâu), so với lần trước, độ cũ, sparkline. series/conv: mới → cũ."""
    last = series[0]
    nums = [n for n in reversed(conv[:12]) if n is not None]
    prev = next(((o, x) for o, x in zip(series[1:], conv[1:]) if x is not None), (None, None))
    unit = labvalues.unit(last.get("value")) or ""
    age = days_between(last.get("date"), today_d)
    return {"label": label, "key": key, "kind": kind, "panel": series_panel(series),
            "about": analyte_about.about(last), "value": value_text(last.get("value")), "date": last.get("date"),
            "ref": last.get("reference_range"), "count": len(series),
            "basis": a["basis"], "basis_text": a["basis_text"],
            "delta": watch.delta(conv[0], prev[1], (prev[0] or {}).get("date"), a["lo"], a["hi"], unit),
            "age_days": age, "stale": age is not None and age > watch.STALE_DAYS,
            "sparkg": charts.spark(nums, a["lo"], a["hi"]),
            "rangebar": charts.range_bar(conv[0], a["lo"], a["hi"]) if len(nums) < 2 else None,
            "spark": sparkline_points(nums), **extra}


def _trend(conv: list[float | None]) -> str:
    nums = [n for n in reversed(conv[:12]) if n is not None]
    if len(nums) < 2 or nums[-2] == 0:
        return ""
    pct = (nums[-1] - nums[-2]) / abs(nums[-2]) * 100
    return "→" if abs(pct) < 3 else ("↑" if pct > 0 else "↓")


def key_metrics(observations: list[dict], today_d: date, gender: str | None = None) -> list[dict]:
    """Ô chỉ số chính (KEY_METRICS) — có ô khi người đó từng đo chỉ số ấy."""
    out = []
    for label, analyte, vital, words in KEY_METRICS:
        series = metric_series(observations, metric_codes(analyte, vital), words, analyte)
        if not series:
            continue
        last = series[0]
        conv = series_numbers(series)
        a = watch.assess(label, last, number(last.get("value")), last.get("reference_range"), gender=gender)
        level = watch.LEVEL.get(a["status"]) if a["status"] else None
        out.append(_tile(label, analytes.key(last), "key", series, conv, a, today_d,
                         trend=_trend(conv), flag=level == "out", status=a["status"],
                         status_label=watch.label_for(label, a["status"]), level=level))
    return out


# ---- chỉ số đáng chú ý NGOÀI nhóm chỉ số chính: lần đo gần nhất bị phiếu đánh dấu (H/L, ngoài khoảng tham chiếu)
# chỉ số phụ của công thức máu / que thử nước tiểu: lệch nhẹ thường không có ý nghĩa riêng → không đưa lên thẻ
MINOR = {"mpv", "pdw", "pct-plt", "p-lcr", "rdw-cv", "rdw-sd", "mch", "mchc", "mono-pct", "mono-abs", "baso-pct",
         "baso-abs", "ig-pct", "ig-abs", "nrbc-pct", "nrbc-abs", "u-sg", "u-ph", "u-ubg", "u-asc"}
# quan trọng hơn → lên trước (cùng mức độ mới / cũ)
IMPORTANT = ["hbv-dna", "hbsag", "hcv-ab", "alt", "ast", "ggt", "plt", "hgb", "wbc", "neut-abs", "neut-pct", "egfr",
             "creat", "urea", "k", "na", "ca", "tsh", "ft4", "crp", "hs-crp", "afp", "psa", "uric", "vitd", "rbc", "hct"]
# xét nghiệm ngoài danh mục chuẩn (khoá = tên bỏ dấu): quan trọng → xếp ngay sau mục IMPORTANT có số thứ tự gần nhất
IMPORTANT_NAMES = {"m2bpgi": 6.5, "fev1/fvc": 11.5, "fev1 (": 11.6}
# phụ: bản đo lại sau thuốc giãn phế quản, chỉ số hô hấp ký phụ, creatinin niệu (chỉ là mẫu số để tính tỷ lệ)
MINOR_NAMES = re.compile(r"sau dan phe quan|^fef|^svc|^fvc|^pefr|fev1/svc|creatinin (nieu|nuoc tieu)")


def _short(name: str | None) -> str:
    """'M2BPGi (Mac-2 Binding Protein …)' → 'M2BPGi' cho ô chỉ số nhỏ."""
    n = (name or "?").split(" — ")[0]
    return n.split(" (")[0] if len(n) > 24 and " (" in n else n


def notable_labs(observations: list[dict], skip_keys: set[str], today_d: date, gender: str | None = None) -> list[dict]:
    """Ô chỉ số cho các xét nghiệm có lần đo GẦN NHẤT ngoài ngưỡng theo phiếu (không thuộc nhóm chỉ số chính),
    xếp: mới trước cũ, quan trọng trước, rồi theo ngày. Mỗi cặp %/số lượng (vd bạch cầu ái toan % và #) chỉ giữ một."""
    by_key: dict[str, list[dict]] = {}
    for o in observations:                                   # mới → cũ
        if o.get("category") != "vital-signs":
            by_key.setdefault(analytes.key(o), []).append(o)
    out = []
    for key, series in by_key.items():
        last = series[0]
        if key in skip_keys or key in MINOR or MINOR_NAMES.search(key) or not is_flagged(last, gender=gender):
            continue
        if key.endswith("-pct") and key[:-4] + "-abs" in by_key:     # phiếu có số lượng tuyệt đối → bỏ dạng %
            continue
        conv = series_numbers(series)
        a = watch.assess(key, last, number(last.get("value")), last.get("reference_range"), gender=gender)
        if key in GOOD_WHEN_HIGH and a["status"] == "high":
            continue
        status = a["status"] or "abnormal"
        if conv[0] is None and isinstance(last.get("value"), str):
            status_label = "Dương tính" if labvalues.is_positive(last["value"]) else "Bất thường"
        else:
            status_label = watch.label_for(key, status)
        out.append(_tile(_short(analytes.display_name(last)), key, "lab", series, conv,
                         {**a, "basis": a["basis"] or "phieu", "basis_text": a["basis_text"] or "đánh giá trên phiếu"},
                         today_d, trend="", flag=True, status=status, status_label=status_label, level="out"))
    rank: dict[str, float] = {k: i for i, k in enumerate(IMPORTANT)}

    def order(x: dict) -> tuple:
        k = x["key"]
        r = rank.get(k, next((v for p, v in IMPORTANT_NAMES.items() if k.startswith(p)), None))
        return x["stale"], 0 if r is not None else (1 if analytes.BY_ID.get(k) else 2), r or 0
    out.sort(key=lambda x: x["date"] or "", reverse=True)
    out.sort(key=order)
    return out


async def member_view(records: HealthRecords, m: dict, encounters_limit: int = 6, today_d: date | None = None,
                      skipped: set[str] | frozenset[str] = frozenset()) -> dict:
    """Hồ sơ một người cho các trang. skipped: khoá các việc cần làm người này đã "Bỏ qua" (actions.skipped) — hẹn đã
    bỏ qua không còn trong lịch hẹn / quá hẹn; các việc khác actions.member_actions tự lọc theo v["skipped"]."""
    obs_rows, med_rows, enc_rows, cond_rows, appt_rows, alg_rows, imm_rows = await asyncio.gather(
        records.rows(m, "Observation"), records.rows(m, "MedicationRequest"), records.rows(m, "Encounter"),
        records.rows(m, "Condition"), records.rows(m, "Appointment"), records.rows(m, "AllergyIntolerance"),
        records.rows(m, "Immunization"))
    observations = [compact.observation(r) for r in obs_rows]  # mới → cũ
    today_d = today_d or date.today()
    gender = m.get("gender")
    metrics = key_metrics(observations, today_d, gender=gender)
    notable = notable_labs(observations, {x["key"] for x in metrics}, today_d, gender=gender)
    meds = [x for x in (compact.medication(r, today_d.isoformat()) for r in med_rows) if compact.medication_current(x)]
    conds = [compact.condition(r) for r in cond_rows]
    # Một lần đi khám có nhiều phiếu → mỗi phiếu một Encounter: gộp theo compact.visit_key (ngày, nơi khám).
    visits: dict[tuple, dict] = {}
    papers: dict[tuple, list[dict]] = {}
    all_visits: set[tuple] = set()
    for r in enc_rows:
        x = compact.encounter(r)
        key = compact.visit_key(x)
        all_visits.add(key)
        papers.setdefault(key, []).append(dict(x))
        v = visits.get(key)
        if v is None:
            if len(visits) >= encounters_limit:
                continue
            x["diagnoses"] = _unique(c["name"] for c in conds if c.get("date") == x.get("date") and c.get("name"))[:4]
            x["sid"], x["rid"] = r.get("source_id"), r.get("source_resource_id")
            visits[key] = x
        elif not v.get("reason") and x.get("reason"):
            v["reason"] = x["reason"]
    for key, v in visits.items():
        v["notes"] = compact.visit_notes(papers[key])
    encounters = list(visits.values())
    allergies = allergy_list(alg_rows)
    facility_of = {x.get("date"): x.get("facility") for x in (compact.encounter(r) for r in enc_rows) if x.get("facility")}
    visit_dates = sorted(d for d, _ in all_visits if d)
    tracked = conditions.tracked(cond_rows)
    fu = followups(appt_rows, enc_rows, conds, today_d, skipped)
    rx = prescription_days(med_rows, facility_of, conds, tracked, today_d)
    vdue = vaccines_due(imm_rows)
    soon = date.fromordinal(today_d.toordinal() + VACCINE_SOON_DAYS).isoformat()
    return {"member": m, "metrics": metrics, "basics": basics(observations, m.get("age")), "meds": meds[:10],
            "chronic": [{"name": n} for n in _unique(c["name"] for c in conds
                                                     if compact.condition_active(c) and c.get("name"))],
            "tracked": tracked, "skipped": skipped,
            "appointments": fu["upcoming"][:5], "missed": fu["missed"], "encounters": encounters,
            "notable": notable,
            "abnormal": [x for x in metrics if x["flag"]] + [x for x in notable if not x["stale"]],
            "allergies": allergies, "active_allergies": [a for a in allergies if a["active"]],
            "immunizations": immunization_list(imm_rows), "vaccines_due": vdue,
            # mũi đã hẹn trong VACCINE_SOON_DAYS tới hoặc đã quá hẹn → chấm màu trên nút "Tiêm chủng"
            "vaccine_soon": any(d <= soon for d in [x["date"] for x in vdue] + [
                a["date"] for a in fu["upcoming"] + fu["missed"] if a.get("vaccine") is not None]),
            "visit_dates": visit_dates,
            "last_rx": rx[0] if rx else None, "rx_days": rx,
            "counts": {"Observation": len(obs_rows), "MedicationRequest": len(med_rows), "Encounter": len(all_visits),
                       "Condition": len(conds), "AllergyIntolerance": len(alg_rows), "Immunization": len(imm_rows)}}


# ------------------------------------------------------------------ tái khám, tiêm nhắc, đơn thuốc theo ngày
APPT_OPEN = ("booked", "proposed", "pending")
VACCINE_SOON_DAYS = 45  # mũi hẹn trong chừng này ngày tới → chấm màu trên nút Tiêm chủng (như Việc cần làm)
MISSED_DAYS = 90        # hẹn đã qua tối đa chừng này ngày mà chưa thấy tái khám → "quá hẹn"


def followed_up(src: str | None, place: str | None, start: str, visits: set[tuple[str, str | None]]) -> bool:
    """Hẹn tái khám (hẹn ngày `start` từ lần khám ngày `src` ở `place` = practitioners.hospital_key) coi như đã đi khi:
    - đã QUAY LẠI đúng nơi hẹn (cùng hệ thống bệnh viện) sau lần khám đó, kể cả sớm hơn ngày hẹn: lần khám sau là kế
      hoạch mới của bác sĩ (có hẹn mới thì theo hẹn mới); hoặc
    - có lần khám ĐÚNG ngày hẹn ở bất kỳ đâu (cả nhà đổi sang nơi khác để khám lại).
    Lần khám khác nơi, khác ngày (đi tiêm, khám bệnh khác) KHÔNG xoá "quá hẹn". Không biết hẹn từ đâu (phiếu hẹn không
    kèm lần khám) thì lần khám nào từ ngày hẹn trở đi cũng tính. visits: {(ngày, hospital_key)} của mọi lần khám."""
    if not place:
        return any(day >= start for day, _ in visits)
    return any(day == start or (key == place and (not src or day > src)) for day, key in visits)


def visit_skip_key(day: str, facility: str | None) -> str:
    """Khoá "Bỏ qua" của MỘT hẹn: ngày hẹn + nơi hẹn (theo hệ thống bệnh viện). Hai phiếu của cùng lần khám cùng ghi một
    hẹn → cùng khoá, bỏ qua một lần là hết cả hai."""
    return f"hen:{day}:{practitioners.hospital_key(facility) or ''}"


def followups(appt_rows: list[dict], enc_rows: list[dict], conds: list[dict], today_d: date,
              skipped: set[str] | frozenset[str] = frozenset()) -> dict:
    """Lịch hẹn (tái khám ghi trên phiếu) → {upcoming, missed}. Mỗi hẹn kèm nơi khám và chẩn đoán của lần khám đã hẹn
    (Appointment do trình nhập sinh ra nằm CÙNG lần nhập với phiếu khám đó) — để biết đi đâu, khám lại bệnh gì.
    Hẹn đã qua ≤ MISSED_DAYS ngày mà chưa tái khám (followed_up) → missed. Cùng ngày, cùng nơi (hai phiếu của một lần
    khám cùng ghi hẹn) → một hẹn. Hẹn người dùng đã "Bỏ qua" (khoá visit_skip_key trong `skipped`) → bỏ hẳn: không còn
    trong việc cần làm, lịch tái khám, thẻ sức khoẻ, file lịch."""
    today = today_d.isoformat()
    cutoff = date.fromordinal(today_d.toordinal() - MISSED_DAYS).isoformat()
    encs = [(r.get("source_id"), compact.encounter(r)) for r in enc_rows]
    visit_of: dict[str, dict] = {}
    for sid, x in encs:                                        # mới → cũ: lần khám đầu tiên gặp của mỗi lần nhập
        visit_of.setdefault(sid, x)
    visits = {(x["date"], practitioners.hospital_key(x.get("facility"))) for _, x in encs if x.get("date")}
    upcoming, missed = [], []
    seen: set[str] = set()
    for r in appt_rows:
        a = r["resource_raw"]
        start = (a.get("start") or "")[:10]
        if not start or a.get("status") not in APPT_OPEN or start < cutoff:
            continue
        v = visit_of.get(r.get("source_id")) or {}
        key = visit_skip_key(start, v.get("facility"))
        if key in skipped or key in seen:
            continue
        seen.add(key)
        src = v.get("date")
        # hẹn của PHIẾU TIÊM CHỦNG (vd "6 trong 1 mũi 4") là lịch tiêm, không phải tái khám
        vac = slip_vaccine(v, start)
        item = {"date": start, "time": (a.get("start") or "")[11:16] or None,
                "what": ("Tiêm " + vac if vac else "Hẹn tiêm") if vac is not None else a.get("description") or "Lịch hẹn",
                "vaccine": vac,
                "facility": v.get("facility"), "from": src if src and src < start else None,
                "for": _unique(c["name"] for c in conds if src and c.get("date") == src and c.get("name"))[:3],
                "days": days_between(today, start), "sid": r.get("source_id"), "rid": r.get("source_resource_id"),
                "key": key}
        if start >= today:
            upcoming.append(item)
        elif not followed_up(src, practitioners.hospital_key(v.get("facility")), start, visits):
            missed.append(item)
    upcoming.sort(key=lambda x: x["date"])
    missed.sort(key=lambda x: x["date"])
    return {"upcoming": upcoming, "missed": missed}


async def member_followups(records: HealthRecords, m: dict, today_d: date | None = None,
                           skipped: set[str] | frozenset[str] = frozenset()) -> dict:
    """Chỉ lịch tái khám của một người (file lịch .ics) — đọc 3 loại bản ghi thay vì cả hồ sơ như member_view."""
    appt_rows, enc_rows, cond_rows = await asyncio.gather(
        records.rows(m, "Appointment"), records.rows(m, "Encounter"), records.rows(m, "Condition"))
    return followups(appt_rows, enc_rows, [compact.condition(r) for r in cond_rows], today_d or date.today(), skipped)


def prescription_days(med_rows: list[dict], facility_of: dict[str, str], conds: list[dict], tracked: list[dict],
                      today: date | None = None, limit: int = 12) -> list[dict]:
    """Đơn thuốc theo NGÀY kê (mới → cũ; mọi thuốc kê cùng ngày là một đơn) → [{date, facility, names, in_course, end,
    left, refs, diagnoses, chronic}]. refs: thuốc còn trong đợt ("sid/rid") — để biết đơn nào chưa đặt nhắc uống.
    chronic: nhãn các bệnh cần theo dõi (conditions.tracked) có trong chẩn đoán cùng ngày — đơn của bệnh mạn hết thuốc là
    việc phải làm (tái khám lấy thuốc), đơn kháng sinh 5 ngày hết thì không."""
    rx = [(compact.medication(r), r) for r in med_rows]
    rx = [(x, r) for x, r in rx if x.get("date")]
    days = sorted({x["date"][:10] for x, _ in rx}, reverse=True)[:limit]
    keys = {t["key"] for t in tracked}
    out = []
    for day in days:
        items = [reminders.describe_med({"text": x.get("name") or "Thuốc", "sid": r.get("source_id"),
                                         "rid": r.get("source_resource_id"), "dosage": x.get("dosage"),
                                         "raw": r.get("resource_raw")}, day, today)
                 for x, r in rx if x["date"][:10] == day]
        ends = [i["end"] for i in items]
        lefts = [i["left"] for i in items if i["status"] == "dang"]
        diagnoses = _unique(c["name"] for c in conds if c.get("date") == day and c.get("name"))
        chronic = _unique(g.label for g in (conditions.classify(n) for n in diagnoses) if g and g.key in keys)
        chronic += [t["label"] for t in tracked if not t["catalog"] and compact.fold(t["label"]) in
                    {compact.fold(n) for n in diagnoses} and t["label"] not in chronic]
        out.append({"date": day, "facility": facility_of.get(day), "names": _unique(i["name"] for i in items),
                    "in_course": any(i["status"] in ("dang", "sap") for i in items),
                    "end": max(ends) if ends and all(ends) else None, "left": max(lefts) if lefts else None,
                    "refs": [f"{i['sid']}/{i['rid']}" for i in items if i["status"] in ("dang", "sap")],
                    "diagnoses": diagnoses[:4], "chronic": chronic})
    return out


def last_prescription(med_rows: list[dict], facility_of: dict[str, str], today: date | None = None) -> dict | None:
    """Đơn thuốc gần nhất = mọi thuốc kê cùng NGÀY mới nhất (xem prescription_days)."""
    rx = prescription_days(med_rows, facility_of, [], [], today, limit=1)
    return rx[0] if rx else None


def _unique(names) -> list[str]:
    seen, out = set(), []
    for n in names:
        k = compact.fold(n)
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out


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
            if p["key"] not in done:
                done.add(p["key"])
                out.append(_panel_card(p["key"], panels[p["key"]]))
        else:
            out.append({"type": "single", "g": g, "vital": g.get("vital")})
    return out


def _panel_card(key: str, groups: list[dict]) -> dict:
    """Thẻ NHÓM xét nghiệm (trang xét nghiệm, trang nhóm): các chỉ số theo thứ tự trong nhóm, ngày đo gần nhất."""
    items = sorted(groups, key=lambda x: x["panel"]["order"])
    last = max((x["last"]["date"] or "") for x in items)
    return {"type": "panel", "key": key, "name": items[0]["panel"]["name"], "items": items, "last_date": last,
            "vital": False, "flagged": [x for x in items if x["last"]["flag"]],
            "n_recent": sum(1 for x in items if (x["last"]["date"] or "") == last)}


def find_panel(labs: list[dict], key: str) -> dict | None:
    """Trang nhóm: mọi chỉ số thuộc nhóm `key` (kể cả khi nhóm chỉ có một chỉ số — liên kết từ dòng thời gian)."""
    items = [g for g in labs if (g.get("panel") or {}).get("key") == key]
    return _panel_card(key, items) if items else None


async def lab_history(records: HealthRecords, m: dict) -> list[dict]:
    """Mọi xét nghiệm của một người, gom theo loại, kèm chuỗi theo thời gian (cũ → mới)."""
    by_key: dict[str, list[dict]] = {}
    for r in await records.rows(m, "Observation"):  # mới → cũ
        o = {**compact.observation(r), "sid": r.get("source_id"), "rid": r.get("source_resource_id")}
        by_key.setdefault(analytes.key(o), []).append(o)
    gender = m.get("gender")
    groups: dict[str, dict] = {}
    for order, (key, obs) in enumerate(by_key.items()):
        first = obs[0]
        nums = series_numbers(obs)
        target_unit = analytes.series_unit(obs)
        names = list(dict.fromkeys(o.get("name") for o in obs if o.get("name")))
        g = groups[key] = {"key": key, "name": analytes.display_name(first), "code": next((o["code"] for o in obs if o.get("code")), None),
                           "points": [], "ref": next((o["reference_range"] for o in obs if o.get("reference_range")), None),
                           "vital": first.get("category") == "vital-signs", "about": analyte_about.about(first),
                           "log": key in analytes.LOG_SCALE,
                           "names_on_reports": names if names != [analytes.display_name(first)] else [],
                           "order": order, "report_group": report_group(obs)}
        g["panel"] = panel_of(g)
        for o, x in zip(obs, nums):
            is_below = key in analytes.LOG_SCALE and analytes.undetected(o)
            g["points"].append({"date": o.get("date"), "value": value_text(o.get("value")),
                                "num": None if is_below else x, "flag": is_flagged(o, gender=gender),
                                "name": o.get("name"), "sid": o["sid"], "rid": o["rid"],
                                "below": is_below,
                                "converted": (not is_below) and x is not None and analytes.unit_of(o) not in (None, target_unit)})
    out = []
    for g in groups.values():
        g["points"].sort(key=lambda p: p["date"] or "")
        g["spark"] = sparkline_points([p["num"] for p in g["points"] if p["num"] is not None])
        g["last"] = g["points"][-1]
        out.append(g)
    out.sort(key=lambda g: g["last"]["date"] or "", reverse=True)
    out.sort(key=lambda g: g["vital"])  # xét nghiệm trước, chỉ số sinh tồn sau (sort ổn định giữ thứ tự ngày)
    return out


async def original_files(records: HealthRecords, m: dict) -> dict[str, list[dict]]:
    """Ảnh / PDF phiếu gốc của từng lần nhập (nguồn) của một người: source_id → [tệp]. Mỗi lần đo nằm cùng nguồn với
    phiếu nó được đọc ra → từ một con số mở thẳng được ảnh phiếu để đối chiếu (AI có thể đọc sai)."""
    out: dict[str, list[dict]] = {}
    for r in reversed(await records.rows(m, "DocumentReference")):   # cũ → mới: giữ thứ tự trang
        files = [f for f in fhir_view.file_entries(r["resource_raw"], r["source_id"], r["source_resource_id"])
                 if f["src"] and f["src"] != "external"]
        out.setdefault(r["source_id"], []).extend(files)
    return out


# ------------------------------------------------------------------ dòng thời gian, biểu đồ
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
    batches = await asyncio.gather(*[records.rows(m, t) for t in TIMELINE_TYPES])
    gender = m.get("gender")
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
                         "flag": is_flagged(o, gender=gender), "panel": obs_panel(o)}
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
        d["lab_groups"], d["abnormal_groups"] = panel_groups(d["labs"]), panel_groups(d["abnormal"])
        out.append(d)
    return out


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
        elif labvalues.NORMAL_TEXT.match(f):
            level = "ok"
        elif labvalues.TRACE_TEXT.match(f):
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
    lo_ref, hi_ref = (None, None) if log else labvalues.parse_range(ref)
    c = charts.trend(points, lo_ref, hi_ref, w=w, h=h, log=log)
    if c:   # bản vừa khít màn hình điện thoại (_charts.html chọn bản theo bề ngang)
        c["narrow"] = charts.trend(points, lo_ref, hi_ref, w=charts.NARROW_W, h=charts.NARROW_H, log=log, compact=True)
    return c
