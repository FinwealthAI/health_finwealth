"""Diễn biến lần khám: tình huống, triệu chứng, lời bác sĩ, lời dặn trên phiếu — từ lúc nhập tới MCP và các trang.

Dữ liệu ở đây là người và tình huống GIẢ."""
import asyncio
from datetime import date

import pytest
from starlette.datastructures import FormData

from home_health import compact
from home_health.vn_import import extract_ai, importer
from home_health.vn_import.fhir import build_bundle
from home_health.vn_import.schema import ExtractedDocument
from home_health.vn_import.validate import normalize
from home_health.web import app, fhir_view, forms
from home_health.web.health_view import member_view
from home_health.web.history import build_history


@pytest.fixture(autouse=True)
def _chon_nha_cung_cap_kieu_cu(monkeypatch):
    """Các test ở đây thử cách chọn nhà cung cấp khi KHÔNG đặt IMAGE_MODE (bỏ trống). Bản chia sẻ coi bỏ trống là local;
    IMAGE_MODE có test riêng ở test_image_mode.py."""
    from home_health import config
    monkeypatch.setattr(config, "IMAGE_MODE_DEFAULT", "")


MEMBER = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}
TODAY = date(2026, 3, 10)
NOTES = {"situation": "Trượt cầu thang 16:00 ngày 09/03", "symptoms": "Đau cổ chân\nKhông tê",
         "doctor_notes": "Chưa thấy dấu hiệu gãy xương", "conclusion": "Khám lại nếu sưng tăng"}


def _doc(**kw):
    return ExtractedDocument.model_validate({
        "document_kind": "don_thuoc", "document_date": "2026-03-10", "facility": "PK A",
        "patient": {"name": "NGUYỄN VĂN BÌNH", "birth_date": "1960-03-05"}, **kw})


def _rows(doc, sid="s1"):
    out = {}
    for e in build_bundle(doc, normalize(doc, MEMBER, TODAY), MEMBER, today=TODAY)["entry"]:
        r = e["resource"]
        out.setdefault(r["resourceType"], []).append(
            {"source_id": sid, "source_resource_id": r["id"], "sort_date": "2026-03-10", "resource_raw": r})
    return out


def test_notes_reach_the_encounter_that_mcp_reads():
    item = compact.encounter(_rows(_doc(**NOTES))["Encounter"][0])
    assert {k: item[k] for k in NOTES} == NOTES
    assert compact.matches_keyword(item, "cau thang")


def test_printed_advice_is_kept_without_attachment_or_labs():
    # đơn thuốc không kèm file: lời dặn từng mất hẳn (chỉ DocumentReference / DiagnosticReport giữ)
    rows = _rows(_doc(medications=[{"name": "Paracetamol 500mg"}], conclusion="Tái khám khi sốt"))
    assert compact.encounter(rows["Encounter"][0])["conclusion"] == "Tái khám khi sốt"


@pytest.mark.parametrize("key", compact.TOLD_FIELDS)
def test_story_alone_is_enough_to_record_a_visit(key):
    doc = _doc(document_kind="hoa_don", **{key: "Người nhà kể"})
    assert not normalize(doc, MEMBER, TODAY).blocking
    assert compact.encounter(_rows(doc)["Encounter"][0])[key] == "Người nhà kể"


def test_empty_notes_add_nothing():
    assert "extension" not in _rows(_doc(symptoms="  ", medications=[{"name": "Thuốc A"}]))["Encounter"][0]["resource_raw"]


@pytest.mark.parametrize("ext", [None, "x", {"url": "x"}, ["x", {"url": 1}, {"url": compact.VISIT_NOTE_URL + "la",
                                                                             "valueString": "khoá lạ"}]])
def test_odd_extensions_do_not_break_reading(ext):
    assert compact.encounter_notes({"extension": ext}) == {}


def test_windows_line_breaks_are_normalised():
    assert compact.note_extensions({"symptoms": "a\r\nb"})[0]["valueString"] == "a\nb"


def test_preview_shows_every_note_inside_its_own_item():
    draft = {"id": "x", "member": {**MEMBER, "existing": True}, "files": [], "document": _doc(**NOTES).model_dump()}
    text = importer.preview(draft)
    for key, label in compact.VISIT_NOTES:
        assert f"**{label}:** {NOTES[key].splitlines()[0]}" in text
    assert "\n  Không tê" in text


def test_review_form_round_trips_the_notes():
    doc = forms.parse(FormData([("document_kind", "phieu_kham"), *NOTES.items()]))
    assert {k: getattr(doc, k) for k in NOTES} == NOTES


def test_ai_reread_keeps_what_the_family_typed():
    read = _doc(situation="AI đọc", symptoms="AI đọc triệu chứng", conclusion="Lời dặn mới")
    kept = forms.keep_told(read, {"situation": "Người nhà kể", "symptoms": " ", "doctor_notes": "BS nói", "conclusion": "cũ"})
    assert (kept.situation, kept.symptoms, kept.doctor_notes, kept.conclusion) == \
        ("Người nhà kể", "AI đọc triệu chứng", "BS nói", "Lời dặn mới")


def test_ai_never_fills_what_the_doctor_said(monkeypatch):
    monkeypatch.setattr(extract_ai.extract_gemini, "extract",
                        lambda files, model=None: (_doc(doctor_notes="AI bịa", conclusion="trên giấy"), {"model": "m"}))
    doc, _ = extract_ai.extract([], provider_id="gemini")
    assert doc.doctor_notes is None and doc.conclusion == "trên giấy"


def test_member_page_and_history_merge_papers_of_one_visit():
    a, b = _rows(_doc(**NOTES)), _rows(_doc(situation=NOTES["situation"], conclusion="Uống đủ nước"), "s2")
    rows = {"Encounter": a["Encounter"] + b["Encounter"]}

    class Fake:
        async def rows(self, m, rtype, where=None):
            return rows.get(rtype, [])

    visit = asyncio.run(member_view(Fake(), {"name": "X", "source_ids": []}))["encounters"][0]
    past = build_history(rows)["unassigned"][0]
    for notes in (visit["notes"], past["notes"]):
        got = {n["key"]: n["texts"] for n in notes}
        assert got["situation"] == [NOTES["situation"]]
        assert got["conclusion"] == ["Khám lại nếu sưng tăng", "Uống đủ nước"]


def test_record_page_lists_the_notes():
    raw = _rows(_doc(**NOTES))["Encounter"][0]["resource_raw"]
    shown = {r["label"]: r["parts"][0]["text"] for r in fhir_view.describe(raw, "s1")}
    for key, label in compact.VISIT_NOTES:
        assert shown[label] == NOTES[key]


def test_notes_are_escaped_in_html():
    html = app.templates.env.get_template("_widgets.html").module.visit_notes(
        [{"key": "situation", "label": "Tình huống", "texts": ["<script>x</script>"]}])
    assert "<script>" not in html and "&lt;script&gt;" in html
