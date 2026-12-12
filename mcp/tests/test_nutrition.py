"""Dinh dưỡng: gia đình khai sữa, bữa ăn, món thường ăn theo từng thời kỳ; đánh giá theo quy tắc chung cùng đường cân
nặng trong hồ sơ; trang web (chủ kho sửa, tài khoản chỉ xem chỉ xem); MCP đọc / ghi."""
import asyncio
import json
from datetime import date

import pytest

from health_finwealth import ledger, nutrition
from tests.test_viewer_access import app, family, login, make_viewer  # noqa: F401 — fixture kho cả nhà

TODAY = date(2026, 11, 26)
BE = {"id": "khang", "name": "Phan Bé", "birth_date": "2025-08-08"}           # 15 tháng


def w(day, value, unit="kg"):
    return {"date": day, "name": "Cân nặng", "code": "29463-7", "category": "vital-signs",
            "value": {"value": value, "unit": unit}}


OBS = [w("2025-08-08", 2800, "g"), w("2026-08-09", 8.3), w("2026-09-09", 8.8), w("2026-11-03", 8.5),
       w("2026-11-22", 8.5),
       {"date": "2026-11-07", "name": "Chiều cao theo tuổi (CC/T, z-score)", "value": {"value": -1.63, "unit": "SD"},
        "note": "Phiếu đánh giá: nguy cơ suy dinh dưỡng thấp còi; Nhóm: Đánh giá dinh dưỡng"}]
FORM = {"since": "2026-11-26",
        "milk_name_0": "HiPP số 3", "milk_kind_0": "cong_thuc", "milk_ml_0": "150", "milk_times_0": "2",
        "milk_name_1": "a2 Full Cream", "milk_kind_1": "sua_tuoi", "milk_ml_1": "150", "milk_times_1": "1",
        "main_meals": "3", "snacks": "0", "food_tinh_bot": "bánh mì, bắp", "food_gia_cam": "gà", "food_ca": "cá",
        "food_hai_san": "tôm, cua, ghẹ", "food_trai_cay": "chuối, đu đủ", "dislikes": "thịt heo, thịt bò",
        "note": "Bé không thích thì cho ăn món bé thích"}


def test_assessment_of_a_toddler_whose_weight_stalled():
    since, data = nutrition.from_form(FORM)
    a = nutrition.assess(data, BE, OBS, TODAY)
    assert since == "2026-11-26" and a["age_m"] == 15 and a["milk_ml"] == 450
    assert a["need"] == round(89 * 8.5 - 100 + 20) and 40 <= a["share"] <= 50      # IOM, sữa ~ 45% nhu cầu
    titles = [n["title"] for n in a["notes"]]
    levels = {n["title"]: n["level"] for n in a["notes"]}
    stalled = next(n for n in a["notes"] if n["title"].startswith("Cân nặng tăng rất chậm"))
    assert stalled["level"] == "warn" and "8,8 kg ngày 09/09/2026" in stalled["detail"]
    assert levels["Lượng sữa hợp lý: 450 ml / ngày"] == "ok"
    assert levels["0 bữa phụ / ngày"] == "warn"                                    # chậm tăng cân → ưu tiên bữa phụ
    assert levels["Chưa thêm dầu / mỡ / bơ vào món"] == "warn"
    iron = next(n for n in a["notes"] if n["title"].startswith("Sắt chủ yếu từ hải sản"))
    assert "(bé không thích thịt đỏ)" in iron["title"] and "sữa công thức có bổ sung sắt" in iron["detail"]
    assert a["who_score"] == 4 and levels["Đa dạng thực phẩm: 4/8 nhóm"] == "warn"  # thiếu trứng, rau, đậu
    assert any(t.startswith("Chiều cao theo tuổi") for t in titles)
    assert [n["level"] for n in a["notes"]] == sorted((n["level"] for n in a["notes"]),
                                                      key=["warn", "info", "ok"].index)


def test_rules_for_sweet_low_fat_too_much_milk_and_red_meat():
    form = {**FORM, "milk_kind_1": "sua_tuoi_it_beo", "milk_sweet_1": "1", "milk_ml_0": "250", "milk_times_0": "3",
            "food_thit_do": "bò", "added_fat": "co", "snacks": "2", "food_trung": "trứng", "food_rau_cu": "bí đỏ"}
    a = nutrition.assess(nutrition.from_form(form)[1], BE, [w("2026-08-01", 8.0), w("2026-11-20", 9.0)], TODAY)
    titles = [n["title"] for n in a["notes"]]
    assert "Uống nhiều sữa: 900 ml / ngày" in titles and "a2 Full Cream: sữa có đường" in titles
    assert "a2 Full Cream: sữa ít béo dưới 2 tuổi" in titles and "Có nguồn sắt tốt (thịt đỏ / gan)" in titles
    assert not any(t.startswith("Cân nặng tăng rất chậm") or "dầu" in t or "bữa phụ" in t for t in titles)
    adult = nutrition.assess(nutrition.from_form(FORM)[1], {"birth_date": "1960-01-01"}, [], TODAY)
    assert [n["title"] for n in adult["notes"]] == ["Đánh giá tự động áp dụng cho trẻ 6–59 tháng"]


