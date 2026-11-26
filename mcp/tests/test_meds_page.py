"""Trang Uống thuốc: đơn còn trong đợt (hoặc lịch nhắc đang chạy) lên đầu; mỗi lần khám có đơn là một thẻ gọn — buổi uống
kèm liều đúng như ghi trên đơn, số ngày, còn / hết đợt — thay cho các đoạn chữ dài; đơn đã hết đợt không còn bị nhắc
"chưa có lịch nhắc"."""
import asyncio
import re
from datetime import date, timedelta

import pytest
from starlette.testclient import TestClient

from health_finwealth import ledger
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore
from health_finwealth.web import reminders

from .test_viewer_access import bundle

TODAY = date(2026, 11, 21)


def med(dosage: str) -> dict:
    return {"text": "Thuốc", "sid": "s", "rid": "r", "dosage": dosage}


@pytest.mark.parametrize("dosage, slots", [
    ("Uống: Sáng 1 viên, Chiều 1 viên; Số lượng: 14 viên; 7 ngày", ["Sáng 1 viên", "Chiều 1 viên"]),
    ("Uống, Sáng: 02 viên, Tối: 02 viên, sau ăn; Số lượng: 56 viên", ["Sáng 2 viên", "Tối 2 viên"]),
    ("Ngày uống 2 lần, mỗi lần 1 gói (sáng, chiều); Số lượng: 10 gói", ["Sáng 1 gói", "Chiều 1 gói"]),
    ("Sáng 1 viên, chiều (sau 17h) 1 viên; Số lượng: 30 viên", ["Sáng 1 viên", "Chiều 1 viên"]),
    ("Uống, Sáng: 01 viên nang, sau ăn; 14 ngày", ["Sáng 1 viên nang"]),
    ("Uống 0,5 viên tối trước khi ngủ", ["Tối"]),
    ("Uống 1 viên trước khi ngủ", ["Trước khi ngủ"]),
    ("Uống 1.5 gói khi sốt >= 38.5 độ C, cách 4-6 giờ, tối đa 4 cử", []),         # "tối đa" không phải buổi tối
    ("Dạng hít ngày 2 lần mỗi lần 2 hút", []),                                    # không ghi buổi → không bịa buổi
])
def test_slots_are_read_exactly_as_written_on_the_prescription(dosage, slots):
    assert reminders.slot_doses(dosage) == slots


def test_max_dose_wording_is_not_an_evening_reminder():
    s = reminders.parse_schedule("Uống 1.5 gói khi sốt >= 38.5 độ C, cách 4-6 giờ, tối đa 4 cử")
    assert s["prn"] and "20:00" not in s["times"]


def test_each_medicine_knows_whether_it_is_still_being_taken():
    seven = "Sáng 1 viên, tối 1 viên, sau ăn; 7 ngày"
    d = reminders.describe_med(med(seven), "2026-11-18", TODAY)
    assert (d["status"], d["end"], d["left"], d["note"]) == ("dang", "2026-11-24", 4, "Sau ăn")
    assert reminders.describe_med(med(seven), "2026-11-01", TODAY)["status"] == "het"
    assert reminders.describe_med(med(seven), "2026-11-25", TODAY)["status"] == "sap"
    d = reminders.describe_med(med("Ngày 2 lần mỗi lần 2 hút"), "2026-11-01", TODAY)
    assert (d["status"], d["per_day"], d["slots"]) == ("chua_ro", 2, [])          # không rõ số ngày: không đoán hết hay chưa


def visit_bundle(pid: str, name: str, birth: str, visits: list[tuple]) -> bytes:
    """visits: [(id, ngày, nơi khám, chẩn đoán, [(tên thuốc, liều)])]"""
    ref = {"reference": f"urn:uuid:{pid}"}
    res = [{"resourceType": "Patient", "id": pid, "name": [{"text": name}], "birthDate": birth}]
    for vid, day, place, dx, meds in visits:
        enc = {"reference": f"urn:uuid:{vid}"}
        res.append({"resourceType": "Encounter", "id": vid, "status": "finished", "subject": ref,
                    "period": {"start": day}, "serviceProvider": {"display": place}})
        res.append({"resourceType": "Condition", "id": f"{vid}-c", "subject": ref, "encounter": enc,
                    "code": {"text": dx}, "recordedDate": day})
        for i, (drug, dosage) in enumerate(meds):
            res.append({"resourceType": "MedicationRequest", "id": f"{vid}-m{i}", "status": "active", "intent": "order",
                        "subject": ref, "encounter": enc, "authoredOn": day,
                        "medicationCodeableConcept": {"text": drug}, "dosageInstruction": [{"text": dosage}]})
    return bundle(*res)


