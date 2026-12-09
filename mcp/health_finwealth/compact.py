"""Rút gọn resource FHIR thành dict nhỏ cho model đọc.

Nguyên tắc: chỉ giữ trường cần để trả lời câu hỏi sức khoẻ (tên, ngày, giá trị, đơn vị,
ngưỡng tham chiếu, trạng thái). KHÔNG trả địa chỉ, số điện thoại, mã định danh, số BHYT.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Callable

from . import dosage
from .text import fold  # nhiều module nhập fold từ đây; định nghĩa ở text.py (module lá) để dosage dùng được


def concept_text(cc: dict | None) -> str | None:
    """Tên hiển thị của CodeableConcept."""
    if not cc:
        return None
    if cc.get("text"):
        return cc["text"]
    for coding in cc.get("coding") or []:
        if coding.get("display"):
            return coding["display"]
    for coding in cc.get("coding") or []:
        if coding.get("code"):
            return coding["code"]
    return None


def concept_codes(cc: dict | None) -> list[str]:
    return [c["code"] for c in (cc or {}).get("coding") or [] if c.get("code")]


def first_concept(items: list | None) -> str | None:
    for item in items or []:
        text = concept_text(item)
        if text:
            return text
    return None


def status_code(cc: dict | None) -> str | None:
    codes = concept_codes(cc)
    return codes[0] if codes else concept_text(cc)


def _num(value: Any) -> Any:
    if isinstance(value, float):
        return float(f"{value:.4g}") if abs(value) < 1e4 else round(value, 1)
    return value


def quantity(q: dict | None) -> dict | None:
    if not q or q.get("value") is None:
        return None
    out = {"value": _num(q["value"]), "unit": q.get("unit") or q.get("code")}
    if q.get("comparator"):
        out["comparator"] = q["comparator"]
    return out


# Diễn biến của MỘT lần khám: khoá (= tên trường trong lược đồ nhập) → nhãn. FHIR R4 Encounter không có trường ghi chú
# nên lưu bằng extension. Nhập, MCP, các trang và bản xem trước đều đọc bảng này.
VISIT_NOTES = (("situation", "Tình huống"), ("symptoms", "Triệu chứng"),
               ("doctor_notes", "Lời bác sĩ (người nhà thuật lại)"), ("conclusion", "Kết luận / lời dặn trên phiếu"))
VISIT_NOTE_LABEL = dict(VISIT_NOTES)
TOLD_FIELDS = ("situation", "symptoms", "doctor_notes")      # phần người nhà kể: AI đọc lại ảnh không được xoá
VISIT_NOTE_URL = "urn:health-finwealth:encounter:"


def note_extensions(values: dict) -> list[dict]:
    """{khoá: chữ} → Encounter.extension (bỏ mục trống; giữ xuống dòng)."""
    texts = ((key, (values.get(key) or "").replace("\r\n", "\n").strip()) for key, _ in VISIT_NOTES)
    return [{"url": VISIT_NOTE_URL + key, "valueString": text} for key, text in texts if text]


def encounter_notes(raw: dict) -> dict[str, str]:
    """Encounter → {khoá: chữ}; extension lạ / sai hình dạng thì bỏ qua."""
    out: dict[str, str] = {}
    exts = raw.get("extension")
    for e in exts if isinstance(exts, list) else []:
        if not isinstance(e, dict):
            continue
        url, text = e.get("url"), e.get("valueString")
        if isinstance(url, str) and isinstance(text, str) and url.startswith(VISIT_NOTE_URL):
            key = url[len(VISIT_NOTE_URL):]
            if key in VISIT_NOTE_LABEL:
                out[key] = text
    return out


def visit_notes(encounter_items: list[dict]) -> list[dict]:
    """Diễn biến của một lần khám gồm nhiều phiếu (kết quả encounter()) → [{key, label, texts}], chữ trùng hiện một lần."""
    out = []
    for key, label in VISIT_NOTES:
        texts: dict[str, str] = {}
        for x in encounter_items:
            if x.get(key):
                texts.setdefault(fold(x[key]), x[key])
        if texts:
            out.append({"key": key, "label": label, "texts": list(texts.values())})
    return out


def date_of(row: dict) -> str | None:
    d = row.get("sort_date")
    return d[:10] if d else None


def _drop_empty(d: dict) -> dict:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def reference_range(obs: dict) -> str | None:
    for rr in obs.get("referenceRange") or []:
        if rr.get("text"):
            return rr["text"]
        low, high = quantity(rr.get("low")), quantity(rr.get("high"))
        if low or high:
            unit = (low or high).get("unit") or ""
            lo = low["value"] if low else ""
            hi = high["value"] if high else ""
            return f"{lo}–{hi} {unit}".strip()
    return None


def observation_value(obs: dict) -> Any:
    if obs.get("valueQuantity"):
        return quantity(obs["valueQuantity"])
    if obs.get("valueCodeableConcept"):
        return concept_text(obs["valueCodeableConcept"])
    for key in ("valueString", "valueBoolean", "valueInteger"):
        if key in obs:
            return obs[key]
    components = []
    for comp in obs.get("component") or []:
        val = quantity(comp.get("valueQuantity")) or concept_text(comp.get("valueCodeableConcept"))
        if val is not None:
            components.append({"name": concept_text(comp.get("code")), "value": val})
    return components or None


def observation(row: dict) -> dict:
    r = row["resource_raw"]
    category = [concept_codes(c) for c in r.get("category") or []]
    return _drop_empty({
        "date": date_of(row),
        "name": concept_text(r.get("code")),
        "code": (concept_codes(r.get("code")) or [None])[0],
        "category": next((c[0] for c in category if c), None),
        "value": observation_value(r),
        "reference_range": reference_range(r),
        "interpretation": first_concept(r.get("interpretation")),
        "note": "; ".join(n.get("text", "") for n in r.get("note") or []) or None,
    })


def condition(row: dict) -> dict:
    r = row["resource_raw"]
    return _drop_empty({
        "date": date_of(row),
        "name": concept_text(r.get("code")),
        "clinical_status": status_code(r.get("clinicalStatus")),
        "onset": (r.get("onsetDateTime") or "")[:10] or None,
        "resolved": (r.get("abatementDateTime") or "")[:10] or None,
        "severity": concept_text(r.get("severity")),
    })


def dosage_text(raw: dict) -> str | None:
    """Cách dùng trên đơn (MedicationRequest.dosageInstruction[].text) gộp một dòng."""
    return "; ".join(d.get("text", "") for d in raw.get("dosageInstruction") or [] if d.get("text")) or None


def medication(row: dict, today: str | None = None) -> dict:
    """Đơn thuốc rút gọn. `status` là trạng thái TÍNH TỚI HÔM NAY (medication_status); `course_end` = ngày uống cuối khi
    đơn cho biết số ngày."""
    r = row["resource_raw"]
    name = concept_text(r.get("medicationCodeableConcept")) or (r.get("medicationReference") or {}).get("display")
    start = date_of(row)
    status, end = medication_status(r, start, today)
    return _drop_empty({
        "date": start,
        "name": name,
        "status": status,
        "dosage": dosage_text(r),
        "course_end": end,
        "reason": first_concept(r.get("reasonCode")),
    })


def allergy(row: dict) -> dict:
    r = row["resource_raw"]
    reactions = [first_concept(rx.get("manifestation")) for rx in r.get("reaction") or []]
    return _drop_empty({
        "date": date_of(row),
        "name": concept_text(r.get("code")),
        "clinical_status": status_code(r.get("clinicalStatus")),
        "criticality": r.get("criticality"),
        "category": ", ".join(r.get("category") or []) or None,
        "reactions": [x for x in reactions if x],
    })


def immunization(row: dict) -> dict:
    r = row["resource_raw"]
    proto = (r.get("protocolApplied") or [{}])[0] if isinstance(r.get("protocolApplied"), list) and r.get("protocolApplied") else {}
    dose = proto.get("doseNumberString") if isinstance(proto, dict) else None
    note = "; ".join(n.get("text", "") for n in r.get("note") or [] if isinstance(n, dict) and n.get("text")) or None
    return _drop_empty({
        "date": date_of(row),
        "name": concept_text(r.get("vaccineCode")),
        "status": r.get("status"),
        "dose": dose,
        "note": note,
    })


def encounter(row: dict) -> dict:
    r = row["resource_raw"]
    period = r.get("period") or {}
    return _drop_empty({
        "date": date_of(row),
        "type": first_concept(r.get("type")),
        "class": (r.get("class") or {}).get("code"),
        "reason": first_concept(r.get("reasonCode")),
        "facility": (r.get("serviceProvider") or {}).get("display"),
        "end": (period.get("end") or "")[:10] or None,
        **encounter_notes(r),
    })


def procedure(row: dict) -> dict:
    r = row["resource_raw"]
    return _drop_empty({
        "date": date_of(row),
        "name": concept_text(r.get("code")),
        "status": r.get("status"),
        "reason": first_concept(r.get("reasonCode")),
    })


def diagnostic_report(row: dict) -> dict:
    r = row["resource_raw"]
    return _drop_empty({
        "date": date_of(row),
        "name": concept_text(r.get("code")),
        "status": r.get("status"),
        "conclusion": r.get("conclusion"),
        "result_count": len(r.get("result") or []) or None,
    })


def care_plan(row: dict) -> dict:
    r = row["resource_raw"]
    activities = [concept_text((a.get("detail") or {}).get("code")) for a in r.get("activity") or []]
    return _drop_empty({
        "date": date_of(row),
        "name": first_concept(r.get("category")),
        "status": r.get("status"),
        "activities": [a for a in activities if a][:10],
    })


def document(row: dict) -> dict:
    r = row["resource_raw"]
    return _drop_empty({
        "date": date_of(row),
        "type": concept_text(r.get("type")),
        "description": r.get("description"),
        "status": r.get("status"),
    })


# loại hồ sơ (tên tool dùng) → (resourceType FHIR, hàm rút gọn)
RECORD_TYPES: dict[str, tuple[str, Callable[[dict], dict]]] = {
    "conditions": ("Condition", condition),
    "medications": ("MedicationRequest", medication),
    "allergies": ("AllergyIntolerance", allergy),
    "immunizations": ("Immunization", immunization),
    "encounters": ("Encounter", encounter),
    "procedures": ("Procedure", procedure),
    "observations": ("Observation", observation),
    "diagnostic_reports": ("DiagnosticReport", diagnostic_report),
    "care_plans": ("CarePlan", care_plan),
    "documents": ("DocumentReference", document),
}


# ------------------------------------------------------------------ quy ước dùng chung cho MỌI trang và MCP
# Bệnh "đang có": tình trạng lâm sàng active / tái phát và chưa ghi ngày khỏi. Chẩn đoán của từng lần khám (phiếu VN
# không ghi tình trạng) KHÔNG tự coi là bệnh đang có.
CONDITION_ACTIVE = {"active", "recurrence", "relapse"}
# Thuốc còn dùng: đang dùng / tạm dừng / chưa rõ (đơn VN không ghi số ngày → "unknown") VÀ chưa qua ngày uống cuối
# (medication_status)
MEDICATION_CURRENT = {"active", "on-hold", "unknown"}
# Dị ứng còn hiệu lực: active hoặc không ghi tình trạng
ALLERGY_ACTIVE = {None, "active"}


def condition_active(c: dict) -> bool:
    """c: kết quả condition()."""
    return c.get("clinical_status") in CONDITION_ACTIVE and not c.get("resolved")


def medication_status(raw: dict, start: str | None, today: str | None = None) -> tuple[str | None, str | None]:
    """MedicationRequest → (trạng thái tính tới hôm nay, ngày uống cuối nếu đơn cho biết số ngày).

    Trạng thái lưu lúc nhập chỉ đúng hôm nhập: đơn 1 ngày nhập ngay hôm kê mang "active" mãi. Vì vậy đơn còn trạng thái
    "còn dùng" (MEDICATION_CURRENT) mà đã qua ngày uống cuối thì coi là "completed". Số ngày đọc bằng
    dosage.parse_schedule — đúng cách trang Thuốc tính; đơn không cho biết số ngày thì hết sau dosage.MAX_COURSE_DAYS
    ngày kể từ ngày kê."""
    status = raw.get("status")
    end = dosage.course_end(start, dosage.parse_schedule(dosage_text(raw), raw)["days"]) if start else None
    last = end or dosage.course_end(start, dosage.MAX_COURSE_DAYS)
    if status in MEDICATION_CURRENT and last and last < (today or date.today().isoformat()):
        status = "completed"
    return status, end


def medication_current(m: dict) -> bool:
    """m: kết quả medication() — trạng thái đã tính tới hôm nay."""
    return m.get("status") in MEDICATION_CURRENT


def visit_key(encounter_item: dict) -> tuple[str, str]:
    """MỘT lần đi khám = (ngày, nơi khám đã bỏ dấu). Một lần khám thường có nhiều phiếu (xét nghiệm, phiếu khám, đơn
    thuốc), mỗi phiếu một Encounter — mọi nơi (trang thành viên, tiền sử, danh bạ bác sĩ, MCP) gộp theo khoá này.
    encounter_item: kết quả encounter() (hoặc dict có 'date' và 'facility')."""
    return encounter_item.get("date") or "", fold(encounter_item.get("facility"))


def matches_keyword(item: dict, keyword: str) -> bool:
    """So khớp không dấu trên mọi giá trị chuỗi của bản rút gọn."""
    needle = fold(keyword)
    if not needle:
        return True

    def walk(v: Any) -> bool:
        if isinstance(v, str):
            return needle in fold(v)
        if isinstance(v, dict):
            return any(walk(x) for x in v.values())
        if isinstance(v, list):
            return any(walk(x) for x in v)
        return False

    return walk(item)