def test_bơ_is_not_beef_and_weights_in_grams():
    assert not nutrition._has_phrase("bơ, sữa chua", nutrition.RED_MEAT_WORDS)
    assert nutrition._has_phrase("Thịt bò, heo", nutrition.RED_MEAT_WORDS)
    assert nutrition._has_word("nghêu, sò", nutrition.SHELLFISH) and not nutrition._has_word("sốt bơ", nutrition.SHELLFISH)
    assert nutrition.weights(OBS)[0] == ("2025-08-08", 2.8)


def test_form_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    for bad, msg in [({"milk_name_0": "HiPP", "milk_ml_0": "150", "milk_times_0": "2"}, "chọn loại sữa"),
                     ({"milk_kind_0": "cong_thuc", "milk_name_0": "HiPP", "milk_ml_0": "nhiều"}, "phải là số"),
                     ({"milk_kind_0": "cong_thuc", "milk_name_0": "HiPP", "milk_ml_0": "150"}, "số cữ"),
                     ({"main_meals": "9"}, "0–6"), ({}, "Chưa có gì"), ({**FORM, "since": "26/11/2026"}, "không hợp lệ")]:
        with pytest.raises(ValueError, match=msg):
            day, data = nutrition.from_form(bad)
            with ledger.connect() as conn:                                        # ngày sai chặn ở lúc lưu
                nutrition.save(conn, "x", "y", day, data)
    _, breast = nutrition.from_form({"milk_kind_0": "sua_me"})                     # sữa mẹ không cần ml
    assert breast["milks"][0]["name"] == "Sữa mẹ"


def test_web_owner_saves_periods_viewer_only_reads(family):
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    mid = family["be"]["id"]
    url = f"/thanh-vien/{mid}/dinh-duong"
    assert f'href="{url}"' in admin.get(f"/thanh-vien/{mid}").text
    page = admin.get(url).text
    assert "Khai thực đơn" in page and 'name="milk_kind_0"' in page
    r = admin.post(url, data={**FORM, "since": "2026-10-01"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == url + "#danh-gia"
    page = admin.get(url).text
    assert "Thực đơn từ 01/10/2026" in page and "450 ml" in page and "Đa dạng thực phẩm" in page
    assert 'value="HiPP số 3"' in page                                            # form điền sẵn bản gần nhất
    admin.post(url, data={**FORM, "since": "2026-11-26", "snacks": "2"})
    page = admin.get(url).text
    assert "Thực đơn từ 26/11/2026" in page and "Các thời kỳ trước" in page and "Từ 01/10/2026" in page
    err = admin.post(url, data={**FORM, "milk_ml_0": "nhiều"})
    assert err.status_code == 400 and "phải là số" in err.text and 'value="nhiều"' in err.text   # giữ chữ đã gõ

    make_viewer(admin, "ongba", family["be"])
    viewer = login(asgi, "ongba", "matkhau-xem1")
    seen = viewer.get(url)
    assert seen.status_code == 200 and "Thực đơn từ 26/11/2026" in seen.text
    assert 'name="milk_kind_0"' not in seen.text and 'name="plan_id"' not in seen.text      # chỉ xem, không sửa / xoá
    assert viewer.post(url, data=FORM).status_code == 403

    with ledger.connect() as conn:
        old = nutrition.history(conn, "nha", mid)[-1]
    admin.post(url, data={"action": "delete", "plan_id": str(old["id"])})
    assert "Các thời kỳ trước" not in admin.get(url).text


def test_mcp_reads_and_writes_nutrition(family):
    from health_finwealth.config import Settings
    from health_finwealth.server import build_server
    mcp = build_server(Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha"))

    def call(name, **kw):
        res = asyncio.run(mcp.call_tool(name, kw))
        return json.loads(res.content[0].text)

    assert call("get_nutrition", member="bé con")["current"] is None
    saved = call("set_nutrition", member="bé con", since="2026-11-26",
                 milks=[{"name": "HiPP số 3", "kind": "cong_thuc", "ml_per_feed": 150, "feeds_per_day": 2},
                        {"name": "a2 Full Cream", "kind": "sua_tuoi", "ml_per_feed": 150, "feeds_per_day": 1}],
                 main_meals=3, snacks=0, foods={"hai_san": "tôm, cua, ghẹ", "tinh_bot": "bánh mì"},
                 dislikes="thịt heo, thịt bò")
    assert saved["saved"] and "HiPP số 3 150ml×2" in saved["summary"]
    got = call("get_nutrition", member="bé con")
    assert got["current"]["since"] == "2026-11-26" and got["assessment"]["milk_ml_per_day"] == 450
    assert any(n["title"].startswith("Sắt chủ yếu từ hải sản") for n in got["assessment"]["notes"])
    assert "Nhóm thực phẩm không có" in call("set_nutrition", member="bé con", foods={"pizza": "x"})["error"]
