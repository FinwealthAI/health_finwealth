"""Trang tiêm chủng (web/vaccines.py): lộ trình đã tiêm theo tuổi, mũi cần tiêm tiếp theo (hẹn trên phiếu trước, lịch
tham khảo sau), từng bệnh đủ mũi chưa; hồ sơ thiếu mũi thì nói "chưa có trong hồ sơ", không nói "chưa tiêm"; hẹn của
phiếu tiêm chủng không còn hiện thành "Tái khám". Dữ liệu mẫu theo sổ tiêm thật của một bé sinh 08/08/2025."""
import asyncio
from datetime import date

from health_finwealth.records import HealthRecords
from health_finwealth.store.local import LocalStore
from health_finwealth.web import actions, reminders, vaccines, watch
from health_finwealth.web.health_view import followups, member_view
from tests.test_dashboard_actions import FakeRecords, row
from tests.test_viewer_access import app, bundle, family, login, make_viewer  # noqa: F401 — fixture kho cả nhà

TODAY = date(2026, 11, 23)
BIRTH = "2025-08-08"


def imm(rid, name, disease, day, dose, sid="s1", notes=(), place=None):
    raw = {"status": "completed", "vaccineCode": {"text": f"{name} ({disease})"},
           "protocolApplied": [{"doseNumberString": dose, "targetDisease": [{"text": disease}]}]}
    if notes:
        raw["note"] = [{"text": n} for n in notes]
    if place:
        raw["performer"] = [{"actor": {"display": place}}]
    return row("Immunization", rid, raw, day, sid)


def visit(rid, day, sid, kind, facility, reason=None, conclusion=None):
    raw = {"type": [{"text": kind}], "serviceProvider": {"display": facility}}
    if reason:
        raw["reasonCode"] = [{"text": reason}]
    if conclusion:
        raw["extension"] = [{"url": "urn:health-finwealth:encounter:conclusion", "valueString": conclusion}]
    return row("Encounter", rid, raw, day, sid)


def appt(rid, day, sid):
    return row("Appointment", rid, {"status": "booked", "description": "Tái khám", "start": f"{day}T08:00:00+07:00"}, day, sid)


def newest_first(rows):
    return sorted(rows, key=lambda r: r["sort_date"] or "", reverse=True)   # như HealthRecords.rows


