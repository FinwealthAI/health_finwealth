"""Theo dõi từng người: đánh giá chỉ số so với ngưỡng (phiếu trước, ngưỡng chung sau), xu hướng tốt/xấu theo
ngưỡng, trạng thái từng người, thứ tự ưu tiên trên trang Tổng quan."""
import asyncio
from datetime import date

import pytest

from health_finwealth import ledger
from health_finwealth.web import dashboard, watch
from health_finwealth.labvalues import number
from health_finwealth.web.health_view import member_view

TODAY = date(2026, 11, 18)


def bp(s, d):
    return [{"name": "Systolic Blood Pressure", "value": {"value": s, "unit": "mm[Hg]"}},
            {"name": "Diastolic Blood Pressure", "value": {"value": d, "unit": "mm[Hg]"}}]


def q(v, unit):
    return {"value": v, "unit": unit}


@pytest.mark.parametrize("label,obs,ref,status,text", [
    ("Huyết áp", {"value": bp(154, 110)}, None, "high", "Cao"),                     # Synthea: không có đánh giá trên phiếu
    ("Huyết áp", {"value": bp(135, 80)}, None, "borderline", "Bình thường cao"),
    ("Huyết áp", {"value": bp(118, 76)}, None, "normal", "Bình thường"),
    ("Huyết áp", {"value": bp(85, 55)}, None, "low", "Thấp"),
    ("BMI", {"value": q(24.0, "kg/m2")}, None, "borderline", "Thừa cân"),            # chuẩn châu Á: 23–24,9
    ("BMI", {"value": q(29.99, "kg/m2")}, None, "high", "Béo phì"),
    ("BMI", {"value": q(17.9, "kg/m2")}, None, "low", "Gầy"),
    ("HbA1c", {"value": q(6.0, "%")}, None, "borderline", "Tiền ĐTĐ"),
    ("HbA1c", {"value": q(7.6, "%")}, None, "high", "Cao"),
    ("LDL-C", {"value": q(135, "mg/dL")}, None, "borderline", "Hơi cao"),
    ("Đường huyết", {"value": q(8.4, "mmol/L")}, "3,9 - 6,4", "high", "Cao"),       # ngưỡng TRÊN PHIẾU thắng ngưỡng chung
    ("Đường huyết", {"value": q(6.6, "mmol/L")}, "3,9 - 6,4", "high", "Cao"),       # chung (7,0) sẽ nói bình thường
    ("Đường huyết", {"value": q(5.0, "mmol/L"), "interpretation": "H"}, None, "high", "Cao"),   # đánh giá trên phiếu
    ("Đường huyết", {"value": q(5.0, "mmol/L"), "interpretation": "Bình thường"}, None, "normal", "Trong ngưỡng"),
    ("Đường huyết", {"value": q(5.0, "g/L")}, None, None, ""),                       # đơn vị lạ → không đoán
    ("Cân nặng", {"value": q(80, "kg")}, None, None, ""),                            # không có ngưỡng chung
])
def test_assess_prefers_document_then_generic_thresholds(label, obs, ref, status, text):
    a = watch.assess(label, obs, number(obs["value"]), ref)
    assert a["status"] == status and watch.label_for(label, a["status"]) == text
    if status:
        assert a["basis_text"]                                                       # luôn nói ngưỡng lấy từ đâu
        assert ("phiếu" in a["basis_text"]) == (ref is not None or "interpretation" in obs)


def test_delta_direction_depends_on_range_not_on_up_or_down():
    assert watch.delta(150, 140, "2025-03-01", 90, 140, "mmHg")["dir"] == "worse"   # đã cao, tăng thêm
    assert watch.delta(130, 150, "2025-03-01", 90, 140, "mmHg")["dir"] == "better"  # về trong ngưỡng
    assert watch.delta(17.5, 17.0, "2025-03-01", 18.5, 23, "kg/m2")["dir"] == "better"   # đang gầy: tăng là TỐT
    assert watch.delta(120, 115, "2025-03-01", 90, 140, "mmHg")["dir"] == "flat"    # trong ngưỡng: không khen chê
    d = watch.delta(154, 142, "2018-03-05", 90, 140, "mmHg")
    assert d["arrow"] == "▲" and d["text"] == "12 mmHg so với 03/2018"
    assert watch.delta(None, 1, None, None, None, "") is None


