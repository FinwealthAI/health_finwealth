"""Test các phần mới của giao diện: hiển thị bản ghi, tiền sử theo bệnh, danh bạ bác sĩ, nhắc uống thuốc,
bảng điều khiển, biểu đồ."""
import asyncio
import json
from datetime import date

import pytest

from health_finwealth import ledger
from health_finwealth.web import charts, dashboard, fhir_view, history, practitioners, reminders
from health_finwealth.web.health_view import allergy_list, immunization_list

TODAY = date(2026, 11, 18)


def row(rtype, rid, raw, day=None, sid="s1"):
    return {"source_id": sid, "source_resource_id": rid, "sort_date": day,
            "resource_raw": {"resourceType": rtype, "id": rid, **raw}}


# ------------------------------------------------------------------ hiển thị bản ghi
def test_ref_id_handles_urn_relative_absolute_and_conditional():
    assert fhir_view.ref_id({"reference": "urn:uuid:abc-1"}) == "abc-1"
    assert fhir_view.ref_id({"reference": "Encounter/e9"}) == "e9"
    assert fhir_view.ref_id("https://x/fhir/Encounter/e9/_history/2") == "e9"
    assert fhir_view.ref_id({"reference": "Practitioner?identifier=npi|123"}) is None
    assert fhir_view.ref_type({"reference": "Practitioner/p1"}) == "Practitioner"


def test_attachments_found_on_every_type_that_carries_files():
    att = {"contentType": "image/png", "data": "aGk="}
    assert fhir_view.attachments({"resourceType": "Media", "content": att}) == [att]
    assert fhir_view.attachments({"resourceType": "DiagnosticReport", "presentedForm": [att, att]}) == [att, att]
    assert fhir_view.attachments({"resourceType": "Binary", "contentType": "application/pdf", "data": "x"})[0]["data"] == "x"
    assert fhir_view.attachments({"resourceType": "DocumentReference", "content": [{"attachment": att}]}) == [att]
    assert fhir_view.attachment_source({"url": "Binary/b1"}) == "binary:b1"
    assert fhir_view.attachment_source({"url": "https://ehr.example/doc.pdf"}) == "external"
    assert [fhir_view.view_kind({"contentType": t}) for t in ("image/jpeg", "application/pdf", "text/html", "text/plain", "application/dicom")] \
        == ["image", "pdf", "html", "text", "download"]


def test_describe_observation_quantity_with_ucum_code_keeps_the_number():
    raw = {"resourceType": "Observation", "code": {"text": "HbA1c", "coding": [{"system": "http://loinc.org", "code": "4548-4"}]},
           "valueQuantity": {"value": 7.6, "unit": "%", "system": "http://unitsofmeasure.org", "code": "%"},
           "referenceRange": [{"low": {"value": 4}, "high": {"value": 6}, "text": "4,0 - 6,0"}],
           "interpretation": [{"coding": [{"code": "H"}]}], "encounter": {"reference": "urn:uuid:e1"}}
    rows = {r["label"]: r["parts"] for r in fhir_view.describe(raw, "s1", {"e1": "Lần khám · 12/11/2026"})}
    assert rows["Tên"][0]["text"] == "HbA1c (LOINC 4548-4)"
    assert rows["Kết quả"][0]["text"] == "7,6 %"
    assert rows["Khoảng tham chiếu"][0]["text"] == "4,0 - 6,0"   # chữ trên phiếu giữ nguyên
    assert rows["Đánh giá"][0]["text"] == "Cao"
    assert rows["Lần khám"][0] == {"text": "Lần khám · 12/11/2026", "href": "/ban-ghi/s1/e1"}


def test_describe_condition_status_practitioner_link_and_unknown_type_fallback():
    cond = {"resourceType": "Condition", "code": {"text": "Đái tháo đường type 2"},
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "asserter": {"reference": "Practitioner/p1", "display": "BS. An"}}
    rows = {r["label"]: r["parts"] for r in fhir_view.describe(cond, "s1")}
    assert rows["Tình trạng"][0]["text"] == "Đang có"
    assert rows["Người chẩn đoán"][0]["href"] == "/bac-si/ban-ghi/s1/p1"
    odd = {"resourceType": "NutritionOrder", "status": "active", "dateTime": "2026-11-01T08:30:00+07:00"}
    labels = {r["label"]: r["parts"][0]["text"] for r in fhir_view.describe(odd, "s1")}
    assert labels == {"Trạng thái": "Đang hiệu lực", "Date time": "01/11/2026 08:30"}


