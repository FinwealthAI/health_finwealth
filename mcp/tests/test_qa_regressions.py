"""Hồi quy cho các lỗi do đợt QA toàn bộ tính năng tìm ra (B1–B16)."""
import asyncio
import json
import time

import pytest

from health_finwealth import ledger, names
from health_finwealth.records import HealthRecords
from health_finwealth.store import fhir_index, users
from health_finwealth.store.local import LocalStore, StoreError
from health_finwealth.vn_import import importer
from health_finwealth.web import practitioners, reminders, watch
from health_finwealth.labvalues import number, parse_range
from health_finwealth.web.health_view import is_flagged

run = asyncio.run
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    return tmp_path


def _claim_for(conn, owner, insurer="BH Hàng Xóm", paid="777.000"):
    ledger.upsert_coverage(conn, owner=owner, member_name="Lê Văn Tư", birth_date="1970-01-01", kind="tu_nhan",
                           insurer=insurer, valid_from="2026-01-01", valid_to="2026-12-31", claim_deadline_days=30)
    return ledger.record_document(conn, draft_id=f"d-{owner}", member={"name": "Lê Văn Tư", "birth_date": "1970-01-01",
                                  "owner": owner}, doc_date="2026-11-12", kind="hoa_don", facility="BV A", encounter_id=None,
                                  files=[], billing={"invoice_number": "HD1", "patient_paid": paid})


def test_b1_underscore_in_username_does_not_leak_other_accounts_claims(db):
    with ledger.connect() as conn:
        cid = _claim_for(conn, "qaxb")["claim_id"]
        assert cid and ledger.claims(conn, owner="qaxb")
        assert ledger.claims(conn, owner="qa_b") == [] and ledger.claims(conn, owner="qa%") == []   # '_' / '%' không là đại diện
        assert ledger.coverages(conn, owner="qa_b") == []
        assert ledger.money_summary(conn, 2026, owner="qa_b")["private_pending"] == 0
        with pytest.raises(ValueError):
            ledger.update_claim(conn, cid, owner="qa_b", status="tu_choi")
        with pytest.raises(ValueError):
            ledger.get_claim(conn, cid, owner="qa_b")
        assert ledger.get_claim(conn, cid, owner="qaxb")["status"] == "chua_nop"


def test_duplicate_invoice_is_not_claimed_twice(db):
    with ledger.connect() as conn:
        first = _claim_for(conn, "nha_a")
        again = ledger.record_document(conn, draft_id="d2", member={"name": "Lê Văn Tư", "birth_date": "1970-01-01",
                                       "owner": "nha_a"}, doc_date="2026-11-12", kind="hoa_don", facility="BV A",
                                       encounter_id=None, files=[], billing={"invoice_number": "HD1", "patient_paid": "777.000"})
        assert again["invoice_id"] is None
        assert ledger.get_claim(conn, first["claim_id"], owner="nha_a")["amount_claimed"] == 777000


@pytest.mark.parametrize("text,expect", [("3.9-6.4", (3.9, 6.4)), ("3,9-6,4", (3.9, 6.4)), ("70-110", (70.0, 110.0)),
                                         ("4,0–6,5", (4.0, 6.5)), ("< 5,2", (None, 5.2)), ("> 90", (90.0, None)),
                                         ("-2 - 2", (-2.0, 2.0)), ("Âm tính", (None, None))])
def test_b2_hyphenated_reference_ranges(text, expect):
    assert parse_range(text) == expect


def test_b2_b3_status_and_flags_use_reference_range_without_interpretation():
    ok = {"value": {"value": 5.0, "unit": "mmol/L"}, "reference_range": "3.9-6.4"}
    high = {"value": {"value": 9.8, "unit": "mmol/L"}, "reference_range": "3,9 - 6,4"}
    assert watch.assess("Đường huyết", ok, number(ok["value"]), ok["reference_range"])["status"] == "normal"
    assert not is_flagged(ok) and is_flagged(high)
    assert not is_flagged({**high, "interpretation": "N"})        # đánh giá trên phiếu vẫn được ưu tiên
    assert is_flagged({**ok, "interpretation": "H"})


