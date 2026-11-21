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


def test_hyphenated_test_code_is_not_cut_to_its_parent():
    # Yersin 24/12/2021: "AFP-L3" (tỷ lệ %) từng bị cắt ở dấu gạch thành "AFP" và nhận mã AFP 1834-1
    assert loinc_vn.lookup("AFP-L3", "%") is None
    assert loinc_vn.lookup("AFP", "ng/mL")[0] == "1834-1"
    assert loinc_vn.lookup("HbA1c - máu toàn phần", "%")[0] == "4548-4"      # gạch + chú thích thì vẫn cắt
    assert loinc_vn.lookup("Glucose - lúc đói", "mmol/L")[0] == "14749-6"


def test_rdw_sd_and_cv_get_distinct_codes():
    # "RDW - SD" từng bị cắt ở dấu gạch thành "rdw" và nhận nhầm mã 788-0 của RDW-CV
    for name in ("RDW - SD", "RDW-SD", "rdw sd", "- RDW - SD"):
        assert loinc_vn.lookup(name, "fL")[0] == "21000-5", name
    for name in ("RDW - CV", "RDW-CV", "RDW"):
        assert loinc_vn.lookup(name, "%")[0] == "788-0", name
    assert loinc_vn.lookup("HbA1c - máu toàn phần", "%")[0] == "4548-4"


def test_rdw_sd_and_cv_not_reported_as_duplicates():
    doc = _doc(lab_results=[
        {"name": "RDW - SD", "value": "40.2", "unit": "fL", "reference_range": "35. - 45"},
        {"name": "RDW - CV", "value": "13.1", "unit": "%", "reference_range": "11.7 - 14.4"},
    ])
    n = normalize(doc, MEMBER, today=date(2026, 11, 17))
    assert [lab.loinc for lab in n.labs] == ["21000-5", "788-0"]
    assert not any("hai lần" in w.message for w in n.warnings)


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


def _blocking(doc, member):
    return [w.message for w in normalize(doc, member).blocking if "KHÁC thành viên" in w.message]


def test_ai_misread_name_is_tolerated_but_other_person_still_blocks():
    from health_finwealth.vn_import.importer import align_with_member
    existing = {"name": "Phan Tấn Vinh", "birth_date": "1961-07-16", "gender": "male", "existing": True}
    ocr = _doc(patient={"name": "PHAN TN VINH", "birth_date": "1961-07-16", "gender": "male"})   # AI sót dấu «Ấ»
    assert _blocking(ocr, existing) == []
    align_with_member(ocr, existing)
    assert ocr.patient.name == "Phan Tấn Vinh"                      # lấy theo thành viên đã chọn, khỏi sửa tay
    # thành viên mới người dùng gõ cụt, chưa có ngày sinh → tên/ngày sinh/giới tính lấy theo phiếu để soát
    new = {"name": "Phan  Tấn V", "birth_date": None, "gender": None, "existing": False}
    ocr2 = _doc(patient={"name": "PHAN TN VINH", "birth_date": "1961-07-16", "gender": "male"})
    new = align_with_member(ocr2, new)
    assert _blocking(ocr2, new) == [] and new["birth_date"] == "1961-07-16" and new["gender"] == "male"
    # nhầm người: tên khác hẳn → vẫn chặn
    other = _doc(patient={"name": "PHAN THỊ MỸ HUYỀN", "birth_date": "1961-07-16", "gender": "male"})
    assert any("KHÁC thành viên" in m for m in _blocking(other, existing))
    # hai người tên gần giống nhưng khác năm sinh (thành viên có sẵn) → vẫn chặn
    an = {"name": "Nguyễn Văn An", "birth_date": "1980-01-01", "gender": "male", "existing": True}
    anh = _doc(patient={"name": "NGUYỄN VĂN ANH", "birth_date": "1975-05-05", "gender": "male"})
    assert _blocking(anh, an)


