"""Chỉ số chuẩn: cùng một xét nghiệm ghi khác tên / khác đơn vị ở các nơi khám phải gom về một chuỗi."""
import asyncio

import pytest

from health_finwealth import analytes as A
from health_finwealth.records import HealthRecords


def ob(name, value=None, unit=None, code=None, note=None, date="2026-01-01", category="laboratory"):
    v = {"value": value, "unit": unit} if isinstance(value, (int, float)) else value
    return {k: x for k, x in {"name": name, "value": v, "code": code, "note": note, "date": date, "category": category}.items()
            if x is not None}


@pytest.mark.parametrize("names,expected", [
    (["HBV DNA (Quant)", "HBV DNA (tải lượng virus viêm gan B, Real-time PCR)", "HBV tải lượng real-time PCR",
      "HBV - DNA (định lượng Taqman)"], "hbv-dna"),
    (["HEP B S AB", "HBsAb (Kháng thể VGSV B)", "Anti HBs", "HBsAb định lượng"], "hbsab"),
    (["HEP B S AG", "HBsAg (Kháng nguyên VGSV B)", "HBsAg miễn dịch tự động", "HBsAg (miễn dịch)"], "hbsag"),
    (["HCV ANTIBODY", "HEP C AB", "Anti-HCV (quick test)", "HCV Ab miễn dịch tự động"], "hcv-ab"),
    (["Đo hoạt độ AST /SGOT [máu]", "AST (GOT)", "AST ( SGOT )", "Đo hoạt độ AST (GOT) [Máu]"], "ast"),
    (["PLT/ Tieu Cau", "Platelets (PLT)", "PLT (Tiểu cầu)", "Platelet (PLT)"], "plt"),
    (["eGFR", "eGFR-MDRD (độ lọc cầu thận ước tính)", "eGFR (Độ lọc cầu thận ước tính)"], "egfr"),
    (["Đo hoạt độ GGT (Gama", "GGT"], "ggt"),
])
def test_same_test_different_names_share_one_key(names, expected):
    assert {A.key(ob(n, 1.0)) for n in names} == {expected}


def test_urine_and_blood_glucose_stay_apart():
    assert A.key(ob("Glucose", 5.1, "mmol/L")) == "glucose"
    assert A.key(ob("GLUCOSE/ DUONG MAU", 83, "mg/dl")) == "glucose"
    for urine in (ob("GLUC-UA", "NEGATIVE"), ob("Glucose niệu", "Âm tính"), ob("GLUCOSE", "Negative"),
                  ob("GLU (Glucose)", "Negative", note="Nhóm: SINH HÓA NƯỚC TIỂU - DỊCH CHỌC DÒ")):
        assert A.key(urine) == "u-glu", urine
    assert A.key(ob("Creatinin niệu", 8.1, "mmol/L")) != "creat"          # nước tiểu không lẫn vào creatinin máu
    assert A.key(ob("HBsAg (Kháng nguyên VGSV B)", "Positive 8972")) == "hbsag"   # định tính nhưng KHÔNG phải nước tiểu
    assert A.key(ob("pH", 6.0)) == A.key(ob("PH-UA", 6.0)) == "u-ph"
    assert A.key(ob("S.G (tỷ trọng)", 1.02)) == A.key(ob("SG (Tỷ trọng)", 1.026)) == "u-sg"


def test_percent_or_count_decided_by_unit():
    assert A.key(ob("Monocyte", 7.0, "%")) == "mono-pct"
    assert A.key(ob("Monocyte", 0.5, "G/L")) == "mono-abs"
    assert A.key(ob("Eosinophils", 4.2, "%")) == A.key(ob("EOSIN%", 3.8, "%")) == A.key(ob("EOS%", 4.4, "%", "713-8"))


def test_old_rdw_sd_records_miscoded_as_rdw_cv_are_split_out():
    assert A.key(ob("- RDW - SD", 38.0, "fL", code="788-0")) == "rdw-sd"
    assert A.key(ob("RDW - CV", 13.3, "%", code="788-0")) == "rdw-cv"