def test_b2b_malformed_person_record_does_not_break_the_account(db):
    with ledger.connect() as conn:
        users.create(conn, "nha_a", "matkhau-a1")
    s = LocalStore("nha_a")
    run(s.upload_bundle(json.dumps({"resourceType": "Patient", "id": "p1", "name": "chuoi", "birthDate": 19600305}).encode()))
    run(s.upload_bundle(json.dumps({"resourceType": "Practitioner", "id": "d1", "name": {"text": "BS An"},
                                    "telecom": "0901", "qualification": "x"}).encode()))
    members = run(HealthRecords(s).members())
    assert [(m["name"], m["birth_date"]) for m in members] == [("chuoi", None)]
    g = practitioners.build_directory(run(s.query_all("Practitioner")), {}, [])
    assert g[0]["name"] == "BS An"
    with pytest.raises(StoreError, match="nhị phân"):
        run(s.upload_bundle(PNG))


def test_b16_vietnamese_names_family_first_western_given_first():
    assert names.best_name([{"family": "Trần", "given": ["Thị", "Hoa"]}]) == "Trần Thị Hoa"
    assert names.best_name([{"family": "Nguyen", "given": ["Van", "An"]}]) == "Nguyen Van An"   # họ VN không dấu
    assert names.best_name([{"family": "Blick895", "given": ["Britt177"]}]) == "Britt177 Blick895"
    assert names.best_name([{"use": "old", "text": "Cũ"}, {"use": "official", "text": "Mới"}]) == "Mới"
    assert names.best_name("chuoi") == "chuoi" and names.best_name(42) == "" and names.best_name([None, 5]) == ""


def test_b4_duplicate_file_warning_is_per_account(db, tmp_path):
    from health_finwealth.vn_import.schema import ExtractedDocument, PatientOnDocument
    img = tmp_path / "lab.png"
    img.write_bytes(PNG)
    importer._ensure_dir()
    importer._write_private(importer.DRAFT_DIR / "imported.json",
                            {f"nha_a:{importer._sha256([img])}": {"committed_at": "2026-11-19", "member": "Bí Mật A",
                                                                   "draft_id": "x"}})
    doc = ExtractedDocument(document_kind="khac", patient=PatientOnDocument(name="Người B"))
    b = importer.create_draft(doc, {"name": "Người B"}, [img], mode="tay", owner="nha_b")
    assert not any("ĐÃ được nhập" in w["message"] for w in b["warnings"])              # không lộ "Bí Mật A" cho nhà B
    a = importer.create_draft(doc, {"name": "Người A"}, [img], mode="tay", owner="nha_a")
    assert any("ĐÃ được nhập" in w["message"] for w in a["warnings"])


def test_b6_import_only_accepts_real_images_and_pdfs(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MCP_AUTH_TOKEN=bimat")
    fake = tmp_path / "anh.jpg"
    fake.write_text("SECRET=abc")                                                          # đổi đuôi không qua được
    good = tmp_path / "phieu.png"
    good.write_bytes(PNG)
    pdf = tmp_path / "kq.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%...")
    for bad in (env, fake, tmp_path / "x.txt"):
        if not bad.exists():
            bad.write_text("x")
        with pytest.raises(importer.ImportFailed):
            importer.check_files([str(bad)])
    assert importer.check_files([str(good), str(pdf)]) == [good.resolve(), pdf.resolve()]


def test_b11_password_change_ends_sessions(db):
    from health_finwealth.web import auth
    with ledger.connect() as conn:
        users.create(conn, "nha_a", "matkhau-a1")
    sid, _ = auth._new_session("nha_a")
    assert auth.session(sid)
    with ledger.connect() as conn:
        users.set_password(conn, "nha_a", "mat-khau-moi")
    assert auth.session(sid) is None
    with ledger.connect() as conn:
        assert users.get(conn, "nha_a") and users.get(conn, "da_xoa") is None


