"""Trình bày MỘT bản ghi FHIR cho người đọc: nhãn tiếng Việt theo từng loại, tham chiếu bấm được, file đính kèm.

Khác `compact.py` (rút gọn cho model, cố ý bỏ địa chỉ / số điện thoại / mã định danh): trang này dành cho chính chủ
hồ sơ, nên hiện đủ thông tin.
"""
from __future__ import annotations

import base64
import logging
import re
from typing import Any

from .. import compact, fmt, labvalues, names
from ..lite import STRIPPED

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------ tham chiếu
def ref_id(ref: Any) -> str | None:
    """'urn:uuid:X' / 'Encounter/X' / 'https://…/Encounter/X/_history/2' → X.
    Tham chiếu điều kiện ('Practitioner?identifier=…'), nội bộ ('#x') hay oid → None."""
    r = ref.get("reference") if isinstance(ref, dict) else ref
    if not isinstance(r, str) or not r or "?" in r or r.startswith(("#", "urn:oid:")):
        return None
    if r.startswith("urn:uuid:"):
        return r[9:] or None
    parts = [p for p in r.split("/") if p]
    if "_history" in parts:
        parts = parts[:parts.index("_history")]
    return parts[-1] if len(parts) >= 2 else None


def ref_type(ref: Any) -> str | None:
    r = ref.get("reference") if isinstance(ref, dict) else ref
    if not isinstance(r, str) or r.startswith("urn:"):
        return None
    parts = [p for p in r.split("?")[0].split("/") if p]
    if "_history" in parts:
        parts = parts[:parts.index("_history")]
    if "?" in r:
        return parts[-1] if parts else None
    return parts[-2] if len(parts) >= 2 else None


def iter_refs(value: Any):
    """Mọi Reference lồng trong resource (dict có khoá 'reference')."""
    if isinstance(value, dict):
        if isinstance(value.get("reference"), str):
            yield value
        for v in value.values():
            yield from iter_refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from iter_refs(v)


# ------------------------------------------------------------------ file đính kèm
def attachments(raw: dict) -> list[dict]:
    """Mọi file đính kèm của resource, thứ tự CỐ ĐỊNH (chỉ số dùng trong URL /tep/{i})."""
    t = raw.get("resourceType")
    if t == "DocumentReference":
        out = [c.get("attachment") for c in raw.get("content") or [] if isinstance(c, dict)]
    elif t == "Media":
        out = [raw.get("content")]
    elif t == "DiagnosticReport":
        out = list(raw.get("presentedForm") or [])
    elif t == "Binary":
        out = [{"contentType": raw.get("contentType"), "data": raw.get("data"), "title": "Tệp"}]
    elif t in ("Patient", "Practitioner", "RelatedPerson"):
        out = list(raw.get("photo") or [])
    elif t == "Observation":
        out = [raw.get("valueAttachment")]
    elif t == "Communication":
        out = [p.get("contentAttachment") for p in raw.get("payload") or [] if isinstance(p, dict)]
    else:
        out = []
    return [a for a in out if isinstance(a, dict)]


IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp", "image/bmp", "image/svg+xml"}
TEXT_TYPES = {"application/json", "application/xml", "application/fhir+json", "application/fhir+xml"}


def media_type(att: dict) -> str:
    return (att.get("contentType") or "").split(";")[0].strip().lower()


def view_kind(att: dict) -> str:
    """Cách xem tại chỗ: image | pdf | html | text | download."""
    ct = media_type(att)
    if ct in IMAGE_TYPES:
        return "image"
    if ct == "application/pdf":
        return "pdf"
    if ct in ("text/html", "application/xhtml+xml"):
        return "html"
    if (ct.startswith("text/") and ct not in ("text/rtf",)) or ct in TEXT_TYPES:
        return "text"
    return "download"  # RTF, DICOM, Word… — tải về mở bằng phần mềm trên máy


def attachment_source(att: dict) -> str | None:
    """Nơi lấy nội dung: 'data' (base64 kèm ngay), 'binary:<id>' (resource Binary trong cùng nguồn),
    'external' (URL ngoài — KHÔNG tự tải phía server), None (không có gì)."""
    if att.get("data"):
        return "data"
    url = att.get("url") or ""
    if url.startswith(("http://", "https://")) and "/Binary/" not in url:
        return "external"
    rid = ref_id(url) if url else None
    if rid and (url.startswith("urn:uuid:") or "Binary/" in url):
        return f"binary:{rid}"
    return None


def file_entries(raw: dict, sid: str, rid: str) -> list[dict]:
    """Các tệp của MỘT bản ghi để hiện / mở: {i, title, type, kind, src, url, text, external, size}."""
    out = []
    for i, att in enumerate(attachments(raw)):
        src, kind = attachment_source(att), view_kind(att)
        out.append({"i": i, "title": att.get("title") or f"Tệp {i + 1}", "type": media_type(att), "kind": kind, "src": src,
                    "url": f"/ban-ghi/{sid}/{rid}/tep/{i}",
                    # bản nhẹ (danh sách): nội dung đã thay bằng dấu → chỉ có nút "Mở" (tải bản đầy đủ), không hiện tại chỗ
                    "text": decode_text(att["data"]) if kind == "text" and src == "data" and att["data"] != STRIPPED else None,
                    "external": att.get("url") if src == "external" else None, "size": att.get("size")})
    return out


def decode_text(data: str, limit: int = 200_000) -> str:
    raw = base64.b64decode(data)[:limit]
    return raw.decode("utf-8", errors="replace")