def test_unknown_tests_keep_their_old_key():
    o = ob("Nguy cơ tiền sản giật < 34 tuần", "1:4993")
    assert A.identify(o) is None and A.key(o) == A.fold(o["name"])
    assert A.key(ob("FEV1/FVC", 78.0)) == "fev1/fvc"


def test_unit_conversion_and_guessing():
    assert A.convert(ob("Glucose", 90, "mg/dL"), "mmol/l") == pytest.approx(4.995, abs=1e-3)
    assert A.convert(ob("Axit uric", 6.3, "mg/dL"), "umol/l") == pytest.approx(374.7, abs=0.1)
    assert A.convert(ob("CREAT", 1.03, "mg/dL"), "umol/l") == pytest.approx(91.05, abs=0.01)
    assert A.convert(ob("UREA", 25.6, "mg/dl"), "mmol/l") == pytest.approx(4.26, abs=0.01)       # urê mg/dL
    assert A.convert(ob("BUN", 17.1, "mg/dL"), "mmol/l") == pytest.approx(6.10, abs=0.01)        # BUN mg/dL
    assert A.convert(ob("CRP", 0.36, "mg/dL"), "mg/l") == pytest.approx(3.6)
    assert A.unit_of(ob("GLUCOSE/ DUONG MAU", 80)) == "mg/dl"          # phiếu không ghi đơn vị → đoán theo độ lớn
    assert A.unit_of(ob("CHOLESTEROL", 4.77)) == "mmol/l"
    assert A.convert(ob("Glucose", 5.0, "mmol/L"), "u/l") is None       # đơn vị lạ → không đổi bừa


class FakeRecords(HealthRecords):
    def __init__(self, rows):
        self.data = rows

    async def members(self):
        return [{"id": "m1", "name": "Bà A", "source_ids": ["s"]}]

    async def rows(self, m, resource_type, where=None, max_rows=2000):
        return self.data


def row(name, value, unit=None, date="2026-01-01", code=None):
    raw = {"resourceType": "Observation", "code": {"text": name, **({"coding": [{"code": code}]} if code else {})},
           "category": [{"coding": [{"code": "laboratory"}]}]}
    raw.update({"valueQuantity": {"value": value, "unit": unit}} if isinstance(value, (int, float)) else {"valueString": value})
    return {"sort_date": date, "resource_raw": raw}


def test_trend_merges_names_and_units_into_one_series():
    rows = [row("Định lượng Cholesterol toàn phần [Máu]", 7.74, "mmol/L", "2026-04-17"),   # mới → cũ
            row("Total cholesterol", 140, "mg/dL", "2025-09-10", "2093-3"),
            row("CHOLESTEROL TOTAL", 5.49, "mmol/L", "2021-11-27", "14647-2")]
    rec = FakeRecords(rows)
    t = asyncio.run(rec.lab_trend("m1", "cholesterol"))
    assert len(t["series"]) == 1
    s = t["series"][0]
    assert s["name"] == "Cholesterol toàn phần" and len(s["names_on_reports"]) == 3
    pts = {p["date"]: p for p in s["points"]}
    assert pts["2025-09-10"]["value"] == {"value": pytest.approx(3.62, abs=0.01), "unit": "mmol/L"}
    assert pts["2025-09-10"]["original"] == {"value": 140, "unit": "mg/dL"}
    tests = asyncio.run(rec.lab_tests("m1"))["tests"]
    assert [x["count"] for x in tests] == [3]


def test_hbv_dna_found_by_any_name():
    rows = [row("HBV DNA (tải lượng virus viêm gan B, Real-time PCR)", "Dưới ngưỡng phát hiện", date="2026-08-08"),
            row("HBV DNA (Quant)", 4722430, "IU/ml", "2025-07-14")]
    for q in ("HBV DNA", "hbv-dna", "tải lượng virus"):
        t = asyncio.run(FakeRecords(rows).lab_trend("m1", q))
        assert len(t["series"]) == 1 and t["series"][0]["count"] == 2, q


