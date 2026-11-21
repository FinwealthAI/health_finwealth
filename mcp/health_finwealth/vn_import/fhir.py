"""Dựng bundle FHIR R4 (transaction, tham chiếu urn:uuid) từ bản nháp."""
from __future__ import annotations

import base64
import mimetypes
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from ..compact import fold
from . import loinc_vn
from .schema import ExtractedDocument
from .validate import Normalized

NS = uuid.UUID("6f1b8f4e-2c55-4c1e-9a7e-0b5f3f1d7a10")
LOINC = "http://loinc.org"
ICD10 = "http://hl7.org/fhir/sid/icd-10"
OBS_CAT = "http://terminology.hl7.org/CodeSystem/observation-category"
INTERP = "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation"
ACT = "http://terminology.hl7.org/CodeSystem/v3-ActCode"
COND_CLINICAL = "http://terminology.hl7.org/CodeSystem/condition-clinical"
COND_VERIFY = "http://terminology.hl7.org/CodeSystem/condition-ver-status"
COND_CAT = "http://terminology.hl7.org/CodeSystem/condition-category"
DR_CAT = "http://terminology.hl7.org/CodeSystem/v2-0074"

KIND_LABEL = {
    "xet_nghiem": "Phiếu kết quả xét nghiệm", "don_thuoc": "Đơn thuốc", "phieu_kham": "Phiếu khám bệnh",
    "giay_ra_vien": "Giấy ra viện", "chan_doan_hinh_anh": "Phiếu chẩn đoán hình ảnh",
    "kham_suc_khoe": "Phiếu khám sức khoẻ", "tiem_chung": "Phiếu tiêm chủng", "hoa_don": "Hoá đơn viện phí",
    "khac": "Giấy tờ y tế",
}
VISIT_CLASS = {"ngoai_tru": ("AMB", "Ngoại trú"), "noi_tru": ("IMP", "Nội trú"), "cap_cuu": ("EMER", "Cấp cứu"),
               "kham_suc_khoe": ("AMB", "Khám sức khoẻ"), "tu_xa": ("VR", "Khám từ xa")}
INTERP_DISPLAY = {"H": "Cao", "L": "Thấp", "A": "Bất thường", "N": "Bình thường"}


def member_patient_id(member: dict) -> str:
    """Id cố định cho một thành viên: mọi phiếu của cùng người dùng chung một Patient id."""
    return str(uuid.uuid5(NS, f"{fold(member['name'])}|{member.get('birth_date') or ''}"))


def _id() -> str:
    return str(uuid.uuid4())


def _ref(rid: str) -> dict:
    return {"reference": f"urn:uuid:{rid}"}


def _concept(text: str, system: str | None = None, code: str | None = None, display: str | None = None) -> dict:
    cc: dict[str, Any] = {"text": text}
    if system and code:
        cc["coding"] = [{"system": system, "code": code, "display": display or text}]
    return cc


def _split_vn_name(full: str) -> dict:
    parts = full.split()
    name: dict[str, Any] = {"use": "official", "text": full}
    if len(parts) >= 2:
        name["family"] = parts[0]
        name["given"] = [" ".join(parts[1:])]
    return name


def _quantity(number: float, unit: str | None, comparator: str | None = None) -> dict:
    q: dict[str, Any] = {"value": number}
    if unit:
        q["unit"] = unit
    if comparator:
        q["comparator"] = comparator
    return q


