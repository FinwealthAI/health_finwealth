"""Đọc bundle FHIR R4 (JSON) và tính 2 cột chỉ mục cho từng bản ghi: sort_date (để xếp theo thời gian, lọc theo
ngày) và sort_title (nhãn ngắn). """
from __future__ import annotations

import json
import re
import uuid
from datetime import date, timedelta
from typing import Any, Iterator

from .. import compact
from ..names import best_name

# Trường ngày theo thứ tự ưu tiên của từng loại ('a.b' = trường lồng). Loại không liệt kê → GENERIC_DATES.
DATE_FIELDS: dict[str, tuple[str, ...]] = {
    "Observation": ("effectiveDateTime", "effectivePeriod.start", "effectiveInstant", "issued"),
    "Condition": ("onsetDateTime", "onsetPeriod.start", "recordedDate", "abatementDateTime"),
    "Encounter": ("period.start",),
    "MedicationRequest": ("authoredOn", "dispenseRequest.validityPeriod.start"),
    "MedicationStatement": ("effectiveDateTime", "effectivePeriod.start", "dateAsserted"),
    "MedicationAdministration": ("effectiveDateTime", "effectivePeriod.start"),
    "MedicationDispense": ("whenHandedOver", "whenPrepared"),
    "Procedure": ("performedDateTime", "performedPeriod.start"),
    "DiagnosticReport": ("effectiveDateTime", "effectivePeriod.start", "issued"),
    "Immunization": ("occurrenceDateTime", "recorded"),
    "AllergyIntolerance": ("recordedDate", "onsetDateTime", "lastOccurrence"),
    "DocumentReference": ("date", "context.period.start"),
    "Media": ("createdDateTime", "createdPeriod.start", "issued"),
    "ImagingStudy": ("started",),
    "Appointment": ("start",),
    "CarePlan": ("period.start", "created"),
    "CareTeam": ("period.start",),
    "Goal": ("startDate", "statusDate"),
    "ServiceRequest": ("occurrenceDateTime", "occurrencePeriod.start", "authoredOn"),
    "Claim": ("billablePeriod.start", "created"),
    "ExplanationOfBenefit": ("billablePeriod.start", "created"),
    "Coverage": ("period.start",),
    "Composition": ("date",),
    "Provenance": ("recorded",),
}
NO_DATE = {"Patient", "Practitioner", "PractitionerRole", "Organization", "Location", "Medication", "Device",
           "Binary", "Substance", "HealthcareService", "Endpoint", "RelatedPerson"}
GENERIC_DATES = ("effectiveDateTime", "date", "issued", "recordedDate", "authoredOn", "occurrenceDateTime",
                 "created", "period.start")
DATE_RE = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?(T[\d:.]+(?:Z|[+-]\d{2}:\d{2})?)?$")


class BundleError(ValueError):
    pass


def _get(raw: dict, path: str) -> Any:
    cur: Any = raw
    for seg in path.split("."):
        cur = cur.get(seg) if isinstance(cur, dict) else None
    return cur


def normalize_date(value: Any) -> str | None:
    """'2024' → '2024-01-01', '2024-05' → '2024-05-01', ngày/giờ đầy đủ giữ nguyên (KHÔNG đổi sang UTC: đổi múi giờ
    làm khám lúc 6h sáng ở VN rơi về ngày hôm trước). Sai dạng → None."""
    if not isinstance(value, str):
        return None
    m = DATE_RE.match(value.strip())
    if not m:
        return None
    y, mo, d, t = m.groups()
    mo, d = mo or "01", d or "01"
    if not (1 <= int(mo) <= 12 and 1 <= int(d) <= 31):
        return None
    return f"{y}-{mo}-{d}" + (t or "")


def sort_date(raw: dict) -> str | None:
    rtype = raw.get("resourceType", "")
    if rtype in NO_DATE:
        return None
    for path in DATE_FIELDS.get(rtype, GENERIC_DATES):
        d = normalize_date(_get(raw, path))
        if d:
            return d
    return None


# Trường mang NGÀY CỦA PHIẾU trong bản ghi do vn_import/fhir.py tạo (build_bundle). Giá trị: dạng ghi —
# 'day' = 'YYYY-MM-DD', 'instant' = 'YYYY-MM-DDT00:00:00+07:00'. Hẹn tái khám (Appointment) có ngày riêng, không đụng.
DOC_DATE_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "Encounter": (("period.start", "day"), ("period.end", "day")),
    "Condition": (("recordedDate", "day"), ("onsetDateTime", "day")),
    "Observation": (("effectiveDateTime", "day"),),
    "DiagnosticReport": (("effectiveDateTime", "day"), ("issued", "instant")),
    "MedicationRequest": (("authoredOn", "day"),),
    "Immunization": (("occurrenceDateTime", "day"),),
    "DocumentReference": (("date", "instant"),),
}
DURATION_RE = re.compile(r"(?:^|; )(\d+) ngày$")   # đuôi dosageInstruction do build_bundle ghi: '…; 7 ngày'


def _set(raw: dict, path: str, value: str) -> None:
    *parents, last = path.split(".")
    cur = raw
    for seg in parents:
        cur = cur.setdefault(seg, {})
    cur[last] = value