def test_viral_load_chart_uses_log_axis_converts_copies_and_keeps_undetected():
    from health_finwealth.labvalues import value_text
    from health_finwealth.web.health_view import chart, lab_history
    rows = [row("HBV DNA (tải lượng virus viêm gan B, Real-time PCR)", "Dưới ngưỡng phát hiện", date="2026-08-08"),
            row("HBV DNA (Quant)", 4722430, "IU/ml", "2025-07-14"),
            row("HBV - DNA (định lượng Taqman)", 133110, "copies/mL", "2021-12-24")]
    m = {"id": "m1", "name": "Bà A", "source_ids": ["s"]}
    g = next(x for x in asyncio.run(lab_history(FakeRecords(rows), m)) if x["key"] == "hbv-dna")
    old, mid, new = g["points"]                                            # cũ → mới
    assert old["num"] == pytest.approx(133110 / 5.82, rel=1e-3) and old["converted"] and old["value"] == "133.110 copies/mL"
    assert mid["value"] == "4.722.430 IU/ml"                               # không còn "4,72243e+06"
    assert new["num"] is None and new["below"]
    c = chart(g["points"], g["ref"], log=g["log"])
    assert c and c["log"] and len(c["points"]) == 3 and c["band"] is None
    assert c["points"][-1]["y"] == c["bottom"] and c["points"][-1]["below"]   # dưới ngưỡng → đáy trục
    # vạch đáy là hàng "không phát hiện", không phải 1.000 IU/mL
    assert [t["label"] for t in c["yticks"]][:2] == ["KPH", "10K"] and c["yticks"][-1]["label"] == "10 Tr"
    assert c["yticks"][0]["y"] == c["bottom"]
    # không có điểm dưới ngưỡng → vạch đáy vẫn là số
    plain = chart(g["points"][:2], g["ref"], log=True)
    assert plain["yticks"][0]["label"] == "10K"
    assert value_text({"value": 1.02, "unit": None}) == "1,02" and value_text({"value": 250.0, "unit": "G/L"}) == "250 G/L"


def test_undetected_point_is_drawn_visibly():
    """Điểm "dưới ngưỡng phát hiện" là vòng rỗng viền màu (lớp .below) — trước đây tô ruột và viền cùng màu nền thẻ
    nên tàng hình, đường chỉ cắm xuống trục."""
    from health_finwealth.web.app import templates
    from health_finwealth.web.health_view import chart
    pts = [{"date": "2023-07-17", "value": "920.000 IU/mL", "num": 920000.0, "flag": False, "below": False},
           {"date": "2025-07-14", "value": "4.722.430 IU/ml", "num": 4722430.0, "flag": True, "below": False},
           {"date": "2026-08-08", "value": "Dưới ngưỡng phát hiện", "num": None, "flag": False, "below": True}]
    html = templates.env.from_string('{% import "_charts.html" as ch %}{{ ch.trend(c, "HBV DNA") }}').render(
        c=chart(pts, None, log=True))
    assert html.count('class="pt below"') == 2                              # bản rộng + bản điện thoại
    assert "fill:var(--card)" not in html                                  # không còn tô đè bằng màu nền
    assert ">KPH<" in html and "KPH: dưới ngưỡng phát hiện" in html


def test_prefix_percent_and_hash_names_join_their_series():
    # BV Truyền máu Huyết học 31/12/2021 ghi "%NEUT", "#LYMPH" — cùng chuỗi với "NEU%", "LYMPH#" ở nơi khác
    assert A.key(ob("%NEUT", 53.3, "%")) == A.key(ob("NEU %", 28.5, "%")) == "neut-pct"
    assert A.key(ob("#LYMPH", 2.07, "K/uL")) == A.key(ob("LYMPH#", 1.75, "k/uL")) == "lymph-abs"
    assert A.key(ob("#NRBC", 0.0, "K/µL")) == "nrbc-abs" and A.key(ob("%IG", 0.3, "%")) == "ig-pct"
    from health_finwealth import analyte_about as B
    assert "sinh thiết" in B.about(ob("H. pylori (CLO test)", "Negative"))      # không nhầm với kháng thể máu
    assert "Kháng thể" in B.about(ob("H.PYLORI IgG", "Âm tính"))


