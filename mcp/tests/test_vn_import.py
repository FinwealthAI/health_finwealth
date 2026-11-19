from datetime import date

from health_finwealth.vn_import import loinc_vn
from health_finwealth.vn_import.fhir import build_bundle, member_patient_id
from health_finwealth.vn_import.schema import ExtractedDocument
from health_finwealth.vn_import.validate import normalize, parse_reference, to_number

MEMBER = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}


def _doc(**kw):
    base = {"document_kind": "xet_nghiem", "document_date": "2026-11-12",
            "patient": {"name": "NGUYỄN VĂN BÌNH", "birth_date": "1960-03-05", "gender": "male"}}
    return ExtractedDocument.model_validate({**base, **kw})


def test_loinc_depends_on_unit_and_skips_urine():
    assert loinc_vn.lookup("Glucose (lúc đói)", "mmol/L")[0] == "14749-6"
    assert loinc_vn.lookup("Glucose", "mg/dL")[0] == "2345-7"
    assert loinc_vn.lookup("Đường huyết", "mmol/l")[0] == "14749-6"
    assert loinc_vn.lookup("Glucose niệu", None) is None
    assert loinc_vn.lookup("Glucose", "mmol/L", group="Nước tiểu") is None
    assert loinc_vn.lookup("Xét nghiệm lạ", "U/L") is None


def test_vietnamese_decimal_comma_and_ranges():
    assert to_number("8,4") == 8.4
    assert to_number("1.234,5") is None          # mơ hồ → để người soát
    assert parse_reference("3,9 - 6,4") == (3.9, 6.4)
    assert parse_reference("< 5,2") == (None, 5.2)
    assert parse_reference("> 0,9") == (0.9, None)


def test_flag_contradicting_numbers_is_flagged_for_review():
    n = normalize(_doc(lab_results=[{"name": "Glucose", "value": "5,1", "unit": "mmol/L",
                                     "reference_range": "3,9 - 6,4", "flag": "cao"}]), MEMBER, today=date(2026, 11, 17))
    assert any("lại ra N" in w.message for w in n.warnings)


def test_wrong_member_and_future_date_are_blocking():
    other = {"name": "Trần Thị Mai", "birth_date": "1990-01-01", "gender": "female"}
    n = normalize(_doc(document_date="2027-01-01", lab_results=[{"name": "HbA1c", "value": "7", "unit": "%"}]),
                  other, today=date(2026, 11, 17))
    msgs = " ".join(w.message for w in n.blocking)
    assert "KHÁC thành viên" in msgs and "TƯƠNG LAI" in msgs


def test_same_member_name_case_and_accents_do_not_block():
    n = normalize(_doc(lab_results=[{"name": "HbA1c", "value": "7", "unit": "%"}]), MEMBER, today=date(2026, 11, 17))
    assert not n.blocking


def test_bundle_links_everything_to_the_member_and_encounter():
    doc = _doc(diagnoses=[{"name": "Đái tháo đường type 2", "icd10": "e11", "is_chronic": True}],
               lab_results=[{"name": "HbA1c", "value": "7,6", "unit": "%", "reference_range": "4,0 - 6,0", "flag": "cao"},
                            {"name": "Glucose niệu", "value": "Âm tính"}],
               vital_signs=[{"kind": "huyet_ap", "value": "138/86", "unit": "mmHg"}],
               medications=[{"name": "Metformin 850mg", "duration_days": 30}], follow_up_date="2026-12-12")
    norm = normalize(doc, MEMBER, today=date(2026, 11, 17))
    b = build_bundle(doc, norm, MEMBER, today=date(2026, 11, 17))
    by_type = {}
    for e in b["entry"]:
        by_type.setdefault(e["resource"]["resourceType"], []).append(e["resource"])
    pid = member_patient_id(MEMBER)
    assert by_type["Patient"][0]["id"] == pid and by_type["Patient"][0]["name"][0]["text"] == "Nguyễn Văn Bình"
    for t in ("Condition", "Observation", "MedicationRequest", "DiagnosticReport"):
        for r in by_type[t]:
            assert r["subject"]["reference"] == f"urn:uuid:{pid}"
    cond = by_type["Condition"][0]
    assert cond["code"]["coding"][0] == {"system": "http://hl7.org/fhir/sid/icd-10", "code": "E11",
                                         "display": "Đái tháo đường type 2"}
    hba1c = next(o for o in by_type["Observation"] if o["code"]["text"] == "HbA1c")
    assert hba1c["valueQuantity"] == {"value": 7.6, "unit": "%"} and hba1c["interpretation"][0]["coding"][0]["code"] == "H"
    urine = next(o for o in by_type["Observation"] if o["code"]["text"] == "Glucose niệu")
    assert urine["valueString"] == "Âm tính" and "coding" not in urine["code"]
    bp = next(o for o in by_type["Observation"] if o["code"]["text"] == "Huyết áp")
    assert [c["valueQuantity"]["value"] for c in bp["component"]] == [138.0, 86.0]
    assert by_type["MedicationRequest"][0]["status"] == "active"      # 12/11 + 30 ngày > 17/11
    assert by_type["Appointment"][0]["start"].startswith("2026-12-12")
    assert len(by_type["DiagnosticReport"][0]["result"]) == 2


def test_patient_id_stable_across_accent_and_case():
    assert member_patient_id({"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05"}) == \
        member_patient_id({"name": "NGUYEN VAN BINH", "birth_date": "1960-03-05"})