def test_guess_member_from_name_on_sheet():
    from health_finwealth.vn_import.importer import guess_member
    fam = [{"id": "a1", "name": "Phan Tấn Vinh", "birth_date": "1961-07-16", "gender": "male"},
           {"id": "b2", "name": "Phan Thị Mỹ Huyền", "birth_date": "1965-02-01", "gender": "female"},
           {"id": "c3", "name": "Nguyễn Văn An", "birth_date": None, "gender": "male"},
           {"id": "d4", "name": "Nguyễn Văn Anh", "birth_date": None, "gender": "male"}]
    pat = lambda name, birth=None: _doc(patient={"name": name, "birth_date": birth})
    m, cands, notes = guess_member(fam, pat("PHAN TN VINH", "1961-07-16"))           # AI sót dấu → vẫn nhận ra
    assert m["member_id"] == "a1" and m["existing"] and m["auto"] and not cands
    assert notes and notes[0][0] == "kiem_tra" and "gần đúng" in notes[0][1]
    m, _, notes = guess_member(fam, pat("PHAN TẤN VINH", "1961"))
    assert m["member_id"] == "a1" and notes == []                                       # khớp hẳn → không cần nhắc
    m, _, _ = guess_member(fam, pat("PHAN TẤN VINH", "1990-01-01"))                    # khác năm sinh → người khác
    assert m["existing"] is False and m["name"] == "Phan Tấn Vinh" and m["birth_date"] == "1990-01-01"
    m, cands, _ = guess_member(fam, pat("NGUYỄN VĂN AN"))                               # «An»/«Anh» → ưu tiên trùng hẳn
    assert m["member_id"] == "c3" and not cands
    m, cands, notes = guess_member(fam, pat("NGUYEN VAN A"))                            # mơ hồ → không tự gộp
    assert m["name"] == "" and {c["id"] for c in cands} == {"c3", "d4"} and notes[0][0] == "nghiem_trong"
    m, _, notes = guess_member(fam, pat(None))
    assert m["name"] == "" and "không đọc được tên" in notes[0][1]


def test_vaccination_book_becomes_one_immunization_per_dose():
    # sổ tiêm chủng: nhiều mũi, mỗi mũi một ngày riêng (khác ngày của phiếu)
    doc = _doc(document_kind="tiem_chung", document_date="2023-07-24", facility="VNVC",
               immunizations=[{"vaccine": "MMR II", "disease": "Sởi – Quai bị – Rubella", "date": "2023-06-24", "dose": "Mũi 1",
                               "dose_ml": "0,5", "lot": "7299 - 11/24", "manufacturer": "Mỹ", "route_site": "TDD"},
                              {"vaccine": "MMR II", "disease": "Sởi – Quai bị – Rubella", "date": "2023-07-24", "dose": "Mũi 2"}])
    norm = normalize(doc, MEMBER, today=date(2026, 11, 21))
    assert not [w for w in norm.warnings if w.level == "nghiem_trong"]
    b = build_bundle(doc, norm, MEMBER, today=date(2026, 11, 21))
    imms = [e["resource"] for e in b["entry"] if e["resource"]["resourceType"] == "Immunization"]
    assert [i["occurrenceDateTime"] for i in imms] == ["2023-06-24", "2023-07-24"]
    assert imms[0]["vaccineCode"]["text"] == "MMR II (Sởi – Quai bị – Rubella)" and imms[0]["lotNumber"] == "7299 - 11/24"
    assert imms[0]["doseQuantity"] == {"unit": "ml", "value": 0.5} and imms[0]["protocolApplied"][0]["doseNumberString"] == "Mũi 1"
    assert all(i["status"] == "completed" and None not in i.values() for i in imms)
    from health_finwealth.web.health_view import immunization_list
    rows = [{"source_id": "s", "source_resource_id": str(k), "sort_date": i["occurrenceDateTime"], "resource_raw": i}
            for k, i in enumerate(reversed(imms))]
    assert [(g["name"], g["count"]) for g in immunization_list(rows)] == [("MMR II (Sởi – Quai bị – Rubella)", 2)]


def test_scientific_notation_viral_load_is_a_number():
    # BV Y Dược Sài Gòn 17/07/2023: "HBV tải lượng real-time PCR 9.2E+5 IU/mL"
    doc = _doc(lab_results=[{"name": "HBV tải lượng real-time PCR", "value": "9.2E+5", "unit": "IU/mL"}])
    norm = normalize(doc, MEMBER, today=date(2026, 11, 21))
    assert norm.labs[0].number == 920000 and not any("không đọc được thành số" in w.text for w in norm.warnings)


def test_vaginal_smear_cells_get_no_blood_loinc():
    from health_finwealth.vn_import import loinc_vn
    assert loinc_vn.lookup("Bạch cầu (soi tươi)", None, "Soi tươi dịch âm đạo") is None
    assert loinc_vn.lookup("Hồng cầu", None, "Sản phụ khoa - Soi tươi") is None
    assert loinc_vn.lookup("WBC", "K/µL", "Huyết học") is not None