# ------------------------------------------------------------------ định dạng giá trị
STATUS = {
    "active": "Đang hiệu lực", "inactive": "Không còn", "resolved": "Đã khỏi", "remission": "Thuyên giảm",
    "recurrence": "Tái phát", "relapse": "Tái phát", "final": "Chính thức", "preliminary": "Sơ bộ",
    "amended": "Đã sửa", "corrected": "Đã sửa", "registered": "Đã đăng ký", "partial": "Một phần",
    "cancelled": "Đã huỷ", "entered-in-error": "Nhập nhầm", "finished": "Đã xong", "in-progress": "Đang diễn ra",
    "planned": "Dự kiến", "arrived": "Đã đến", "completed": "Hoàn tất", "stopped": "Đã ngừng",
    "on-hold": "Tạm dừng", "draft": "Bản nháp", "unknown": "Không rõ", "booked": "Đã đặt",
    "proposed": "Đề xuất", "pending": "Chờ", "fulfilled": "Đã thực hiện", "noshow": "Không đến",
    "current": "Hiện hành", "superseded": "Đã thay thế", "not-done": "Không thực hiện",
    "accepted": "Đồng ý", "declined": "Từ chối", "confirmed": "Đã xác nhận", "unconfirmed": "Chưa xác nhận",
    "provisional": "Tạm thời", "differential": "Chẩn đoán phân biệt", "refuted": "Đã loại trừ",
    "achieved": "Đã đạt", "not-achieved": "Chưa đạt", "complete": "Hoàn tất", "error": "Lỗi", "queued": "Trong hàng đợi",
}
ENUMS = {
    "clinicalStatus": {"active": "Đang có", "recurrence": "Tái phát", "relapse": "Tái phát", "inactive": "Không còn",
                       "remission": "Thuyên giảm", "resolved": "Đã khỏi"},
    "gender": {"male": "Nam", "female": "Nữ", "other": "Khác", "unknown": "Không rõ"},
    "criticality": {"low": "Thấp", "high": "Cao — nguy hiểm", "unable-to-assess": "Chưa đánh giá được"},
    "severity": {"mild": "Nhẹ", "moderate": "Vừa", "severe": "Nặng"},
    "intent": {"order": "Chỉ định", "plan": "Kế hoạch", "proposal": "Đề xuất", "original-order": "Chỉ định gốc",
               "option": "Lựa chọn", "directive": "Chỉ thị"},
    "priority": {"routine": "Thường quy", "urgent": "Khẩn", "asap": "Càng sớm càng tốt", "stat": "Cấp cứu"},
    "category": {"food": "Thức ăn", "medication": "Thuốc", "environment": "Môi trường", "biologic": "Sinh phẩm"},
    "type": {"allergy": "Dị ứng", "intolerance": "Không dung nạp"},
    "use": {"work": "Cơ quan", "home": "Nhà", "mobile": "Di động", "official": "Chính thức", "temp": "Tạm"},
    "outcome": {"complete": "Hoàn tất", "error": "Lỗi", "partial": "Một phần", "queued": "Trong hàng đợi"},
}
ENCOUNTER_CLASS = {"AMB": "Ngoại trú", "IMP": "Nội trú", "EMER": "Cấp cứu", "VR": "Từ xa", "HH": "Tại nhà",
                   "OBSENC": "Theo dõi", "SS": "Trong ngày", "ACUTE": "Nội trú cấp", "wellness": "Khám định kỳ",
                   "ambulatory": "Ngoại trú", "emergency": "Cấp cứu", "inpatient": "Nội trú"}
CLAIM_KIND = {"institutional": "cơ sở y tế", "professional": "bác sĩ", "pharmacy": "nhà thuốc", "oral": "nha khoa",
              "vision": "mắt"}
SYSTEMS = {"loinc": "LOINC", "snomed": "SNOMED", "icd-10": "ICD-10", "icd10": "ICD-10", "rxnorm": "RxNorm",
           "cvx": "CVX", "us-npi": "NPI", "ndc": "NDC", "cpt": "CPT"}
TELECOM = {"phone": "Điện thoại", "email": "Email", "fax": "Fax", "sms": "SMS", "url": "Web"}


def system_label(system: str | None) -> str | None:
    """'http://loinc.org' → LOINC; 'http://hl7.org/fhir/sid/icd-10' → ICD-10; hệ mã lạ → None."""
    s = (system or "").lower()
    return next((v for k, v in SYSTEMS.items() if k in s), None)


def fmt_date(s: Any) -> str:
    """Ngày/giờ FHIR để đọc: '2026-11-12' → 12/11/2026; có giờ → thêm HH:MM; '2026-11' → 11/2026."""
    return fmt.dmy(s, empty="", with_time=True)


def is_dateish(s: Any) -> bool:
    return isinstance(s, str) and bool(re.match(r"^\d{4}-\d{2}(-\d{2})?(T\d{2}:\d{2}.*)?$", s))


def concept(cc: dict | None, with_code: bool = True) -> str:
    text = compact.concept_text(cc) or ""
    if not with_code or not cc:
        return text
    for c in cc.get("coding") or []:
        code, label = c.get("code"), system_label(c.get("system"))
        if code and label and code != text:
            return f"{text} ({label} {code})" if text else f"{label} {code}"
    return text


def quantity_text(q: dict | None) -> str:
    if not q or q.get("value") is None:
        return ""
    unit = (q.get("unit") or q.get("code") or "").replace("mm[Hg]", "mmHg")
    return f"{q.get('comparator') or ''}{fmt.num(q['value'])} {unit}".strip()


