"""Nhập tay không cần ảnh — vd mũi tiêm chỉ có tên vắc-xin và ngày tiêm."""
import asyncio

import pytest
from starlette.testclient import TestClient

from health_finwealth import ledger
from health_finwealth.records import HealthRecords
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore
from health_finwealth.vn_import.schema import ExtractedDocument
from health_finwealth.vn_import.tidy import tidy


@pytest.fixture
def site(tmp_path, monkeypatch):
    from health_finwealth.config import Settings
    from health_finwealth.vn_import import importer
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin")
    c = TestClient(appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t",
                                         allowed_hosts=["testserver"])), base_url="http://testserver")
    c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1"})
    return c, importer


def _new_member(c):
    return {"member": "__new__", "new_name": "Nguyễn Văn Bé", "new_birth": "2025-08-13", "new_gender": "male"}


def test_manual_vaccine_without_photo_goes_into_the_record(site):
    c, importer = site
    assert "Nhập tay" in c.get("/nhap-phieu").text
    r = c.post("/nhap-phieu", data={**_new_member(c), "manual": "1", "kind": "tiem_chung"}, follow_redirects=False)
    assert r.status_code == 303 and "hf_ai" not in r.cookies                     # nhập tay không đè AI quen dùng
    did = r.headers["location"].rsplit("/", 1)[-1]
    draft = importer.load_draft(did, "nha")
    assert draft["files"] == [] and draft["document"]["document_kind"] == "tiem_chung"
    r = c.post(f"/nhap-phieu/{did}", data={
        "document_kind": "tiem_chung", "member.name": "Nguyễn Văn Bé", "member.birth_date": "2025-08-13",
        "immunizations.0.vaccine": "Bexsero", "immunizations.0.disease": "Não mô cầu B",
        "immunizations.0.date": "2026-11-15", "immunizations.0.dose": "Mũi 3", "action": "commit"})
    assert r.status_code == 200 and "Bexsero" not in importer.list_drafts("nha").__repr__()
    store = LocalStore("nha")
    imm = asyncio.run(store.query_all("Immunization"))
    assert [(x["sort_title"], x["sort_date"]) for x in imm] == [("Bexsero (Não mô cầu B)", "2026-11-15")]
    enc = asyncio.run(store.query_all("Encounter"))
    assert enc[0]["sort_date"] == "2026-11-15"                                 # ngày phiếu lấy theo ngày tiêm
    mid = asyncio.run(HealthRecords(store).members())[0]["id"]
    assert "Bexsero" in c.get(f"/thanh-vien/{mid}/tiem-chung").text


def test_vaccines_page_button_opens_a_manual_vaccine_draft(site):
    c, importer = site
    r = c.post("/nhap-phieu", data={**_new_member(c), "manual": "1", "kind": "tiem_chung"}, follow_redirects=False)
    did = r.headers["location"].rsplit("/", 1)[-1]
    c.post(f"/nhap-phieu/{did}", data={"document_kind": "tiem_chung", "member.name": "Nguyễn Văn Bé",
                                       "member.birth_date": "2025-08-13", "immunizations.0.vaccine": "MMR II",
                                       "immunizations.0.date": "2026-09-09", "action": "commit"})
    mid = asyncio.run(HealthRecords(LocalStore("nha")).members())[0]["id"]
    page = c.get(f"/thanh-vien/{mid}/tiem-chung").text
    assert "Ghi mũi tiêm" in page and f'name="member" value="{mid}"' in page
    r = c.post("/nhap-phieu", data={"member": mid, "manual": "1", "kind": "tiem_chung"}, follow_redirects=False)
    assert r.status_code == 303 and "/nhap-phieu/" in r.headers["location"]


def test_no_photo_and_no_manual_is_a_clear_error(site):
    c, _ = site
    r = c.post("/nhap-phieu", data={**_new_member(c)})
    assert r.status_code == 400 and "Nhập tay" in r.text


def test_single_shot_date_becomes_the_sheet_date_but_many_dates_do_not():
    one = tidy(ExtractedDocument.model_validate({"document_kind": "tiem_chung", "patient": {},
                                                 "immunizations": [{"vaccine": "A", "date": "15/11/2026"}]}))
    assert one.document_date == "2026-11-15"
    many = tidy(ExtractedDocument.model_validate({"document_kind": "tiem_chung", "patient": {}, "immunizations": [
        {"vaccine": "A", "date": "2026-01-01"}, {"vaccine": "B", "date": "2026-03-01"}]}))
    assert many.document_date is None
    kept = tidy(ExtractedDocument.model_validate({"document_kind": "tiem_chung", "document_date": "2026-11-20",
                                                  "patient": {}, "immunizations": [{"vaccine": "A", "date": "2026-11-15"}]}))
    assert kept.document_date == "2026-11-20"                                  # ngày phiếu có sẵn: giữ nguyên


def test_vaccine_review_page_is_short_and_keeps_its_grid(site):
    """Phiếu tiêm chủng: mục Tiêm chủng lên trước, các mục phiếu khám gom vào «Mục khác»; dòng mũi tiêm KHÔNG dùng
    class .imm (trùng .imm{display:flex} của trang Tiêm chủng → các ô dồn một hàng)."""
    c, _ = site
    r = c.post("/nhap-phieu", data={**_new_member(c), "manual": "1", "kind": "tiem_chung"})
    page = r.text
    assert "rowedit vax" in page and "rowedit imm" not in page
    assert page.index('id="sec-imm"') < page.index("Mục khác") < page.index('id="sec-dx"')
    assert page.count('name="patient.name"') == 1 and page.count('name="follow_up_date"') == 1   # không lặp ô
    r = c.post("/nhap-phieu", data={**_new_member(c), "manual": "1", "kind": "phieu_kham"})
    assert "Mục khác" not in r.text and r.text.index('id="sec-dx"') < r.text.index('id="sec-imm"')
