"""Giải thích chỉ số: mọi chỉ số chuẩn đều có lời giải thích, các xét nghiệm ngoài danh mục khớp đúng mẫu tên,
và lời giải thích hiện ra trên web (tooltip ⓘ, trang chi tiết, ô chỉ số) lẫn qua MCP (get_lab_trend)."""
import asyncio

import pytest

from health_finwealth import analyte_about as B
from health_finwealth import analytes as A

from .test_analytes import FakeRecords, ob, row


def test_every_standard_analyte_has_an_explanation():
    assert [a.id for a in A.ANALYTES if not B.ABOUT.get(a.id)] == []
    assert all(40 <= len(t) <= 260 for t in B.ABOUT.values())         # vừa một tooltip


@pytest.mark.parametrize("o,needle", [
    (ob("HBsAb (Kháng thể VGSV B)", 4.35), "10 mIU/mL"),                  # qua chỉ số chuẩn
    (ob("Monocyte", 0.5, "G/L"), "Số lượng bạch cầu mono"),
    (ob("Monocyte", 7.0, "%"), "Tỷ lệ bạch cầu mono"),
    (ob("Huyết áp", None, code="85354-9", category="vital-signs"), "tâm thu"),
    (ob("Mạch", 80.0, "/min", category="vital-signs"), "tim đập"),       # sinh tồn không mã → theo tên
    (ob("PT chứng", 12.1), "mẫu chứng"),                                   # giá trị chứng ≠ kết quả người bệnh
    (ob("Tỷ lệ APTT bệnh / APTT chứng", 1.02), "nội sinh"),
    (ob("INR", 1.0), "chuẩn hoá quốc tế"),
    (ob("Thời gian prothrombin (PT)", 11.8), "ngoại sinh"),
    (ob("FEV1/FVC", 78.0), "tắc nghẽn"),
    (ob("uACR (tỉ lệ Albumin/Creatinin niệu)", 12.0), "30 mg/g"),
    (ob("Microalbumin niệu", 8.0), "dấu hiệu sớm"),
    (ob("Creatinin niệu", 8.1, "mmol/L"), "mẫu số"),
    (ob("Tế bào học cổ tử cung (ThinPrep/Pap)", "NILM"), "Bethesda"),
    (ob("Soi dịch âm đạo – Nấm", "Âm tính"), "Candida"),
    (ob("Rubella virus IgM miễn dịch tự", "Âm tính"), "IgM"),
    (ob("Nguy cơ tiền sản giật < 34 tuần", "1:4993"), "1:N"),
])
def test_explanation_found_by_standard_key_vital_code_or_name(o, needle):
    assert needle in (B.about(o) or ""), o


def test_post_bronchodilator_rows_get_the_extra_sentence_and_unknowns_get_nothing():
    pre, post = B.about(ob("FEV1 (thể tích thở ra gắng sức giây đầu)", 2.9)), \
        B.about(ob("FEV1 (thể tích thở ra gắng sức giây đầu) — sau dãn phế quản", 3.1))
    assert post.startswith(pre) and "giãn phế quản" in post and "giãn phế quản" not in pre
    assert B.about(ob("PAPP-A", 1.2)) is None                              # không nhầm với Pap
    assert B.about(ob("Một xét nghiệm lạ", 1.0)) is None


def test_mcp_trend_carries_about():
    t = asyncio.run(FakeRecords([row("HBV DNA (Quant)", 4722430, "IU/ml", "2025-07-14")]).lab_trend("m1", "hbv-dna"))
    assert "Tải lượng virus" in t["series"][0]["about"]


