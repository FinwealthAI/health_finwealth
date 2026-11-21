"""Hồi quy cho các lỗi tìm thấy khi review: liều thuốc tiếng Việt, ngày sai lọt vào sổ, đổi tên bác sĩ, liều 'trễ'
khi xem ngày khác, id khi cập nhật lịch, và URL file tĩnh có phiên bản."""
import pytest

from health_finwealth import ledger
from health_finwealth.web import practitioners, reminders

M = {"id": "m1", "name": "Nguyễn Văn Bình", "birth_date": "1960-03-05"}


# ------------------------------------------------------------------ đọc liều trên đơn
@pytest.mark.parametrize("text,times,days", [
    ("Uống 2 lần 1 ngày, mỗi lần 1 viên", ["07:00", "19:00"], None),          # "1 ngày" ở đây là "mỗi ngày", không phải số ngày
    ("1 lần 1 ngày x 10 ngày", ["08:00"], 10),
    ("Ngày 2 lần x 7 ngày", ["07:00", "19:00"], 7),
    ("Uống 1 viên/lần, 2 lần/ngày, trong 14 ngày", ["07:00", "19:00"], 14),
])
def test_times_per_day_phrase_is_not_a_duration(text, times, days):
    s = reminders.parse_schedule(text)
    assert (s["times"], s["days"]) == (times, days)


@pytest.mark.parametrize("text,days", [
    ("Ngày 2 lần, mỗi lần 1/2 viên; Số lượng: 10 viên", 10),                   # nửa viên × 2 lần = 1 viên/ngày
    ("Ngày 2 lần, mỗi lần nửa viên; Số lượng: 10 viên", 10),
    ("Ngày 2 lần, mỗi lần 1,5 viên; Số lượng: 30 viên", 10),
    ("Ngày 2 lần, mỗi lần 2 viên; Số lượng: 20 viên", 5),
    ("Ngày 2 lần, mỗi lần 0 viên; Số lượng: 10 viên", 5),                      # liều 0 vô nghĩa → coi như 1 viên, không chia cho 0
    ("Ngày 2 lần, mỗi lần 1/0 viên; Số lượng: 10 viên", 5),
    ("Ngày 2 lần; Số lượng: 0 viên", None),
])
def test_per_dose_fractions_and_zero(text, days):
    assert reminders.parse_schedule(text)["days"] == days


@pytest.mark.parametrize("text,times", [
    ("Ngày uống 1 lần, uống tới khi hết thuốc", ["08:00"]),                    # "tới" không phải "tối"
    ("Sang tuần tái khám, ngày 1 lần", ["08:00"]),                            # câu có dấu → "Sang" là "sang", không phải "sáng"
    ("Sáng 1 viên, tối 1 viên", ["07:00", "20:00"]),
    ("sang 1 vien, toi 1 vien", ["07:00", "20:00"]),                          # gõ không dấu vẫn nhận
    ("SÁNG 1 VIÊN, CHIỀU 1 VIÊN", ["07:00", "17:00"]),
    ("Chiếu đèn, ngày 1 lần", ["08:00"]),                                     # "chiếu" không phải "chiều"
])
def test_slot_words_compare_with_diacritics(text, times):
    assert reminders.parse_schedule(text)["times"] == times


# ------------------------------------------------------------------ ngày sai không được vào sổ
@pytest.mark.parametrize("start,end", [("12/11/2026", None), ("2026-11-12", "11/12/2026"), ("2026-02-30", None),
                                       ("2026-11-12", "2026-11-1")])
def test_create_rejects_bad_dates(tmp_path, start, end):
    with ledger.connect(tmp_path / "t.db") as conn:
        with pytest.raises(ValueError):
            reminders.create(conn, owner="a", member=M, med_name="X", times=["08:00"], start=start, end=end)
        assert reminders.list_for(conn, "a") == []


