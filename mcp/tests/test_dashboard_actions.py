"""Tổng quan hướng hành động: bệnh nguy hiểm cao / cần theo dõi (conditions), tái khám (quá hẹn, sắp tới, nơi khám,
khám lại bệnh gì), tiêm nhắc, đơn thuốc bệnh mạn sắp hết, danh sách việc cần làm và file lịch tái khám."""
import asyncio
from datetime import date, timedelta

import pytest

from health_finwealth import conditions
from health_finwealth.vn_import.schema import ExtractedDocument, Immunization, PatientOnDocument
from health_finwealth.vn_import.tidy import tidy
from health_finwealth.web import actions, reminders, watch
from health_finwealth.web.health_view import followups, member_view, vaccines_due
from tests.test_viewer_access import family  # noqa: F401 — fixture kho cả nhà

TODAY = date(2026, 11, 18)


def row(rtype, rid, raw, day=None, sid="s1"):
    return {"source_id": sid, "source_resource_id": rid, "sort_date": day,
            "resource_raw": {"resourceType": rtype, "id": rid, **raw}}


def enc(rid, day, facility, sid="s1"):
    return row("Encounter", rid, {"serviceProvider": {"display": facility}}, day, sid)


def cond(rid, name, day, sid="s1", icd=None, status=None, resolved=None):
    raw = {"code": {"text": name, "coding": [{"system": "http://hl7.org/fhir/sid/icd-10", "code": icd}] if icd else []}}
    if status:
        raw["clinicalStatus"] = {"coding": [{"code": status}]}
    if resolved:
        raw["abatementDateTime"] = resolved
    return row("Condition", rid, raw, day, sid)


def appt(rid, day, sid="s1", status="booked"):
    return row("Appointment", rid, {"status": status, "description": "Tái khám", "start": f"{day}T08:00:00+07:00"}, day, sid)


def med(rid, name, dosage, day, sid="s1"):
    return row("MedicationRequest", rid, {"status": "active", "medicationCodeableConcept": {"text": name},
                                          "dosageInstruction": [{"text": dosage}]}, day, sid)


def bp(rid, day, s, d, sid="s1"):
    return row("Observation", rid, {"code": {"text": "Huyết áp", "coding": [{"code": "85354-9"}]}, "category": [
        {"coding": [{"code": "vital-signs"}]}], "component": [
        {"code": {"text": "Huyết áp tâm thu"}, "valueQuantity": {"value": s, "unit": "mmHg"}},
        {"code": {"text": "Huyết áp tâm trương"}, "valueQuantity": {"value": d, "unit": "mmHg"}}]}, day, sid)


class FakeRecords:
    def __init__(self, rows):
        self.data = rows

    async def rows(self, m, resource_type, where=None):
        return [r for r in self.data.get(resource_type, []) if r["source_id"] in m["source_ids"]]


# ------------------------------------------------------------------ bệnh nguy hiểm cao / cần theo dõi
def test_classify_by_icd_then_vietnamese_name_and_abbreviations():
    cases = {"Tăng huyết áp vô căn (nguyên phát)": "tha", "THA độ 2": "tha", "ĐTĐ typ 2": "dtd",
             "Tiền đái tháo đường": "tien_dtd", "Viêm gan virus B mạn tính": "viem_gan_b", "Theo dõi K gan": "ung_thu",
             "Thiếu máu cục bộ cơ tim": "mach_vanh", "Nhồi máu não cũ": "dot_quy", "RLLM": "mo_mau",
             "Suy thận mạn giai đoạn 3": "than_man", "Nhân giáp TIRADS 3": "tuyen_giap", "Hypertension": "tha",
             "Malignant neoplasm of breast": "ung_thu"}
    for name, key in cases.items():
        assert conditions.classify(name).key == key, name
    # không phải bệnh: tầm soát, lành tính, khám sức khoẻ, kháng thể; "hẹn" không phải "hen"; "không" không phải "K"
    for name in ("Tầm soát ung thư cổ tử cung", "U lành tính tuyến giáp", "Khám sức khoẻ định kỳ", "Viêm họng cấp",
                 "Chưa có kháng thể viêm gan B", "Hẹn tái khám", "Không ho", "Benign neoplasm"):
        assert conditions.classify(name) is None, name
    assert conditions.classify("Bệnh lạ", ["E11.9"]).key == "dtd" and conditions.classify("x", ["Z12.4"]) is None
    assert conditions.BY_KEY["ung_thu"].tier == "danger" and conditions.BY_KEY["tha"].tier == "watch"


