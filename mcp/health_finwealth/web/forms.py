"""Form sửa bản nháp ⇄ ExtractedDocument.

Tên ô: `document_date`, `patient.name`, `billing.total_amount`, và dòng lặp `lab_results.3.value`,
`billing.lines.0.amount`. Dòng có ô `<nhóm>.<i>._delete` hoặc rỗng toàn bộ thì bỏ.
"""
from __future__ import annotations

import re
from typing import Any

from ..compact import TOLD_FIELDS
from ..vn_import.schema import ExtractedDocument

LIST_SECTIONS = {
    "diagnoses": ["name", "icd10", "is_primary", "is_chronic"],
    "lab_results": ["name", "value", "unit", "reference_range", "flag", "group", "loinc", "method_or_note"],
    "vital_signs": ["kind", "value", "unit"],
    "medications": ["name", "active_ingredient", "dosage", "quantity", "duration_days"],
    "imaging_or_procedures": ["name", "findings", "conclusion"],
    "billing.lines": ["description", "amount"],
}
SCALARS = ["document_kind", "document_date", "facility", "department", "doctor", "visit_kind", "reason",
           *TOLD_FIELDS, "conclusion", "follow_up_date", "unreadable_notes"]
PATIENT = ["name", "birth_date", "gender", "patient_code"]
BILLING = ["invoice_number", "invoice_date", "total_amount", "insurance_paid", "patient_paid"]
BOOL_FIELDS = {"is_primary", "is_chronic"}
INT_FIELDS = {"duration_days"}
ROW = re.compile(r"^(diagnoses|lab_results|vital_signs|medications|imaging_or_procedures|billing\.lines)\.(\d+)\.(\w+)$")


def _clean(v: Any) -> Any:
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def keep_told(doc: ExtractedDocument, form) -> ExtractedDocument:
    """AI đọc lại ảnh: phần người nhà kể đang có trên form (kể cả chưa bấm lưu) thắng bản AI đọc."""
    return doc.model_copy(update={k: text for k in TOLD_FIELDS if (text := _clean(form.get(k)))})


def parse(form) -> ExtractedDocument:
    data: dict[str, Any] = {k: _clean(form.get(k)) for k in SCALARS}
    data["patient"] = {k: _clean(form.get(f"patient.{k}")) for k in PATIENT}
    rows: dict[str, dict[int, dict]] = {k: {} for k in LIST_SECTIONS}
    for key in form.keys():
        m = ROW.match(key)
        if m:
            section, idx, field = m.group(1), int(m.group(2)), m.group(3)
            rows[section].setdefault(idx, {})[field] = form.get(key)
    for section, fields in LIST_SECTIONS.items():
        items = []
        for _, r in sorted(rows[section].items()):
            if r.get("_delete"):
                continue
            item = {}
            for f in fields:
                v = _clean(r.get(f))
                if f in BOOL_FIELDS:
                    v = True if v in ("on", "true", "1") else None
                elif f in INT_FIELDS and v is not None:
                    v = int(re.sub(r"[^\d]", "", v) or 0) or None
                item[f] = v
            if all(item.get(f) in (None, "") for f in fields):
                continue
            items.append(item)
        if section == "billing.lines":
            billing_lines = items
        else:
            data[section] = items
    billing = {k: _clean(form.get(f"billing.{k}")) for k in BILLING}
    if any(billing.values()) or billing_lines:
        data["billing"] = {**billing, "lines": billing_lines}
    # dòng thiếu trường bắt buộc (tên, giá trị) → báo lỗi rõ thay vì 500
    for section, req in (("lab_results", ("name", "value")), ("diagnoses", ("name",)), ("medications", ("name",)),
                         ("vital_signs", ("kind", "value")), ("imaging_or_procedures", ("name",))):
        for i, item in enumerate(data.get(section) or []):
            missing = [f for f in req if not item.get(f)]
            if missing:
                raise ValueError(f"Dòng {i + 1} mục «{section}» thiếu: {', '.join(missing)}")
    if not data.get("document_kind"):
        data["document_kind"] = "khac"
    return ExtractedDocument.model_validate(data)