IMMS = newest_first([
    imm("i1", "Vắc xin viêm gan B (sơ sinh)", "Viêm gan B", "2025-08-09", "Sơ sinh", place="BV Phương Nam — Q.7"),
    imm("i2", "BCG", "Lao", "2025-08-09", "1", place="BV Phương Nam — Q.7"),
    imm("i3", "Vaxneuvance", "Phế cầu", "2025-10-08", "1"), imm("i4", "Vaxneuvance", "Phế cầu", "2025-11-08", "2"),
    imm("i5", "Vaxneuvance", "Phế cầu", "2025-12-08", "3"),
    imm("i6", "Vaxneuvance", "Phế cầu", "2026-07-11", "4", notes=["Hẹn mũi kế tiếp: 2027-08-11"]),
    imm("i7", "Rotarix", "Rotavirus", "2025-10-08", "1"), imm("i8", "Rotarix", "Rotavirus", "2025-11-08", "2"),
    imm("i9", "Bexsero", "Não mô cầu nhóm B", "2026-01-08", "1"),
    imm("i10", "Bexsero", "Não mô cầu nhóm B", "2026-03-08", "2", notes=["Hẹn mũi kế tiếp: 2026-11-08"]),
    imm("i11", "Bexsero", "Não mô cầu nhóm B", "2026-11-15", "3", sid="s2", place="Tiêm chủng Long Châu (FPT)"),
    imm("i12", "Vaxigrip Tetra", "Cúm mùa", "2026-02-08", "1"),
    imm("i13", "Vaxigrip Tetra", "Cúm mùa", "2026-03-08", "2", notes=["Hẹn mũi kế tiếp: 2027-03-08"]),
    imm("i14", "MenQuadfi", "Não mô cầu ACYW", "2026-04-08", "1"), imm("i15", "MenQuadfi", "Não mô cầu ACYW", "2026-09-09", "2"),
    imm("i16", "Priorix", "Sởi", "2026-05-10", "1"),
    imm("i17", "Priorix", "Sởi – Quai bị – Rubella", "2026-08-09", "1", notes=["Hẹn mũi kế tiếp: 2029-08-09"]),
    imm("i18", "Varilrix", "Thủy đậu", "2026-05-10", "1"), imm("i19", "Varilrix", "Thủy đậu", "2026-08-09", "2"),
    imm("i20", "Imojev", "Viêm não Nhật Bản B", "2026-06-07", "1", notes=["Hẹn mũi kế tiếp: 2027-06-07"]),
    imm("i21", "Avaxim 80U", "Viêm gan A", "2026-09-09", "1", notes=["Hẹn mũi kế tiếp: 2027-05-09"]),
])
# phiếu tiêm 15/11: hẹn 6 trong 1 mũi 4 (chỉ ghi trong lý do / kết luận của phiếu); phiếu khám bệnh viện hẹn tái khám
ENCS = newest_first([
    visit("e2", "2026-11-15", "s2", "Phiếu tiêm chủng", "Tiêm chủng Long Châu (FPT)",
          reason="Tiêm Bexsero mũi 3; hẹn 6 trong 1 mũi 4 ngày 08/12/2026",
          conclusion="Hẹn 6 trong 1 mũi 4: 08/12/2026\nViết tay: Hapacol 150mg uống 2/3 gói, 4-6h"),
    visit("e3", "2026-11-07", "s3", "Phiếu khám bệnh", "Bệnh viện Nhi Đồng 1"),
])
APPTS = newest_first([appt("a2", "2026-12-08", "s2"), appt("a3", "2026-11-25", "s3")])


def test_child_roadmap_next_doses_from_paper_first_then_reference_schedule():
    p = vaccines.plan(IMMS, APPTS, ENCS, BIRTH, TODAY)
    assert p["child"] and p["age_text"] == "15 tháng" and p["count"] == 21
    nxt = [(n["date"], n["kind"], n["what"]) for n in p["next"]]
    assert nxt == [
        ("2026-12-08", "hen", "6 trong 1 mũi 4"),                       # hẹn của phiếu tiêm, không phải "Tái khám"
        ("2027-03-08", "hen", "Vaxigrip Tetra (Cúm mùa) · mũi 3"),
        ("2027-05-09", "hen", "Avaxim 80U (Viêm gan A) · mũi 2"),
        ("2027-06-07", "hen", "Imojev (Viêm não Nhật Bản B) · mũi 2"),
        ("2027-08-08", "ref", "Mũi 1 (thường lúc 2 tuổi)"),              # thương hàn: chưa tới tuổi, lịch tham khảo
        ("2027-08-11", "hen", "Vaxneuvance (Phế cầu) · mũi 5"),
        ("2029-08-09", "hen", "Priorix (Sởi – Quai bị – Rubella) · mũi 2")]
    # hẹn Bexsero mũi 3 (08/11) đã tiêm 15/11 → xong; tái khám bệnh viện 25/11 không phải lịch tiêm
    assert p["next"][0]["labels"] == ["Bạch hầu – Ho gà – Uốn ván – Bại liệt – Hib", "Viêm gan B"]
    assert "phiếu tiêm 15/11/2026" in p["next"][0]["from"] and not p["next"][0]["overdue"]
    # hẹn mũi 4 mà hồ sơ chưa có 3 mũi trước → báo thiếu trong hồ sơ (sổ chưa chụp trang 6 trong 1)
    assert {x["key"]: x["missing_before"] for x in p["missing_before"]} == {"6in1": 3, "vgb": 3}
    by = {x["key"]: x for x in p["series"]}
    assert [d["state"] for d in by["6in1"]["dots"]] == ["missing", "missing", "missing", "next", "todo"]
    assert [d["state"] for d in by["vgb"]["dots"]] == ["done", "missing", "missing", "missing", "next"]
    assert {k: by[k]["status"] for k in ("phe-cau", "rota", "nmc-b", "nmc-acyw", "thuy-dau", "lao")} == dict.fromkeys(
        ("phe-cau", "rota", "nmc-b", "nmc-acyw", "thuy-dau", "lao"), "done")
    assert (by["cum"]["status"], by["soi"]["status_text"], by["thuong-han"]["status"]) == ("repeat", "Đã tiêm 2/3 mũi", "upcoming")
    # ô mũi: nhãn ngắn; sổ ghi trùng "Mũi 1" (sởi 9 tháng, MMR 12 tháng) → mũi sau lấy tên theo lịch
    assert [d["label"] for d in by["soi"]["dots"]] == ["Mũi 1", "Sởi – quai bị – rubella 12 tháng", "Mũi 2"]
    assert [d["label"] for d in by["vga"]["dots"]] == ["Mũi 1", "Mũi 2"] and by["vga"]["dots"][1]["state"] == "next"
    assert p["gaps"] == [] and [x["key"] for x in p["later"]] == ["sxh", "hpv"]
    first = p["by_visit"][0]
    assert (first["date"], first["age"], len(first["items"]), first["places"]) == ("2025-08-09", "sơ sinh", 2, ["BV Phương Nam — Q.7"])
    assert p["by_visit"][1]["age"] == "2 tháng tuổi"