def redate(raw: dict, old_day: str | None, new_day: str, today: date) -> bool:
    """Đổi ngày của phiếu trên một bản ghi: trường ngày đang TRỐNG hoặc đang bằng ngày cũ (`old_day`) → `new_day`.
    Trường mang ngày riêng (vd mũi tiêm ghi ngày khác ngày phiếu) giữ nguyên. Đơn thuốc: tính lại còn dùng / đã xong
    theo số ngày uống. Trả True nếu có đổi."""
    fields = DOC_DATE_FIELDS.get(raw.get("resourceType", ""))
    if not fields:
        return False
    changed = False
    for path, kind in fields:
        cur = _get(raw, path)
        if cur is not None and (not isinstance(cur, str) or cur[:10] != old_day):
            continue
        value = new_day if kind == "day" else f"{new_day}T00:00:00+07:00"
        if cur != value:
            _set(raw, path, value)
            changed = True
    if raw["resourceType"] == "Immunization" and raw.get("occurrenceDateTime") and "occurrenceString" in raw:
        del raw["occurrenceString"]   # 'không rõ ngày' — nay đã có ngày
        changed = True
    if raw["resourceType"] == "MedicationRequest" and raw.get("status") in ("unknown", "active", "completed"):
        text = ((raw.get("dosageInstruction") or [{}])[0] or {}).get("text") or ""
        m = DURATION_RE.search(text)
        if m:
            status = "completed" if date.fromisoformat(new_day) + timedelta(days=int(m.group(1))) < today else "active"
            if status != raw["status"]:
                raw["status"] = status
                changed = True
    return changed


def sort_title(raw: dict) -> str | None:
    rtype = raw.get("resourceType", "")
    if rtype in ("Patient", "Practitioner", "RelatedPerson"):
        return best_name(raw.get("name")) or None
    for key in ("code", "vaccineCode", "medicationCodeableConcept", "type", "category"):
        v = raw.get(key)
        if isinstance(v, list):
            v = v[0] if v else None
        if isinstance(v, dict):
            text = compact.concept_text(v)
            if text:
                return text[:200]
    for key in ("name", "title", "description"):
        v = raw.get(key)
        if isinstance(v, dict):
            v = compact.concept_text(v)
        if isinstance(v, str) and v.strip():
            return v.strip()[:200]
    return None


def _coerce(raw: dict) -> dict:
    """Nắn vài trường hay bị ghi sai kiểu ở bản ghi người (name là chuỗi/dict thay vì danh sách, ngày sinh không phải
    chuỗi) để một bản ghi lạ không làm vỡ mọi trang của tài khoản. Bản ghi khác giữ nguyên."""
    if raw.get("resourceType") in ("Patient", "Practitioner", "RelatedPerson"):
        n = raw.get("name")
        if isinstance(n, str):
            raw["name"] = [{"text": n}] if n.strip() else []
        elif isinstance(n, dict):
            raw["name"] = [n]
        elif n is not None and not isinstance(n, list):
            raw.pop("name")
        if "birthDate" in raw and not isinstance(raw["birthDate"], str):
            raw.pop("birthDate")
    return raw


def _id_from_full_url(full_url: Any, rtype: str) -> str | None:
    if not isinstance(full_url, str) or not full_url:
        return None
    if full_url.startswith("urn:uuid:"):
        return full_url[9:] or None
    parts = [p for p in full_url.split("/") if p]
    if "_history" in parts:
        parts = parts[:parts.index("_history")]
    return parts[-1] if len(parts) >= 2 and parts[-2] == rtype else None


def _resources(doc: Any) -> Iterator[tuple[dict, str | None]]:
    if not isinstance(doc, dict):
        raise BundleError("Nội dung không phải resource FHIR (JSON object).")
    if doc.get("resourceType") == "Bundle":
        for e in doc.get("entry") or []:
            if isinstance(e, dict) and isinstance(e.get("resource"), dict):
                yield e["resource"], e.get("fullUrl")
    else:
        yield doc, None


def parse_bundle(payload: bytes | str) -> list[dict]:
    """Bundle / một resource / NDJSON → [{type, id, sort_date, sort_title, raw}]. id: resource.id, hoặc lấy từ
    fullUrl (urn:uuid:X — tham chiếu trong bundle trỏ bằng X), hoặc sinh mới. Trùng (type, id) → bản sau thắng."""
    try:
        text = payload.decode("utf-8-sig") if isinstance(payload, bytes) else payload
    except UnicodeDecodeError:
        raise BundleError("File không phải FHIR JSON (có vẻ là ảnh/PDF/file nhị phân) — ảnh phiếu thì dùng Nhập phiếu.") from None
    text = text.strip()
    if not text:
        raise BundleError("File rỗng.")
    if text.startswith("<"):
        raise BundleError("Chỉ nhận FHIR dạng JSON (chưa hỗ trợ XML).")
    try:
        docs = [json.loads(text)]
    except json.JSONDecodeError:
        try:  # NDJSON: mỗi dòng một resource
            docs = [json.loads(line) for line in text.splitlines() if line.strip()]
        except json.JSONDecodeError as exc:
            raise BundleError(f"File không phải JSON hợp lệ (dòng {exc.lineno}).") from exc
    out: dict[tuple[str, str], dict] = {}
    for doc in docs:
        for raw, full_url in _resources(doc):
            rtype = raw.get("resourceType")
            if not isinstance(rtype, str) or not rtype.isalnum() or rtype == "Bundle":
                continue
            rid = raw.get("id") if isinstance(raw.get("id"), str) and raw.get("id") else None
            rid = rid or _id_from_full_url(full_url, rtype) or str(uuid.uuid4())
            raw = _coerce({**raw, "id": rid})
            out[(rtype, rid)] = {"type": rtype, "id": rid, "sort_date": sort_date(raw), "sort_title": sort_title(raw),
                                 "raw": raw}
    if not out:
        raise BundleError("Không có resource FHIR nào trong file.")
    return list(out.values())