def test_tracked_groups_one_disease_keeps_chronic_and_drops_resolved_or_acute():
    rows = [cond("c1", "Tăng huyết áp", "2026-10-01", icd="I10"), cond("c2", "THA độ 2", "2025-03-01"),
            cond("c3", "Viêm gan virus B mạn tính", "2025-06-01"),
            cond("c4", "Viêm họng", "2026-09-01"),                                       # cấp, không ghi mạn → bỏ
            cond("c5", "Lao phổi", "2019-01-01", status="resolved", resolved="2019-09-01"),   # đã khỏi → bỏ
            cond("c6", "Viêm khớp dạng thấp", "2026-02-01", status="active"),           # ngoài danh mục, ghi mạn → giữ
            cond("c7", "Tầm soát ung thư đại tràng", "2026-02-01")]
    t = conditions.tracked(rows)
    assert [(x["label"], x["tier"], x["first"], x["last"]) for x in t] == [
        ("Viêm gan B", "danger", "2025-06-01", "2025-06-01"),                            # nguy hiểm cao lên đầu
        ("Tăng huyết áp", "watch", "2025-03-01", "2026-10-01"),
        ("Viêm khớp dạng thấp", "watch", "2026-02-01", "2026-02-01")]
    assert t[1]["names"] == ["Tăng huyết áp", "THA độ 2"] and t[1]["recheck"] == 365


# ------------------------------------------------------------------ tái khám, tiêm nhắc
def test_followups_carry_place_and_reason_and_detect_missed_visits():
    appt_rows = [appt("a1", "2026-11-10", "s1"), appt("a2", "2026-11-20", "s2"),
                 appt("a3", "2026-07-01", "s3"),                                          # quá 90 ngày → bỏ
                 appt("a4", "2026-11-30", "s3", status="cancelled")]
    enc_rows = [enc("e2", "2026-11-05", "PK Hoà Hảo", "s2"), enc("e1", "2026-10-01", "BV Bạch Mai", "s1")]
    conds = [{"date": "2026-10-01", "name": "Tăng huyết áp"}, {"date": "2026-11-05", "name": "Viêm dạ dày"}]
    fu = followups(appt_rows, enc_rows, conds, TODAY)
    missed = fu["missed"][0]
    assert (missed["date"], missed["facility"], missed["for"], missed["from"], missed["days"]) == \
        ("2026-11-10", "BV Bạch Mai", ["Tăng huyết áp"], "2026-10-01", -8)
    assert [(a["date"], a["facility"], a["days"]) for a in fu["upcoming"]] == [("2026-11-20", "PK Hoà Hảo", 2)]
    # đã quay lại đúng nơi hẹn → không còn "quá hẹn"
    back = [enc("e3", "2026-11-12", "Bệnh viện Bạch Mai", "s4")]
    assert followups(appt_rows, back + enc_rows, conds, TODAY)["missed"] == []