def test_vaginal_smear_cells_are_not_blood_or_urine_counts():
    smear = ob("Bạch cầu (soi tươi)", "+++", note="Nhóm: Soi tươi dịch âm đạo")
    assert A.key(smear) == "vag-wbc"
    assert A.key(ob("Bạch cầu", "+++", note="Nhóm: Sản phụ khoa - Soi tươi")) == "vag-wbc"
    assert A.key(ob("WBC", 6.21, "K/µL")) == "wbc"
    assert A.key(ob("Leukocytes", "75 Leu/µl", note="Nhóm: Nước tiểu")) == "u-leu"
    # bản ghi cũ đã mang nhầm mã WBC
    assert A.key(ob("Bạch cầu (soi tươi)", "+++", code="6690-2", note="Nhóm: Soi tươi dịch âm đạo")) == "vag-wbc"


@pytest.mark.parametrize("names,expected", [
    (["PT", "Thời gian prothrombin (PT)"], "pt"),
    (["APTT", "Thời gian thromboplastin từng phần hoạt hóa (APTT)"], "aptt"),
    (["APTT (bn)/APTT (chứng)", "Tỷ lệ APTT bệnh / APTT chứng"], "aptt-ratio"),
    (["Tỷ lệ Prothrombin (PT)"], "pt-pct"),
    (["PT chứng"], "pt-ctrl"),
    (["Nhóm máu ABO", "Nhóm máu hệ ABO (Gelcard)"], "abo"),
    (["Nhóm máu Rh(D)", "Nhóm máu RhD (Gelcard)"], "rhd"),
    (["HIV Ag/Ab", "HIV Ag/Ab COMBO - Abbott", "HIV Ag/Ab miễn dịch tự động"], "hiv"),
    (["Syphilis", "Syphilis (giang mai) test nhanh", "Treponema pallidum miễn dịch tự động"], "syphilis"),
    (["AFB trực tiếp nhuộm Ziehl", "AFB trực tiếp nhuộm Ziehl (đàm lần 2, 16:14)"], "afb"),
    (["Vòng đầu", "Vòng đầu lúc sinh"], "head-circ"),
    (["Calci ion hoá"], "ca-ion"),
])
def test_more_report_names_share_one_key(names, expected):
    assert {A.key(ob(n, "x")) for n in names} == {expected}


def test_calcium_ionized_is_not_total_calcium():
    assert A.key(ob("Calci ion hoá", 1.36, "mmol/L")) == "ca-ion"
    assert A.key(ob("Calci toàn phần (máu)", 2.3, "mmol/L")) == "ca"


@pytest.mark.parametrize("names,expected", [
    (["Bạch cầu (soi tươi)", "Soi dịch âm đạo – Bạch cầu"], "vag-wbc"),
    (["Tế bào (soi tươi)", "Soi dịch âm đạo – Tế bào", "Soi dịch âm đạo – Tế bào biểu mô âm đạo"], "vag-epi"),
    (["Nấm men", "Soi dịch âm đạo – Nấm", "Soi dịch âm đạo – Nấm men"], "vag-yeast"),
    (["Tạp trùng", "Soi dịch âm đạo – Tạp trùng"], "vag-mixed"),
    (["Hồng cầu (soi tươi)", "Soi dịch âm đạo – Hồng cầu"], "vag-rbc"),
    (["Pap smear (tế bào học cổ tử cung, Bethesda 2014)", "Tế bào học cổ tử cung (ThinPrep/Pap)",
      "Pap smear Liqui-Prep (Bethesda 2014)"], "pap"),
])
def test_vaginal_smear_names_unify_but_never_become_blood_counts(names, expected):
    assert {A.key(ob(n, "+++", note="Nhóm: Soi tươi dịch âm đạo")) for n in names} == {expected}
    # bản ghi cũ mang nhầm mã WBC / RBC máu
    assert A.key(ob("Bạch cầu (soi tươi)", "+++", code="6690-2", note="Nhóm: Soi tươi dịch âm đạo")) == "vag-wbc"


def test_semen_and_smear_parts_stay_unrecognized():
    assert A.identify(ob("Tinh dịch đồ – Bạch cầu", 0.0, "triệu/mL")) is None
    assert A.identify(ob("Phết máu ngoại vi – Lympho", 35.0, "%")) is None