def money_text(m: dict | None) -> str:
    if not m or m.get("value") is None:
        return ""
    cur = m.get("currency") or ""
    if cur == "VND":
        return fmt.vnd(m["value"])
    return f"{m['value']:,.2f}".replace(",", " ").replace(".", ",") + (f" {cur}" if cur else "")


def period_text(p: dict | None) -> str:
    if not p:
        return ""
    a, b = fmt_date(p.get("start")), fmt_date(p.get("end"))
    if a and b and a != b:
        return f"{a} – {b}"
    return a or (f"đến {b}" if b else "")


def human_name(n) -> str:
    return names.human_name(n, with_titles=True)


def address_text(a: dict | None) -> str:
    if not a:
        return ""
    if a.get("text"):
        return a["text"]
    return ", ".join(x for x in [*a.get("line", []), a.get("district"), a.get("city"), a.get("state"),
                                 a.get("postalCode"), a.get("country")] if x)


def telecom_text(t: dict) -> str:
    kind = TELECOM.get(t.get("system"), t.get("system") or "")
    use = ENUMS["use"].get(t.get("use"), "")
    return f"{kind}{f' ({use})' if use else ''}: {t.get('value') or ''}".strip(": ")


def identifier_text(i: dict) -> str:
    label = compact.concept_text(i.get("type")) or system_label(i.get("system")) or ""
    return f"{label}: {i.get('value')}" if label else str(i.get("value") or "")


def enum_text(key: str, v: str) -> str:
    return ENUMS.get(key, {}).get(v) or (STATUS.get(v, v) if key.lower().endswith("status") or key == "status" else v)


# ------------------------------------------------------------------ dựng các dòng hiển thị
class LinkContext:
    """sid để dựng link tham chiếu; labels: id → nhãn của bản ghi được trỏ tới (đã tra trước)."""

    def __init__(self, sid: str, labels: dict[str, str] | None = None):
        self.sid = sid
        self.labels = labels or {}

    def link(self, ref: dict) -> dict:
        rid, rtype = ref_id(ref), ref_type(ref)
        text = ref.get("display") or (self.labels.get(rid) if rid else None) or TYPE_LABEL.get(rtype or "", "") or "Bản ghi liên quan"
        if not rid:
            return {"text": text}
        is_prac = rtype == "Practitioner" or (self.labels.get(rid, "").startswith(TYPE_LABEL["Practitioner"]))
        return {"text": text, "href": f"/bac-si/ban-ghi/{self.sid}/{rid}" if is_prac else f"/ban-ghi/{self.sid}/{rid}"}


def parts_of(value: Any, key: str, c: LinkContext) -> list[dict]:
    """Một giá trị FHIR bất kỳ → danh sách mảnh {text, href?} (đoán theo hình dạng dữ liệu)."""
    if value is None or value == "" or value == [] or value == {}:
        return []
    if isinstance(value, list):
        out: list[dict] = []
        for v in value[:40]:
            out.extend(parts_of(v, key, c))
        return out
    if isinstance(value, bool):
        return [{"text": "Có" if value else "Không"}]
    if isinstance(value, (int, float)):
        return [{"text": fmt.num(value)}]
    if isinstance(value, str):
        if is_dateish(value):
            return [{"text": fmt_date(value)}]
        return [{"text": enum_text(key, value)}]
    if not isinstance(value, dict):
        return [{"text": str(value)}]
    if isinstance(value.get("reference"), str):
        return [c.link(value)]
    if "coding" in value or ("text" in value and len(value) == 1):
        txt = concept(value)
        if key in ("interpretation",):
            codes = compact.concept_codes(value)
            txt = (labvalues.interp_label(codes[0]) or txt) if codes else txt
        elif key.lower().endswith("status") or key in ("criticality", "severity"):
            code = compact.status_code(value)
            txt = enum_text(key, code) if code else txt
        return [{"text": txt}] if txt else []
    if "value" in value and "currency" in value:
        return [{"text": money_text(value)}]
    if isinstance(value.get("value"), (int, float)) and not isinstance(value.get("value"), bool):
        return [{"text": quantity_text(value)}]  # Quantity / Duration / Age (có thể kèm system+code UCUM)
    if "low" in value or "high" in value:
        if isinstance(value.get("text"), str) and value["text"]:
            return [{"text": value["text"]}]  # ngưỡng ghi bằng chữ trên phiếu — giữ nguyên
        lo, hi = quantity_text(value.get("low")), quantity_text(value.get("high"))
        return [{"text": f"{lo} – {hi}".strip(" –")}]
    if value.get("display") and len(value) <= 3 and "value" not in value:
        return [{"text": ENCOUNTER_CLASS.get(value.get("code") or "", value["display"]) if key == "class" else value["display"]}]
    if "system" in value and "code" in value and "value" not in value:  # Coding đơn (vd Encounter.class)
        code = value.get("code")
        return [{"text": ENCOUNTER_CLASS.get(code) or value.get("display") or code}]
    if "start" in value or "end" in value:
        t = period_text(value)
        return [{"text": t}] if t else []
    if "line" in value or "city" in value or "country" in value:
        return [{"text": address_text(value)}]
    if "system" in value and "value" in value and key == "telecom":
        return [{"text": telecom_text(value)}]
    if "value" in value and ("system" in value or "type" in value) and key in ("identifier", "subscriberId"):
        return [{"text": identifier_text(value)}]
    if "family" in value or "given" in value:
        return [{"text": human_name(value)}]
    if "contentType" in value or "title" in value and ("data" in value or "url" in value):
        return [{"text": value.get("title") or value.get("contentType") or "Tệp"}]
    # dict lồng khác: "nhãn: giá trị" nông
    out = []
    for k, v in value.items():
        if k in SKIP_KEYS:
            continue
        sub = parts_of(v, k, c)
        if sub:
            label = LABELS.get(k, humanize(k))
            out.append({"text": f"{label}: " + "; ".join(p["text"] for p in sub)})
    return out