def test_a_visit_elsewhere_for_something_else_does_not_clear_a_missed_follow_up():
    # mẫu thật 11/2026: hẹn ở Nhi Đồng 1, sau đó chỉ đi tiêm và khám nơi khác → hẹn từng biến mất khỏi "quá hẹn"
    enc_rows = [enc("e5", "2026-11-22", "Hệ thống Y tế Nhi đồng 315", "s5"),
                enc("e4", "2026-11-15", "Tiêm chủng Long Châu (FPT)", "s4"),
                enc("e3", "2026-11-07", "Bệnh viện Nhi Đồng 1", "s3"),
                enc("e2", "2026-11-03", "Phòng khám Đa khoa Tâm Anh Quận 7", "s2"),
                enc("e1", "2026-11-02", "Bệnh viện Nhi Đồng 1", "s1")]
    appt_rows = [appt("a5", "2026-11-23", "s5"), appt("a4", "2026-12-08", "s4"),
                 appt("a3", "2026-11-09", "s3"),        # quay lại Nhi Đồng 1 ngày 07/11 hẹn 09/11 → chưa thấy đi
                 appt("a2", "2026-11-07", "s2"),        # hẹn Tâm Anh 07/11, hôm đó khám ở Nhi Đồng 1 → coi là đã đi
                 appt("a1", "2026-11-11", "s1")]        # hẹn 11/11 từ 02/11, đã quay lại Nhi Đồng 1 sớm (07/11) → hẹn mới thay
    fu = followups(appt_rows, enc_rows, [], date(2026, 11, 23))
    assert [(a["date"], a["facility"], a["from"]) for a in fu["missed"]] == \
        [("2026-11-09", "Bệnh viện Nhi Đồng 1", "2026-11-07")]
    assert [a["date"] for a in fu["upcoming"]] == ["2026-11-23", "2026-12-08"]
    # đi tái khám đúng nơi (ghi tên khác, kèm địa chỉ) sau ngày hẹn → hết "quá hẹn" ở đó; hẹn 23/11 ở nơi khác thì vẫn còn
    back = [enc("e6", "2026-11-24", "BV Nhi Đồng 1 (341 Sư Vạn Hạnh)", "s6")]
    assert [(a["date"], a["facility"]) for a in followups(appt_rows, back + enc_rows, [], date(2026, 11, 25))["missed"]] == \
        [("2026-11-23", "Hệ thống Y tế Nhi đồng 315")]
    # phiếu hẹn không kèm lần khám (không biết nơi hẹn): lần khám nào từ ngày hẹn trở đi cũng tính
    orphan = [appt("a9", "2026-11-10", "s9")]
    assert followups(orphan, enc_rows, [], date(2026, 11, 23))["missed"] == []
    assert followups(orphan, enc_rows[3:], [], date(2026, 11, 23))["missed"][0]["date"] == "2026-11-10"


def test_vaccine_next_dose_from_note_and_done_when_a_newer_dose_exists():
    def imm(rid, name, day, note=None):
        return row("Immunization", rid, {"status": "completed", "vaccineCode": {"text": name},
                                         **({"note": [{"text": note}]} if note else {})}, day)
    rows = [imm("i2", "Cúm", "2025-11-25", "Hẹn mũi kế tiếp: 2026-11-25"),
            imm("i4", "Viêm gan B", "2026-10-01"), imm("i3", "Viêm gan B", "2026-09-01", "Hẹn mũi kế tiếp: 01/10/2026"),
            imm("i5", "Sởi", "2026-06-01", "Hẹn mũi kế tiếp: 15/12/2026")]
    assert [(v["name"], v["date"]) for v in vaccines_due(rows)] == [("Cúm", "2026-11-25"), ("Sởi", "2026-12-15")]
    doc = tidy(ExtractedDocument(document_kind="khac", patient=PatientOnDocument(name="Bé"),
                                 immunizations=[Immunization(vaccine="Cúm", date="25/11/2025", next_due="25/11/2026")]))
    assert (doc.immunizations[0].date, doc.immunizations[0].next_due) == ("2025-11-25", "2026-11-25")


# ------------------------------------------------------------------ việc cần làm
BINH = {"id": "binh", "name": "Nguyễn Văn Bình", "source_ids": ["s1"], "age": 66, "gender": "male"}
LAN = {"id": "lan", "name": "Trần Thị Lan", "source_ids": ["s2"], "age": 60, "gender": "female"}
ROWS = {
    "Encounter": [enc("e1", "2026-10-01", "BV Bạch Mai"), enc("e0", "2025-06-01", "BV Nhiệt đới"),
                  enc("e2", "2026-11-01", "BV Nội tiết", "s2")],
    "Condition": [cond("c1", "Tăng huyết áp", "2026-10-01", icd="I10"),
                  cond("c0", "Viêm gan virus B mạn tính", "2025-06-01"),
                  cond("c2", "Đái tháo đường type 2", "2026-11-01", "s2", icd="E11")],
    "Appointment": [appt("a1", "2026-11-10"), appt("a2", "2026-11-19", "s2")],
    "MedicationRequest": [med("m1", "Amlodipin 5mg", "Sáng 1 viên; 30 ngày", "2026-10-01"),
                          med("m2", "Metformin 500mg", "Sáng 1 viên, tối 1 viên; 20 ngày", "2026-11-01", "s2")],
    "Observation": [bp("o1", "2026-10-01", 152, 96), bp("o2", "2026-11-01", 150, 95, "s2")],
    "Immunization": [row("Immunization", "i1", {"status": "completed", "vaccineCode": {"text": "Cúm"},
                                                "note": [{"text": "Hẹn mũi kế tiếp: 2026-11-25"}]}, "2025-11-25")],
}