def test_missing_records_overdue_appointment_and_age_limits():
    rows = [imm("a1", "Vaxigrip Tetra", "Cúm mùa", "2026-05-01", "1", notes=["Hẹn mũi kế tiếp: 2026-06-01"])]
    p = vaccines.plan(rows, [], [], "2025-11-01", date(2026, 7, 1))            # 8 tháng tuổi
    assert (p["next"][0]["date"], p["next"][0]["kind"], p["next"][0]["overdue"]) == ("2026-06-01", "hen", True)
    gaps = [x["key"] for x in p["gaps"]]
    assert {"lao", "6in1", "phe-cau"} <= set(gaps) and "soi" not in gaps    # sởi lúc 9 tháng: chưa tới tuổi
    by = {x["key"]: x for x in p["series"]}
    assert by["rota"]["status"] == "none" and by["soi"]["status"] == "upcoming"
    later = vaccines.plan(rows, [], [], "2025-11-01", date(2027, 7, 1))
    assert all(n["kind"] != "hen" for n in later["next"])                   # quá hẹn hơn 1 năm → thôi nhắc hẹn đó
    assert {x["key"]: x for x in later["series"]}["rota"]["status"] == "late"   # rota: quá tuổi uống


def test_adults_get_their_doses_and_yearly_flu_but_no_child_schedule():
    rows = newest_first([imm("b1", "Vaxigrip Tetra", "Cúm mùa", "2025-10-01", "1"),
                         imm("b2", "Gardasil 9", "HPV", "2023-06-24", "1")])
    p = vaccines.plan(rows, [], [], "1996-03-05", TODAY)
    by = {x["key"]: x for x in p["series"]}
    assert not p["child"] and set(by) == {"cum", "hpv"} and p["gaps"] == []
    assert (by["hpv"]["status"], by["hpv"]["status_text"]) == ("adult", "1 mũi · gần nhất 24/06/2023")
    assert [d["state"] for d in by["hpv"]["dots"]] == ["done"]                 # không có ô "mũi 2" theo lịch trẻ em
    assert (p["next"][0]["what"], p["next"][0]["date"], p["next"][0]["kind"]) == ("Nhắc hằng năm", "2026-10-01", "ref")


