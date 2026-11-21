import asyncio

import pytest
from starlette.datastructures import FormData

from health_finwealth.web import forms
from health_finwealth.labvalues import parse_range, value_text
from health_finwealth.web.health_view import member_view, metric_series

GLUCOSE_CODES = {"14749-6"}


def test_urine_glucose_is_not_mixed_into_blood_glucose():
    obs = [{"name": "Glucose niệu", "value": "Âm tính"},
           {"name": "Glucose (lúc đói)", "code": "14749-6", "value": {"value": 8.4, "unit": "mmol/L"}},
           {"name": "Đường huyết mao mạch", "value": {"value": 7.1, "unit": "mmol/L"}}]
    names = [o["name"] for o in metric_series(obs, GLUCOSE_CODES, ("glucose", "duong huyet"))]
    assert names == ["Glucose (lúc đói)", "Đường huyết mao mạch"]


def test_blood_pressure_always_systolic_first():
    v = [{"name": "Diastolic Blood Pressure", "value": {"value": 74.2, "unit": "mm[Hg]"}},
         {"name": "Systolic Blood Pressure", "value": {"value": 113.1, "unit": "mm[Hg]"}}]
    assert value_text(v) == "113/74 mmHg"


class FakeRecords:
    """Đủ cho member_view: trả bản ghi theo loại."""

    def __init__(self, rows):
        self.data = rows

    async def rows(self, m, resource_type, where=None):
        return self.data.get(resource_type, [])


def _enc(day, facility, reason=None):
    raw = {"resourceType": "Encounter", "serviceProvider": {"display": facility}}
    if reason:
        raw["reasonCode"] = [{"text": reason}]
    return {"sort_date": day, "resource_raw": raw}


def _cond(day, name):
    return {"sort_date": day, "resource_raw": {"code": {"text": name}, "clinicalStatus": {"coding": [{"code": "active"}]}}}


def test_same_day_same_facility_documents_are_one_visit_and_diagnoses_deduped():
    rows = {"Encounter": [_enc("2026-11-12", "BV A"), _enc("2026-11-12", "BV A", "Tái khám"), _enc("2026-10-01", "BV B")],
            "Condition": [_cond("2026-11-12", "Đái tháo đường type 2"), _cond("2026-11-12", "ĐÁI THÁO ĐƯỜNG TYPE 2"),
                          _cond("2026-11-12", "Rối loạn lipid máu")]}
    v = asyncio.run(member_view(FakeRecords(rows), {"name": "X", "source_ids": []}))
    assert [(e["date"], e["facility"]) for e in v["encounters"]] == [("2026-11-12", "BV A"), ("2026-10-01", "BV B")]
    assert v["encounters"][0]["reason"] == "Tái khám"
    assert v["encounters"][0]["diagnoses"] == ["Đái tháo đường type 2", "Rối loạn lipid máu"]
    assert [c["name"] for c in v["chronic"]] == ["Đái tháo đường type 2", "Rối loạn lipid máu"]


def test_review_form_parses_rows_deletes_and_billing():
    form = FormData([
        ("document_kind", "xet_nghiem"), ("document_date", "2026-11-12"), ("patient.name", "Nguyễn Văn Bình"),
        ("lab_results.0.name", "HbA1c"), ("lab_results.0.value", "7,6"), ("lab_results.0.unit", "%"),
        ("lab_results.1.name", "Xoá tôi"), ("lab_results.1.value", "1"), ("lab_results.1._delete", "on"),
        ("lab_results.2.name", ""), ("lab_results.2.value", ""),                       # dòng trống thêm thừa
        ("diagnoses.0.name", "Đái tháo đường type 2"), ("diagnoses.0.is_chronic", "on"),
        ("medications.0.name", "Metformin 850mg"), ("medications.0.duration_days", "30 ngày"),
        ("billing.patient_paid", "750.000"), ("billing.lines.0.description", "Khám"), ("billing.lines.0.amount", "50.000"),
    ])
    doc = forms.parse(form)
    assert [(x.name, x.value) for x in doc.lab_results] == [("HbA1c", "7,6")]
    assert doc.diagnoses[0].is_chronic is True and doc.diagnoses[0].is_primary is None
    assert doc.medications[0].duration_days == 30
    assert doc.billing.patient_paid == "750.000" and doc.billing.lines[0].amount == "50.000"