SKIP_KEYS = {"id", "meta", "text", "resourceType", "extension", "modifierExtension", "implicitRules", "language",
             "contained", "subject", "patient", "data", "fullUrl", "request"}

# Tên tiếng Việt của từng loại hồ sơ FHIR — MỘT bảng cho mọi trang (dòng thời gian, bản ghi, nguồn, bảng điều khiển)
TYPE_LABEL = {
    "Encounter": "Lần khám", "Condition": "Chẩn đoán", "Observation": "Chỉ số / xét nghiệm",
    "MedicationRequest": "Đơn thuốc", "MedicationStatement": "Thuốc đang dùng", "Medication": "Thuốc",
    "DiagnosticReport": "Phiếu kết quả", "Procedure": "Thủ thuật", "Immunization": "Tiêm chủng",
    "DocumentReference": "Tài liệu", "Media": "Hình ảnh", "AllergyIntolerance": "Dị ứng", "Patient": "Người bệnh",
    "Organization": "Cơ sở y tế", "Practitioner": "Bác sĩ / nhân viên y tế",
    "PractitionerRole": "Vai trò nhân viên y tế", "Location": "Địa điểm", "Appointment": "Lịch hẹn",
    "CarePlan": "Kế hoạch điều trị", "CareTeam": "Nhóm điều trị", "Goal": "Mục tiêu", "Coverage": "Bảo hiểm",
    "Claim": "Hồ sơ thanh toán bảo hiểm (kiểu Mỹ)", "ExplanationOfBenefit": "Giải trình quyền lợi bảo hiểm (kiểu Mỹ)",
    "ServiceRequest": "Chỉ định", "Binary": "Tệp", "Specimen": "Mẫu bệnh phẩm", "Device": "Thiết bị",
    "ImagingStudy": "Ảnh chẩn đoán", "Provenance": "Nguồn gốc dữ liệu", "Composition": "Văn bản tổng hợp",
}

LABELS = {
    "status": "Trạng thái", "clinicalStatus": "Tình trạng", "verificationStatus": "Xác minh", "category": "Nhóm",
    "code": "Mã / tên", "severity": "Mức độ", "onsetDateTime": "Khởi phát", "onsetPeriod": "Khởi phát",
    "onsetString": "Khởi phát", "abatementDateTime": "Khỏi ngày", "abatementString": "Khỏi", "recordedDate": "Ngày ghi nhận",
    "recorder": "Người ghi", "asserter": "Người xác nhận", "bodySite": "Vị trí cơ thể", "encounter": "Lần khám",
    "note": "Ghi chú", "effectiveDateTime": "Thời điểm", "effectivePeriod": "Thời gian", "issued": "Ngày trả kết quả",
    "performer": "Người / nơi thực hiện", "valueQuantity": "Kết quả", "valueString": "Kết quả",
    "valueCodeableConcept": "Kết quả", "interpretation": "Đánh giá", "referenceRange": "Khoảng tham chiếu",
    "method": "Phương pháp", "specimen": "Mẫu bệnh phẩm", "hasMember": "Gồm các chỉ số", "conclusion": "Kết luận",
    "conclusionCode": "Mã kết luận", "result": "Kết quả", "intent": "Mục đích", "priority": "Mức ưu tiên",
    "authoredOn": "Ngày chỉ định", "requester": "Người chỉ định", "reasonCode": "Lý do", "reasonReference": "Lý do",
    "dosageInstruction": "Liều dùng", "dispenseRequest": "Cấp phát", "period": "Thời gian", "class": "Hình thức",
    "type": "Loại", "serviceType": "Dịch vụ", "serviceProvider": "Cơ sở y tế", "participant": "Người tham gia",
    "location": "Địa điểm", "diagnosis": "Chẩn đoán", "hospitalization": "Nhập/ra viện", "name": "Tên",
    "telecom": "Liên hệ", "address": "Địa chỉ", "gender": "Giới tính", "birthDate": "Ngày sinh",
    "identifier": "Mã định danh", "qualification": "Chuyên môn", "active": "Đang hoạt động",
    "maritalStatus": "Tình trạng hôn nhân", "communication": "Ngôn ngữ", "description": "Mô tả", "date": "Ngày",
    "author": "Tác giả", "custodian": "Nơi lưu giữ", "context": "Bối cảnh", "content": "Nội dung",
    "vaccineCode": "Vắc-xin", "occurrenceDateTime": "Ngày tiêm", "lotNumber": "Số lô", "site": "Vị trí tiêm",
    "route": "Đường dùng", "doseQuantity": "Liều", "primarySource": "Ghi nhận trực tiếp",
    "protocolApplied": "Phác đồ", "criticality": "Mức nguy hiểm", "reaction": "Phản ứng",
    "lastOccurrence": "Lần gần nhất", "start": "Bắt đầu", "end": "Kết thúc", "comment": "Ghi chú",
    "created": "Ngày tạo", "billablePeriod": "Thời gian dịch vụ", "provider": "Đơn vị cung cấp", "insurer": "Bảo hiểm",
    "insurance": "Bảo hiểm", "total": "Tổng", "payment": "Chi trả", "outcome": "Kết quả", "item": "Các dòng",
    "payor": "Đơn vị chi trả", "subscriberId": "Số thẻ", "relationship": "Quan hệ", "beneficiary": "Người hưởng",
    "lifecycleStatus": "Trạng thái", "achievementStatus": "Mức đạt", "target": "Chỉ tiêu", "addresses": "Điều trị cho",
    "goal": "Mục tiêu", "activity": "Hoạt động", "title": "Tiêu đề", "managingOrganization": "Tổ chức quản lý",
    "partOf": "Thuộc", "medicationCodeableConcept": "Thuốc",
    "medicationReference": "Thuốc", "form": "Dạng bào chế", "ingredient": "Thành phần", "manufacturer": "Nhà sản xuất",
    "modality": "Phương thức", "view": "Góc chụp", "performedDateTime": "Thời điểm", "performedPeriod": "Thời gian",
    "focalDevice": "Thiết bị", "usedCode": "Vật tư", "followUp": "Theo dõi sau", "complication": "Biến chứng",
    "subject": "Người bệnh", "patient": "Người bệnh", "photo": "Ảnh", "deceasedDateTime": "Ngày mất",
    "deceasedBoolean": "Đã mất", "multipleBirthBoolean": "Sinh đôi/ba", "generalPractitioner": "Bác sĩ gia đình",
    "issuer": "Nơi cấp", "valueInteger": "Kết quả", "valueBoolean": "Kết quả", "component": "Thành phần",
    "occurrencePeriod": "Thời gian", "supportingInfo": "Thông tin kèm", "careTeam": "Nhóm điều trị",
    "basedOn": "Theo chỉ định", "orderDetail": "Chi tiết", "quantityQuantity": "Số lượng", "asNeededBoolean": "Khi cần",
}