def _actions(m, covered=frozenset(), doses=None):
    v = asyncio.run(member_view(FakeRecords(ROWS), m, today_d=TODAY))
    w = watch.member_status(v, doses, TODAY)
    return v, actions.sort(actions.member_actions(v, w, doses, TODAY, "s1", None if covered is None else set(covered)))


def test_actions_for_missed_visit_finished_chronic_meds_overdue_checkup_and_vaccine():
    doses = {"slots": [{"items": [{"member_id": "binh", "late": True, "taken": False, "med_name": "Amlodipin", "slot": "07:00"}]}]}
    v, acts = _actions(BINH, doses=doses)
    assert [(a["level"], a["title"], a["badge"]) for a in acts] == [
        ("urgent", "Thuốc Tăng huyết áp đã hết từ 30/10/2026", "Quá 19 ngày"),   # đơn bệnh mạn hết, chưa có đơn mới
        ("urgent", "Quá hẹn tái khám 10/11/2026", "Quá 8 ngày"),
        ("urgent", "1 liều thuốc đã quá giờ, chưa uống", "Hôm nay"),
        ("soon", "Tiêm Cúm: Thứ Tư 25/11/2026", "Còn 7 ngày"),
        ("soon", "Ngoài ngưỡng: Huyết áp (cao)", None),                          # chưa có lịch tái khám → hỏi bác sĩ
        ("soon", "Khám định kỳ: Viêm gan B", None)]                              # nguy hiểm cao, 17 tháng chưa khám lại
    missed = next(a for a in acts if a["title"].startswith("Quá hẹn"))
    assert "BV Bạch Mai · khám lại: Tăng huyết áp" in missed["detail"] and missed["href"] == "/thanh-vien/binh/dong-thoi-gian"
    assert [t["label"] for t in v["tracked"]] == ["Viêm gan B", "Tăng huyết áp"]


def test_upcoming_visit_absorbs_chronic_meds_ending_and_reminds_to_bring_results():
    _, acts = _actions(LAN)
    assert [(a["level"], a["title"]) for a in acts] == [
        ("urgent", "Tái khám Thứ Năm 19/11/2026"),                                # ngày mai
        ("soon", "Đặt nhắc uống thuốc")]                                          # đơn ĐTĐ còn trong đợt, chưa đặt nhắc
    assert "BV Nội tiết · khám lại: Đái tháo đường type 2 · mang theo kết quả: Huyết áp (cao)" == acts[0]["detail"]
    assert [a["title"] for a in _actions(LAN, covered={"s2/m2"})[1]] == ["Tái khám Thứ Năm 19/11/2026"]
    assert [a["title"] for a in _actions(LAN, covered=None)[1]] == ["Tái khám Thứ Năm 19/11/2026"]   # chỉ xem: không đặt nhắc


def test_chronic_meds_running_out_without_a_booked_visit():
    rows = {**ROWS, "Appointment": []}
    v = asyncio.run(member_view(FakeRecords(rows), LAN, today_d=TODAY))
    acts = actions.member_actions(v, watch.member_status(v, None, TODAY), None, TODAY, "s2", {"s2/m2"})
    assert [(a["level"], a["title"], a["badge"]) for a in acts][:1] == [
        ("soon", "Thuốc Đái tháo đường sắp hết (20/11/2026)", "Còn 2 ngày")]