@pytest.fixture
def client(tmp_path, monkeypatch):
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    today = date.today()
    day = lambda n: (today - timedelta(days=n)).isoformat()  # noqa: E731
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin")
    store = LocalStore("nha")
    asyncio.run(store.upload_bundle(visit_bundle("bo", "Trần Văn Bố", "1960-01-01", [
        ("v-now", day(3), "BV Hồng Hưng", "Tăng huyết áp vô căn (nguyên phát)",
         [("Amlodipin 5mg", "Uống, Sáng: 01 viên; 28 ngày"), ("Cefdinir 300mg", "Sáng 1 viên, Chiều 1 viên; 2 ngày")]),
        ("v-old", day(40), "PK Tâm Anh", "Bệnh lý tăng huyết áp", [("Nebivolol 2.5mg", "Uống: Sáng 1 viên; 7 ngày")]),
    ])))
    asyncio.run(store.upload_bundle(visit_bundle("me", "Lê Thị Mẹ", "1962-02-02", [
        ("v-me", day(400), "BV Hồng Hưng", "Viêm gan B", [("Tenofovir 25mg", "Uống: Sáng 1 viên; 28 ngày")]),
    ])))
    asgi = appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t", allowed_hosts=["testserver"]))
    c = TestClient(asgi, base_url="http://testserver")
    assert c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1", "remember": "1"},
                  follow_redirects=False).status_code == 303
    return c


def section(page: str, title: str, until: str | None) -> str:
    start = page.index(title)
    return page[start:page.index(until, start)] if until else page[start:]


def test_current_prescription_is_on_top_and_others_are_cards_per_visit(client):
    page = client.get("/nhac-thuoc").text
    assert "chưa có lịch nhắc" not in page                                      # hết các khung chữ vàng
    top = section(page, "Đang uống</h2>", "Đơn thuốc theo lần khám")
    assert "Amlodipin 5mg" in top and "Nebivolol" not in top
    assert re.search(r"Amlodipin 5mg</a>\s*<span class=\"rx-left\">còn 25 ngày", top)
    assert "Cefdinir 300mg" in top and '<li class="st-het">' in top             # cùng đơn, thuốc kháng sinh đã hết
    assert '<span class="slot">Sáng 1 viên</span>' in top and "BV Hồng Hưng" in top
    rest = section(page, "Đơn thuốc theo lần khám", "Báo giờ uống")
    assert "Nebivolol 2.5mg" in rest and "Amlodipin" not in rest                 # không lặp lại đơn đang uống
    assert "Hết " in rest and "Tenofovir" not in rest and "Còn 1 đơn cũ hơn" in rest   # mặc định: 120 ngày gần đây
    me = re.search(r'href="/nhac-thuoc\?nguoi=([0-9a-f]{8})">Mẹ', rest).group(1)
    mine = client.get(f"/nhac-thuoc?nguoi={me}").text                           # lọc một người: mọi đơn của người đó
    assert "Tenofovir 25mg" in section(mine, "Đơn thuốc theo lần khám", "Báo giờ uống")
    assert "Nebivolol" not in section(mine, "Đơn thuốc theo lần khám", "Báo giờ uống")


def test_prescription_with_reminders_moves_to_running_schedules(client):
    from health_finwealth.records import HealthRecords
    top = section(client.get("/nhac-thuoc").text, "Đang uống</h2>", "Đơn thuốc theo lần khám")
    refs = re.findall(r'<a class="rx-name" href="/ban-ghi/([^"]+)">([^<]+)</a>', top)
    assert [n for _, n in refs] == ["Amlodipin 5mg", "Cefdinir 300mg"]
    bo = next(m for m in asyncio.run(HealthRecords(LocalStore("nha")).members()) if m["name"] == "Trần Văn Bố")
    with ledger.connect() as conn:                                              # đặt nhắc cho cả đơn
        for ref, name in refs:
            reminders.create(conn, owner="nha", member=bo, med_name=name, times=["07:00"],
                             start=date.today().isoformat(), end=None, source_ref=ref)
    page = client.get("/nhac-thuoc").text
    top = section(page, "Đang uống</h2>", "Đơn thuốc theo lần khám")
    assert "Lịch nhắc đang chạy (2)" in top and 'class="card rx' not in top     # thẻ đơn nhường chỗ cho lịch nhắc
    assert "Amlodipin 5mg" in section(page, "Đơn thuốc theo lần khám", "Báo giờ uống")   # đơn vẫn xem lại được
    assert "Có lịch nhắc" in section(page, "Đơn thuốc theo lần khám", "Báo giờ uống")