def humanize(key: str) -> str:
    s = re.sub(r"(?<!^)(?=[A-Z])", " ", key).lower()
    return s[:1].upper() + s[1:]


def get_path(raw: dict, path: str) -> Any:
    """'a.b' và 'a[].b' (gom phần tử của danh sách)."""
    cur: Any = [raw]
    for seg in path.split("."):
        many = seg.endswith("[]")
        seg = seg[:-2] if many else seg
        nxt: list = []
        for x in cur:
            v = x.get(seg) if isinstance(x, dict) else None
            if v is None:
                continue
            if isinstance(v, list):
                nxt.extend(v)
            else:
                nxt.append(v)
        cur = nxt
    if not cur:
        return None
    return cur if len(cur) > 1 else cur[0]


def _observation_value(raw: dict) -> list[dict]:
    for k in ("valueQuantity", "valueCodeableConcept", "valueString", "valueInteger", "valueBoolean", "valueRange",
              "valueRatio", "valuePeriod", "valueDateTime"):
        if k in raw:
            return parts_of(raw[k], k, LinkContext(""))
    lines = []
    for comp in raw.get("component") or []:
        name = concept(comp.get("code"), with_code=False)
        val = next((parts_of(comp[k], k, LinkContext("")) for k in comp if k.startswith("value")), [])
        if val:
            lines.append({"text": f"{name}: " + "; ".join(p["text"] for p in val)})
    return lines


def _dosage(raw: dict) -> list[dict]:
    out = []
    for d in raw.get("dosageInstruction") or raw.get("dosage") or []:
        if d.get("text"):
            out.append({"text": d["text"]})
            continue
        bits = []
        rep = ((d.get("timing") or {}).get("repeat") or {})
        for dr in d.get("doseAndRate") or []:
            q = quantity_text(dr.get("doseQuantity"))
            if q:
                bits.append(q)
        if rep.get("frequency") and rep.get("period"):
            unit = {"d": "ngày", "h": "giờ", "wk": "tuần", "mo": "tháng"}.get(rep.get("periodUnit"), rep.get("periodUnit", ""))
            bits.append(f"{rep['frequency']} lần / {fmt.num(rep['period'])} {unit}".replace("/ 1 ", "/ "))
        if d.get("asNeededBoolean"):
            bits.append("khi cần")
        if bits:
            out.append({"text": ", ".join(bits)})
    return out


def _reactions(raw: dict) -> list[dict]:
    out = []
    for rx in raw.get("reaction") or []:
        names = ", ".join(x for x in (concept(m, with_code=False) for m in rx.get("manifestation") or []) if x)
        sev = ENUMS["severity"].get(rx.get("severity"), "")
        text = " — ".join(x for x in (names, sev and f"mức {sev.lower()}", rx.get("description")) if x)
        if text:
            out.append({"text": text})
    return out


def _med_status(raw: dict) -> list[dict]:
    """Trạng thái đơn thuốc TÍNH TỚI HÔM NAY (compact.medication_status — cùng quy ước với MCP và trang thành viên),
    kèm ngày uống cuối khi đơn cho biết số ngày."""
    start = (raw.get("authoredOn") or ((raw.get("dispenseRequest") or {}).get("validityPeriod") or {}).get("start") or "")
    status, end = compact.medication_status(raw, start[:10] or None)
    if not status:
        return []
    return [{"text": STATUS.get(status, status) + (f" (đợt thuốc đến hết {fmt.dmy(end)})" if end else "")}]


def _immunization_dose(raw: dict) -> list[dict]:
    out = []
    for p in raw.get("protocolApplied") or []:
        n = p.get("doseNumberPositiveInt") or p.get("doseNumberString")
        tot = p.get("seriesDosesPositiveInt") or p.get("seriesDosesString")
        if n:
            out.append({"text": f"Mũi {n}" + (f"/{tot}" if tot else "")})
    return out