def test_b12_new_card_with_existing_name_is_refused(db):
    with ledger.connect() as conn:
        practitioners.save_card(conn, "a", {"name": "Nguyễn Văn An", "specialty": "Nội tiết - ĐTĐ"})
        with pytest.raises(ValueError, match="Danh bạ đã có"):
            practitioners.save_card(conn, "a", {"name": "BS Nguyễn Văn An", "specialty": "GHI ĐÈ"})
        assert practitioners.load_cards(conn, "a")["nguyen van an"]["specialty"] == "Nội tiết - ĐTĐ"
        practitioners.save_card(conn, "a", {"name": "Nguyễn Văn An", "specialty": "Sửa"}, old_key="nguyen van an")
        assert practitioners.load_cards(conn, "a")["nguyen van an"]["specialty"] == "Sửa"     # sửa chính thẻ đó vẫn được


def test_b13_b14_impossible_or_out_of_range_dates_rejected(db):
    from datetime import date, timedelta
    today = date.today()
    with ledger.connect() as conn:
        rid = reminders.create(conn, owner="a", member={"name": "X"}, med_name="M", times=["08:00"],
                               start=(today - timedelta(days=3)).isoformat(), end=None)
        for bad in ("2026-02-30", (today + timedelta(days=1)).isoformat(), (today - timedelta(days=10)).isoformat()):
            with pytest.raises(ValueError):
                reminders.set_taken(conn, rid, "a", bad, "08:00", True)
        reminders.set_taken(conn, rid, "a", today.isoformat(), "08:00", True)
        for bad in ("31/12/2026", "2026-13-01"):
            with pytest.raises(ValueError, match="không hợp lệ"):
                ledger.upsert_coverage(conn, owner="a", member_name="X", birth_date=None, kind="bhyt", insurer="BHXH",
                                       valid_from=bad)


def test_web_security_fixes_end_to_end(db):
    """B5 tệp bản nháp chạy được script, B8 chuyển hướng mở, B11 phiên của tài khoản đã xoá, chọn 'none' trên trang soát."""
    from starlette.testclient import TestClient

    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod, auth
    with ledger.connect() as conn:
        users.create(conn, "nha_a", "matkhau-a1", role="admin")
        cid = _claim_for(conn, "nha_a")["claim_id"]
    settings = Settings(http_host="testserver", http_port=80,
                        mcp_auth_token="t", allowed_hosts=["testserver"], mcp_owner="nha_a")
    c = TestClient(appmod.build(settings), base_url="http://testserver")
    c.post("/dang-nhap", data={"username": "nha_a", "password": "matkhau-a1"})
    r = c.post("/nhap-phieu", data={"member": "__new__", "new_name": "Trần Mai", "ai": "none"},
               files={"files": ("x.html", b"<script>alert(1)</script>", "text/html")}, follow_redirects=False)
    assert r.status_code == 400 and "không phải ảnh hoặc PDF" in r.text                  # HTML/SVG/.txt không được nhận
    r = c.post("/nhap-phieu", data={"member": "__new__", "new_name": "Trần Mai", "ai": "none"},
               files={"files": ("p.png", PNG, "image/png")}, follow_redirects=False)
    did = r.headers["location"].rsplit("/", 1)[-1]
    f = c.get(f"/nhap-phieu/{did}/tep/0")
    assert f.headers["content-type"] == "image/png" and f.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in f.headers["content-security-policy"]
    r = c.post(f"/nhap-phieu/{did}", data={"action": "ai", "ai": "none"})
    assert r.status_code == 200 and "Chọn một AI" in r.text
    # gõ nhầm tên người mới lúc tạo bản nháp → sửa được ngay trên trang soát, hết cảnh báo lệch tên
    r = c.post(f"/nhap-phieu/{did}", data={"action": "save", "member.name": "Trần Thị Mai", "member.birth_date": "1961-04-21",
                                           "member.gender": "female", "patient.name": "Trần Thị Mai",
                                           "patient.birth_date": "1961-04-21", "patient.gender": "female"},
               follow_redirects=False)
    assert r.status_code in (200, 303), r.text[:300]
    from health_finwealth.vn_import import importer as _imp
    d = _imp.load_draft(did, "nha_a")
    assert d["member"]["name"] == "Trần Thị Mai" and d["member"]["birth_date"] == "1961-04-21"
    assert not [w for w in d["warnings"] if w["level"] == "nghiem_trong" and "KHÁC" in w["message"]]
    r = c.post(f"/boi-thuong/{cid}", data={"status": "da_nop", "back": "//evil.com"}, follow_redirects=False)
    assert r.headers["location"] == "/boi-thuong"
    assert c.get("/boi-thuong?nam=abc").status_code == 200
    with ledger.connect() as conn:
        conn.execute("DELETE FROM app_user WHERE username='nha_a'")
    assert c.get("/", follow_redirects=False).status_code == 303                         # tài khoản bị xoá → hết phiên
    assert auth.COOKIE


