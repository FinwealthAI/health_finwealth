"""Kiểm thử tool MCP get_upcoming_health: lịch tiêm chủng, tái khám, việc cần làm và ẩn danh hoá strict."""
from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

from health_finwealth import ledger
from health_finwealth.config import Settings
from health_finwealth.server import build_server
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore


def run(coro):
    return asyncio.run(coro)


def _call(mcp, name: str, **kw) -> dict:
    res = run(mcp.call_tool(name, kw))
    return json.loads(res.content[0].text)


def _bundle(*resources) -> bytes:
    return json.dumps(
        {"resourceType": "Bundle", "type": "transaction",
         "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in resources]},
        ensure_ascii=False,
    ).encode()


def test_get_upcoming_health_vaccines_and_privacy(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-1234", full_name="Chủ nhà", role="admin")

    today = date.today()
    last_month = (today - timedelta(days=23)).isoformat()
    in_5_days = (today + timedelta(days=5)).isoformat()
    today_s = today.isoformat()
    today_dmy = today.strftime("%d/%m/%Y")

    store = LocalStore("nha")
    kid_ref = {"reference": "urn:uuid:pat-kid"}
    enc_ref = {"reference": "urn:uuid:enc-vac"}
    bundle = _bundle(
        {"resourceType": "Patient", "id": "pat-kid", "name": [{"text": "Phan Minh Khôi"}],
         "birthDate": "2025-07-15", "gender": "male"},
        {"resourceType": "Encounter", "id": "enc-vac", "subject": kid_ref,
         "type": [{"text": "Phiếu tiêm chủng"}],
         "reasonCode": [{"text": f"Tiêm Bexsero mũi 3; hẹn 6 trong 1 mũi 4 ngày {today_dmy}"}],
         "period": {"start": last_month},
         "serviceProvider": {"display": "Tiêm chủng Long Châu (FPT)"}},
        {"resourceType": "Appointment", "id": "appt-vac", "status": "booked",
         "description": "Tái khám", "start": f"{today_s}T08:00:00+07:00",
         "participant": [{"actor": kid_ref, "status": "accepted"}]},
        {"resourceType": "Immunization", "id": "imm-1", "status": "completed", "patient": kid_ref,
         "encounter": enc_ref, "vaccineCode": {"text": "Vaxigrip Tetra (Cúm)"},
         "occurrenceDateTime": last_month,
         "protocolApplied": [{"doseNumberString": "1"}],
         "note": [{"text": f"Hẹn mũi kế tiếp: {in_5_days}"}]},
    )
    run(store.upload_bundle(bundle))

    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
                        mcp_privacy_mode="strict", mcp_member_aliases={"Phan Minh Khôi": "Sonic"})
    mcp = build_server(settings, read_only=True)
    names = {t.name for t in run(mcp.list_tools())}
    assert "get_upcoming_health" in names

    res = _call(mcp, "get_upcoming_health", days=14)
    raw = json.dumps(res, ensure_ascii=False)
    assert "Phan Minh Khôi" not in raw
    assert "2025-07-15" not in raw

    assert res["counts"]["vaccines"] == 2
    by_date = {v["date"]: v for v in res["vaccines"]}
    assert today_s in by_date
    assert by_date[today_s]["member"] == "Sonic"
    assert by_date[today_s]["member_id"] == "p1"
    assert by_date[today_s]["status"] == "today"
    assert "6 trong 1 mũi 4" in by_date[today_s]["name"]

    assert in_5_days in by_date
    assert by_date[in_5_days]["status"] == "upcoming"
    assert "Vaxigrip Tetra" in by_date[in_5_days]["name"]

    # get_records(immunizations) giờ giữ lại dose & note
    recs = _call(mcp, "get_records", record_type="immunizations", member="Sonic")
    imm_item = recs["results"][0]["items"][0]
    assert imm_item["dose"] == "1"
    assert in_5_days in imm_item["note"]


def test_get_upcoming_health_encounter_only_vaccine_slip(tmp_path, monkeypatch):
    """Phiếu tiêm chỉ ghi 'Hẹn ... ngày DD/MM/YYYY' trên Encounter (không có Appointment/note) vẫn phải được nhắc."""
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-1234", full_name="Chủ nhà", role="admin")

    today = date.today()
    last_month = (today - timedelta(days=23)).isoformat()
    today_s = today.isoformat()
    today_dmy = today.strftime("%d/%m/%Y")

    store = LocalStore("nha")
    kid_ref = {"reference": "urn:uuid:pat-kid"}
    bundle = _bundle(
        {"resourceType": "Patient", "id": "pat-kid", "name": [{"text": "Phan Minh Khôi"}],
         "birthDate": "2025-07-15", "gender": "male"},
        {"resourceType": "Encounter", "id": "enc-vac", "subject": kid_ref,
         "type": [{"text": "Phiếu tiêm chủng"}],
         "reasonCode": [{"text": f"Tiêm Bexsero mũi 3; hẹn 6 trong 1 mũi 4 ngày {today_dmy}"}],
         "period": {"start": last_month},
         "serviceProvider": {"display": "Tiêm chủng Long Châu (FPT)"}},
    )
    run(store.upload_bundle(bundle))

    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
                        mcp_privacy_mode="strict", mcp_member_aliases={"Phan Minh Khôi": "Sonic"})
    mcp = build_server(settings, read_only=True)
    res = _call(mcp, "get_upcoming_health", days=14)
    assert res["counts"]["vaccines"] == 1
    v = res["vaccines"][0]
    assert v["member"] == "Sonic"
    assert v["date"] == today_s
    assert v["status"] == "today"
    assert "6 trong 1 mũi 4" in v["name"]
    assert any(a["level"] == "urgent" and "6 trong 1 mũi 4" in a["title"] for a in res["actions"])