def _care_team(raw: dict, c: LinkContext) -> list[dict]:
    out = []
    for p in raw.get("participant") or []:
        who = parts_of(p.get("member"), "member", c)
        role = ", ".join(concept(r, with_code=False) for r in p.get("role") or [] if concept(r, with_code=False))
        for w in who:
            out.append({**w, "text": w["text"] + (f" ({role})" if role else "")})
    return out


def _eob_total(raw: dict) -> list[dict]:
    total = raw.get("total")
    if isinstance(total, dict):  # Claim.total là MỘT khoản tiền; ExplanationOfBenefit.total là DANH SÁCH theo loại
        return [{"text": money_text(total)}]
    out = []
    for t in total if isinstance(total, list) else []:
        if not isinstance(t, dict):
            continue
        cat = concept(t.get("category"), with_code=False)
        out.append({"text": f"{cat}: {money_text(t.get('amount'))}" if cat else money_text(t.get("amount"))})
    return out


def _items(raw: dict) -> list[dict]:
    out = []
    for it in (raw.get("item") or [])[:25]:
        name = concept(it.get("productOrService"), with_code=False) or concept(it.get("service"), with_code=False)
        net = money_text(it.get("net"))
        if name or net:
            out.append({"text": " — ".join(x for x in (name, net) if x)})
    return out


def _encounter_participants(raw: dict, c: LinkContext) -> list[dict]:
    out = []
    for p in raw.get("participant") or []:
        ind = p.get("individual")
        if not ind:
            continue
        role = ", ".join(concept(t, with_code=False) for t in p.get("type") or [] if concept(t, with_code=False))
        for w in parts_of(ind, "individual", c):
            out.append({**w, "text": w["text"] + (f" ({role})" if role else "")})
    return out


def _visit_note(key: str):
    def read(raw: dict) -> list[dict]:
        text = compact.encounter_notes(raw).get(key)
        return [{"text": text}] if text else []
    return read


