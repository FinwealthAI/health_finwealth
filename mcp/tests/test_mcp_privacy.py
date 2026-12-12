"""Kiểm thử lớp riêng tư MCP (MCP_PRIVACY_MODE=strict): bí danh, ẩn ngày sinh, cắt số thẻ/đường dẫn file,
quét & che PII trong văn bản tự do và tắt các tool nhập phiếu / ghi thẻ qua MCP."""
from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest

from health_finwealth import compact, ledger
from health_finwealth.config import Settings
from health_finwealth.mcp_privacy import PrivacyGuard
from health_finwealth.records import HealthRecords
from health_finwealth.server import build_server
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore


def run(coro):
    return asyncio.run(coro)


def _tool_names(mcp) -> set[str]:
    return {t.name for t in run(mcp.list_tools())}


def _call(mcp, name: str, **kw) -> dict:
    res = run(mcp.call_tool(name, kw))
    return json.loads(res.content[0].text)


def _bundle(*resources) -> bytes:
    return json.dumps(
        {"resourceType": "Bundle", "type": "transaction",
         "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in resources]},
        ensure_ascii=False,
    ).encode()


@pytest.fixture
def pii_family(tmp_path, monkeypatch):
    """Tạo DB tạm gồm 2 thành viên (người lớn + trẻ nhỏ) kèm nhiều PII trong ghi chú, thẻ BH và claim."""
    db_file = tmp_path / "family.db"
    monkeypatch.setattr(ledger, "DB_PATH", db_file)
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-1234", full_name="Chủ nhà", role="admin")

    store = LocalStore("nha")
    dad_ref = {"reference": "urn:uuid:pat-dad"}
    dad_bundle = _bundle(
        {"resourceType": "Patient", "id": "pat-dad", "name": [{"text": "Nguyễn Văn Hùng"}],
         "birthDate": "1985-04-12", "gender": "male"},
        {"resourceType": "Condition", "id": "cond-1", "subject": dad_ref,
         "code": {"text": "Tăng huyết áp", "coding": [{"code": "I10"}]},
         "clinicalStatus": {"coding": [{"code": "active"}]}, "recordedDate": "2026-11-12"},
        {"resourceType": "Observation", "id": "obs-glu", "subject": dad_ref,
         "code": {"text": "Glucose", "coding": [{"code": "14749-6"}]},
         "valueQuantity": {"value": 5.6, "unit": "mmol/L"},
         "referenceRange": [{"text": "3,9 - 6,4"}],
         "effectiveDateTime": "2026-11-12",
         "note": [{"text": "BN Nguyễn Văn Hùng (NS 12/04/1985) SĐT 0912.345.678"}]},
        {"resourceType": "Observation", "id": "obs-tsh", "subject": dad_ref,
         "code": {"text": "TSH", "coding": [{"code": "3016-3"}]},
         "valueQuantity": {"value": 0.345678901, "unit": "mIU/L"},
         "effectiveDateTime": "2026-11-12"},
        {"resourceType": "MedicationRequest", "id": "med-1", "subject": dad_ref, "status": "active",
         "authoredOn": "2026-11-12",
         "medicationCodeableConcept": {"text": "Amlodipin 5mg"},
         "dosageInstruction": [{"text": "1 viên sáng trong 30 ngày"}]},
        {"resourceType": "Encounter", "id": "enc-1", "subject": dad_ref,
         "period": {"start": "2026-11-12"},
         "serviceProvider": {"display": "Bệnh viện Đại học Y Dược"},
         "extension": compact.note_extensions({
             "situation": "Anh NGUYEN VAN HUNG đi khám định kỳ, địa chỉ: 123 Lê Lợi, Q1; email hung.nv@example.com",
             "symptoms": "Đau đầu nhẹ, liên hệ +84 987 654 321",
             "doctor_notes": "Bác sĩ dặn Văn Hùng uống thuốc đều, mang CCCD 079085012345 và thẻ DN4791234567890",
             "conclusion": "Tái khám 12/12/2026. Mã BN: BN-2026-99881. Hợp đồng HD-SECRET-999.",
         })},
        {"resourceType": "DocumentReference", "id": "doc-1", "subject": dad_ref,
         "date": "2026-11-12", "description": "Phieu kham Nguyen Van Hung 12/04/1985.pdf",
         "status": "current"},
    )
    run(store.upload_bundle(dad_bundle))

    kid_ref = {"reference": "urn:uuid:pat-kid"}
    kid_bundle = _bundle(
        {"resourceType": "Patient", "id": "pat-kid", "name": [{"text": "Nguyễn Minh Khang"}],
         "birthDate": "2024-06-10", "gender": "male"},
        {"resourceType": "Observation", "id": "obs-w", "subject": kid_ref,
         "category": [{"coding": [{"code": "vital-signs"}]}],
         "code": {"text": "Cân nặng", "coding": [{"code": "29463-7"}]},
         "valueQuantity": {"value": 12.5, "unit": "kg"},
         "effectiveDateTime": "2026-11-15"},
        {"resourceType": "Encounter", "id": "enc-kid", "subject": kid_ref,
         "period": {"start": "2026-11-15"},
         "serviceProvider": {"display": "Bệnh viện Nhi Đồng 1"},
         "extension": compact.note_extensions({"conclusion": "Bé Minh Khang tăng cân tốt, bình thường."})},
    )
    run(store.upload_bundle(kid_bundle))

    rec = HealthRecords(store)
    members = {m["name"]: m for m in run(rec.members())}
    dad = members["Nguyễn Văn Hùng"]
    kid = members["Nguyễn Minh Khang"]

    claim_file = tmp_path / "hoa-don-nguyen-van-hung.jpg"
    claim_file.write_bytes(b"\xff\xd8\xff\xd9")

    with ledger.connect() as conn:
        ledger.upsert_coverage(
            conn, owner="nha", member_name=dad["name"], birth_date=dad["birth_date"],
            kind="bhyt", insurer="BHYT", card_number="DN4791234567890",
            benefit_percent=80, primary_facility="BV Đa khoa Khu vực",
            valid_from="2026-01-01", valid_to="2026-12-31",
            note="Thẻ của Nguyễn Văn Hùng, SĐT 0912345678",
        )
        ledger.upsert_coverage(
            conn, owner="nha", member_name=dad["name"], birth_date=dad["birth_date"],
            kind="tu_nhan", insurer="Bảo Việt", card_number="HD-SECRET-999",
            annual_limit=50_000_000, claim_deadline_days=30,
            valid_from="2026-01-01", valid_to="2026-12-31",
        )
        res = ledger.record_document(
            conn, draft_id="d-claim-1",
            member={"name": dad["name"], "birth_date": dad["birth_date"], "owner": "nha"},
            doc_date="2026-11-12", kind="hoa_don", facility="Bệnh viện Đại học Y Dược",
            encounter_id=None, files=[str(claim_file)],
            billing={"total_amount": 2_000_000, "insurance_paid": 500_000, "patient_paid": 1_500_000},
        )
        ledger.update_claim(
            conn, res["claim_id"], owner="nha", status="da_nop",
            claim_number="CLM-2026-888777",
            note="Đã nộp cho Nguyễn Văn Hùng mã CLM-2026-888777 qua email hung.nv@example.com",
        )
    return {"dad": dad, "kid": kid, "claim_file": str(claim_file)}


# ------------------------------------------------------------------ cấu hình từ môi trường
def test_from_env_defaults_to_strict_privacy(monkeypatch):
    monkeypatch.delenv("MCP_PRIVACY_MODE", raising=False)
    monkeypatch.setenv("MCP_MEMBER_ALIASES", "abc12345=Bố, Nguyễn Thị Mai = Mẹ")
    monkeypatch.setenv("MCP_PRIVACY_HIDE_INSURANCE", "1")
    monkeypatch.setenv("MCP_PRIVACY_HIDE_FACILITY", "true")
    s = Settings.from_env()
    assert s.mcp_privacy_mode == "strict" and s.mcp_strict is True
    assert s.mcp_member_aliases == {"abc12345": "Bố", "Nguyễn Thị Mai": "Mẹ"}
    assert s.mcp_privacy_hide_insurance is True and s.mcp_privacy_hide_facility is True

    monkeypatch.setenv("MCP_PRIVACY_MODE", "off")
    assert Settings.from_env().mcp_strict is False

    monkeypatch.setenv("MCP_PRIVACY_MODE", "invalid_value")
    with pytest.raises(ValueError, match="MCP_PRIVACY_MODE"):
        Settings.from_env()


# ------------------------------------------------------------------ bước 1 + 3 + 4: ẩn danh, scrub, chặn tool
def test_strict_mode_hides_pii_and_blocks_import_and_write_card_tools(pii_family):
    dad = pii_family["dad"]
    kid = pii_family["kid"]
    settings = Settings(
        http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
        mcp_privacy_mode="strict",
        mcp_member_aliases={dad["id"]: "Bố", "Nguyễn Minh Khang": "Bé 1"},
    )
    mcp = build_server(settings)

    # Bước 4: không đăng ký các tool nhập ảnh/PDF và ghi số thẻ/claim
    tools = _tool_names(mcp)
    for blocked in ("prepare_import", "extract_document", "commit_import", "list_import_drafts",
                    "discard_import", "set_insurance", "update_claim"):
        assert blocked not in tools
    for kept in ("list_family_members", "get_health_overview", "get_records", "list_lab_tests",
                 "get_lab_trend", "get_nutrition", "set_nutrition", "list_insurance", "list_claims", "get_cost_summary"):
        assert kept in tools

    # Bước 1: list_family_members chỉ trả bí danh, id mờ, tuổi (trẻ nhỏ có age_months), không tên thật / ngày sinh / id sha1
    fam = _call(mcp, "list_family_members")
    raw_fam = json.dumps(fam, ensure_ascii=False)
    for secret in ("Nguyễn Văn Hùng", "Nguyễn Minh Khang", "1985-04-12", "2024-06-10", dad["id"], kid["id"]):
        assert secret not in raw_fam
    by_alias = {m["name"]: m for m in fam["members"]}
    assert set(by_alias) == {"Bố", "Bé 1"}
    assert by_alias["Bố"]["id"] == "p1" and "birth_date" not in by_alias["Bố"] and by_alias["Bố"]["age"] >= 40
    assert by_alias["Bé 1"]["id"] == "p2" and "birth_date" not in by_alias["Bé 1"] and by_alias["Bé 1"]["age_months"] >= 12

    # Đầu vào chỉ nhận bí danh / id mờ; từ chối tên thật và thông báo lỗi KHÔNG lộ tên thật
    err = _call(mcp, "get_health_overview", member="Nguyễn Văn Hùng")
    assert "error" in err
    assert "Nguyễn Văn Hùng" not in err["error"] and "Nguyễn Minh Khang" not in err["error"]
    assert "Bố (p1)" in err["error"] and "Bé 1 (p2)" in err["error"]

    # Bước 1 + 3: overview, records, lab_tests, lab_trend, nutrition đều dùng bí danh và quét sạch PII trong ghi chú
    ov = _call(mcp, "get_health_overview", member="bo")
    ov_text = json.dumps(ov, ensure_ascii=False)
    assert ov["member"]["name"] == "Bố" and ov["member"]["id"] == "p1" and "birth_date" not in ov["member"]
    for leaked in ("Nguyễn Văn Hùng", "NGUYEN VAN HUNG", "Văn Hùng", "1985-04-12", "12/04/1985",
                   "0912.345.678", "+84 987 654 321", "079085012345", "DN4791234567890",
                   "hung.nv@example.com", "123 Lê Lợi", "BN-2026-99881", "HD-SECRET-999", dad["id"]):
        assert leaked not in ov_text, f"Lọt PII trong overview: {leaked}"
    # Ngày khám, giá trị xét nghiệm, số thập phân 0.345678901 KHÔNG bị che nhầm
    assert "2026-11-12" in ov_text and "12/12/2026" in ov_text
    assert "5.6" in ov_text and "0.3457" in ov_text or "0.345678901" in ov_text
    assert "Tăng huyết áp" in ov_text and "Amlodipin 5mg" in ov_text

    # get_records (cả nhà) và documents (không lộ tên thật trong tên file / mô tả)
    recs = _call(mcp, "get_records", record_type="encounters")
    recs_text = json.dumps(recs, ensure_ascii=False)
    assert {r["member"] for r in recs["results"]} == {"Bố", "Bé 1"}
    assert "Nguyễn Văn Hùng" not in recs_text and "Minh Khang" not in recs_text
    assert "bình thường" in recs_text.lower()   # không che nhầm chữ lâm sàng

    docs = _call(mcp, "get_records", record_type="documents", member="Bố")
    docs_text = json.dumps(docs, ensure_ascii=False)
    assert "Nguyen Van Hung" not in docs_text and "12/04/1985" not in docs_text and "Bố" in docs_text

    # lab_tests & lab_trend
    tests = _call(mcp, "list_lab_tests", member="p1")
    assert tests["member"] == "Bố" and tests["member_id"] == "p1"
    trend = _call(mcp, "get_lab_trend", member="Bố", test="glucose")
    assert trend["member"] == "Bố" and trend["member_id"] == "p1" and trend["series"]
    no_hit = _call(mcp, "get_lab_trend", member="Bố", test="khong-ton-tai")
    assert no_hit["member"] == "Bố" and "Nguyễn Văn Hùng" not in json.dumps(no_hit, ensure_ascii=False)

    # nutrition đọc & ghi qua bí danh
    saved = _call(mcp, "set_nutrition", member="Bé 1", since="2026-11-26", main_meals=3,
                  note="Bé Nguyễn Minh Khang uống sữa đều, liên hệ 0912345678")
    assert saved["saved"] is True and saved["member"] == "Bé 1" and saved["member_id"] == "p2"
    nut = _call(mcp, "get_nutrition", member="p2")
    nut_text = json.dumps(nut, ensure_ascii=False)
    assert nut["member"] == "Bé 1" and nut["member_id"] == "p2"
    assert "Nguyễn Minh Khang" not in nut_text and "0912345678" not in nut_text


# ------------------------------------------------------------------ bước 2: bảo hiểm & bồi thường không lộ số thẻ / đường dẫn file
def test_insurance_and_claims_redaction_in_strict_and_off_modes(pii_family):
    dad = pii_family["dad"]
    strict_mcp = build_server(Settings(
        http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
        mcp_privacy_mode="strict", mcp_privacy_hide_facility=True,
        mcp_member_aliases={"Nguyễn Văn Hùng": "Bố"},
    ))
    covs = _call(strict_mcp, "list_insurance")
    covs_text = json.dumps(covs, ensure_ascii=False)
    assert len(covs["coverages"]) == 2
    for c in covs["coverages"]:
        assert "card_number" not in c and "member_key" not in c and "member_name" not in c
        assert c["has_card"] is True and c["member"] == "Bố" and c["member_id"] == "p1"
        if "primary_facility" in c:
            assert c["primary_facility"] == "[Cơ sở y tế]"
    for leaked in ("DN4791234567890", "HD-SECRET-999", "Nguyễn Văn Hùng", "0912345678", "BV Đa khoa Khu vực"):
        assert leaked not in covs_text

    claims = _call(strict_mcp, "list_claims", member="p1")
    claims_text = json.dumps(claims, ensure_ascii=False)
    assert len(claims["claims"]) == 1
    cl = claims["claims"][0]
    assert cl["member"] == "Bố" and cl["member_id"] == "p1"
    assert cl["file_count"] == 1 and cl["has_claim_number"] is True
    assert cl["facility"] == "[Cơ sở y tế]"
    for forbidden in ("claim_number", "member_key", "member_name", "files"):
        assert forbidden not in cl
    for leaked in ("CLM-2026-888777", "Nguyễn Văn Hùng", "hung.nv@example.com",
                   pii_family["claim_file"], "hoa-don-nguyen-van-hung", "Bệnh viện Đại học Y Dược"):
        assert leaked not in claims_text

    cost = _call(strict_mcp, "get_cost_summary", year=2026, member="Bố")
    assert cost["total_cost"] == 2_000_000 and cost["family_paid"] == 1_500_000

    # Ngay cả ở chế độ off: list_insurance vẫn KHÔNG trả card_number hay member_key (đúng README)
    off_mcp = build_server(Settings(
        http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
        mcp_privacy_mode="off",
    ))
    off_covs = _call(off_mcp, "list_insurance", member=dad["id"])
    off_text = json.dumps(off_covs, ensure_ascii=False)
    assert "DN4791234567890" not in off_text and "HD-SECRET-999" not in off_text
    assert all("card_number" not in c and "member_key" not in c and c["has_card"] is True for c in off_covs["coverages"])


# ------------------------------------------------------------------ tuỳ chọn ẩn hoàn toàn nhóm bảo hiểm
def test_strict_mode_can_hide_insurance_tools_completely(pii_family):
    mcp = build_server(Settings(
        http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha",
        mcp_privacy_mode="strict", mcp_privacy_hide_insurance=True,
    ))
    tools = _tool_names(mcp)
    for hidden in ("list_insurance", "list_claims", "get_cost_summary",
                   "set_insurance", "update_claim", "prepare_import", "extract_document"):
        assert hidden not in tools
    assert {"list_family_members", "get_health_overview", "get_records", "list_lab_tests", "get_lab_trend"} <= tools


# ------------------------------------------------------------------ kiểm tra trực tiếp bộ lọc regex PII
def test_pii_scrubber_preserves_clinical_numbers_and_catches_vn_patterns():
    g = PrivacyGuard(
        [{"id": "11111111", "name": "Trần Thị Hoa", "birth_date": "1990-02-05", "age": 36, "source_ids": ["s1"]}],
        custom_aliases={"11111111": "Mẹ"},
        known_secrets=["BV-POL-2026-0099"],
        today=date(2026, 12, 1),
    )
    sample = (
        "BN Trần Thị Hoa (TRAN THI HOA, sinh 5/2/1990, 1990-02-05) khám ngày 2026-11-20. "
        "TSH 0.345678901 mIU/L, Tiểu cầu 250.000 /µL, Glucose 5,6 mmol/L. "
        "CCCD 079090001234, BHYT GD-4-79-1234567890, SĐT 0909-123-456, "
        "HĐ BV-POL-2026-0099, email hoa@test.vn, Địa chỉ: 45 Nguyễn Huệ."
    )
    cleaned = g.scrub_text(sample)
    assert "Mẹ" in cleaned
    for secret in ("Trần Thị Hoa", "TRAN THI HOA", "5/2/1990", "1990-02-05",
                   "079090001234", "GD-4-79-1234567890", "0909-123-456",
                   "BV-POL-2026-0099", "hoa@test.vn", "45 Nguyễn Huệ"):
        assert secret not in cleaned
    # Giá trị y khoa và ngày khám giữ nguyên
    assert "2026-11-20" in cleaned
    assert "0.345678901" in cleaned
    assert "250.000" in cleaned
    assert "5,6 mmol/L" in cleaned


# ------------------------------------------------------------------ kiểm thử end-to-end qua HTTP /mcp
def test_mcp_http_strict_mode_end_to_end(pii_family):
    from starlette.testclient import TestClient

    from health_finwealth.web import app as appmod

    settings = Settings(
        http_host="testserver", http_port=80, mcp_auth_token="tok",
        allowed_hosts=["testserver"], mcp_owner="nha", mcp_privacy_mode="strict",
        mcp_member_aliases={"Nguyễn Văn Hùng": "Bố"},
    )
    headers = {"Authorization": "Bearer tok", "Accept": "application/json, text/event-stream"}
    with TestClient(appmod.build(settings), base_url="http://testserver") as c:
        r_list = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, headers=headers)
        assert r_list.status_code == 200
        names = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert "prepare_import" not in names and "list_family_members" in names

        r_call = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                      "params": {"name": "list_family_members", "arguments": {}}}, headers=headers)
        assert r_call.status_code == 200
        body = r_call.json()["result"]["content"][0]["text"]
        assert "Nguyễn Văn Hùng" not in body and "1985-04-12" not in body and '"Bố"' in body