def test_owner_actions_claim_deadlines_and_drafts():
    claims = [{"status": "chua_nop", "days_left": 2, "insurer": "PTI", "member_name": "Nguyễn Văn Bình",
               "visit_date": "2026-11-12", "amount_claimed": 1250000, "deadline": "2026-11-20"},
              {"status": "chua_nop", "days_left": 25, "insurer": "PTI", "member_name": "Bình", "deadline": "2026-12-13"},
              {"status": "cho_bo_sung", "insurer": "Bảo Việt", "member_name": "Trần Thị Lan", "visit_date": "2026-10-01"},
              {"status": "da_nop", "insurer": "PTI", "member_name": "Lan"}]
    acts = actions.sort(actions.owner_actions(claims, drafts=2))
    assert [(a["level"], a["title"], a["badge"]) for a in acts] == [
        ("urgent", "Nộp hồ sơ bồi thường PTI", "Còn 2 ngày"), ("soon", "Bổ sung giấy tờ bồi thường Bảo Việt", None),
        ("later", "2 phiếu chưa lưu vào hồ sơ", None)]
    assert "Bình · khám 12/11/2026 · 1.250.000 đ" == acts[0]["detail"]


# ------------------------------------------------------------------ file lịch tái khám
def test_followups_calendar_has_place_reason_and_two_alarms():
    cal = reminders.followups_ics([{"member_name": "Nguyễn Văn Bình", "date": "2026-11-26", "time": "08:00",
                                    "facility": "BV Bạch Mai", "for": ["Tăng huyết áp"], "from": "2026-10-01",
                                    "sid": "s1", "rid": "a/1"}])
    assert "DTSTART;TZID=Asia/Ho_Chi_Minh:20261126T080000" in cal and "LOCATION:BV Bạch Mai" in cal
    assert "SUMMARY:Tái khám (Bình): BV Bạch Mai" in cal and "Khám lại: Tăng huyết áp" in cal
    assert cal.count("BEGIN:VALARM") == 2 and "TRIGGER:-P1D" in cal and "UID:hf-taikham-s1-a1@health-finwealth" in cal
    assert all(len(line.encode()) <= 75 for line in cal.split("\r\n"))