def test_claim_total_is_money_but_eob_total_is_a_list_and_odd_shapes_dont_break_the_page():
    claim = {"resourceType": "Claim", "total": {"value": 1250000, "currency": "VND"}, "status": "active"}
    assert {r["label"]: r["parts"][0]["text"] for r in fhir_view.describe(claim, "s1")}["Tổng"] == "1.250.000 đ"
    eob = {"resourceType": "ExplanationOfBenefit", "total": [{"category": {"text": "Đã trả"}, "amount": {"value": 12.5, "currency": "USD"}}]}
    assert fhir_view.describe(eob, "s1")[0]["parts"][0]["text"] == "Đã trả: 12,50 USD"
    weird = {"resourceType": "Encounter", "participant": ["không phải dict"], "period": "2026", "type": {"x": 1},
             "class": ["AMB"], "status": "finished"}
    rows = {r["label"] for r in fhir_view.describe(weird, "s1")}          # không ném lỗi
    assert "Trạng thái" in rows


def test_content_disposition_is_latin1_safe_for_vietnamese_names():
    from health_finwealth.web.app import content_disposition
    h = content_disposition("inline", "01-phiếu khám đường huyết.jpg")
    h.encode("latin-1")  # Starlette mã hoá header bằng latin-1 — không được lỗi
    assert 'filename="01-phieukhamduonghuyet.jpg"' in h and "filename*=UTF-8''01-phi%E1%BA%BFu" in h


def test_allergies_dedupe_latest_and_put_active_high_risk_first():
    def alg(rid, name, day, status="active", crit=None):
        raw = {"code": {"text": name}, "clinicalStatus": {"coding": [{"code": status}]}, "category": ["medication"]}
        if crit:
            raw["criticality"] = crit
        return row("AllergyIntolerance", rid, raw, day)
    items = allergy_list([alg("a3", "Tôm", "2026-05-01", "resolved"), alg("a2", "Penicillin", "2026-01-01", crit="high"),
                          alg("a1", "Penicillin", "2020-01-01", "resolved"), alg("a0", "Phấn hoa", "2019-01-01")])
    assert [(a["name"], a["active"]) for a in items] == [("Penicillin", True), ("Phấn hoa", True), ("Tôm", False)]
    assert items[0]["category_labels"] == ["Thuốc"]


def test_immunizations_grouped_by_vaccine_skip_not_done():
    def imm(rid, name, day, status="completed"):
        return row("Immunization", rid, {"vaccineCode": {"text": name}, "status": status}, day)
    g = immunization_list([imm("i3", "Cúm", "2026-10-01"), imm("i2", "Cúm", "2025-10-01"), imm("i1", "Viêm gan B", "2024-01-01", "not-done")])
    assert [(x["name"], x["count"], x["last"]) for x in g] == [("Cúm", 2, "2026-10-01")]


# ------------------------------------------------------------------ tiền sử theo bệnh
def _hist_rows():
    enc = lambda rid, day, fac, doc=None: row("Encounter", rid, {  # noqa: E731
        "serviceProvider": {"display": fac}, "participant": [{"individual": {"reference": "urn:uuid:p1", "display": doc}}] if doc else []}, day)
    ref = lambda e: {"encounter": {"reference": f"urn:uuid:{e}"}}  # noqa: E731
    return {
        "Encounter": [enc("e2", "2026-11-12", "BV A", "BS. An"), enc("e2b", "2026-11-12", "BV A"),  # hai phiếu, một lần khám
                      enc("e1", "2026-05-02", "BV A", "BS. An"), enc("e0", "2026-01-03", "PK B")],
        "Condition": [row("Condition", "c2", {"code": {"text": "Đái tháo đường type 2"}, "clinicalStatus": {"coding": [{"code": "active"}]}, **ref("e2")}, "2026-11-12"),
                      row("Condition", "c1", {"code": {"text": "ĐÁI THÁO ĐƯỜNG TYPE 2"}, **ref("e1")}, "2026-05-02"),
                      row("Condition", "c0", {"code": {"text": "Viêm họng"}, "clinicalStatus": {"coding": [{"code": "resolved"}]},
                                              "abatementDateTime": "2025-12-20"}, "2025-12-15")],
        "MedicationRequest": [row("MedicationRequest", "m1", {"medicationCodeableConcept": {"text": "Metformin 850mg"},
                                                              "dosageInstruction": [{"text": "Sáng 1, tối 1; 30 ngày"}], **ref("e2b")}, "2026-11-12")],
        "Observation": [row("Observation", "o1", {"code": {"text": "HbA1c"}, "valueQuantity": {"value": 7.6, "unit": "%"},
                                                  "interpretation": [{"coding": [{"code": "H", "display": "Cao"}]}], **ref("e2")}, "2026-11-12")],
        "DocumentReference": [row("DocumentReference", "d1", {"type": {"text": "Phiếu khám"}, "context": {"encounter": [{"reference": "urn:uuid:e2"}]},
                                                             "content": [{"attachment": {"title": "phieu.jpg"}}]}, "2026-11-12")],
    }