def test_review_form_rejects_row_without_value():
    with pytest.raises(ValueError, match="thiếu: value"):
        forms.parse(FormData([("document_kind", "xet_nghiem"), ("lab_results.0.name", "HbA1c")]))


# ------------------------------------------------------------------ bước 4–5
from health_finwealth.web.health_view import chart, timeline  # noqa: E402


def test_parse_reference_ranges_vietnamese_and_synthea():
    assert parse_range("3,9 - 6,4") == (3.9, 6.4)
    assert parse_range("3.9–6.4 mmol/L") == (3.9, 6.4)
    assert parse_range("< 5,2") == (None, 5.2)
    assert parse_range("> 0,9") == (0.9, None)
    assert parse_range("Âm tính") == (None, None)


def test_chart_needs_two_points_and_places_reference_band():
    pts = [{"date": "2026-01-10", "num": 7.0, "value": "7 %"}, {"date": "2026-06-10", "num": 7.6, "value": "7,6 %",
                                                               "flag": True}]
    c = chart(pts, "4,0 - 6,0")
    assert c and len(c["points"]) == 2 and c["band"]["h"] > 0
    assert c["points"][0]["x"] < c["points"][1]["x"]          # thời gian tăng sang phải
    assert c["points"][1]["y"] < c["points"][0]["y"]          # giá trị lớn hơn nằm cao hơn
    assert c["points"][1]["y"] < c["band"]["y"]               # 7,6 nằm TRÊN dải tham chiếu 4–6
    assert chart(pts[:1], None) is None


def test_timeline_groups_one_day_and_lists_abnormal_labs():
    def obs(name, value, interp=None, cat="laboratory"):
        raw = {"resourceType": "Observation", "code": {"text": name}, "valueQuantity": {"value": value, "unit": "x"},
               "category": [{"coding": [{"code": cat}]}]}
        if interp:
            raw["interpretation"] = [{"coding": [{"code": "H", "display": interp}]}]
        return {"sort_date": "2026-11-12", "source_id": "s", "source_resource_id": name, "resource_raw": raw}
    rows = {"Observation": [obs("HbA1c", 7.6, "Cao"), obs("Creatinin", 92), obs("Cân nặng", 72, cat="vital-signs")],
            "Encounter": [_enc("2026-11-12", "BV A")] }
    rows["Encounter"][0].update(source_id="s", source_resource_id="e1")
    days = asyncio.run(timeline(FakeRecords(rows), {"name": "X", "source_ids": []}))
    assert len(days) == 1 and days[0]["facilities"] == ["BV A"]
    assert [o["name"] for o in days[0]["abnormal"]] == ["HbA1c"]
    assert len(days[0]["labs"]) == 2 and len(days[0]["vitals"]) == 1


def test_drafts_are_private_to_their_account(tmp_path, monkeypatch):
    from health_finwealth.vn_import import importer
    from health_finwealth.vn_import.schema import ExtractedDocument
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path)
    doc = ExtractedDocument.model_validate({"document_kind": "xet_nghiem", "patient": {},
                                            "lab_results": [{"name": "HbA1c", "value": "7"}]})
    d = importer.create_draft(doc, {"name": "A"}, [], mode="mcp", owner="nha_a")
    assert [x["id"] for x in importer.list_drafts("nha_a")] == [d["id"]]
    assert importer.list_drafts("nha_b") == []
    with pytest.raises(importer.ImportFailed):
        importer.load_draft(d["id"], "nha_b")
    with pytest.raises(importer.ImportFailed):
        importer.discard_draft(d["id"], "nha_b")