def test_user_changes_own_password(db):
    """Tự đổi mật khẩu: phải đúng mật khẩu cũ; đổi xong thiết bị khác bị đăng xuất, trình duyệt này vẫn đăng nhập."""
    from starlette.testclient import TestClient

    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    with ledger.connect() as conn:
        users.create(conn, "nha_b", "matkhau-cu1")
    settings = Settings(http_host="testserver", http_port=80,
                        mcp_auth_token="t", allowed_hosts=["testserver"], mcp_owner="nha_b")
    app = appmod.build(settings)
    me, other = TestClient(app, base_url="http://testserver"), TestClient(app, base_url="http://testserver")
    for c in (me, other):
        c.post("/dang-nhap", data={"username": "nha_b", "password": "matkhau-cu1"})
    assert "Đổi mật khẩu" in me.get("/khac").text and me.get("/doi-mat-khau").status_code == 200

    def change(cur, new, new2=None):
        return me.post("/doi-mat-khau", data={"current": cur, "password": new, "password2": new2 or new},
                       follow_redirects=False)

    r = change("sai-mat-khau", "matkhau-moi2")
    assert r.status_code == 400 and "hiện tại không đúng" in r.text
    assert "không khớp" in change("matkhau-cu1", "matkhau-moi2", "matkhau-moi3").text
    assert "ít nhất 8" in change("matkhau-cu1", "ngan").text
    assert "phải khác" in change("matkhau-cu1", "matkhau-cu1").text
    with ledger.connect() as conn:                       # thử sai không đổi gì
        assert users.authenticate(conn, "nha_b", "matkhau-cu1")

    r = change("matkhau-cu1", "matkhau-moi2")
    assert r.status_code == 303 and r.headers["location"] == "/doi-mat-khau?xong=1"
    assert "Đã đổi mật khẩu" in me.get("/doi-mat-khau?xong=1").text      # trình duyệt này còn phiên mới
    assert other.get("/khac", follow_redirects=False).status_code == 303  # thiết bị khác bị đăng xuất
    with ledger.connect() as conn:
        assert users.authenticate(conn, "nha_b", "matkhau-moi2") and not users.authenticate(conn, "nha_b", "matkhau-cu1")
    # POST từ trang khác bị chặn
    assert me.post("/doi-mat-khau", data={"current": "matkhau-moi2", "password": "x" * 9, "password2": "x" * 9},
                   headers={"origin": "http://evil.com"}).status_code == 403