def test_history_groups_by_disease_merges_visits_and_attaches_items():
    h = history.build_history(_hist_rows())
    names = [p["name"] for p in h["problems"]]
    assert names == ["Đái tháo đường type 2", "Viêm họng"]          # đang có trước; trùng tên khác hoa → một bệnh
    dm = h["problems"][0]
    assert dm["active"] and dm["first"] == "2026-05-02" and dm["last"] == "2026-11-12"
    assert [v["date"] for v in dm["visits"]] == ["2026-11-12", "2026-05-02"]
    v = dm["visits"][0]
    assert len(v["encounters"]) == 2                                # phiếu khám + phiếu xét nghiệm cùng ngày, cùng nơi
    assert [x["text"] for x in v["meds"]] == ["Metformin 850mg"] and v["doctors"] == ["BS. An"]
    assert v["labs"] == 1 and v["abnormal"][0]["text"] == "HbA1c" and v["documents"][0]["text"] == "Phiếu khám — phieu.jpg"
    assert dm["meds"] == ["Metformin 850mg"]
    sore = h["problems"][1]
    assert not sore["active"] and sore["resolved"] == "2025-12-20" and sore["visits"] == []   # không có lần khám ngày đó
    assert [u["date"] for u in h["unassigned"]] == ["2026-01-03"]


def test_history_date_fallback_only_when_one_visit_that_day():
    rows = {"Encounter": [row("Encounter", "a", {"serviceProvider": {"display": "BV A"}}, "2026-03-01"),
                          row("Encounter", "b", {"serviceProvider": {"display": "BV B"}}, "2026-03-01"),
                          row("Encounter", "c", {"serviceProvider": {"display": "BV C"}}, "2026-04-01")],
            "Condition": [row("Condition", "x", {"code": {"text": "Sốt"}}, "2026-03-01"),
                          row("Condition", "y", {"code": {"text": "Ho"}}, "2026-04-01")]}
    h = history.build_history(rows)
    by = {p["name"]: p for p in h["problems"]}
    assert by["Sốt"]["visits"] == []                                # hai nơi khám cùng ngày → không đoán
    assert [v["facility"] for v in by["Ho"]["visits"]] == ["BV C"]


# ------------------------------------------------------------------ danh bạ bác sĩ
def test_name_key_strips_vietnamese_and_english_titles():
    assert practitioners.name_key("BS.CKII Nguyễn Văn An") == "nguyen van an"
    assert practitioners.name_key("PGS.TS. Trần Bình") == "tran binh"
    assert practitioners.name_key("Dr. Lyndsey652 Kuhn253") == "lyndsey652 kuhn253"
    assert practitioners.name_key("Drake Ramoray") == "drake ramoray"   # 'Dr' giữa chữ không phải học hàm


def test_directory_merges_duplicates_links_visits_and_prefers_my_card(tmp_path):
    prac = [row("Practitioner", "p1", {"name": [{"text": "BS. Nguyễn Văn An"}]}, sid="phieu1"),
            row("Practitioner", "p2", {"name": [{"text": "Nguyễn Văn An"}], "telecom": [{"system": "phone", "value": "0911"}]}, sid="phieu2")]
    bob = {"id": "m1", "name": "Bình"}
    encs = [row("Encounter", "e1", {"serviceProvider": {"display": "BV A"},
                                    "participant": [{"individual": {"reference": "urn:uuid:p1", "display": "BS. Nguyễn Văn An"}}]},
                "2026-11-12", sid="phieu1"),
            row("Encounter", "e2", {"participant": [{"individual": {"display": "BS Lê Thị Hoa"}}]}, "2026-10-01", sid="phieu2")]
    with ledger.connect(tmp_path / "t.db") as conn:
        practitioners.save_card(conn, "nha_a", {"name": "BS. Nguyễn Văn An", "phone": "0909, 0912", "specialty": "Nội tiết"})
        practitioners.set_favorite(conn, "nha_a", "nguyen van an", "BS. Nguyễn Văn An", True)
        practitioners.save_card(conn, "nha_a", {"name": "Bác sĩ Chỉ Có Thẻ", "workplace": "PK X"})
        cards, other = practitioners.load_cards(conn, "nha_a"), practitioners.load_cards(conn, "nha_b")
    assert other == {} and cards["nguyen van an"]["favorite"] == 1       # sổ tách theo tài khoản; lưu thẻ không làm mất sao
    groups = practitioners.build_directory(prac, cards, [(bob, encs)])
    an = next(g for g in groups if g["key"] == "nguyen van an")
    assert len(an["records"]) == 2 and an["card"] and an["favorite"]
    assert an["info"]["phones"] == ["0909", "0912"] and an["info"]["specialty"] == "Nội tiết"   # thẻ của tôi thắng hồ sơ gốc (0911)
    assert an["facility"] == "BV A" and [v["date"] for v in an["visits"]] == ["2026-11-12"] and an["members"] == ["Bình"]
    hoa = next(g for g in groups if g["key"] == "le thi hoa")             # chỉ có tên trên phiếu
    assert hoa["records"] == [] and hoa["card"] is None and len(hoa["visits"]) == 1
    only = next(g for g in groups if g["key"] == "chi co the")            # chỉ có thẻ, chưa khám lần nào
    assert only["visits"] == [] and only["facility"] == "PK X"
    assert groups[0] is an                                                # yêu thích lên đầu


