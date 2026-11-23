"""Một quy tắc — một nơi: bước nhập phiếu, các trang web và MCP phải hiểu dữ liệu GIỐNG NHAU.

Mỗi test ở đây khoá một chỗ trước đây từng có hai cách xử lý khác nhau (bảng mã LOINC riêng lúc nhập, bộ cờ cao/thấp
phân biệt hoa thường, bệnh "đang có" mỗi trang một định nghĩa…)."""
import asyncio
from datetime import date

import pytest

from health_finwealth import analytes, compact, errors, fmt, labvalues
from health_finwealth.records import HealthRecords
from health_finwealth.vn_import import importer
from health_finwealth.web import fhir_view, health_view, watch


def ob(name, value, unit=None, code=None, **kw):
    v = {"value": value, "unit": unit} if isinstance(value, (int, float)) else value
    return {"name": name, "value": v, "code": code, **kw}


# ------------------------------------------------------------------ đánh giá ghi trên phiếu
@pytest.mark.parametrize("text,status", [
    ("H", "high"), ("high", "high"), ("High", "high"), ("Cao", "high"), ("cao", "high"), ("↑", "high"),
    ("Critical High", "high"), ("LL", "low"), ("Thấp", "low"), ("A", "abnormal"), ("Bất thường", "abnormal"),
    ("N", "normal"), ("Bình thường", "normal"), ("Dương tính", None), ("", None), (None, None)])
def test_interpretation_words_map_to_one_status(text, status):
    assert labvalues.interp_status(text) == status


def test_flag_and_status_agree_for_any_spelling_of_the_interpretation():
    for interp in ("high", "HIGH", "Cao", "H"):
        o = ob("Glucose", 9.0, "mmol/L", interpretation=interp, reference_range="3,9 - 6,4")
        assert health_view.is_flagged(o)
        assert watch.assess("Đường huyết", o, 9.0, o["reference_range"])["status"] == "high"
    normal = ob("Glucose", 9.0, "mmol/L", interpretation="normal", reference_range="3,9 - 6,4")
    assert not health_view.is_flagged(normal)          # đánh giá trên phiếu thắng khoảng tham chiếu


def test_unknown_interpretation_text_falls_back_to_the_reference_range():
    o = ob("HBsAg", "Dương tính", interpretation="Dương tính", reference_range="Âm tính")
    assert health_view.is_flagged(o)


def test_labels_for_flags_and_codes_come_from_one_table():
    assert labvalues.FLAG_LABEL == {"cao": "Cao", "thap": "Thấp", "bat_thuong": "Bất thường", "binh_thuong": "Bình thường"}
    assert labvalues.interp_label("H") == labvalues.interp_label("high") == "Cao"


# ------------------------------------------------------------------ số và khoảng tham chiếu
def test_one_number_and_range_reader():
    assert labvalues.to_number("8,4") == 8.4 and labvalues.to_number("9.2E+5") == 920000
    assert labvalues.to_number("1.234,5") is None
    assert labvalues.parse_range("3,9 - 6,4 mmol/L") == (3.9, 6.4)
    assert labvalues.parse_range("≤ 5,2") == (None, 5.2)
    assert labvalues.parse_number("< 0,5") == ("<", 0.5)


# ------------------------------------------------------------------ một danh mục xét nghiệm cho cả nhập lẫn đọc
@pytest.mark.parametrize("name,unit", [
    ("HbA1c - máu toàn phần", "%"), ("Glucose - lúc đói", "mmol/L"), ("Glucose: lúc đói", "mmol/L"),
    ("RDW", "fL"), ("Bilirubin toàn phần", "µmol/L"), ("Sắt huyết thanh", "µmol/L"), ("CEA", "ng/mL")])
def test_import_code_and_read_key_use_the_same_recognizer(name, unit):
    code, _ = analytes.loinc_for(name, unit)
    read = analytes.identify(ob(name, 1.0, unit))
    assert read is not None and code in read.codes
    # bản ghi đã nhập (mang mã) và bản ghi chưa có mã gom về CÙNG một chuỗi
    assert analytes.key(ob(name, 1.0, unit, code=code)) == analytes.key(ob(name, 1.0, unit)) == read.id


def test_dipstick_result_is_never_given_a_blood_code():
    assert analytes.loinc_for("Glucose", None, value="Negative") is None
    assert analytes.loinc_for("Glucose", "mmol/L", value="5,6") == ("14749-6", "Glucose máu (đường huyết)")


def test_rdw_in_fl_is_rdw_sd_on_both_sides():
    assert analytes.loinc_for("RDW", "fL")[0] == "21000-5"
    assert analytes.key(ob("RDW", 41.0, "fL")) == "rdw-sd"


def test_key_metrics_take_codes_from_the_catalog():
    for label, analyte, vital, _ in health_view.KEY_METRICS:
        assert (analyte is None) != (vital is None), label
        assert health_view.metric_codes(analyte, vital)
    assert analytes.VITAL_LABEL["huyet_ap"] == "Huyết áp" and "55284-4" in analytes.VITALS["huyet_ap"].codes


