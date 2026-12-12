"""Sửa / bổ sung ngày của phiếu đã lưu (AI đọc thiếu hoặc sai ngày) — khỏi phải xoá nguồn rồi nhập lại."""
import asyncio
import json
from datetime import date

import pytest
from starlette.testclient import TestClient

from health_finwealth import ledger
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore, StoreError
from health_finwealth.vn_import.fhir import build_bundle
from health_finwealth.vn_import.schema import ExtractedDocument
from health_finwealth.vn_import.validate import normalize

run = asyncio.run
TODAY = date(2026, 12, 9)
MEMBER = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male", "owner": "nha"}


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin")
        users.create(conn, "khac", "matkhau-khac1")
    return tmp_path


def _import(draft_id="d1", day=None):
    """Như importer.commit: bundle → kho (nhãn vn-import-<draft>.json) + sổ."""
    doc = ExtractedDocument.model_validate({
        "document_kind": "xet_nghiem", "document_date": day, "facility": "BV A",
        "patient": {"name": "NGUYỄN VĂN BÌNH"},
        "diagnoses": [{"name": "Đái tháo đường type 2"}],
        "lab_results": [{"name": "HbA1c", "value": "7,6", "unit": "%"}],
        "medications": [{"name": "Metformin 850mg", "dosage": "2 lần/ngày", "duration_days": 30}],
        "immunizations": [{"vaccine": "Cúm", "date": "2026-10-01"}, {"vaccine": "Phế cầu"}],
        "follow_up_date": "2026-12-20",
        "billing": {"total_amount": "500000", "patient_paid": "500000"}})
    bundle = build_bundle(doc, normalize(doc, MEMBER, today=TODAY), MEMBER, today=TODAY)
    store = LocalStore("nha")
    sid = run(store.upload_bundle(json.dumps(bundle).encode(), filename=f"vn-import-{draft_id}.json"))["source_id"]
    with ledger.connect() as conn:
        ledger.record_document(conn, draft_id=draft_id, member=MEMBER, doc_date=day, kind="xet_nghiem",
                               facility="BV A", encounter_id=None, files=[], billing=doc.billing.model_dump())
    return store, sid


def _by_type(store, sid):
    out = {}
    for t in ("Encounter", "Condition", "Observation", "MedicationRequest", "DiagnosticReport", "Immunization",
              "Appointment"):
        out[t] = run(store.query_all(t, {"source_id": [sid]}))
    return out


def test_fill_missing_date_on_every_record_of_the_sheet(db):
    store, sid = _import(day=None)
    assert run(store.source_date(sid)) == {"draft_id": "d1", "date": None}
    res = run(store.set_source_date(sid, "2026-11-12", today=TODAY))
    assert res["old_date"] is None and res["new_date"] == "2026-11-12" and res["updated"] > 0
    r = _by_type(store, sid)
    enc = r["Encounter"][0]
    assert enc["resource_raw"]["period"] == {"start": "2026-11-12", "end": "2026-11-12"}
    for t in ("Encounter", "Condition", "Observation", "MedicationRequest", "DiagnosticReport"):
        assert all(x["sort_date"][:10] == "2026-11-12" for x in r[t]), t
    assert r["DiagnosticReport"][0]["resource_raw"]["issued"] == "2026-11-12T00:00:00+07:00"
    assert r["MedicationRequest"][0]["resource_raw"]["status"] == "active"          # 12/11 + 30 ngày > 9/12
    imm = {x["sort_title"]: x["resource_raw"] for x in r["Immunization"]}
    assert imm["Cúm"]["occurrenceDateTime"] == "2026-10-01"                         # mũi có ngày riêng: giữ
    assert imm["Phế cầu"]["occurrenceDateTime"] == "2026-11-12" and "occurrenceString" not in imm["Phế cầu"]
    assert r["Appointment"][0]["resource_raw"]["start"].startswith("2026-12-20")    # hẹn tái khám: giữ
    with ledger.connect() as conn:
        assert conn.execute("SELECT doc_date FROM document WHERE draft_id='d1'").fetchone()[0] == "2026-11-12"
        assert conn.execute("SELECT visit_date FROM invoice WHERE draft_id='d1'").fetchone()[0] == "2026-11-12"
    assert run(store.source_date(sid))["date"] == "2026-11-12"


def test_correct_wrong_date_moves_only_fields_that_had_the_old_date(db):
    store, sid = _import(day="2025-01-12")
    run(store.set_source_date(sid, "2025-10-12", today=TODAY))
    r = _by_type(store, sid)
    assert r["Encounter"][0]["sort_date"] == "2025-10-12"
    assert all(x["sort_date"][:10] == "2025-10-12" for x in r["Observation"])
    imm = {x["sort_title"]: x["sort_date"] for x in r["Immunization"]}
    assert imm == {"Cúm": "2026-10-01", "Phế cầu": "2025-10-12"}
    assert r["MedicationRequest"][0]["resource_raw"]["status"] == "completed"     # 12/10/2025 + 30 ngày đã qua
    assert run(store.query_all("Observation", {"date": "2025-01-12"})) == []        # lọc theo ngày cũ: hết


def test_rejects_bad_future_foreign_and_non_import_sources(db):
    store, sid = _import()
    for bad in ("12/11/2026", "", "2026-02-30"):
        with pytest.raises(StoreError, match="không hợp lệ"):
            run(store.set_source_date(sid, bad, today=TODAY))
    with pytest.raises(StoreError, match="tương lai"):
        run(store.set_source_date(sid, "2026-12-10", today=TODAY))
    with pytest.raises(StoreError):                                                 # kho người khác
        run(LocalStore("khac").set_source_date(sid, "2026-11-12", today=TODAY))
    fhir = run(store.upload_bundle(json.dumps({"resourceType": "Observation", "id": "o"}).encode(), "cong-bv.json"))
    with pytest.raises(StoreError, match="Nhập phiếu"):
        run(store.set_source_date(fhir["source_id"], "2026-11-12", today=TODAY))


def test_web_edit_date_from_saved_list(db):
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    _, sid = _import(day=None)
    c = TestClient(appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t",
                                         allowed_hosts=["testserver"])), base_url="http://testserver")
    c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1", "remember": "1"})
    page = c.get("/nhap-phieu").text
    assert "Chưa có ngày phiếu" in page and f"/nguon/{sid}#ngay" in page
    assert "chưa có ngày" in c.get(f"/nguon/{sid}").text
    r = c.post(f"/nguon/{sid}/ngay", data={"date": "2099-01-01"})
    assert r.status_code == 200 and "tương lai" in r.text                           # lỗi hiện tại chỗ
    r = c.post(f"/nguon/{sid}/ngay", data={"date": "2026-11-12"})
    assert r.status_code == 200 and "Đã cập nhật ngày" in r.text and "12/11/2026" in r.text
    assert "Ngày phiếu 12/11/2026" in c.get("/nhap-phieu").text