class FakeRecords:
    def __init__(self, rows):
        self.data = rows

    async def rows(self, m, resource_type, where=None):
        return [r for r in self.data.get(resource_type, []) if r["source_id"] in m["source_ids"]]


def obs_row(sid, rid, day, name, code, value, ref=None):
    raw = {"resourceType": "Observation", "code": {"text": name, "coding": [{"code": code}]}}
    if isinstance(value, list):
        raw["component"] = [{"code": {"text": c["name"]}, "valueQuantity": {"value": c["value"]["value"], "unit": "mm[Hg]"}}
                            for c in value]
    else:
        raw["valueQuantity"] = value
    if ref:
        raw["referenceRange"] = [{"text": ref}]
    return {"source_id": sid, "source_resource_id": rid, "sort_date": day, "resource_raw": raw}


def enc_row(sid, rid, day):
    return {"source_id": sid, "source_resource_id": rid, "sort_date": day,
            "resource_raw": {"resourceType": "Encounter", "serviceProvider": {"display": "BV A"}}}


MEMBERS = [{"id": "binh", "name": "Nguyễn Văn Bình", "source_ids": ["s1"], "age": 66, "gender": "male", "birth_date": "1960-03-05"},
           {"id": "tania", "name": "Tania Harris", "source_ids": ["s2"], "age": 27, "gender": "female", "birth_date": "1999-01-01"},
           {"id": "lan", "name": "Trần Thị Lan", "source_ids": ["s3"], "age": 40, "gender": "female", "birth_date": "1986-01-01"},
           {"id": "an", "name": "Lê An", "source_ids": ["s4"], "age": 30, "gender": "male", "birth_date": "1996-01-01"}]
ROWS = {
    "Observation": [
        # Bình: đường huyết cao TRÊN PHIẾU, mới đo → cần chú ý
        obs_row("s1", "g2", "2026-11-12", "Glucose", "14749-6", q(8.4, "mmol/L"), "3,9 - 6,4"),
        obs_row("s1", "g1", "2026-05-02", "Glucose", "14749-6", q(7.2, "mmol/L"), "3,9 - 6,4"),
        # Tania: huyết áp 154/110 nhưng đo năm 2018 → nên theo dõi (đo lại), không phải "cần chú ý" ngay
        obs_row("s2", "b2", "2018-08-11", "Blood Pressure", "85354-9", bp(154, 110)),
        obs_row("s2", "b1", "2018-03-05", "Blood Pressure", "85354-9", bp(142, 95)),
        # Lan: mọi thứ trong ngưỡng, đo gần đây → ổn định
        obs_row("s3", "l1", "2026-10-01", "Blood Pressure", "85354-9", bp(118, 76)),
        obs_row("s3", "l2", "2026-10-01", "BMI", "39156-5", q(21.0, "kg/m2")),
        # An: chỉ có số liệu từ 2019, trong ngưỡng → thiếu số liệu mới
        obs_row("s4", "a1", "2019-06-03", "BMI", "39156-5", q(22.0, "kg/m2")),
    ],
    "Encounter": [enc_row("s1", "e1", "2026-11-12"), enc_row("s2", "e2", "2018-08-11"), enc_row("s3", "e3", "2026-10-01"),
                  enc_row("s4", "e4", "2019-06-03")],
}


def views():
    rec = FakeRecords(ROWS)
    return {m["id"]: asyncio.run(member_view(rec, m)) for m in MEMBERS}


def test_member_status_levels_and_reasons():
    v = views()
    w = {k: watch.member_status(x, None, TODAY) for k, x in v.items()}
    assert {k: x["level"] for k, x in w.items()} == {"binh": "critical", "tania": "warning", "lan": "good", "an": "stale"}
    assert w["binh"]["reasons"][0]["text"] == "Ngoài ngưỡng: Đường huyết (cao, đang xấu đi)"
    assert w["binh"]["reasons"][0]["href"] == "/thanh-vien/binh/xet-nghiem/glucose"        # một chỉ số → link thẳng (khoá chuẩn)
    assert w["tania"]["reasons"][0]["text"] == "Ngoài ngưỡng ở lần đo cũ: Huyết áp (cao, đang xấu đi) — nên đo lại"
    assert w["lan"]["reasons"][0]["sev"] == "good"
    assert "Số liệu gần nhất từ 03/06/2019" in w["an"]["reasons"][-1]["text"]
    bp_t = next(x for x in v["tania"]["metrics"] if x["label"] == "Huyết áp")
    assert bp_t["flag"] and bp_t["stale"] and bp_t["basis"] == "chung" and bp_t["delta"]["dir"] == "worse"
    assert bp_t["sparkg"]["band"] is not None                      # 2 lần đo → sparkline có dải ngưỡng
    lan_bmi = next(x for x in v["lan"]["metrics"] if x["label"] == "BMI")
    assert lan_bmi["sparkg"] is None and lan_bmi["rangebar"]["band_width"] > 0   # 1 lần đo → thanh vị trí