# ------------------------------------------------------------------ trạng thái bệnh / thuốc, gộp lần khám
def test_condition_and_medication_status_rules():
    assert compact.condition_active({"clinical_status": "recurrence"})
    assert not compact.condition_active({"clinical_status": "active", "resolved": "2024-01-01"})
    assert not compact.condition_active({"clinical_status": None})       # chẩn đoán một lần khám ≠ bệnh đang có
    assert compact.medication_current({"status": "unknown"}) and not compact.medication_current({"status": "completed"})


def test_one_visit_key_ignores_accents_and_case_of_the_facility():
    a = compact.visit_key({"date": "2026-11-12", "facility": "Bệnh viện Hùng Vương"})
    assert a == compact.visit_key({"date": "2026-11-12", "facility": "BENH VIEN HUNG VUONG"})


class _Store:
    owner = "nha"

    def __init__(self, rows):
        self.data = rows

    async def query_all(self, resource_type, where=None, max_rows=2000):
        sid = (where or {}).get("source_id")
        ids = set(sid) if isinstance(sid, (list, tuple, set)) else {sid}   # như LocalStore: một hoặc nhiều lần nhập
        return [r for r in self.data.get(resource_type, []) if not where or r["source_id"] in ids]


def _row(rtype, raw, day):
    return {"source_id": "s1", "source_resource_type": rtype, "source_resource_id": raw.get("id", rtype),
            "sort_date": day, "sort_title": None, "resource_raw": {"resourceType": rtype, **raw}}


def test_mcp_overview_uses_the_same_status_rules_as_the_web():
    pat = _row("Patient", {"id": "p", "name": [{"text": "Lê Văn Tư"}], "birthDate": "1970-01-01"}, None)
    rows = {"Patient": [pat],
            "Condition": [_row("Condition", {"id": "c1", "code": {"text": "Viêm họng"}}, "2026-11-01"),
                          _row("Condition", {"id": "c2", "code": {"text": "Tăng huyết áp"},
                                             "clinicalStatus": {"coding": [{"code": "active"}]}}, "2026-10-01")],
            "MedicationRequest": [_row("MedicationRequest", {"id": "m1", "status": "unknown",
                                                             "medicationCodeableConcept": {"text": "Amlodipin 5mg"}},
                                       "2026-10-01")]}
    o = asyncio.run(HealthRecords(_Store(rows)).overview("tu", today=date(2026, 11, 1)))
    assert [c["name"] for c in o["active_conditions"]] == ["Tăng huyết áp"]
    assert [c["name"] for c in o["recent_visit_diagnoses"]] == ["Viêm họng"]
    assert [m["name"] for m in o["active_medications"]] == ["Amlodipin 5mg"]


# ------------------------------------------------------------------ nhãn, định dạng, lỗi
def test_one_table_of_record_type_labels():
    assert health_view.TYPE_LABEL is fhir_view.TYPE_LABEL


def test_vietnamese_formatting():
    assert fmt.dmy("2026-11-12") == "12/11/2026" and fmt.dmy(None) == "—" and fmt.dmy("2026-11") == "11/2026"
    assert fmt.dmy("2026-11-12T08:30:00+07:00", with_time=True) == "12/11/2026 08:30"
    assert fmt.num(5.6) == "5,6" and fmt.num(4722430) == "4.722.430" and fmt.num(250.0) == "250"
    assert fmt.vnd(1250000) == "1.250.000 đ" and fmt.vnd(None) == "—"


def test_every_user_facing_error_shares_one_base():
    for cls in (errors.StoreError, errors.DatabaseLocked, errors.MemberNotFound, errors.ImportFailed,
                errors.ExtractionError, errors.LoginError, importer.BlockedByWarnings):
        assert issubclass(cls, errors.AppError) and issubclass(cls, errors.USER_ERRORS)
    assert importer.ImportFailed is errors.ImportFailed


def test_each_lab_point_links_to_its_record_and_the_original_document():
    pat = _row("Patient", {"id": "p", "name": [{"text": "Lê Văn Tư"}], "birthDate": "1970-01-01"}, None)
    obs = _row("Observation", {"id": "o1", "code": {"text": "Glucose"}, "valueQuantity": {"value": 7.8, "unit": "mmol/L"}},
               "2026-11-10")
    doc = _row("DocumentReference", {"id": "d1", "content": [{"attachment": {"contentType": "image/jpeg", "title": "p1.jpg",
                                                                             "data": "AAAA"}}]}, "2026-11-10")
    recs = HealthRecords(_Store({"Patient": [pat], "Observation": [obs], "DocumentReference": [doc]}))
    m = asyncio.run(recs.members())[0]
    pt = asyncio.run(health_view.lab_history(recs, m))[0]["points"][0]
    assert (pt["sid"], pt["rid"]) == ("s1", "o1")
    files = asyncio.run(health_view.original_files(recs, m))
    assert [f["url"] for f in files["s1"]] == ["/ban-ghi/s1/d1/tep/0"]
