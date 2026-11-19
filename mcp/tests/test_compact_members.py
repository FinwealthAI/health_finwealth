from datetime import date

import pytest

from health_finwealth import compact
from health_finwealth.records import MemberNotFound, build_members, resolve_member


def _patient(source_id, name_text=None, given=None, family=None, birth="1960-03-05", gender="male"):
    name = {"use": "official"}
    if name_text:
        name["text"] = name_text
    if given:
        name["given"] = given
    if family:
        name["family"] = family
    return {"source_id": source_id, "resource_raw": {"resourceType": "Patient", "name": [name],
                                                     "birthDate": birth, "gender": gender}}


def test_fold_strips_vietnamese_diacritics():
    assert compact.fold("  Đường HUYẾT  lúc đói ") == "duong huyet luc doi"


def test_members_merge_sources_of_same_person_across_hospitals():
    rows = [
        _patient("s1", name_text="Nguyễn Văn Bình"),
        _patient("s2", name_text="NGUYEN VAN BINH"),          # bệnh viện khác, viết hoa không dấu
        _patient("s3", name_text="Nguyễn Văn Bình", birth="1990-01-01"),  # trùng tên, khác ngày sinh
    ]
    members = build_members(rows, today=date(2026, 11, 17))
    assert len(members) == 2
    father = next(m for m in members if m["birth_date"] == "1960-03-05")
    assert father["source_ids"] == ["s1", "s2"]
    assert father["age"] == 66


def test_member_name_falls_back_to_given_family():
    [m] = build_members([_patient("s1", given=["Britt177"], family="Blick895")])
    assert m["name"] == "Britt177 Blick895"


def test_resolve_member_by_id_and_accentless_name():
    members = build_members([_patient("s1", name_text="Trần Thị Mai", gender="female"),
                             _patient("s2", name_text="Trần Văn An", birth="2015-02-02")])
    mai = next(m for m in members if "Mai" in m["name"])
    assert resolve_member(members, "mai") is mai
    assert resolve_member(members, mai["id"]) is mai
    with pytest.raises(MemberNotFound, match="nhiều người"):
        resolve_member(members, "tran")
    with pytest.raises(MemberNotFound, match="Không có"):
        resolve_member(members, "hoa")


def test_observation_quantity_range_and_interpretation():
    row = {"sort_date": "2026-05-04T08:00:00+07:00", "resource_raw": {
        "resourceType": "Observation",
        "category": [{"coding": [{"code": "laboratory"}]}],
        "code": {"text": "Glucose máu lúc đói", "coding": [{"system": "http://loinc.org", "code": "1558-6"}]},
        "valueQuantity": {"value": 7.2345678, "unit": "mmol/L"},
        "referenceRange": [{"low": {"value": 3.9, "unit": "mmol/L"}, "high": {"value": 6.4, "unit": "mmol/L"}}],
        "interpretation": [{"coding": [{"code": "H", "display": "High"}]}],
        "identifier": [{"value": "SECRET-123"}],
    }}
    o = compact.observation(row)
    assert o == {
        "date": "2026-05-04", "name": "Glucose máu lúc đói", "code": "1558-6", "category": "laboratory",
        "value": {"value": 7.235, "unit": "mmol/L"}, "reference_range": "3.9–6.4 mmol/L", "interpretation": "High",
    }


def test_observation_components_for_blood_pressure():
    row = {"sort_date": "2026-01-01", "resource_raw": {"code": {"text": "Huyết áp"}, "component": [
        {"code": {"text": "Tâm thu"}, "valueQuantity": {"value": 135, "unit": "mmHg"}},
        {"code": {"text": "Tâm trương"}, "valueQuantity": {"value": 85, "unit": "mmHg"}},
    ]}}
    assert compact.observation(row)["value"] == [
        {"name": "Tâm thu", "value": {"value": 135, "unit": "mmHg"}},
        {"name": "Tâm trương", "value": {"value": 85, "unit": "mmHg"}},
    ]


def test_compact_never_leaks_contact_or_identifiers():
    raw = {"code": {"text": "Viêm họng"}, "identifier": [{"value": "BHYT-DN123"}],
           "subject": {"reference": "Patient/x", "display": "Nguyễn Văn Bình"},
           "recorder": {"display": "BS. A"}, "note": [{"text": "uống nhiều nước"}]}
    row = {"sort_date": "2026-02-02", "resource_raw": raw}
    for _, fn in compact.RECORD_TYPES.values():
        flat = repr(fn(row))
        assert "BHYT" not in flat and "Patient/x" not in flat


def test_keyword_match_is_accent_insensitive_and_nested():
    item = {"name": "Đái tháo đường type 2", "value": [{"name": "HbA1c"}]}
    assert compact.matches_keyword(item, "dai thao duong")
    assert compact.matches_keyword(item, "hba1c")
    assert not compact.matches_keyword(item, "tang huyet ap")
