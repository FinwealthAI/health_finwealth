"""Thuốc còn dùng = chưa qua ngày uống cuối của đợt, tính tới HÔM NAY — không tin trạng thái ghi lúc nhập.

Đơn 1 ngày nhập ngay hôm kê từng mang "active" mãi: MCP và trang thành viên báo bé vẫn "đang dùng" thuốc hạ sốt mấy ngày
sau. Dữ liệu ở đây là người GIẢ."""
import asyncio
from datetime import date

from health_finwealth import compact, dosage
from health_finwealth.records import HealthRecords
from health_finwealth.vn_import.fhir import build_bundle
from health_finwealth.vn_import.schema import ExtractedDocument
from health_finwealth.vn_import.validate import normalize
from health_finwealth.web import fhir_view
from health_finwealth.web.health_view import member_view

MEMBER = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}


def mr(status="active", dosage_text=None, **extra):
    raw = {"resourceType": "MedicationRequest", "status": status, "medicationCodeableConcept": {"text": "Thuốc A"}, **extra}
    if dosage_text:
        raw["dosageInstruction"] = [{"text": dosage_text}]
    return raw


def row(raw, day, rid="m1"):
    return {"source_id": "s1", "source_resource_type": "MedicationRequest", "source_resource_id": rid, "sort_date": day,
            "resource_raw": {"id": rid, **raw}}


def test_course_end_counts_the_prescription_day_as_day_one():
    assert dosage.course_end("2026-11-22", 1) == "2026-11-22"
    assert dosage.course_end("2026-11-28T08:00:00+07:00", 5) == "2026-12-02"
    assert dosage.course_end(None, 5) is None and dosage.course_end("2026-11-22", None) is None


def test_status_follows_the_course_not_the_day_it_was_imported():
    one_day = mr(dosage_text="Uống khi sốt; Số lượng: 2 gói; 1 ngày")
    assert compact.medication_status(one_day, "2026-11-22", "2026-11-22") == ("active", "2026-11-22")
    assert compact.medication_status(one_day, "2026-11-22", "2026-11-23") == ("completed", "2026-11-22")
    # "2 lần 1 ngày" là số lần mỗi ngày, không phải đợt 1 ngày
    assert compact.medication_status(mr(dosage_text="Uống 2 lần 1 ngày; 10 ngày"), "2026-11-20", "2026-11-23")[0] == "active"
    # số ngày ghi theo cấu trúc FHIR
    supply = mr(dispenseRequest={"expectedSupplyDuration": {"value": 5, "unit": "d"}})
    assert compact.medication_status(supply, "2026-11-01", "2026-11-06") == ("completed", "2026-11-05")
    # trạng thái đã đóng giữ nguyên
    assert compact.medication_status(mr("stopped"), "2026-11-22", "2026-11-22") == ("stopped", None)


def test_prescription_without_a_length_ends_after_the_longest_outpatient_course():
    unknown = mr("unknown")
    last = dosage.course_end("2026-08-01", dosage.MAX_COURSE_DAYS)
    assert last == "2026-10-29"
    assert compact.medication_status(unknown, "2026-08-01", last) == ("unknown", None)
    assert compact.medication_status(unknown, "2026-08-01", "2026-10-30") == ("completed", None)
    assert compact.medication_status(unknown, None, "2030-01-01") == ("unknown", None)   # không có ngày kê → không đoán


def test_one_day_course_imported_on_the_day_is_not_current_the_next_day():
    doc = ExtractedDocument.model_validate({
        "document_kind": "don_thuoc", "document_date": "2026-11-22", "facility": "PK A", "patient": {"name": MEMBER["name"]},
        "medications": [{"name": "Paracetamol 80mg", "dosage": "Uống khi sốt", "quantity": "2 gói", "duration_days": 1},
                        {"name": "Men vi sinh", "dosage": "Ngày 2 lần", "duration_days": 7}]})
    today = date(2026, 11, 22)
    rows = [{"source_id": "s1", "source_resource_type": "MedicationRequest", "source_resource_id": r["id"],
             "sort_date": "2026-11-22", "resource_raw": r}
            for r in (e["resource"] for e in build_bundle(doc, normalize(doc, MEMBER, today), MEMBER, today=today)["entry"])
            if r["resourceType"] == "MedicationRequest"]
    assert {r["resource_raw"]["status"] for r in rows} == {"active"}                     # ghi lúc nhập: đều đang dùng
    meds = [compact.medication(r, "2026-11-23") for r in rows]
    assert [(m["name"], m["status"], m["course_end"]) for m in meds] == [
        ("Paracetamol 80mg", "completed", "2026-11-22"), ("Men vi sinh", "active", "2026-11-28")]
    assert [m["name"] for m in meds if compact.medication_current(m)] == ["Men vi sinh"]


class _Store:
    owner = "nha"

    def __init__(self, rows):
        self.data = rows

    async def query_all(self, resource_type, where=None, max_rows=2000):
        return self.data.get(resource_type, [])


def test_mcp_overview_and_member_page_agree_on_what_is_still_taken():
    pat = {"source_id": "s1", "source_resource_type": "Patient", "source_resource_id": "p", "sort_date": None,
           "resource_raw": {"resourceType": "Patient", "id": "p", "name": [{"text": "Lê Văn Tư"}], "birthDate": "1970-01-01"}}
    meds = [row(mr(dosage_text="Uống khi sốt; 1 ngày"), "2026-11-17", "m1"),
            row(mr(dosage_text="Sáng 1 viên; 30 ngày"), "2026-11-01", "m2"),
            row(mr("unknown"), "2026-05-01", "m3")]
    today = date(2026, 11, 18)
    o = asyncio.run(HealthRecords(_Store({"Patient": [pat], "MedicationRequest": meds})).overview("tu", today=today))
    assert [(m["status"], m.get("course_end")) for m in o["active_medications"]] == [("active", "2026-11-30")]

    class Records:
        async def rows(self, m, rtype, where=None):
            return meds if rtype == "MedicationRequest" else []

    page = asyncio.run(member_view(Records(), {"name": "X", "source_ids": []}, today_d=today))
    assert [m["date"] for m in page["meds"]] == ["2026-11-01"]


def test_record_page_shows_the_status_as_of_today():
    shown = {r["label"]: r["parts"][0]["text"]
             for r in fhir_view.describe(mr(dosage_text="Uống khi sốt; 1 ngày", authoredOn="2020-01-05"), "s1")}
    assert shown["Trạng thái"] == "Hoàn tất (đợt thuốc đến hết 05/01/2020)"