def test_save_uploads_validates_before_writing(db):
    """File gửi kèm qua MCP: chỉ ảnh/PDF thật, tên file không thoát khỏi thư mục upload, quyền 600."""
    with pytest.raises(importer.ImportFailed, match="không phải ảnh"):
        importer.save_uploads([("ok.png", PNG), ("x.png", b"<script>alert(1)</script>")])
    assert not (db / "files").exists() or not any((db / "files").iterdir())     # lỗi ở file 2 → không ghi file nào
    with pytest.raises(importer.ImportFailed, match="Tối đa"):
        importer.save_uploads([("a.png", PNG)] * (importer.MAX_UPLOAD_FILES + 1))
    [p] = importer.save_uploads([("../../etc/phiếu 1.png", PNG)])
    assert p.parent.parent == db / "files" and p.name == "01-phiếu1.png"
    assert p.read_bytes() == PNG and (p.stat().st_mode & 0o777) == 0o600


def test_mcp_prepare_import_accepts_uploaded_files(db):
    import base64

    from health_finwealth.config import Settings
    from health_finwealth.server import build_server
    with ledger.connect() as conn:
        users.create(conn, "nha_c", "matkhau-c1")
    mcp = build_server(Settings(http_host="testserver", http_port=80, mcp_auth_token="t", mcp_owner="nha_c"))
    doc = {"document_kind": "xet_nghiem", "document_date": "2026-11-12",
           "patient": {"name": "Trần Thị Mai", "birth_date": "1961-04-21", "gender": "female"},
           "lab_results": [{"name": "Glucose", "value": "5,1", "unit": "mmol/L"}]}
    new = {"name": "Trần Thị Mai", "birth_date": "1961-04-21", "gender": "female"}

    def call(**kw):
        res = run(mcp.call_tool("prepare_import", {"document": doc, "new_member": new, **kw}))
        return json.loads(res.content[0].text)

    bad = call(upload_files=[{"name": "p.png", "content_base64": "khong-phai-base64!!"}])
    assert "base64" in bad["error"]
    out = call(upload_files=[{"name": "p.png", "content_base64": base64.b64encode(PNG).decode()}])
    draft = importer.load_draft(out["draft_id"], "nha_c")
    assert len(draft["files"]) == 1 and open(draft["files"][0], "rb").read() == PNG
    done = run(importer.commit(LocalStore("nha_c"), out["draft_id"], owner="nha_c"))
    assert done["stored"] > 0
    with ledger.connect() as conn:
        raw = [json.loads(r["raw"]) for r in conn.execute("SELECT raw FROM fhir_resource WHERE resource_type='DocumentReference'")]
    assert any(c["attachment"].get("data") == base64.b64encode(PNG).decode() for d in raw for c in d.get("content", []))


def test_mcp_http_accepts_request_larger_than_4mib(db):
    """Vài trang siêu âm gửi kèm dạng base64 dễ vượt 4 MiB (mặc định của thư viện MCP) — server phải nhận."""
    import base64

    from starlette.testclient import TestClient

    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    with ledger.connect() as conn:
        users.create(conn, "nha_d", "matkhau-d1")
    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="t", allowed_hosts=["testserver"], mcp_owner="nha_d")
    big = PNG + b"\0" * (5 * 1024 * 1024)          # ~5 MB → ~6.7 MB base64
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "prepare_import", "arguments": {
        "document": {"document_kind": "chan_doan_hinh_anh", "document_date": "2026-11-12",
                     "patient": {"name": "Trần Thị Mai", "birth_date": "1961-04-21", "gender": "female"},
                     "imaging_or_procedures": [{"name": "Siêu âm", "conclusion": "Bình thường"}]},
        "new_member": {"name": "Trần Thị Mai", "birth_date": "1961-04-21", "gender": "female"},
        "upload_files": [{"name": "sa.png", "content_base64": base64.b64encode(big).decode()}]}}}
    with TestClient(appmod.build(settings), base_url="http://testserver") as c:   # 'with' chạy lifespan của MCP
        r = c.post("/mcp", json=body, headers={"Authorization": "Bearer t", "Accept": "application/json, text/event-stream"})
    assert r.status_code == 200, r.status_code
    out = json.loads(r.json()["result"]["content"][0]["text"])
    assert out.get("draft_id") and len(importer.load_draft(out["draft_id"], "nha_d")["files"]) == 1
