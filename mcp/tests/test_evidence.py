"""Chứng từ đi kèm câu trả lời MCP (evidence.py): mỗi mục lấy từ phiếu mang mã `evidence`, kết quả có `evidence_index`,
get_evidence mở nguyên văn dòng đã chép + tệp gốc (ảnh chỉ gửi khi được phép). Dữ liệu giả hoàn toàn."""
from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import replace

import pytest

from health_finwealth import evidence, ledger
from health_finwealth.config import Settings
from health_finwealth.server import build_server
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 3000).decode()   # đủ lớn để có bản nhẹ (lite.MIN_DATA)


def run(coro):
    return asyncio.run(coro)


def _call(mcp, name: str, **kw):
    return run(mcp.call_tool(name, kw))


def _json(res) -> dict:
    return json.loads(res.content[0].text)


def _bundle(*resources) -> bytes:
    return json.dumps({"resourceType": "Bundle", "type": "transaction",
                       "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in resources]},
                      ensure_ascii=False).encode()


@pytest.fixture
def family(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-1234", full_name="Chủ nhà", role="admin")
    store = LocalStore("nha")
    pat = {"reference": "urn:uuid:pat-a"}
    # phiếu 1: nhập từ ảnh (nhãn vn-import-*), có ảnh gốc
    res1 = run(store.upload_bundle(_bundle(
        {"resourceType": "Patient", "id": "pat-a", "name": [{"text": "Trần Thị Mẫu"}], "birthDate": "1990-01-02",
         "gender": "female"},
        {"resourceType": "Encounter", "id": "enc-a1", "subject": pat, "period": {"start": "2026-10-01"},
         "serviceProvider": {"display": "Phòng khám Giả Lập"}},
        {"resourceType": "Observation", "id": "obs-a1-glucose-0001", "subject": pat,
         "code": {"text": "Glucose", "coding": [{"code": "14749-6"}]},
         "valueQuantity": {"value": 6.1, "unit": "mmol/L"}, "referenceRange": [{"text": "3,9 - 6,4"}],
         "effectiveDateTime": "2026-10-01"},
        {"resourceType": "Condition", "id": "cond-a1", "subject": pat, "code": {"text": "Tiền đái tháo đường"},
         "clinicalStatus": {"coding": [{"code": "active"}]}, "recordedDate": "2026-10-01"},
        {"resourceType": "DocumentReference", "id": "doc-a1", "subject": pat, "status": "current",
         "type": {"text": "Phiếu kết quả xét nghiệm"}, "date": "2026-10-01T00:00:00+07:00",
         "content": [{"attachment": {"contentType": "image/png", "title": "phieu-xn.png", "data": PNG}}]},
    ), filename="vn-import-draft-a1.json"))
    with ledger.connect() as conn:
        ledger.record_document(conn, draft_id="draft-a1",
                               member={"name": "Trần Thị Mẫu", "birth_date": "1990-01-02", "owner": "nha"},
                               doc_date="2026-10-01", kind="xet_nghiem", facility="Phòng khám Giả Lập",
                               encounter_id="enc-a1", files=[], billing=None)
    # phiếu 2: tải bundle, không có tệp gốc
    res2 = run(store.upload_bundle(_bundle(
        {"resourceType": "Patient", "id": "pat-a", "name": [{"text": "Trần Thị Mẫu"}], "birthDate": "1990-01-02",
         "gender": "female"},
        {"resourceType": "Observation", "id": "obs-a2-glucose-0002", "subject": pat,
         "code": {"text": "Glucose", "coding": [{"code": "14749-6"}]},
         "valueQuantity": {"value": 5.4, "unit": "mmol/L"}, "effectiveDateTime": "2026-12-01"},
    )))
    return {"s1": res1["source_id"], "s2": res2["source_id"]}


def _settings(**kw) -> Settings:
    base = Settings(http_host="127.0.0.1", http_port=8765, mcp_auth_token="x", mcp_owner="nha", mcp_privacy_mode="off",
                    web_url="http://may-chu:8765")
    return replace(base, **kw)


def test_every_item_from_a_paper_carries_its_evidence_and_the_index_lists_the_paper(family):
    mcp = build_server(_settings())
    trend = _json(_call(mcp, "get_lab_trend", member="mau", test="glucose"))
    points = trend["series"][0]["points"]
    assert [p["evidence"] for p in points] == [evidence.ref(family["s1"], "obs-a1-glucose-0001"),
                                               evidence.ref(family["s2"], "obs-a2-glucose-0002")]
    docs = {d["doc"]: d for d in trend["evidence_index"]}
    paper = docs[family["s1"][:8]]
    assert paper["type"] == "Phiếu kết quả xét nghiệm" and paper["date"] == "2026-10-01"
    assert paper["facility"] == "Phòng khám Giả Lập"
    assert paper["files"][0]["name"] == "phieu-xn.png"
    assert paper["files"][0]["open"] == f"http://may-chu:8765/ban-ghi/{family['s1']}/doc-a1/tep/0"
    assert paper["open"] == f"http://may-chu:8765/nguon/{family['s1']}"
    no_file = docs[family["s2"][:8]]
    assert no_file["files"] == [] and "Không có ảnh/PDF gốc" in no_file["note"]
    assert "LUÔN dẫn chứng từ" in trend["evidence_note"]


def test_overview_records_and_lab_tests_are_cited(family):
    mcp = build_server(_settings())
    ov = _json(_call(mcp, "get_health_overview", member="mau"))
    assert ov["active_conditions"][0]["evidence"] == evidence.ref(family["s1"], "cond-a1")
    assert ov["latest_labs"][0]["evidence"] == evidence.ref(family["s2"], "obs-a2-glucose-0002")
    assert ov["recent_encounters"][0]["evidence"].startswith(family["s1"][:8] + "/")
    assert ov["evidence_index"]
    rec = _json(_call(mcp, "get_records", record_type="observations", member="mau"))
    assert all(i.get("evidence") for i in rec["results"][0]["items"])
    tests = _json(_call(mcp, "list_lab_tests", member="mau"))
    assert tests["tests"][0]["evidence"] == evidence.ref(family["s2"], "obs-a2-glucose-0002")   # lần đo mới nhất


def test_keyword_never_matches_the_evidence_code(family):
    mcp = build_server(_settings())
    rec = _json(_call(mcp, "get_records", record_type="observations", member="mau", keyword=family["s1"][:8]))
    assert rec["results"][0]["total"] == 0


def test_get_evidence_returns_the_line_as_recorded_and_the_whole_paper(family):
    mcp = build_server(_settings())
    code = evidence.ref(family["s1"], "obs-a1-glucose-0001")
    res = _call(mcp, "get_evidence", ref=code)
    info = _json(res)
    assert len(res.content) == 1                                       # không xin tệp → không gửi ảnh
    assert info["record"]["summary"]["value"] == {"value": 6.1, "unit": "mmol/L"}
    labels = {f["label"]: f["text"] for f in info["record"]["as_recorded"]}
    assert "6,1" in labels["Kết quả"] or "6.1" in labels["Kết quả"]
    assert "Người bệnh" not in labels                                  # không trả tên người bệnh / định danh
    assert info["document"]["type"] == "Phiếu kết quả xét nghiệm"
    assert {"observations", "conditions", "encounters"} <= set(info["document_content"])
    assert "Trần Thị Mẫu" not in json.dumps(info["document_content"], ensure_ascii=False)


def test_original_image_is_sent_only_when_asked_and_allowed(family):
    code = evidence.ref(family["s1"], "obs-a1-glucose-0001")
    res = _call(build_server(_settings()), "get_evidence", ref=code, include_file=True)
    assert len(res.content) == 2 and res.content[1].type == "image"
    assert res.content[1].data == PNG and res.content[1].mime_type == "image/png"
    assert _json(res)["file"]["name"] == "phieu-xn.png"

    # strict (đi lên AI đám mây): mặc định không gửi ảnh, chỉ link
    strict = _call(build_server(_settings(mcp_privacy_mode="strict")), "get_evidence", ref=code, include_file=True)
    assert len(strict.content) == 1 and "Không gửi ảnh/PDF gốc" in _json(strict)["file"]
    # chủ bật MCP_EVIDENCE_FILES=1 thì strict cũng gửi
    allowed = _call(build_server(_settings(mcp_privacy_mode="strict", mcp_evidence_files=True)), "get_evidence",
                    ref=code, include_file=True)
    assert len(allowed.content) == 2


def test_strict_mode_scrubs_names_inside_evidence(family):
    mcp = build_server(_settings(mcp_privacy_mode="strict", mcp_member_aliases={"Trần Thị Mẫu": "Mẹ"}))
    ov = json.dumps(_json(_call(mcp, "get_health_overview", member="Mẹ")), ensure_ascii=False)
    assert "Trần Thị Mẫu" not in ov and "evidence_index" in ov
    info = json.dumps(_json(_call(mcp, "get_evidence", ref=family["s1"][:8])), ensure_ascii=False)
    assert "Trần Thị Mẫu" not in info and "1990-01-02" not in info


def test_bad_or_unknown_code_is_a_clear_error(family):
    mcp = build_server(_settings())
    assert "không hợp lệ" in _json(_call(mcp, "get_evidence", ref="../etc"))["error"]
    assert "Không có phiếu" in _json(_call(mcp, "get_evidence", ref="ffffffff/abc"))["error"]


def test_nutrition_says_it_has_no_paper(family):
    mcp = build_server(_settings())
    nut = _json(_call(mcp, "get_nutrition", member="mau"))
    assert "Không có chứng từ y tế" in nut["evidence_note"]


def test_read_only_server_has_get_evidence():
    names = {t.name for t in run(build_server(_settings(), read_only=True).list_tools())}
    assert "get_evidence" in names


def test_evidence_files_setting_from_env(monkeypatch):
    monkeypatch.setattr("health_finwealth.config.load_env", lambda *a, **k: None)
    monkeypatch.delenv("MCP_EVIDENCE_FILES", raising=False)
    monkeypatch.setenv("HF_WEB_URL", "http://may-chu:8765/")
    s = Settings.from_env()
    assert s.mcp_evidence_files is None and evidence.file_allowed(s) is False    # strict mặc định: không gửi ảnh
    assert evidence.Evidence(None, s.web_url)._url("/nguon/x") == "http://may-chu:8765/nguon/x"
    monkeypatch.setenv("MCP_EVIDENCE_FILES", "1")
    assert evidence.file_allowed(Settings.from_env()) is True


def test_claim_points_to_its_invoice_paper(family):
    store = LocalStore("nha")
    pat = {"reference": "urn:uuid:pat-a"}
    res = run(store.upload_bundle(_bundle(
        {"resourceType": "Patient", "id": "pat-a", "name": [{"text": "Trần Thị Mẫu"}], "birthDate": "1990-01-02",
         "gender": "female"},
        {"resourceType": "DocumentReference", "id": "doc-hd", "subject": pat, "status": "current",
         "type": {"text": "Hoá đơn viện phí"}, "date": "2026-11-05T00:00:00+07:00",
         "content": [{"attachment": {"contentType": "image/png", "title": "hoa-don.png", "data": PNG}}]},
    ), filename="vn-import-draft-hd.json"))
    with ledger.connect() as conn:
        ledger.upsert_coverage(conn, owner="nha", member_name="Trần Thị Mẫu", birth_date="1990-01-02", kind="tu_nhan",
                               insurer="Bảo hiểm Giả", card_number="GIA-0001", annual_limit=10_000_000,
                               claim_deadline_days=30, valid_from="2026-01-01", valid_to="2026-12-31")
        out = ledger.record_document(conn, draft_id="draft-hd",
                                     member={"name": "Trần Thị Mẫu", "birth_date": "1990-01-02", "owner": "nha"},
                                     doc_date="2026-11-05", kind="hoa_don", facility="Phòng khám Giả Lập",
                                     encounter_id=None, files=[],
                                     billing={"total_amount": 500_000, "insurance_paid": 0, "patient_paid": 500_000})
    assert out.get("claim_id")
    claims = _json(_call(build_server(_settings()), "list_claims"))
    c = claims["claims"][0]
    assert c["evidence"] == res["source_id"][:8]
    assert c["open"] == f"http://may-chu:8765/boi-thuong/{out['claim_id']}"
    assert claims["evidence_index"][0]["files"][0]["name"] == "hoa-don.png"
    strict = _json(_call(build_server(_settings(mcp_privacy_mode="strict")), "list_claims"))
    assert strict["claims"][0]["evidence"] == res["source_id"][:8]
    assert "GIA-0001" not in json.dumps(strict, ensure_ascii=False)