def test_web_shows_info_button_detail_paragraph_and_tile_title():
    from health_finwealth.web.app import templates
    from health_finwealth.web.health_view import lab_history
    m = {"id": "m1", "name": "Bà A", "source_ids": ["s"]}
    rec = FakeRecords([row("HBsAb (Kháng thể VGSV B)", 4.35, "mIU/mL", "2026-08-08"),
                       row("HEP B S AB", 2.1, "mIU/mL", "2021-11-27"),
                       row("Nguy cơ tiền sản giật < 34 tuần", "1:4993", date="2025-03-01")])
    labs = asyncio.run(lab_history(rec, m))
    g = next(x for x in labs if x["key"] == "hbsab")
    assert g["about"] == B.ABOUT["hbsab"]
    from health_finwealth.web.health_view import lab_sections
    html = templates.get_template("labs.html").render(m=m, labs=labs, sections=lab_sections(labs), user="u", path="/")
    assert html.count('class="about-i"') == 2 and 'data-l="Kháng thể chống virus viêm gan B' in html
    detail = templates.get_template("lab_detail.html").render(m=m, g=g, c=None, user="u", path="/")
    assert "là gì?" in detail and "10 mIU/mL" in detail and "HEP B S AB" in detail   # tên trên các phiếu
    tile = templates.get_template("_widgets.html").module.metric_tile(
        {"label": "HbA1c", "value": "6,1 %", "key": "hba1c", "date": "2026-01-01", "count": 1, "level": None,
         "about": B.ABOUT["hba1c"]}, m)
    assert "&#10;Đường huyết trung bình 2–3 tháng" in str(tile)


def test_lab_panel_page_and_card_render():
    from health_finwealth.web.app import templates
    from health_finwealth.web.health_view import chart, find_panel, lab_history, lab_sections, qual_strip
    m = {"id": "m1", "name": "Bà A", "source_ids": ["s"]}
    rec = FakeRecords([row("HBsAb (Kháng thể VGSV B)", 4.35, "mIU/mL", "2026-08-08"),
                       row("HEP B S AB", 2.1, "mIU/mL", "2021-11-27"),
                       row("HBsAg", "Positive 8972", date="2021-11-27"),
                       row("HBsAg", "Pos 8297", date="2023-07-18")])
    labs = asyncio.run(lab_history(rec, m))
    html = templates.get_template("labs.html").render(m=m, labs=labs, sections=lab_sections(labs), user="u", path="/")
    assert "/nhom-xet-nghiem/viem-gan" in html and "Xem biểu đồ 2 chỉ số" in html
    p = find_panel(labs, "viem-gan")
    cards = [{"g": g, "c": chart(g["points"], g["ref"], w=440, h=190), "qs": qual_strip(g["points"])} for g in p["items"]]
    page = templates.get_template("lab_panel.html").render(m=m, p=p, cards=cards, user="u", path="/")
    assert page.count('class="v-wide"') == 2   # cả HBsAg (chữ kèm chỉ số) lẫn Anti-HBs đều có biểu đồ


def test_phone_gets_a_trend_chart_that_fits_the_screen():
    """Điện thoại: bản hẹp vẽ đúng cỡ (thấy trọn trục số + mọi lần đo, không cuộn ngang); nhãn số mới nhất nằm TRÊN điểm
    cuối, không chừa lề phải. Máy tính giữ bản rộng."""
    from health_finwealth.web import charts
    from health_finwealth.web.app import templates
    from health_finwealth.web.health_view import chart
    pts = [{"date": f"2026-{m:02d}-01", "num": 120 + m, "value": f"{120 + m}/80 mmHg", "flag": False} for m in range(1, 11)]
    c = chart(pts, "90-139")
    n = c["narrow"]
    assert (c["w"], n["w"]) == (640, charts.NARROW_W)
    assert n["right"] >= n["w"] - 12                                   # vùng vẽ kéo gần sát mép phải
    assert n["points"][0]["x"] == n["left"] and len(n["points"]) == 10   # lần đo đầu nằm trong khung, không bị cắt
    assert n["end"]["anchor"] == "end" and n["end"]["x"] <= n["right"] and n["end"]["y"] < n["points"][-1]["y"]
    assert len(n["xticks"]) == 3 and n["yticks"]
    html = templates.get_template("_charts.html").module.trend(c, "Huyết áp")
    assert 'class="viz two"' in html and 'class="v-wide"' in html and 'class="v-narrow"' in html and "scroll-end" not in html