def test_vaccine_slip_appointment_is_a_vaccination_not_a_follow_up_visit():
    fu = followups(APPTS, ENCS, [], TODAY)
    shot = next(a for a in fu["upcoming"] if a["date"] == "2026-12-08")
    visit_ = next(a for a in fu["upcoming"] if a["date"] == "2026-11-25")
    assert (shot["vaccine"], shot["what"]) == ("6 trong 1 mũi 4", "Tiêm 6 trong 1 mũi 4")
    assert (visit_["vaccine"], visit_["what"]) == (None, "Tái khám")
    ics = reminders.followups_ics([{**shot, "member_name": "Phan Hà Thiện Khôi"}])
    assert "SUMMARY:Tiêm 6 trong 1 mũi 4 (Khôi)" in ics and "Tái khám" not in ics
    # việc cần làm: một mục "Tiêm 6 trong 1 mũi 4" dẫn tới trang tiêm chủng; tái khám bệnh viện vẫn là "Tái khám"
    m = {"id": "khoi", "name": "Phan Hà Thiện Khôi", "source_ids": ["s1", "s2", "s3"], "age": 1, "birth_date": BIRTH}
    v = asyncio.run(member_view(FakeRecords({"Immunization": IMMS, "Encounter": ENCS, "Appointment": APPTS}), m,
                                today_d=TODAY))
    acts = actions.member_actions(v, watch.member_status(v, None, TODAY), None, TODAY, "s1", None)
    titles = [a["title"] for a in acts]
    assert "Tiêm 6 trong 1 mũi 4: Thứ Ba 08/12/2026" in titles
    assert not any("08/12/2026" in t and "Tái khám" in t for t in titles)
    assert next(a for a in acts if a["title"].startswith("Tiêm 6 trong 1"))["href"] == "/thanh-vien/khoi/tiem-chung"
    assert any(t.startswith("Tái khám") and "25/11/2026" in t for t in titles)
    assert v["vaccine_soon"]                                                   # chấm màu trên nút Tiêm chủng


def test_vaccination_tab_page_for_owner_and_view_only_account(family):
    be = family["be"]
    ref = {"reference": "urn:uuid:be"}
    asyncio.run(LocalStore("nha").upload_bundle(bundle(
        {"resourceType": "Patient", "id": "be", "name": [{"text": be["name"]}], "birthDate": "2024-07-06"},
        {"resourceType": "Immunization", "id": "be-i1", "status": "completed", "patient": ref,
         "vaccineCode": {"text": "Imojev (Viêm não Nhật Bản B)"}, "occurrenceDateTime": "2025-04-10",
         "protocolApplied": [{"doseNumberString": "1"}], "note": [{"text": "Hẹn mũi kế tiếp: 2099-04-10"}]})))
    assert any(m["name"] == be["name"] for m in asyncio.run(HealthRecords(LocalStore("nha")).members()))
    admin = login(app(), "nha", "matkhau-nha1")
    page = admin.get(f"/thanh-vien/{be['id']}")
    assert f'href="/thanh-vien/{be["id"]}/tiem-chung"' in page.text and 'id="tiem-chung"' not in page.text
    r = admin.get(f"/thanh-vien/{be['id']}/tiem-chung")
    assert r.status_code == 200
    for text in ("Tiêm chủng", "Mũi kế tiếp", "Imojev (Viêm não Nhật Bản B) · mũi 2", "Lộ trình theo từng bệnh",
                 "Viêm não Nhật Bản", "Chưa có trong hồ sơ", "Lịch tham khảo"):
        assert text in r.text, text
    make_viewer(admin, "ongba", be)
    viewer = login(app(), "ongba", "matkhau-xem1")
    assert viewer.get(f"/thanh-vien/{be['id']}/tiem-chung").status_code == 200
    r = viewer.get(f"/thanh-vien/{family['bo']['id']}/tiem-chung")
    assert r.status_code == 400 and "Bố" not in r.text                     # người không được xem: không lộ tên