def _num_or_none(text: str | None) -> float | None:
    try:
        return float(str(text).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


def build_bundle(doc: ExtractedDocument, norm: Normalized, member: dict, files: list[Path] | None = None,
                 today: date | None = None) -> dict:
    today = today or date.today()
    entries: list[dict] = []

    def add(resource: dict) -> str:
        for k in [k for k, v in resource.items() if v is None]:  # FHIR không cho trường null (vd encounter khi là hoá đơn thuần)
            del resource[k]
        rid = resource.setdefault("id", _id())
        entries.append({"fullUrl": f"urn:uuid:{rid}", "resource": resource,
                        "request": {"method": "POST", "url": resource["resourceType"]}})
        return rid

    when = doc.document_date or None
    kind_label = KIND_LABEL.get(doc.document_kind, "Giấy tờ y tế")

    # --- Patient: theo THÀNH VIÊN đã chọn (không theo chữ trên phiếu) để gộp đúng người
    patient = {"resourceType": "Patient", "id": member_patient_id(member), "name": [_split_vn_name(member["name"])]}
    if member.get("birth_date"):
        patient["birthDate"] = str(member["birth_date"])
    if member.get("gender"):
        patient["gender"] = member["gender"]
    if doc.patient.patient_code and doc.facility:
        patient["identifier"] = [{"system": f"urn:vn-facility:{fold(doc.facility).replace(' ', '-')}",
                                  "value": doc.patient.patient_code}]
    pid = add(patient)
    subject = _ref(pid)

    org_id = add({"resourceType": "Organization", "name": doc.facility}) if doc.facility else None
    prac_id = add({"resourceType": "Practitioner", "name": [{"text": doc.doctor}]}) if doc.doctor else None

    # --- Encounter: lần khám chứa mọi thứ của phiếu. Hoá đơn thuần (không nội dung y khoa) KHÔNG tạo lần khám
    # riêng — nếu không, một lần đi khám (phiếu khám + hoá đơn) thành hai lần khám trên dòng thời gian.
    clinical = any([doc.diagnoses, doc.lab_results, doc.vital_signs, doc.medications, doc.imaging_or_procedures,
                    doc.immunizations, doc.reason, doc.conclusion])
    cls_code, cls_label = VISIT_CLASS.get(doc.visit_kind or "ngoai_tru", ("AMB", "Ngoại trú"))
    encounter: dict[str, Any] = {
        "resourceType": "Encounter", "status": "finished",
        "class": {"system": ACT, "code": cls_code, "display": cls_label},
        "type": [_concept(" · ".join(x for x in (kind_label, doc.department) if x))],
        "subject": subject,
    }
    if when:
        encounter["period"] = {"start": when, "end": when}
    if doc.reason:
        encounter["reasonCode"] = [{"text": doc.reason, "coding": [{"display": doc.reason}]}]
    if org_id:
        encounter["serviceProvider"] = {**_ref(org_id), "display": doc.facility}
    if prac_id:
        encounter["participant"] = [{"individual": {**_ref(prac_id), "display": doc.doctor}}]
    enc_id = add(encounter) if clinical or doc.document_kind != "hoa_don" else None
    enc_ref = _ref(enc_id) if enc_id else None

    # --- Chẩn đoán
    for dx in doc.diagnoses:
        cond: dict[str, Any] = {
            "resourceType": "Condition", "subject": subject, "encounter": enc_ref,
            "code": _concept(dx.name, ICD10 if dx.icd10 else None, (dx.icd10 or "").strip().upper() or None, dx.name),
            "category": [{"coding": [{"system": COND_CAT, "code": "encounter-diagnosis", "display": "Chẩn đoán lần khám"}]}],
            "verificationStatus": {"coding": [{"system": COND_VERIFY, "code": "confirmed"}]},
        }
        if dx.is_chronic:
            cond["clinicalStatus"] = {"coding": [{"system": COND_CLINICAL, "code": "active"}]}
        if when:
            cond["recordedDate"] = when
            cond["onsetDateTime"] = when
        add(cond)

    # --- Xét nghiệm
    lab_ids: list[str] = []
    for n in norm.labs:
        obs: dict[str, Any] = {
            "resourceType": "Observation", "status": "final", "subject": subject, "encounter": enc_ref,
            "category": [{"coding": [{"system": OBS_CAT, "code": "laboratory", "display": "Xét nghiệm"}]}],
            "code": _concept(n.name, LOINC if n.loinc else None, n.loinc, n.canonical_name or n.name),
        }
        if when:
            obs["effectiveDateTime"] = when
        if n.number is not None:
            obs["valueQuantity"] = _quantity(n.number, n.unit, n.comparator)
        else:
            obs["valueString"] = n.text_value or n.raw_value
        if n.ref_low is not None or n.ref_high is not None or n.ref_text:
            rr: dict[str, Any] = {}
            if n.ref_low is not None:
                rr["low"] = _quantity(n.ref_low, n.unit)
            if n.ref_high is not None:
                rr["high"] = _quantity(n.ref_high, n.unit)
            if n.ref_text:
                rr["text"] = n.ref_text
            obs["referenceRange"] = [rr]
        if n.interpretation:
            obs["interpretation"] = [{"coding": [{"system": INTERP, "code": n.interpretation,
                                                  "display": INTERP_DISPLAY[n.interpretation]}]}]
        notes = [x for x in (n.note, f"Nhóm: {n.group}" if n.group else None,
                             "Mã LOINC do AI đề xuất, chưa đối chiếu" if n.loinc_source == "ai" else None) if x]
        if notes:
            obs["note"] = [{"text": t} for t in notes]
        lab_ids.append(add(obs))

    # --- Chỉ số sinh tồn
    for v in doc.vital_signs:
        code, label, default_unit = loinc_vn.VITALS[v.kind]
        obs = {
            "resourceType": "Observation", "status": "final", "subject": subject, "encounter": enc_ref,
            "category": [{"coding": [{"system": OBS_CAT, "code": "vital-signs", "display": "Chỉ số sinh tồn"}]}],
            "code": _concept(label, LOINC, code, label),
        }
        if when:
            obs["effectiveDateTime"] = when
        if v.kind == "huyet_ap" and "/" in v.value:
            sys_v, dia_v = (x.strip() for x in v.value.split("/", 1))
            comps = []
            for (c, lab), val in ((loinc_vn.BP_SYSTOLIC, sys_v), (loinc_vn.BP_DIASTOLIC, dia_v)):
                num = _to_float(val)
                comp = {"code": _concept(lab, LOINC, c, lab)}
                comp["valueQuantity" if num is not None else "valueString"] = (
                    _quantity(num, "mm[Hg]") if num is not None else val)
                comps.append(comp)
            obs["component"] = comps
        else:
            num = _to_float(v.value)
            if num is not None:
                obs["valueQuantity"] = _quantity(num, v.unit or default_unit)
            else:
                obs["valueString"] = v.value
        add(obs)

    # --- Phiếu xét nghiệm gom các chỉ số
    if lab_ids:
        dr: dict[str, Any] = {
            "resourceType": "DiagnosticReport", "status": "final", "subject": subject, "encounter": enc_ref,
            "category": [{"coding": [{"system": DR_CAT, "code": "LAB", "display": "Xét nghiệm"}]}],
            "code": _concept(f"{kind_label}" + (f" – {doc.facility}" if doc.facility else "")),
            "result": [_ref(i) for i in lab_ids],
        }
        if when:
            dr["effectiveDateTime"] = when
            dr["issued"] = f"{when}T00:00:00+07:00"
        if doc.conclusion:
            dr["conclusion"] = doc.conclusion
        add(dr)

    # --- Chẩn đoán hình ảnh / thăm dò
    for item in doc.imaging_or_procedures:
        dr = {
            "resourceType": "DiagnosticReport", "status": "final", "subject": subject, "encounter": enc_ref,
            "category": [{"coding": [{"system": DR_CAT, "code": "IMG", "display": "Chẩn đoán hình ảnh"}]}],
            "code": _concept(item.name),
        }
        if when:
            dr["effectiveDateTime"] = when
        text = "\n".join(x for x in (item.findings, f"Kết luận: {item.conclusion}" if item.conclusion else None) if x)
        if text:
            dr["conclusion"] = text
        add(dr)

    # --- Đơn thuốc
    doc_day = _date(when)
    for med in doc.medications:
        status = "unknown"
        if doc_day and med.duration_days:
            status = "completed" if doc_day + timedelta(days=med.duration_days) < today else "active"
        mr: dict[str, Any] = {
            "resourceType": "MedicationRequest", "status": status, "intent": "order", "subject": subject,
            "encounter": enc_ref, "medicationCodeableConcept": _concept(med.name),
        }
        if when:
            mr["authoredOn"] = when
        if prac_id:
            mr["requester"] = {**_ref(prac_id), "display": doc.doctor}
        dosage = "; ".join(x for x in (med.dosage, f"Số lượng: {med.quantity}" if med.quantity else None,
                                        f"{med.duration_days} ngày" if med.duration_days else None) if x)
        if dosage:
            mr["dosageInstruction"] = [{"text": dosage}]
        if med.active_ingredient:
            mr["note"] = [{"text": f"Hoạt chất: {med.active_ingredient}"}]
        add(mr)

    # --- Tiêm chủng: mỗi mũi một Immunization, ngày của MŨI (sổ tiêm có nhiều mũi trên một phiếu)
    for v in doc.immunizations:
        name = v.vaccine + (f" ({v.disease})" if v.disease else "")
        imm: dict[str, Any] = {"resourceType": "Immunization", "status": "completed", "patient": subject,
                               "encounter": enc_ref, "vaccineCode": _concept(name),
                               "occurrenceDateTime": v.date or when}
        if imm["occurrenceDateTime"] is None:
            imm["occurrenceString"] = "không rõ ngày"
            del imm["occurrenceDateTime"]
        if v.lot:
            imm["lotNumber"] = v.lot
        if v.manufacturer:
            imm["manufacturer"] = {"display": v.manufacturer}
        if v.dose_ml:
            imm["doseQuantity"] = {"unit": "ml", "value": _num_or_none(v.dose_ml)} if _num_or_none(v.dose_ml) is not None \
                else None
        proto = {k: x for k, x in {"doseNumberString": v.dose,
                                   "targetDisease": [{"text": v.disease}] if v.disease else None}.items() if x}
        if proto:
            imm["protocolApplied"] = [proto]
        if org_id:
            imm["performer"] = [{"actor": {**_ref(org_id), "display": doc.facility}}]
        notes = [x for x in (f"Đường/vị trí tiêm: {v.route_site}" if v.route_site else None,
                             f"Hẹn mũi kế tiếp: {v.next_due}" if v.next_due else None,
                             f"Liều: {v.dose_ml} ml" if v.dose_ml and _num_or_none(v.dose_ml) is None else None, v.note) if x]
        if notes:
            imm["note"] = [{"text": n} for n in notes]
        add(imm)

    # --- Hẹn tái khám
    if doc.follow_up_date:
        add({"resourceType": "Appointment", "status": "booked", "description": "Tái khám",
             "start": f"{doc.follow_up_date}T08:00:00+07:00", "end": f"{doc.follow_up_date}T09:00:00+07:00",
             "participant": [{"actor": subject, "status": "accepted"}]})

    # --- File gốc
    for f in files or []:
        mime = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        ref: dict[str, Any] = {
            "resourceType": "DocumentReference", "status": "current", "subject": subject,
            "type": _concept(kind_label),
            "content": [{"attachment": {"contentType": mime, "title": f.name,
                                        "data": base64.b64encode(f.read_bytes()).decode()}}],
        }
        if enc_ref:
            ref["context"] = {"encounter": [enc_ref]}
        if when:
            ref["date"] = f"{when}T00:00:00+07:00"
        desc = " · ".join(x for x in (doc.facility, doc.conclusion) if x)
        if desc:
            ref["description"] = desc
        add(ref)

    return {"resourceType": "Bundle", "type": "transaction", "entry": entries}


def _to_float(text: str) -> float | None:
    t = (text or "").strip().replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _date(s: str | None) -> date | None:
    try:
        return date.fromisoformat(s[:10]) if s else None
    except ValueError:
        return None