def test_late_doses_and_appointments_become_reasons():
    v = views()["lan"]
    v["appointments"] = [{"date": "2026-11-25", "what": "Tái khám tim mạch"}, {"date": "2027-03-01", "what": "Xa quá"}]
    doses = {"slots": [{"items": [{"member_id": "lan", "late": True, "taken": False},
                                  {"member_id": "lan", "late": False, "taken": True},
                                  {"member_id": "khac", "late": True, "taken": False}]}]}
    w = watch.member_status(v, doses, TODAY)
    texts = [r["text"] for r in w["reasons"]]
    assert w["level"] == "warning" and "1 liều thuốc hôm nay đã quá giờ chưa uống" in texts
    assert "Lịch hẹn 25/11/2026: Tái khám tim mạch" in texts and not any("Xa quá" in t for t in texts)
    assert (w["doses_today"], w["taken_today"]) == (2, 1)


def test_home_puts_people_needing_attention_first_with_fixed_colors(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    items = asyncio.run(dashboard.build(FakeRecords(ROWS), dashboard.tracking_layout() + dashboard.default_layout(),
                                        "nha_a", MEMBERS, today=TODAY))
    assert items[0]["kind"] == "members"
    cards = items[0]["data"]["cards"]
    assert [c["v"]["member"]["id"] for c in cards] == ["binh", "tania", "an", "lan"]       # cần chú ý → … → ổn định
    assert {c["v"]["member"]["id"]: c["slot"] for c in cards} == {"binh": "s1", "tania": "s2", "lan": "s3", "an": "s4"}
    assert [(c["level"], c["n"]) for c in items[0]["data"]["counts"]] == [("critical", 1), ("warning", 1), ("stale", 1), ("good", 1)]
    health = next(i for i in items if i["kind"] == "health")["data"]            # Tổng quan: cùng thứ tự, cùng màu
    assert [(c["v"]["member"]["id"], c["level"], c["slot"]) for c in health] == \
        [("binh", "critical", "s1"), ("tania", "warning", "s2"), ("an", "stale", "s4"), ("lan", "good", "s3")]
    acts = next(i for i in items if i["kind"] == "actions")["data"]["items"]
    assert [(a["member"]["id"], a["level"], a["title"]) for a in acts] == [
        ("binh", "soon", "Ngoài ngưỡng: Đường huyết (cao, đang xấu đi)"),          # chưa có lịch tái khám → hỏi bác sĩ
        ("tania", "later", "Đo lại: Huyết áp")]                                     # ngoài ngưỡng từ 2018 → đo lại
    from health_finwealth.web.app import templates
    html = templates.get_template("tracking.html").render(widgets=items[:1], members=MEMBERS, user="nha_a", path="/theo-doi")
    home = templates.get_template("home.html").render(widgets=items[1:], members=MEMBERS, open_claims=[], drafts=[],
                                                      edit=False, user="nha_a", path="/")
    assert 'id="thanh-vien"' not in home and 'href="/theo-doi"' in home          # Tổng quan chỉ còn link sang trang riêng
    assert "Việc cần làm" in home and "Sức khoẻ cả nhà" in home and "Lần khám 12 tháng qua" not in home
    assert 'aria-current="page"' in html and html.count('href="/theo-doi"') >= 2  # mục menu "Theo dõi" đang chọn
    assert html.index("Nguyễn Văn Bình") < html.index("Tania Harris") < html.index("Trần Thị Lan")
    assert "Theo dõi từng người" in html and "1 cần chú ý" in html and "nên đo lại" in html
    assert 'class="sparkb"' in html and 'class="rbar"' in html and "Béo phì" not in html


def test_flagged_labs_outside_key_metrics_go_first_and_change_status():
    # Lệ Ảnh 08/08/2026: huyết áp, đường huyết… trong ngưỡng nhưng tiểu cầu thấp, M2BPGi cao trên phiếu
    def lab(rid, name, v, unit, interp, day="2026-08-08"):
        raw = {"resourceType": "Observation", "code": {"text": name}, "valueQuantity": {"value": v, "unit": unit},
               "interpretation": [{"text": interp}], "category": [{"coding": [{"code": "laboratory"}]}]}
        return {"source_id": "s3", "source_resource_id": rid, "sort_date": day, "resource_raw": raw}
    rows = {**ROWS, "Observation": ROWS["Observation"] + [
        lab("p1", "PLT", 103, "10^3/ul", "Thấp"), lab("p2", "M2BPGi (Mac-2 Binding Protein Glycosylation Isomer)", 2.04, "COI", "Cao"),
        lab("p3", "MPV", 12.5, "fl", "Cao"),                                     # chỉ số phụ → không lên thẻ
        lab("p4", "Anti HBs", 1000, "mIU/mL", "Cao")]}                          # kháng thể cao là tốt → bỏ
    lan = next(m for m in MEMBERS if m["id"] == "lan")
    v = asyncio.run(member_view(FakeRecords(rows), lan))
    assert [x["label"] for x in v["notable"]] == ["Tiểu cầu (PLT)", "M2BPGi"]
    w = watch.member_status(v, None, TODAY)
    assert w["level"] == "warning" and [x["label"] for x in w["tiles"][:2]] == ["Tiểu cầu (PLT)", "M2BPGi"]
    assert any(r["text"].startswith("Xét nghiệm ngoài ngưỡng trên phiếu: Tiểu cầu (PLT) (thấp)") for r in w["reasons"])
    assert not any("đều trong ngưỡng" in r["text"] for r in w["reasons"])


def test_same_panel_tests_are_grouped_everywhere_on_member_status():
    from health_finwealth.web import watch
    from health_finwealth.web.app import templates
    from health_finwealth.web.panels import panel_of

    def tile(key, label, level, kind="key", name=None, date="2026-06-13"):
        return {"key": key, "label": label, "level": level, "kind": kind, "value": "1", "date": date, "stale": False,
                "status_label": {"out": "Cao", "ok": "Bình thường"}.get(level, ""), "count": 1, "flag": level == "out",
                "panel": panel_of({"key": key, "name": name or label, "order": 0, "report_group": None})}
    metrics = [tile("ldl", "LDL-C", "out"), tile("chol", "Cholesterol", "out"), tile("tg", "Triglycerid", "ok")]
    notable = [tile("a", "Mật độ", "out", "lab", "Tinh dịch đồ – Mật độ tinh trùng", "2026-01-16"),
               tile("b", "Tổng số", "out", "lab", "Tinh dịch đồ – Tổng số tinh trùng", "2026-01-16"),
               tile("plt", "Tiểu cầu", "out", "lab", "Tiểu cầu (PLT)", "2026-01-16")]
    m = {"id": "m1", "name": "A"}
    w = watch.member_status({"member": m, "metrics": metrics, "notable": notable})
    kinds = [(t.get("kind"), t["label"]) for t in w["tiles"]]
    assert ("panel", "Mỡ máu") in kinds and ("panel", "Tinh dịch đồ") in kinds and ("lab", "Tiểu cầu") in kinds
    assert len(w["tiles"]) == 3
    lipid = next(t for t in w["tiles"] if t["label"] == "Mỡ máu")
    assert lipid["n_out"] == 2 and lipid["level"] == "out" and lipid["status_label"] == "2 ngoài ngưỡng"
    texts = " | ".join(r["text"] for r in w["reasons"])
    assert "Mỡ máu (2 chỉ số)" in texts and "Tinh dịch đồ (2 chỉ số)" in texts and "Tiểu cầu (cao)" in texts
    assert any(r.get("href") == "/thanh-vien/m1/nhom-xet-nghiem/mo-mau" for r in w["reasons"])
    tile_html = str(templates.get_template("_widgets.html").module.metric_tile(lipid, m))
    assert "/nhom-xet-nghiem/mo-mau" in tile_html and "LDL-C" in tile_html and "2 ngoài ngưỡng" in tile_html