# Mỗi loại: (đường dẫn | hàm, nhãn). Không liệt kê → hiển thị chung mọi trường cấp một.
FIELDS: dict[str, list[tuple[Any, str]]] = {
    "Patient": [("name", "Họ tên"), ("gender", "Giới tính"), ("birthDate", "Ngày sinh"),
                ("deceasedDateTime", "Ngày mất"), ("deceasedBoolean", "Đã mất"), ("telecom", "Liên hệ"),
                ("address", "Địa chỉ"), ("identifier", "Mã định danh"), ("maritalStatus", "Tình trạng hôn nhân"),
                ("communication[].language", "Ngôn ngữ"), ("generalPractitioner", "Bác sĩ gia đình"),
                ("managingOrganization", "Cơ sở quản lý")],
    "Practitioner": [("name", "Họ tên"), ("gender", "Giới tính"), ("qualification[].code", "Chuyên môn"),
                     ("qualification[].issuer", "Nơi cấp / nơi làm việc"), ("telecom", "Liên hệ"),
                     ("address", "Địa chỉ"), ("identifier", "Mã định danh"), ("active", "Đang hoạt động")],
    "Organization": [("name", "Tên"), ("alias", "Tên khác"), ("type", "Loại"), ("telecom", "Liên hệ"),
                     ("address", "Địa chỉ"), ("identifier", "Mã định danh"), ("partOf", "Trực thuộc")],
    "Location": [("name", "Tên"), ("type", "Loại"), ("status", "Trạng thái"), ("address", "Địa chỉ"),
                 ("telecom", "Liên hệ"), ("managingOrganization", "Đơn vị quản lý"), ("partOf", "Thuộc")],
    "Encounter": [("period", "Thời gian"), ("class", "Hình thức"), ("type", "Loại"), ("serviceType", "Dịch vụ"),
                  ("reasonCode", "Lý do khám"), ("reasonReference", "Lý do khám"),
                  *[(_visit_note(key), label) for key, label in compact.VISIT_NOTES], ("serviceProvider", "Nơi khám"),
                  (_encounter_participants, "Bác sĩ / nhân viên"), ("location[].location", "Địa điểm"),
                  ("diagnosis[].condition", "Chẩn đoán"), ("hospitalization.dischargeDisposition", "Ra viện"),
                  ("status", "Trạng thái")],
    "Condition": [("code", "Bệnh"), ("clinicalStatus", "Tình trạng"), ("verificationStatus", "Xác minh"),
                  ("category", "Nhóm"), ("severity", "Mức độ"), ("onsetDateTime", "Khởi phát"),
                  ("onsetPeriod", "Khởi phát"), ("onsetString", "Khởi phát"), ("abatementDateTime", "Khỏi ngày"),
                  ("abatementString", "Khỏi"), ("recordedDate", "Ngày ghi nhận"), ("bodySite", "Vị trí cơ thể"),
                  ("asserter", "Người chẩn đoán"), ("encounter", "Lần khám"), ("note[].text", "Ghi chú")],
    "Observation": [("code", "Tên"), ("category", "Nhóm"), (_observation_value, "Kết quả"),
                    ("referenceRange", "Khoảng tham chiếu"), ("interpretation", "Đánh giá"),
                    ("effectiveDateTime", "Thời điểm"), ("effectivePeriod", "Thời gian"), ("issued", "Ngày trả"),
                    ("method", "Phương pháp"), ("specimen", "Mẫu bệnh phẩm"), ("performer", "Nơi / người thực hiện"),
                    ("hasMember", "Gồm các chỉ số"), ("encounter", "Lần khám"), ("note[].text", "Ghi chú"),
                    ("status", "Trạng thái")],
    "DiagnosticReport": [("code", "Tên"), ("category", "Nhóm"), ("effectiveDateTime", "Thời điểm"),
                         ("effectivePeriod", "Thời gian"), ("issued", "Ngày trả kết quả"), ("conclusion", "Kết luận"),
                         ("conclusionCode", "Mã kết luận"), ("performer", "Nơi thực hiện"),
                         ("resultsInterpreter", "Người đọc kết quả"), ("encounter", "Lần khám"),
                         ("status", "Trạng thái")],
    "MedicationRequest": [("medicationCodeableConcept", "Thuốc"), ("medicationReference", "Thuốc"),
                          (_dosage, "Liều dùng"), ("dispenseRequest.quantity", "Số lượng"),
                          ("dispenseRequest.expectedSupplyDuration", "Đủ dùng"), ("authoredOn", "Ngày kê"),
                          ("requester", "Người kê"), ("reasonCode", "Lý do"), ("reasonReference", "Lý do"),
                          ("encounter", "Lần khám"), ("note[].text", "Ghi chú"), (_med_status, "Trạng thái"),
                          ("intent", "Loại")],
    "MedicationStatement": [("medicationCodeableConcept", "Thuốc"), ("medicationReference", "Thuốc"),
                            (_dosage, "Liều dùng"), ("effectiveDateTime", "Thời điểm"), ("effectivePeriod", "Thời gian"),
                            ("reasonCode", "Lý do"), ("status", "Trạng thái"), ("note[].text", "Ghi chú")],
    "Medication": [("code", "Tên thuốc"), ("form", "Dạng bào chế"), ("ingredient[].itemCodeableConcept", "Hoạt chất"),
                   ("ingredient[].itemReference", "Hoạt chất"), ("manufacturer", "Nhà sản xuất"), ("status", "Trạng thái")],
    "Procedure": [("code", "Thủ thuật"), ("performedDateTime", "Thời điểm"), ("performedPeriod", "Thời gian"),
                  ("reasonCode", "Lý do"), ("reasonReference", "Lý do"), ("performer[].actor", "Người thực hiện"),
                  ("location", "Địa điểm"), ("bodySite", "Vị trí cơ thể"), ("outcome", "Kết quả"),
                  ("complication", "Biến chứng"), ("followUp", "Theo dõi sau"), ("encounter", "Lần khám"),
                  ("note[].text", "Ghi chú"), ("status", "Trạng thái")],
    "Immunization": [("vaccineCode", "Vắc-xin"), ("occurrenceDateTime", "Ngày tiêm"), (_immunization_dose, "Mũi"),
                     ("doseQuantity", "Liều"), ("site", "Vị trí tiêm"), ("route", "Đường tiêm"),
                     ("lotNumber", "Số lô"), ("manufacturer", "Nhà sản xuất"), ("location", "Nơi tiêm"),
                     ("performer[].actor", "Người tiêm"), ("encounter", "Lần khám"), ("note[].text", "Ghi chú"),
                     ("status", "Trạng thái")],
    "AllergyIntolerance": [("code", "Dị nguyên"), ("type", "Loại"), ("category", "Nhóm"),
                           ("criticality", "Mức nguy hiểm"), ("clinicalStatus", "Tình trạng"),
                           ("verificationStatus", "Xác minh"), (_reactions, "Phản ứng"),
                           ("onsetDateTime", "Khởi phát"), ("recordedDate", "Ngày ghi nhận"),
                           ("lastOccurrence", "Lần gần nhất"), ("note[].text", "Ghi chú")],
    "DocumentReference": [("type", "Loại"), ("category", "Nhóm"), ("description", "Mô tả"), ("date", "Ngày"),
                          ("author", "Tác giả"), ("custodian", "Nơi lưu giữ"), ("context.encounter", "Lần khám"),
                          ("context.period", "Thời gian"), ("status", "Trạng thái")],
    "Media": [("type", "Loại"), ("modality", "Phương thức"), ("view", "Góc chụp"), ("createdDateTime", "Thời điểm"),
              ("bodySite", "Vị trí cơ thể"), ("operator", "Người thực hiện"), ("content.title", "Tên tệp"),
              ("encounter", "Lần khám"), ("note[].text", "Ghi chú"), ("status", "Trạng thái")],
    "Binary": [("contentType", "Loại tệp")],
    "Appointment": [("start", "Bắt đầu"), ("end", "Kết thúc"), ("description", "Mô tả"), ("serviceType", "Dịch vụ"),
                    ("reasonCode", "Lý do"), ("participant[].actor", "Người tham gia"), ("comment", "Ghi chú"),
                    ("status", "Trạng thái")],
    "CarePlan": [("title", "Tiêu đề"), ("category", "Nhóm"), ("description", "Mô tả"), ("period", "Thời gian"),
                 ("addresses", "Điều trị cho"), ("goal", "Mục tiêu"), ("activity[].detail.code", "Hoạt động"),
                 ("careTeam", "Nhóm điều trị"), ("encounter", "Lần khám"), ("status", "Trạng thái"),
                 ("intent", "Loại")],
    "CareTeam": [("name", "Tên"), ("category", "Nhóm"), ("period", "Thời gian"), (_care_team, "Thành viên"),
                 ("reasonCode", "Lý do"), ("managingOrganization", "Tổ chức quản lý"), ("encounter", "Lần khám"),
                 ("status", "Trạng thái")],
    "Goal": [("description", "Mục tiêu"), ("lifecycleStatus", "Trạng thái"), ("achievementStatus", "Mức đạt"),
             ("target[].measure", "Chỉ số"), ("target[].detailQuantity", "Chỉ tiêu"), ("target[].detailRange", "Chỉ tiêu"),
             ("target[].dueDate", "Hạn"), ("startDate", "Bắt đầu"), ("addresses", "Điều trị cho"),
             ("note[].text", "Ghi chú")],
    "ServiceRequest": [("code", "Chỉ định"), ("category", "Nhóm"), ("priority", "Mức ưu tiên"),
                       ("authoredOn", "Ngày chỉ định"), ("occurrenceDateTime", "Thời điểm thực hiện"),
                       ("occurrencePeriod", "Thời gian thực hiện"), ("requester", "Người chỉ định"),
                       ("performer", "Nơi / người thực hiện"), ("reasonCode", "Lý do"), ("encounter", "Lần khám"),
                       ("note[].text", "Ghi chú"), ("status", "Trạng thái"), ("intent", "Loại")],
    "Coverage": [("type", "Loại"), ("payor", "Đơn vị chi trả"), ("subscriberId", "Số thẻ"), ("period", "Thời hạn"),
                 ("relationship", "Quan hệ với chủ thẻ"), ("class[].name", "Gói"), ("class[].value", "Mã gói"),
                 ("status", "Trạng thái")],
    "Claim": [("type", "Loại"), ("billablePeriod", "Thời gian dịch vụ"), ("created", "Ngày tạo"),
              ("provider", "Đơn vị khám"), ("insurance[].coverage", "Bảo hiểm"), ("diagnosis[].diagnosisReference", "Chẩn đoán"),
              (_eob_total, "Tổng"), (_items, "Các dòng"), ("priority", "Mức ưu tiên"), ("status", "Trạng thái")],
    "ExplanationOfBenefit": [("type", "Loại"), ("billablePeriod", "Thời gian dịch vụ"), ("created", "Ngày tạo"),
                             ("provider", "Đơn vị khám"), ("insurer", "Bảo hiểm"), ("insurance[].coverage", "Thẻ bảo hiểm"),
                             ("outcome", "Kết quả"), (_eob_total, "Tổng"), ("payment.amount", "Đã chi trả"),
                             (_items, "Các dòng"), ("status", "Trạng thái")],
}