def test_card_rename_moves_card_keeps_favorite_and_delete_leaves_clinical_records(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        practitioners.save_card(conn, "a", {"name": "BS. An", "phone": "1"})
        practitioners.set_favorite(conn, "a", "an", "BS. An", True)
        key = practitioners.save_card(conn, "a", {"name": "BS. Nguyễn Văn An", "phone": "2"}, old_key="an")   # đổi tên
        cards = practitioners.load_cards(conn, "a")
        assert key == "nguyen van an" and list(cards) == ["nguyen van an"] and cards[key]["favorite"] == 1
        practitioners.set_favorite(conn, "a", key, "x", False)
        assert practitioners.load_cards(conn, "a")[key]["favorite"] == 0
        practitioners.delete_card(conn, "a", key)
        assert practitioners.load_cards(conn, "a") == {}
        with pytest.raises(ValueError):
            practitioners.save_card(conn, "a", {"name": "  "})
        with pytest.raises(ValueError):
            practitioners.save_card(conn, "a", {"name": "An", "note": "x" * 500})


# ------------------------------------------------------------------ nhắc uống thuốc
@pytest.mark.parametrize("text,times,days,note,prn", [
    ("Sáng 1 viên, tối 1 viên, uống sau ăn; Số lượng: 60 viên; 30 ngày", ["07:00", "20:00"], 30, "Sau ăn", False),
    ("Ngày 2 lần, mỗi lần 1 viên", ["07:00", "19:00"], None, None, False),
    ("Uống 3 lần/ngày trước ăn", ["07:00", "12:00", "19:00"], None, "Trước ăn", False),
    ("Mỗi 8 giờ 1 gói", ["07:00", "15:00", "23:00"], None, None, False),
    ("Ngày 2 lần; Số lượng: 20 viên", ["07:00", "19:00"], 10, None, False),
    ("Uống khi đau, cách nhau 6 tiếng", ["00:00", "06:00", "12:00", "18:00"], None, None, True),
    ("Tối trước khi ngủ 1 viên", ["20:00"], None, None, False),
])
def test_parse_vietnamese_dosage(text, times, days, note, prn):
    s = reminders.parse_schedule(text)
    assert s["times"] == times and s["days"] == days and s["note"] == note and s["prn"] == prn


def test_parse_structured_fhir_timing_and_supply_and_unknown():
    raw = {"dosageInstruction": [{"timing": {"repeat": {"frequency": 2, "period": 1, "periodUnit": "d"}}}],
           "dispenseRequest": {"expectedSupplyDuration": {"value": 14, "unit": "days"}}}
    s = reminders.parse_schedule(None, raw)
    assert s["times"] == ["07:00", "19:00"] and s["days"] == 14 and not s["unsure"]
    assert reminders.parse_schedule("Theo chỉ dẫn")["unsure"]
    assert reminders.parse_times("7h, 19:30 21h30 xx 25:00") == ["07:00", "19:30", "21:30"]


def test_reminders_store_doses_privacy_and_calendar(tmp_path):
    m = {"id": "m1", "name": "Nguyễn Văn Bình", "birth_date": "1960-03-05"}
    with ledger.connect(tmp_path / "t.db") as conn:
        rid = reminders.create(conn, owner="nha_a", member=m, med_name="Metformin 850mg", times=["07:00", "20:00"],
                               start="2026-11-12", end="2026-12-11", source_ref="s1/m1", conditions="Đái tháo đường type 2")
        reminders.create(conn, owner="nha_a", member=m, med_name="Metformin 850mg", times=["08:00"],  # cùng đơn → cập nhật
                         start="2026-11-12", end="2026-12-11", source_ref="s1/m1")
        assert len(reminders.list_for(conn, "nha_a")) == 1
        reminders.update(conn, rid, "nha_a", times=["07:00", "20:00"])
        d = reminders.doses_for_day(conn, "nha_a", "2026-11-18", now_hhmm="12:00", today="2026-11-18")
        assert d["total"] == 2 and d["late"] == 1 and d["next"]["time"] == "20:00"
        reminders.set_taken(conn, rid, "nha_a", "2026-11-18", "07:00", True)
        d = reminders.doses_for_day(conn, "nha_a", "2026-11-18", now_hhmm="12:00", today="2026-11-18")
        assert (d["taken"], d["late"], d["pct"]) == (1, 0, 50)
        assert reminders.doses_for_day(conn, "nha_b", "2026-11-18")["total"] == 0      # tài khoản khác không thấy
        with pytest.raises(ValueError):
            reminders.set_taken(conn, rid, "nha_b", "2026-11-18", "07:00", True)
        with pytest.raises(ValueError):
            reminders.set_taken(conn, rid, "nha_a", "2026-11-18", "09:00", True)           # giờ không có trong lịch
        assert reminders.covered_refs(conn, "nha_a") == {"s1/m1"}
        cal = reminders.ics(reminders.list_for(conn, "nha_a"), today=TODAY)
    assert "RRULE:FREQ=DAILY;COUNT=24" in cal and "TRIGGER:PT0M" in cal and cal.count("BEGIN:VEVENT") == 2
    assert "DTSTART;TZID=Asia/Ho_Chi_Minh:20261118T070000" in cal
    assert all(len(line.encode()) <= 75 for line in cal.split("\r\n"))


def test_suggestions_need_diagnosis_and_prescription_and_skip_covered():
    h = history.build_history(_hist_rows())
    s = reminders.suggestions(h, set(), today=TODAY)
    assert [(v["date"], [m["text"] for m in v["todo"]]) for v in s] == [("2026-11-12", ["Metformin 850mg"])]
    assert reminders.suggestions(h, {"s1/m1"}, today=TODAY) == []
    rows = reminders.propose(s[0], today=TODAY)
    assert rows[0]["times"] == ["07:00", "20:00"] and rows[0]["end"] == "2026-12-11" and rows[0]["checked"]


# ------------------------------------------------------------------ bảng điều khiển
def test_dashboard_layout_operations():
    lay = dashboard.default_layout()
    assert [w["kind"] for w in lay][:2] == ["actions", "health"]       # Tổng quan mở đầu bằng việc cần làm, sức khoẻ
    assert "members" not in [w["kind"] for w in lay]                   # theo dõi từng người có trang riêng /theo-doi
    assert [w["kind"] for w in dashboard.tracking_layout()] == ["members"]
    assert dashboard.sanitize([{"id": "old", "kind": "members", "w": "full"}]) == []   # bố cục cũ đã lưu: bỏ ô này
    lay = dashboard.apply(lay, "add", {"kind": "chart", "member": "m1"})
    new = lay[-1]["id"]
    assert lay[-1]["w"] == "2"
    lay = dashboard.apply(lay, "up", {"wid": new})
    assert lay[-2]["id"] == new
    lay = dashboard.apply(lay, "resize", {"wid": new})
    assert next(w for w in lay if w["id"] == new)["w"] == "full"
    lay = dashboard.apply(lay, "config", {"wid": new, "member": "m1", "test": "4548-4"})
    assert next(w for w in lay if w["id"] == new)["test"] == "4548-4"
    lay = dashboard.apply(lay, "config", {"wid": new, "member": "m2"})        # đổi người → bỏ xét nghiệm cũ
    assert "test" not in next(w for w in lay if w["id"] == new)
    lay = dashboard.apply(lay, "reorder", {"order": f"{new},d1"})
    assert [w["id"] for w in lay][:2] == [new, "d1"]
    lay = dashboard.apply(lay, "remove", {"wid": new})
    assert new not in [w["id"] for w in lay]
    with pytest.raises(ValueError):
        dashboard.apply(lay, "add", {"kind": "chart"})                         # ô của một người cần chọn người
    assert dashboard.sanitize([{"id": "x", "kind": "hack"}, {"id": "d1", "kind": "actions", "w": "9"}]) == \
        [{"id": "d1", "kind": "actions", "w": "full"}]
    assert not {"stats", "visits_chart", "records"} & set(dashboard.WIDGETS)     # số đếm không giúp làm gì → đã bỏ


def test_saved_layout_with_old_count_widgets_gets_the_new_ones_in_their_place(tmp_path):
    """Bố cục lưu trước khi đổi: "Tổng quan nhanh" → Việc cần làm + Sức khoẻ cả nhà đúng chỗ đó; biểu đồ số lần khám,
    tóm tắt số bản ghi bị bỏ; ô khác giữ nguyên thứ tự."""
    old = [{"id": "d1", "kind": "stats", "w": "full"}, {"id": "d2", "kind": "meds_today", "w": "1"},
           {"id": "d5", "kind": "visits_chart", "w": "2"}, {"id": "z", "kind": "records", "w": "1", "member": "m1"},
           {"id": "d4", "kind": "claims", "w": "1"}]
    with ledger.connect(tmp_path / "t.db") as conn:
        conn.execute("INSERT INTO dashboard VALUES (?,?,?)", ("nha_a", json.dumps(old), "2026-11-01T00:00:00"))
        assert [(w["kind"], w["w"]) for w in dashboard.load(conn, "nha_a")] == [
            ("actions", "full"), ("health", "full"), ("meds_today", "1"), ("claims", "1")]
    keep = [{"id": "a", "kind": "health", "w": "full"}, {"id": "d1", "kind": "stats", "w": "full"}]
    assert [w["kind"] for w in dashboard.migrate(keep)] == ["health", "actions"]   # đã có thì không thêm lần nữa


def test_dashboard_saved_per_account(tmp_path):
    with ledger.connect(tmp_path / "t.db") as conn:
        dashboard.save(conn, "nha_a", [{"id": "z", "kind": "allergies", "w": "1"}])
        assert [w["kind"] for w in dashboard.load(conn, "nha_a")] == ["allergies"]
        assert dashboard.load(conn, "nha_b") == dashboard.default_layout()
        dashboard.reset(conn, "nha_a")
        assert dashboard.load(conn, "nha_a") == dashboard.default_layout()


class FakeRecords:
    def __init__(self, rows):
        self.data = rows

    async def rows(self, m, resource_type, where=None):
        return [r for r in self.data.get(resource_type, []) if r["source_id"] in m["source_ids"]]


def test_dashboard_builds_every_widget_kind(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    rows = _hist_rows()
    rows["Observation"] += [row("Observation", f"g{i}", {"code": {"text": "Glucose", "coding": [{"code": "14749-6"}]},
                                                       "valueQuantity": {"value": v, "unit": "mmol/L"},
                                                       "referenceRange": [{"text": "3,9 - 6,4"}]}, d)
                            for i, (v, d) in enumerate([(7.2, "2026-05-02"), (8.4, "2026-11-12")])]
    members = [{"id": "m1", "name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "source_ids": ["s1"], "age": 66, "gender": "male"}]
    layout = dashboard.default_layout() + dashboard.tracking_layout() + [dashboard.new_widget(k, "m1") for k, w in dashboard.WIDGETS.items() if w.scope == "member"] + \
        [dashboard.new_widget(k) for k in ("allergies", "abnormal", "claims", "recent_visits")] + [dashboard.new_widget("metrics", "gone")]
    items = asyncio.run(dashboard.build(FakeRecords(rows), layout, "nha_a", members, today=TODAY))
    by = {it["kind"]: it for it in items if not it["error"]}
    assert set(by) == set(dashboard.WIDGETS)
    assert items[-1]["error"]                                         # thành viên không còn → báo, không vỡ trang
    assert by["chart"]["data"]["c"] and by["chart"]["title"] == "Glucose máu (đường huyết)"   # tên chỉ số chuẩn
    card = by["health"]["data"][0]
    assert [t["label"] for t in card["watch"]] == ["Đái tháo đường"] and card["danger"] == [] and card["level"] == "critical"
    assert [(t["label"], t["tier"], t["last"]) for t in by["problems"]["data"]] == [("Đái tháo đường", "watch", "2026-11-12")]
    acts = [(a["level"], a["title"]) for a in by["actions"]["data"]["items"]]
    assert acts == [("soon", "Đặt nhắc uống thuốc"),                               # đơn ĐTĐ còn trong đợt, chưa đặt nhắc
                    ("soon", "Ngoài ngưỡng: Đường huyết (2 chỉ số)")]              # glucose + HbA1c cùng nhóm

    # mọi ô phải render được bằng template thật
    from health_finwealth.web.app import templates
    html = templates.get_template("home.html").render(widgets=items, members=members, open_claims=[], drafts=[], edit=True,
                                                      user="nha_a", path="/")
    assert "Biểu đồ xu hướng" not in html or "Glucose" in html
    assert html.count('class="w w-') == len(items) and "Việc cần làm" in html and "Đái tháo đường" in html


# ------------------------------------------------------------------ biểu đồ
def test_nice_ticks():
    assert charts.nice_ticks(0, 7, 4) == [0, 2.5, 5.0, 7.5]


def test_trend_chart_has_hover_columns_and_area():
    pts = [{"date": "2026-01-10", "num": 7.0, "value": "7 %"}, {"date": "2026-03-10", "num": 7.4, "value": "7,4 %"},
           {"date": "2026-06-10", "num": 7.6, "value": "7,6 %", "flag": True}]
    c = charts.trend(pts, 4.0, 6.0)
    assert len(c["hits"]) == 3 and c["hits"][0]["x"] == c["left"]
    assert abs(sum(hh["w"] for hh in c["hits"]) - (c["right"] - c["left"])) < 0.5   # phủ kín chiều ngang
    assert c["area"].startswith("M") and c["end"]["label"] == "7,6 %"
    assert [t["label"] for t in c["yticks"]] == ["2", "4", "6", "8"]   # mốc tròn phủ cả dải tham chiếu


def test_qualitative_results_with_index_are_charted_and_flagged():
    from health_finwealth.web import health_view as hv
    from health_finwealth.labvalues import number
    assert number("POSITIVE (S/CO=7657)") == 7657
    assert number("Pos 8297") == 8297
    assert number("NEG: 0.469") == 0.469
    assert number("0.544 Âm tính") == 0.544
    assert number("5-10") is None and number("2+") is None and number("Positive") is None
    hbsag = {"name": "HBsAg", "value": "Positive 8972", "reference_range": "NEGATIVE: <1.0"}
    assert hv.is_flagged(hbsag)
    assert not hv.is_flagged({"name": "Anti HBs", "value": "Positive", "reference_range": "Negative: <10 mU/mL"})


def test_member_header_basics():
    from health_finwealth.web import health_view as hv
    obs = [  # mới → cũ
        {"name": "Cân nặng", "code": "29463-7", "category": "vital-signs", "value": {"value": 68.0, "unit": "kg"}, "date": "2026-06-30"},
        {"name": "Chiều cao", "code": "8302-2", "category": "vital-signs", "value": {"value": 171.2, "unit": "cm"}, "date": "2026-06-30"},
        {"name": "Nhóm máu RhD (Gelcard)", "value": "Dương tính", "date": "2021-12-31"},
        {"name": "Nhóm máu hệ ABO (Gelcard)", "value": "B", "date": "2021-12-31"},
    ]
    b = {x["label"]: x for x in hv.basics(obs, 34)}
    assert b["Chiều cao"]["value"] == "171,2 cm" and b["Cân nặng"]["value"] == "68 kg"
    assert b["BMI"]["value"] == "23,2" and "note" in b["BMI"]
    assert b["Nhóm máu"]["value"] == "B Rh+"
    assert "BMI" not in {x["label"] for x in hv.basics(obs, 1)}   # trẻ em: không tự tính BMI người lớn


def test_practitioners_grouped_by_hospital():
    from health_finwealth.web import practitioners as P
    assert P.hospital_name("Bệnh viện Hùng Vương (128 Hồng Bàng, P.12, Q.5, TP.HCM)") == "Bệnh viện Hùng Vương"
    assert P.hospital_name("CarePlus Vietnam — Phòng khám Quận 7 (Crescent Plaza)") == "CarePlus Vietnam"
    assert P.hospital_key("BV Hùng Vương") == P.hospital_key("Bệnh viện Hùng Vương (128 Hồng Bàng)")
    assert P.hospital_key("Bệnh viện Đa khoa Phương Nam — Q.7") == P.hospital_key("BV Phương Nam")

    def g(name, fac, last, fav=False):
        return {"name": name, "facility": fac, "last_visit": last, "favorite": fav}
    secs = P.by_hospital([g("A", "Bệnh viện Hùng Vương (128 Hồng Bàng)", "2024-07-12"), g("B", None, "2026-01-01"),
                          g("C", "BV Hùng Vương", "2022-11-26"), g("D", "Bệnh viện Nhi Đồng 1", "2026-11-07")])
    assert [s["name"] for s in secs] == ["Bệnh viện Nhi Đồng 1", "Bệnh viện Hùng Vương", "Chưa rõ nơi làm việc"]
    assert [x["name"] for x in secs[1]["items"]] == ["A", "C"]
    # cùng hệ thống, khác chi nhánh / loại hình → một nhóm
    tam_anh = ["Phòng khám Đa khoa Tâm Anh Quận 7", "Bệnh viện Đa khoa Tâm Anh",
               "Bệnh viện Đa khoa Tâm Anh TP. Hồ Chí Minh — Trung tâm xét nghiệm",
               "Bệnh viện Đa khoa Tâm Anh - Quận 7 (Phòng khám Đa khoa Tâm Anh Quận 7)"]
    assert {P.hospital_key(x) for x in tam_anh} == {"tam anh"}
    assert P.hospital_key("VNVC Đồng Nai") == P.hospital_key("VNVC")
    assert P.hospital_key("Bệnh viện Đa khoa Hồng Hưng") == P.hospital_key("BỆNH VIỆN ĐA KHOA HỒNG HƯNG")
    assert P.hospital_key("Bệnh viện Nhi Đồng 1") == "nhi dong 1"
    assert P.hospital_key("Bệnh viện Hùng Vương") != P.hospital_key("Bệnh viện Nhi Đồng 1")
    secs = P.by_hospital([g("X", tam_anh[0], "2026-11-03"), g("Y", tam_anh[1], "2026-06-30"), g("Z", tam_anh[0], "2026-02-02")])
    assert len(secs) == 1 and secs[0]["name"] == "Bệnh viện Đa khoa Tâm Anh"
    assert secs[0]["branches"] == ["Phòng khám Đa khoa Tâm Anh Quận 7"]


def test_qualitative_series_get_a_timeline_strip():
    from health_finwealth.web import health_view as hv
    pts = [{"date": "2016-12-10", "value": "Negative", "num": None, "flag": False},
           {"date": "2020-07-30", "value": "25 Leu/µl", "num": None, "flag": True},
           {"date": "2023-09-08", "value": "Trace", "num": None, "flag": False},
           {"date": "2026-09-10", "value": "NEGATIVE", "num": None, "flag": False}]
    qs = hv.qual_strip(pts)
    assert [i["level"] for i in qs["items"]] == ["ok", "abn", "trace", "ok"]
    assert qs["n_ok"] == 2 and qs["last_abn"] == "2023-09-08" and not qs["all_ok"]
    assert hv.qual_strip([{"date": "x", "value": "5,1", "num": 5.1, "flag": False}] * 3) is None


def test_related_tests_collapse_into_panels():
    from health_finwealth.web import health_view as hv

    def g(key, name, last_date, flag=False, order=0, note_group=None, vital=False):
        x = {"key": key, "name": name, "vital": vital, "order": order, "report_group": note_group,
             "last": {"date": last_date, "flag": flag, "value": "1"}}
        x["panel"] = hv.panel_of(x)
        return x
    labs = [g("tinh dich do – mat do", "Tinh dịch đồ – Mật độ tinh trùng", "2023-01-16", True, 2),
            g("ldl", "LDL-Cholesterol", "2026-06-13", True), g("hdl", "HDL-Cholesterol", "2026-06-13"),
            g("tinh dich do – the tich", "Tinh dịch đồ – Thể tích", "2023-01-16", False, 1),
            g("pt", "PT", "2026-06-13", note_group="Đông máu", order=5),
            g("crp", "CRP", "2026-03-27"), g("w", "Cân nặng", "2026-06-30", vital=True)]
    secs = hv.lab_sections(labs)
    kinds = [(s["type"], s.get("name") or s["g"]["name"]) for s in secs]
    assert kinds == [("panel", "Tinh dịch đồ"), ("panel", "Mỡ máu"), ("single", "PT"), ("single", "CRP"), ("single", "Cân nặng")]
    semen = secs[0]
    assert [x["panel"]["short"] for x in semen["items"]] == ["Thể tích", "Mật độ tinh trùng"]
    assert [x["key"] for x in semen["flagged"]] == ["tinh dich do – mat do"]
    assert [x["key"] for x in secs[1]["items"]] == ["ldl", "hdl"]
    assert hv.find_panel(labs, "mo-mau")["name"] == "Mỡ máu"


def test_timeline_groups_same_panel_lab_chips():
    from health_finwealth.web.app import templates
    from health_finwealth.web.panels import obs_panel, panel_groups
    obs = [{"name": "Tinh dịch đồ – Mật độ tinh trùng", "value": "11", "flag": True, "sid": "s", "rid": "1"},
           {"name": "Tinh dịch đồ – Tổng số tinh trùng", "value": "33", "flag": True, "sid": "s", "rid": "2"},
           {"name": "CRP", "value": "0,36", "flag": False, "sid": "s", "rid": "3"}]
    for o in obs:
        o["panel"] = obs_panel({"name": o["name"], "category": "laboratory"})
    d = {"date": "2023-01-16", "facilities": [], "groups": [], "labs": obs, "vitals": [], "abnormal": obs[:2],
         "lab_groups": panel_groups(obs), "abnormal_groups": panel_groups(obs[:2])}
    html = templates.get_template("timeline.html").render(m={"id": "m1", "name": "A"}, days=[d], years=[], year=None,
                                                          total=1, user="u", path="/")
    assert html.count("/nhom-xet-nghiem/tinh-dich-do") == 2          # nhóm ngoài ngưỡng + nhóm trong danh sách đầy đủ
    assert "Mật độ tinh trùng: 11" in html and "CRP: 0,36" in html