def test_page_without_current_medicines_says_so(client, monkeypatch):
    real = reminders.describe_med
    monkeypatch.setattr(reminders, "describe_med", lambda m, start, today=None: real(m, start, date.today() + timedelta(days=60)))
    page = client.get("/nhac-thuoc").text
    assert "Đang uống</h2>" not in page and "Hiện không ai đang trong đợt thuốc" in page
    assert "Amlodipin 5mg" in section(page, "Đơn thuốc theo lần khám", "Báo giờ uống")


# ------------------------------------------------------------------ thẻ "Theo dõi từng người": chỗ bấm được trông bấm được
def cards_of(page: str) -> dict[str, str]:
    out = {}
    for card in re.findall(r'<article class="card watch.*?</article>', page, re.S):
        out[re.search(r'<b>([^<]+)</b>', card).group(1)] = card
    return out


def test_person_card_shows_where_to_tap_and_previews_last_visit_and_prescription(client):
    cards = cards_of(client.get("/theo-doi").text)
    bo = cards["Trần Văn Bố"]
    mid = re.search(r'<a class="watch-h" href="/thanh-vien/([0-9a-f]{8})">', bo).group(1)   # cả hàng tên là nút
    assert 'class="ic go"' in bo                                                # có mũi tên
    go = re.search(r'<nav class="watch-go".*?</nav>', bo, re.S).group(0)        # 3 nút to thay hàng chữ nhỏ
    assert re.findall(r'href="([^"]+)"', go) == [f"/thanh-vien/{mid}/xet-nghiem", f"/thanh-vien/{mid}/dong-thoi-gian",
                                                f"/thanh-vien/{mid}/tien-su"]
    assert "2 lần" in go
    peek = re.search(r'<ul class="peek">.*?</ul>', bo, re.S).group(0)
    assert "Lần khám gần nhất" in peek and "BV Hồng Hưng" in peek and "Tăng huyết áp vô căn" in peek
    assert "Đơn thuốc gần nhất" in peek and "Amlodipin 5mg, Cefdinir 300mg" in peek
    assert "Đang uống · còn 25 ngày" in peek and f'href="/nhac-thuoc?nguoi={mid}"' in peek
    assert "Đã hết đợt" in cards["Lê Thị Mẹ"]


def test_viewer_cards_never_link_to_admin_pages_and_single_person_goes_straight_in(client):
    from health_finwealth.records import HealthRecords
    ids = {m["name"]: m["id"] for m in asyncio.run(HealthRecords(LocalStore("nha")).members())}
    with ledger.connect() as conn:
        users.create(conn, "ongba", "matkhau-xem1")
        users.set_access(conn, "ongba", "nha", list(ids.values()))
        users.create(conn, "con", "matkhau-xem1")
        users.set_access(conn, "con", "nha", [ids["Lê Thị Mẹ"]])
    asgi = client.app
    viewer = TestClient(asgi, base_url="http://testserver")
    viewer.post("/dang-nhap", data={"username": "ongba", "password": "matkhau-xem1", "remember": "1"})
    bo = cards_of(viewer.get("/theo-doi").text)["Trần Văn Bố"]
    assert "Đơn thuốc gần nhất" in bo and f'href="/nhac-thuoc?nguoi={ids["Trần Văn Bố"]}"' in bo   # tab Uống thuốc (chỉ xem)
    one = TestClient(asgi, base_url="http://testserver")
    one.post("/dang-nhap", data={"username": "con", "password": "matkhau-xem1", "remember": "1"})
    r = one.get("/theo-doi", follow_redirects=False)                            # chỉ một người: bỏ bước danh sách
    assert r.status_code == 303 and r.headers["location"] == f"/thanh-vien/{ids['Lê Thị Mẹ']}"


def test_person_page_header_is_balanced_with_six_equal_buttons(client):
    """Trang một người: không còn dòng "‹ Theo dõi từng người" (đã có nút Quay lại), 6 nút đều nhau thành 2 hàng × 3
    (Tiêm chủng, Dinh dưỡng có trang riêng)."""
    page = client.get("/theo-doi").text
    mid = re.search(r'<a class="watch-h" href="/thanh-vien/([0-9a-f]{8})">', page).group(1)
    html = client.get(f"/thanh-vien/{mid}").text
    assert 'class="crumb"' not in html and 'class="backbtn" href="/theo-doi"' in html
    nav = re.search(r'<nav class="watch-go six".*?</nav>', html, re.S).group(0)
    assert re.findall(r'href="([^"]+)"', nav) == [f"/thanh-vien/{mid}/{p}" for p in
                                                  ("xet-nghiem", "dong-thoi-gian", "tien-su", "tiem-chung", "dinh-duong", "tai-lieu")]
    assert '<div class="mhead">' in html and f'href="/nhap-phieu?member={mid}"' in html     # quản trị: nút nhập phiếu
