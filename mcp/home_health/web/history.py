"""Tiền sử bệnh theo TỪNG BỆNH.

Mỗi bệnh → các lần khám có chẩn đoán đó → trong mỗi lần khám: thuốc, thủ thuật, xét nghiệm, phiếu kết quả,
tài liệu, bác sĩ. Nối bằng tham chiếu FHIR (Condition.encounter, MedicationRequest.encounter,
DocumentReference.context.encounter…) trong CÙNG nguồn; bản ghi không có tham chiếu thì nối theo ngày khi ngày đó
chỉ có MỘT lần khám. Một lần đi khám thường có nhiều phiếu (mỗi phiếu một Encounter) → gộp theo compact.visit_key
(ngày, nơi khám), như mọi trang khác.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict

from .. import compact
from ..labvalues import value_text
from ..records import HealthRecords
from . import fhir_view
from .health_view import is_flagged
from .panels import obs_panel, panel_groups

HISTORY_TYPES = ["Condition", "Encounter", "MedicationRequest", "Procedure", "Observation", "DiagnosticReport",
                 "DocumentReference", "Immunization"]


def encounter_ref(raw: dict) -> str | None:
    if raw.get("resourceType") == "DocumentReference":
        encs = (raw.get("context") or {}).get("encounter") or []
        return fhir_view.ref_id(encs[0]) if encs else None
    return fhir_view.ref_id(raw.get("encounter"))


def participants(raw: dict) -> list[str]:
    """Tên bác sĩ / nhân viên ghi trong Encounter.participant (theo 'display')."""
    return [(p.get("individual") or {}).get("display") for p in raw.get("participant") or []
            if (p.get("individual") or {}).get("display")]


def _add_unique(items: list, value, key=None) -> None:
    if not value:
        return
    k = compact.fold(key if key is not None else (value if isinstance(value, str) else value.get("text")))
    if not any(compact.fold(x if isinstance(x, str) else x.get("text")) == k for x in items):
        items.append(value)


def _code_label(cc: dict | None) -> str | None:
    for c in (cc or {}).get("coding") or []:
        label = fhir_view.system_label(c.get("system"))
        if c.get("code") and label:
            return f"{label} {c['code']}"
    return None


def build_history(rows: dict[str, list[dict]]) -> dict:
    visits: dict[tuple, dict] = {}
    enc_to_visit: dict[tuple[str, str], tuple] = {}
    for r in rows.get("Encounter", []):
        x = compact.encounter(r)
        raw = r["resource_raw"]
        key = compact.visit_key(x)
        v = visits.setdefault(key, {
            "key": key, "date": x.get("date"), "facility": x.get("facility"), "types": [], "reasons": [],
            "doctors": [], "diagnoses": [], "meds": [], "procedures": [], "reports": [], "documents": [],
            "immunizations": [], "labs": 0, "abnormal": [], "encounters": [], "notes": [], "papers": []})
        v["papers"].append(x)
        v["encounters"].append({"sid": r["source_id"], "rid": r["source_resource_id"]})
        _add_unique(v["types"], x.get("type"))
        _add_unique(v["reasons"], x.get("reason"))
        for name in participants(raw):
            _add_unique(v["doctors"], name)
        enc_to_visit[(r["source_id"], r["source_resource_id"])] = key
    by_date: dict[str, list[tuple]] = defaultdict(list)
    for key in visits:
        by_date[key[0]].append(key)

    def visit_of(r: dict) -> tuple | None:
        rid = encounter_ref(r["resource_raw"])
        if rid and (r["source_id"], rid) in enc_to_visit:
            return enc_to_visit[(r["source_id"], rid)]
        same_day = by_date.get((r.get("sort_date") or "")[:10]) or []
        return same_day[0] if len(same_day) == 1 else None  # ngày có nhiều lần khám → không đoán

    def link(r: dict, text: str) -> dict:
        return {"text": text, "sid": r["source_id"], "rid": r["source_resource_id"]}

    for r in rows.get("MedicationRequest", []):
        vk = visit_of(r)
        if vk:
            med = compact.medication(r)
            _add_unique(visits[vk]["meds"], {**link(r, med.get("name") or "Thuốc"), "dosage": med.get("dosage"),
                                             "raw": r["resource_raw"]})
    for r in rows.get("Procedure", []):
        vk = visit_of(r)
        if vk:
            _add_unique(visits[vk]["procedures"], link(r, compact.procedure(r).get("name") or "Thủ thuật"))
    for r in rows.get("DiagnosticReport", []):
        vk = visit_of(r)
        if vk:
            _add_unique(visits[vk]["reports"], link(r, compact.diagnostic_report(r).get("name") or "Phiếu kết quả"))
    for r in rows.get("DocumentReference", []):
        vk = visit_of(r)
        if vk:
            d = compact.document(r)
            att = (fhir_view.attachments(r["resource_raw"]) or [{}])[0]
            visits[vk]["documents"].append(link(r, " — ".join(x for x in (d.get("type"), att.get("title")) if x) or "Tài liệu"))
    for r in rows.get("Immunization", []):
        vk = visit_of(r)
        if vk:
            _add_unique(visits[vk]["immunizations"], compact.immunization(r).get("name"))
    for r in rows.get("Observation", []):
        vk = visit_of(r)
        if not vk:
            continue
        o = compact.observation(r)
        visits[vk]["labs"] += 1
        if is_flagged(o):
            visits[vk]["abnormal"].append({**link(r, o.get("name") or "Chỉ số"), "value": value_text(o.get("value")),
                                           "panel": obs_panel(o)})
    for v in visits.values():
        v["abnormal_groups"] = panel_groups(v["abnormal"])
        v["notes"] = compact.visit_notes(v.pop("papers"))

    problems: dict[str, dict] = {}
    for r in rows.get("Condition", []):  # mới → cũ
        c = compact.condition(r)
        raw = r["resource_raw"]
        name = c.get("name") or "Chẩn đoán không tên"
        p = problems.setdefault(compact.fold(name), {
            "name": name, "code": None, "status": None, "resolved": None, "first": None, "last": None,
            "records": [], "visit_keys": []})
        p["code"] = p["code"] or _code_label(raw.get("code"))
        p["records"].append({"sid": r["source_id"], "rid": r["source_resource_id"]})
        if p["status"] is None and c.get("clinical_status"):
            p["status"] = c["clinical_status"]  # bản ghi MỚI NHẤT có tình trạng quyết định
        p["resolved"] = p["resolved"] or c.get("resolved")
        for day in (c.get("onset"), c.get("date")):
            if day:
                p["first"] = min(p["first"] or day, day)
                p["last"] = max(p["last"] or day, day)
        vk = visit_of(r)
        if vk:
            if vk not in p["visit_keys"]:
                p["visit_keys"].append(vk)
            _add_unique(visits[vk]["diagnoses"], name)

    out = []
    for p in problems.values():
        vs = sorted((visits[k] for k in p["visit_keys"]), key=lambda v: v["date"] or "", reverse=True)
        meds: list = []
        doctors: list = []
        for v in vs:
            for med in v["meds"]:
                _add_unique(meds, med["text"])
            for d in v["doctors"]:
                _add_unique(doctors, d)
        active = compact.condition_active({"clinical_status": p["status"], "resolved": p["resolved"]})
        out.append({**p, "visits": vs, "meds": meds, "doctors": doctors, "active": active,
                    "status_label": fhir_view.ENUMS["clinicalStatus"].get(p["status"] or "", "")})
    out.sort(key=lambda p: p["last"] or "", reverse=True)
    out.sort(key=lambda p: not p["active"])  # đang có trước, mới nhất trước (sort ổn định)
    assigned = {k for p in problems.values() for k in p["visit_keys"]}
    unassigned = sorted((v for k, v in visits.items() if k not in assigned), key=lambda v: v["date"] or "", reverse=True)
    return {"problems": out, "unassigned": unassigned, "visit_count": len(visits)}


async def medical_history(records: HealthRecords, m: dict) -> dict:
    batches = await asyncio.gather(*[records.rows(m, t) for t in HISTORY_TYPES])
    return build_history(dict(zip(HISTORY_TYPES, batches)))