def test_update_rejects_bad_end_date_and_ics_keeps_working(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        rid = reminders.create(conn, owner="a", member=M, med_name="X", times=["08:00"], start="2026-11-12", end=None)
        with pytest.raises(ValueError):
            reminders.update(conn, rid, "a", end="31/12/2026")
        reminders.update(conn, rid, "a", end="2026-12-31")
        assert reminders.list_for(conn, "a")[0]["end_date"] == "2026-12-31"
        assert "BEGIN:VEVENT" in reminders.ics(reminders.list_for(conn, "a"))
    from health_finwealth.dates import is_day
    assert is_day("2026-11-18") and not is_day("2026-13-01") and not is_day(None) and not is_day("2026-11-18T08:00")


def test_create_returns_id_of_updated_row_on_same_prescription(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        first = reminders.create(conn, owner="a", member=M, med_name="A", times=["08:00"], start="2026-11-12", end=None,
                                 source_ref="s1/m1")
        reminders.create(conn, owner="a", member=M, med_name="B", times=["08:00"], start="2026-11-12", end=None,
                         source_ref="s1/m2")
        again = reminders.create(conn, owner="a", member=M, med_name="A", times=["09:00"], start="2026-11-12", end=None,
                                 source_ref="s1/m1")
        assert again == first and reminders.get(conn, again, "a")["times"] == ["09:00"]


# ------------------------------------------------------------------ liều 'trễ' / 'tiếp theo' khi xem ngày khác
def test_late_and_next_only_relative_to_now_on_today(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        reminders.create(conn, owner="a", member=M, med_name="X", times=["07:00", "20:00"], start="2026-11-01",
                         end="2026-11-30")
        today = reminders.doses_for_day(conn, "a", "2026-11-18", now_hhmm="12:00", today="2026-11-18")
        tomorrow = reminders.doses_for_day(conn, "a", "2026-11-19", now_hhmm="12:00", today="2026-11-18")
        yesterday = reminders.doses_for_day(conn, "a", "2026-11-17", now_hhmm="12:00", today="2026-11-18")
    assert (today["late"], today["next"]["time"]) == (1, "20:00")
    assert (tomorrow["late"], tomorrow["next"]["time"]) == (0, "07:00")     # ngày tới: chưa liều nào trễ
    assert (yesterday["late"], yesterday["next"]) == (2, None)             # ngày đã qua: mọi liều chưa uống đều trễ


# ------------------------------------------------------------------ đổi tên bác sĩ
PRAC = [{"source_id": "s1", "source_resource_id": "p1",
         "resource_raw": {"resourceType": "Practitioner", "name": [{"text": "BS. Nguyen Van Anh"}]}}]
ENC = [({"id": "m1", "name": "Bình"}, [{"source_id": "s1", "source_resource_id": "e1", "sort_date": "2026-11-12",
                                         "resource_raw": {"resourceType": "Encounter", "serviceProvider": {"display": "BV A"},
                                                          "participant": [{"individual": {"reference": "urn:uuid:p1"}}]}}])]


def test_renaming_doctor_with_records_keeps_one_entry(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        g = practitioners.build_directory(PRAC, practitioners.load_cards(conn, "a"), ENC)[0]
        key = practitioners.save_card(conn, "a", {"name": "PGS. Nguyễn Văn Anh Tuấn", "phone": "0901"},
                                      old_key=g["key"], keep_key=bool(g["records"] or g["visits"]))
        groups = practitioners.build_directory(PRAC, practitioners.load_cards(conn, "a"), ENC)
    assert key == g["key"] and len(groups) == 1
    one = groups[0]
    assert one["name"] == "PGS. Nguyễn Văn Anh Tuấn" and one["info"]["phones"] == ["0901"]
    assert len(one["records"]) == 1 and len(one["visits"]) == 1 and one["id"] == g["id"]   # link /bac-si/<id> không đổi


def test_renaming_card_onto_another_card_is_refused(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        practitioners.save_card(conn, "a", {"name": "BS. Lê Hoa", "phone": "1"})
        practitioners.save_card(conn, "a", {"name": "BS. Trần Minh", "phone": "2"})
        with pytest.raises(ValueError):
            practitioners.save_card(conn, "a", {"name": "Lê Hoa"}, old_key="tran minh")
        cards = practitioners.load_cards(conn, "a")
    assert cards["le hoa"]["phone"] == "1" and cards["tran minh"]["phone"] == "2"   # không mất thẻ nào


# ------------------------------------------------------------------ file tĩnh có phiên bản (tránh CSS cũ trong cache)
def test_static_urls_carry_a_version():
    from health_finwealth.web.app import static_url, templates
    assert static_url("app.css").startswith("/static/app.css?v=") and not static_url("app.css").endswith("v=0")
    html = templates.get_template("login.html").render(error=None, next="/", user=None, path="/dang-nhap")
    assert static_url("app.css") in html and static_url("app.js") in html