def test_viewer_calendar_has_only_granted_people(family):
    from tests.test_viewer_access import FAMILY, app, bundle, login, make_viewer, run
    from health_finwealth.store.local import LocalStore
    day = (date.today() + timedelta(days=10)).isoformat()
    for key, place in (("ong_noi", "BV Nội"), ("ong_ngoai", "BV Ngoại")):
        name, birth = FAMILY[key]
        ref = {"reference": f"urn:uuid:{key}"}
        run(LocalStore("nha").upload_bundle(bundle(
            {"resourceType": "Patient", "id": key, "name": [{"text": name}], "birthDate": birth},
            {"resourceType": "Encounter", "id": f"{key}-e", "subject": ref, "status": "finished",
             "period": {"start": "2026-11-01"}, "serviceProvider": {"display": place}},
            {"resourceType": "Appointment", "id": f"{key}-a", "status": "booked", "description": "Tái khám",
             "start": f"{day}T08:00:00+07:00", "participant": [{"actor": ref, "status": "accepted"}]})))
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_noi", family["ong_noi"], family["ba_noi"])
    noi = login(asgi, "ongba_noi", "matkhau-xem1")
    r = noi.get("/tai-kham.ics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert "BV Nội" in r.text and "BV Ngoại" not in r.text
    home = noi.get("/").text
    assert 'href="/tai-kham.ics"' in home and "BV Ngoại" not in home
    assert "BV Ngoại" in admin.get("/tai-kham.ics").text


# ------------------------------------------------------------------ "Bỏ qua" một việc cần làm
def _skip_view(m, skipped, rows=ROWS):
    v = asyncio.run(member_view(FakeRecords(rows), m, today_d=TODAY, skipped=frozenset(skipped)))
    return v, actions.sort(actions.member_actions(v, watch.member_status(v, None, TODAY), None, TODAY, "s1", set()))


def test_every_reminder_but_late_doses_carries_skip_keys_tied_to_its_data():
    doses = {"slots": [{"items": [{"member_id": "binh", "late": True, "taken": False, "med_name": "Amlodipin", "slot": "07:00"}]}]}
    _, acts = _actions(BINH, doses=doses)
    keys = {a["title"]: a["skip"] for a in acts}
    assert keys == {
        "Thuốc Tăng huyết áp đã hết từ 30/10/2026": ["thuoc:2026-10-01"],
        "Quá hẹn tái khám 10/11/2026": ["hen:2026-11-10:bach mai"],
        "1 liều thuốc đã quá giờ, chưa uống": None,                 # đánh dấu đã uống ở trang Uống thuốc
        "Tiêm Cúm: Thứ Tư 25/11/2026": ["tiem:Cúm:2026-11-25"],
        "Ngoài ngưỡng: Huyết áp (cao)": ["nguong:85354-9:2026-10-01"],
        "Khám định kỳ: Viêm gan B": [next(f"dinh-ky:{t['key']}:2025-06-01" for t in _actions(BINH)[0]["tracked"]
                                          if t["label"] == "Viêm gan B")]}
    assert all(k.startswith(actions.SKIP_PREFIXES) for ks in keys.values() if ks for k in ks)


def test_skipped_visit_is_gone_everywhere_and_others_stay():
    v, acts = _skip_view(BINH, {"hen:2026-11-10:bach mai", "thuoc:2026-10-01"})
    assert v["missed"] == [] and v["appointments"] == []          # Lịch tái khám, thẻ sức khoẻ, file lịch dùng các list này
    assert [a["title"] for a in acts] == ["Tiêm Cúm: Thứ Tư 25/11/2026", "Ngoài ngưỡng: Huyết áp (cao)",
                                          "Khám định kỳ: Viêm gan B"]
    # hẹn MỚI (ngày khác) vẫn nhắc như thường
    rows = {**ROWS, "Appointment": ROWS["Appointment"] + [appt("a3", "2026-11-12")]}
    v, acts = _skip_view(BINH, {"hen:2026-11-10:bach mai"}, rows)
    assert [a["date"] for a in v["missed"]] == ["2026-11-12"]


def test_skipped_measurement_comes_back_with_a_new_out_of_range_reading():
    _, acts = _skip_view(BINH, {"nguong:85354-9:2026-10-01"})
    assert not any(a["title"].startswith("Ngoài ngưỡng") for a in acts)
    rows = {**ROWS, "Observation": [bp("o3", "2026-11-15", 160, 100)] + ROWS["Observation"]}
    _, acts = _skip_view(BINH, {"nguong:85354-9:2026-10-01"}, rows)
    hit = next(a for a in acts if a["title"].startswith("Ngoài ngưỡng"))
    assert hit["skip"] == ["nguong:85354-9:2026-11-15"] and "Đo 15/11/2026" in hit["detail"]


def test_two_slips_of_one_visit_with_the_same_appointment_show_once():
    rows = {**ROWS, "Encounter": ROWS["Encounter"] + [enc("e1b", "2026-10-01", "Bệnh viện Bạch Mai", "s1b")],
            "Appointment": ROWS["Appointment"] + [appt("a1b", "2026-11-10", "s1b")]}
    v = asyncio.run(member_view(FakeRecords(rows), {**BINH, "source_ids": ["s1", "s1b"]}, today_d=TODAY))
    assert [a["date"] for a in v["missed"]] == ["2026-11-10"]


def test_skip_store_groups_one_tap_and_rejects_foreign_keys(family):
    from health_finwealth import ledger
    from health_finwealth.web import actions as acts_mod
    members = [{"id": "binh", "name": "Nguyễn Văn Bình"}, {"id": "lan", "name": "Trần Thị Lan"}]
    with ledger.connect() as conn:
        acts_mod.skip(conn, "nha", "binh", ["dinh-ky:hbv:2025-06-01", "dinh-ky:tha:2026-10-01"], "Khám định kỳ: Viêm gan B, THA")
        acts_mod.skip(conn, "nha", "lan", ["hen:2026-11-19:noi tiet"], "Tái khám 19/11")
        acts_mod.skip(conn, "khac", "binh", ["hen:2026-11-10:bach mai"], "kho khác")
        assert acts_mod.skipped(conn, "nha") == {"binh": {"dinh-ky:hbv:2025-06-01", "dinh-ky:tha:2026-10-01"},
                                                 "lan": {"hen:2026-11-19:noi tiet"}}
        listed = acts_mod.skipped_list(conn, "nha", members)
        assert sorted((g["member"]["id"], len(g["keys"])) for g in listed) == [("binh", 2), ("lan", 1)]
        assert acts_mod.skipped_list(conn, "nha", members[1:])[0]["member"]["id"] == "lan"   # chỉ người được thấy
        acts_mod.unskip(conn, "nha", "binh", ["dinh-ky:hbv:2025-06-01", "dinh-ky:tha:2026-10-01"])
        assert acts_mod.skipped(conn, "nha") == {"lan": {"hen:2026-11-19:noi tiet"}}
        for bad in ([], ["DROP TABLE"], ["hen:" + "x" * 400]):
            with pytest.raises(ValueError):
                acts_mod.skip(conn, "nha", "binh", bad, "x")


def test_skip_button_hides_the_visit_on_web_for_owner_and_viewers_and_undo_brings_it_back(family):
    from tests.test_viewer_access import FAMILY, app, bundle, login, make_viewer, run
    from health_finwealth.store.local import LocalStore
    from health_finwealth.web.health_view import visit_skip_key
    day = (date.today() - timedelta(days=10)).isoformat()
    name, birth = FAMILY["ong_noi"]
    ref = {"reference": "urn:uuid:ong_noi"}
    run(LocalStore("nha").upload_bundle(bundle(
        {"resourceType": "Patient", "id": "ong_noi", "name": [{"text": name}], "birthDate": birth},
        {"resourceType": "Encounter", "id": "on-e", "subject": ref, "status": "finished",
         "period": {"start": (date.today() - timedelta(days=40)).isoformat()}, "serviceProvider": {"display": "BV Nội"}},
        {"resourceType": "Appointment", "id": "on-a", "status": "booked", "description": "Tái khám",
         "start": f"{day}T08:00:00+07:00", "participant": [{"actor": ref, "status": "accepted"}]})))
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_noi", family["ong_noi"])
    noi = login(asgi, "ongba_noi", "matkhau-xem1")
    title = f"Quá hẹn tái khám {date.fromisoformat(day).strftime('%d/%m/%Y')}"
    key = visit_skip_key(day, "BV Nội")
    home = admin.get("/").text
    assert title in home and 'action="/viec-can-lam/bo-qua"' in home and f'value="{key}"' in home
    assert title in noi.get("/").text and "/viec-can-lam/bo-qua" not in noi.get("/").text   # chỉ xem: không có nút
    form = {"member": family["ong_noi"]["id"], "key": key, "title": title, "back": "/?bo-qua=1#w-d1"}
    r = noi.post("/viec-can-lam/bo-qua", data=form, follow_redirects=False)
    assert r.status_code == 403                                                  # tài khoản chỉ xem không bỏ qua được
    r = admin.post("/viec-can-lam/bo-qua", data=form, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?bo-qua=1#w-d1"
    home = admin.get("/?bo-qua=1").text
    assert "Đã bỏ qua <b>" + title in home and "Hoàn tác" in home and "Đã bỏ qua 1 việc" in home
    assert home.count(title) == 2                                                # chỉ còn ở thông báo + danh sách đã bỏ qua
    assert "Quá hẹn" not in noi.get("/").text                                    # người xem cũng không còn bị nhắc
    assert "Quá hẹn" not in admin.get(f"/thanh-vien/{family['ong_noi']['id']}").text
    r = admin.post("/viec-can-lam/bo-qua", data={**form, "action": "restore", "back": "/"}, follow_redirects=False)
    assert r.status_code == 303 and title in admin.get("/").text.split("Đã bỏ qua")[0]
    bad = admin.post("/viec-can-lam/bo-qua", data={**form, "key": "linh-tinh"}, follow_redirects=False)
    assert bad.status_code == 400