def describe(raw: dict, sid: str, labels: dict[str, str] | None = None) -> list[dict]:
    """→ [{label, parts:[{text, href?}], multi}] theo thứ tự trong FIELDS (loại lạ: mọi trường cấp một)."""
    c = LinkContext(sid, labels)
    rtype = raw.get("resourceType", "")
    spec = FIELDS.get(rtype)
    rows: list[dict] = []
    seen: set[str] = set()
    if spec is None:
        spec = [(k, LABELS.get(k, humanize(k))) for k in raw if k not in SKIP_KEYS]
    for path, label in spec:
        try:
            if callable(path):
                parts = path(raw, c) if path.__code__.co_argcount == 2 else path(raw)
            else:
                value = get_path(raw, path)
                parts = parts_of(value, path.split(".")[-1].rstrip("[]"), c)
        except (AttributeError, TypeError, ValueError, KeyError, IndexError):
            logger.warning("[fhir_view] bỏ qua trường %r của %s (dữ liệu có hình dạng lạ)", label, rtype, exc_info=True)
            continue
        parts = [p for p in parts if isinstance(p, dict) and p.get("text")]
        if not parts:
            continue
        if label in seen:  # vd medicationCodeableConcept / medicationReference cùng nhãn "Thuốc"
            prev = next(r for r in rows if r["label"] == label)
            prev["parts"].extend(parts)
            continue
        seen.add(label)
        rows.append({"label": label, "parts": parts,
                     "multi": len(parts) > 1 or any(len(p["text"]) > 90 or "\n" in p["text"] for p in parts)})
    return rows


def title_of(raw: dict, row: dict | None = None) -> str:
    """Tiêu đề trang: tên chính của bản ghi."""
    t = raw.get("resourceType", "")
    if t in ("Claim", "ExplanationOfBenefit"):  # type = institutional/professional/… → nhãn dễ hiểu kèm ngày
        kind = CLAIM_KIND.get((compact.status_code(raw.get("type")) or "").lower())
        if kind:
            when = fmt_date(((raw.get("billablePeriod") or {}).get("start") or raw.get("created") or "")[:10])
            return f"{TYPE_LABEL[t]} — {kind}" + (f" · {when}" if when else "")
    for key in ("code", "vaccineCode", "medicationCodeableConcept", "type"):
        v = raw.get(key)
        if isinstance(v, list):
            v = v[0] if v else None
        if isinstance(v, dict) and compact.concept_text(v):
            return compact.concept_text(v)
    if t in ("Patient", "Practitioner"):
        name = names.best_name(raw.get("name"), with_titles=True)
        if name:
            return name
    if isinstance(raw.get("name"), str):
        return raw["name"]
    desc = raw.get("description")
    if isinstance(desc, dict):  # Goal.description là CodeableConcept, DocumentReference.description là chuỗi
        desc = compact.concept_text(desc)
    if desc and isinstance(desc, str):
        return desc[:120]
    return (row or {}).get("sort_title") or TYPE_LABEL.get(t, t)


def ref_label(row: dict) -> str:
    """Nhãn ngắn cho link trỏ tới một bản ghi đã tra (dùng khi Reference không có 'display')."""
    t = row.get("source_resource_type") or (row.get("resource_raw") or {}).get("resourceType") or ""
    raw = row.get("resource_raw") or {}
    name = title_of(raw, row)
    when = fmt_date((row.get("sort_date") or "")[:10])
    base = TYPE_LABEL.get(t, t)
    if name and name != base:
        return f"{base}: {name}" + (f" · {when}" if when and t in ("Encounter", "DiagnosticReport") else "")
    return f"{base}{f' · {when}' if when else ''}"
