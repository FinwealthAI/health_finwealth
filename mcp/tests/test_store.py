"""Kho hồ sơ: chỉ mục FHIR, truy vấn, tách theo tài khoản, đăng nhập, chuyển dữ liệu
và chạy trọn giao diện web trên kho riêng."""
import asyncio
import json
import time

import pytest

from health_finwealth import errors, ledger
from health_finwealth.records import HealthRecords
from health_finwealth.store import fhir_index, users
from health_finwealth.store.local import LocalStore, StoreError

run = asyncio.run


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha_a", "matkhau-a1", role="admin", full_name="Nhà A")
        users.create(conn, "nha_b", "matkhau-b1")
    return tmp_path / "family.db"


def bundle(*resources, full_urls=True):
    return json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": f"urn:uuid:{r['id']}" if full_urls and r.get("id") else None, "resource": r} for r in resources]},
        ensure_ascii=False).encode()


PATIENT = {"resourceType": "Patient", "id": "pat1", "name": [{"text": "Nguyễn Văn Bình"}], "birthDate": "1960-03-05"}


def obs(rid, day, value, code="14749-6"):
    return {"resourceType": "Observation", "id": rid, "code": {"text": "Glucose", "coding": [{"code": code}]},
            "valueQuantity": {"value": value, "unit": "mmol/L"}, "effectiveDateTime": day,
            "subject": {"reference": "urn:uuid:pat1"}}


# ------------------------------------------------------------------ chỉ mục
def test_sort_date_per_type_and_partial_dates():
    assert fhir_index.sort_date({"resourceType": "Encounter", "period": {"start": "2026-11-12T08:30:00+07:00"}}) \
        == "2026-11-12T08:30:00+07:00"                                          # giữ múi giờ, không đổi ngày
    assert fhir_index.sort_date({"resourceType": "Condition", "recordedDate": "2024"}) == "2024-01-01"
    assert fhir_index.sort_date({"resourceType": "Immunization", "occurrenceDateTime": "2025-03"}) == "2025-03-01"
    assert fhir_index.sort_date({"resourceType": "MedicationRequest", "authoredOn": "2026-11-12"}) == "2026-11-12"
    assert fhir_index.sort_date({"resourceType": "Observation", "effectiveDateTime": "12/11/2026"}) is None
    assert fhir_index.sort_date({"resourceType": "Patient", "birthDate": "1960-03-05"}) is None
    assert fhir_index.sort_date({"resourceType": "Weird", "date": "2026-01-02"}) == "2026-01-02"
    assert fhir_index.sort_title(PATIENT) == "Nguyễn Văn Bình"
    assert fhir_index.sort_title(obs("o", "2026-01-01", 5)) == "Glucose"


def test_parse_bundle_ids_formats_and_errors():
    items = fhir_index.parse_bundle(json.dumps({"resourceType": "Bundle", "entry": [
        {"fullUrl": "urn:uuid:abc", "resource": {"resourceType": "Encounter"}},              # id lấy từ urn:uuid
        {"fullUrl": "https://x/fhir/Observation/o9", "resource": {"resourceType": "Observation"}},
        {"resource": {"resourceType": "Condition"}},                                          # sinh id mới
        {"resource": {"resourceType": "Encounter", "id": "abc", "status": "finished"}},       # trùng → bản sau thắng
    ]}))
    by = {(i["type"], i["id"]): i for i in items}
    assert ("Observation", "o9") in by and by[("Encounter", "abc")]["raw"]["status"] == "finished"
    assert len(items) == 3 and all(i["raw"]["id"] == i["id"] for i in items)
    assert [i["id"] for i in fhir_index.parse_bundle(json.dumps(PATIENT))] == ["pat1"]       # một resource lẻ
    nd = "\n".join(json.dumps(obs(f"o{i}", "2026-01-01", i)) for i in range(3))
    assert len(fhir_index.parse_bundle(nd)) == 3                                             # NDJSON
    for bad in ["", "<Bundle/>", "{not json", "[1, 2]", json.dumps({"resourceType": "Bundle", "entry": []})]:
        with pytest.raises(fhir_index.BundleError):
            fhir_index.parse_bundle(bad)


# ------------------------------------------------------------------ truy vấn
def test_upload_query_order_filters_and_paging(db):
    a = LocalStore("nha_a")
    res = run(a.upload_bundle(bundle(PATIENT, obs("o1", "2026-01-10", 7.0), obs("o2", "2026-03-31T15:00:00+07:00", 8.0),
                                     obs("o3", "2026-06-01", 9.0), {"resourceType": "Observation", "id": "o4"})))
    sid = res["source_id"]
    assert res["TotalResources"] == 5 and "Observation/o1" in res["UpdatedResources"]
    rows = run(a.query_all("Observation"))
    assert [r["source_resource_id"] for r in rows] == ["o3", "o2", "o1", "o4"]               # mới → cũ, không ngày xếp cuối
    assert rows[0]["resource_raw"]["valueQuantity"]["value"] == 9.0 and rows[0]["source_id"] == sid
    le = run(a.query_all("Observation", {"source_id": sid, "date": ["ge2026-01-10", "le2026-03-31"]}))
    assert [r["source_resource_id"] for r in le] == ["o2", "o1"]                              # 'le' gồm cả 15h ngày 31/3
    assert [r["source_resource_id"] for r in run(a.query("Observation", limit=2, offset=1))] == ["o2", "o1"]
    assert run(a.query_all("Observation", {"source_id": "khac"})) == []
    with pytest.raises(StoreError):
        run(a.query("Observation", {"code": "14749-6"}))                                     # điều kiện lạ → báo, không lờ đi
    with pytest.raises(ValueError):
        run(a.query("Observation", {"date": "ge12/11/2026"}))
    assert run(a.get_resource(sid, "o2"))["resource_raw"]["id"] == "o2"
    assert run(a.get_resource(sid, "khong-co")) == {}


def test_same_day_records_keep_document_order(db):
    """Chẩn đoán chính ghi trước trên phiếu phải hiện trước — không xếp theo id ngẫu nhiên."""
    names = ["Đái tháo đường type 2", "Rối loạn lipid máu", "Tăng huyết áp", "Gút"]
    conds = [{"resourceType": "Condition", "id": rid, "code": {"text": n}, "recordedDate": "2026-11-12"}
             for rid, n in zip(["z9", "a1", "m5", "b2"], names)]
    a = LocalStore("nha_a")
    run(a.upload_bundle(bundle(*conds)))
    assert [r["resource_raw"]["code"]["text"] for r in run(a.query_all("Condition"))] == names


def test_accounts_are_isolated_and_delete_cascades(db):
    a, b = LocalStore("nha_a"), LocalStore("nha_b")
    sid = run(a.upload_bundle(bundle(PATIENT, obs("o1", "2026-01-10", 7.0))))["source_id"]
    assert run(b.query_all("Observation")) == [] and run(b.list_sources()) == []
    assert run(b.get_resource(sid, "o1")) == {}
    for call in (b.source_summary(sid), b.delete_source(sid)):
        with pytest.raises(StoreError):
            run(call)
    sm = run(a.source_summary(sid))
    assert {c["resource_type"]: c["count"] for c in sm["resource_type_counts"]} == {"Patient": 1, "Observation": 1}
    assert sm["patient"]["resource_raw"]["birthDate"] == "1960-03-05"
    assert run(a.delete_source(sid)) == {"deleted_resources": 2}
    with ledger.connect() as conn:
        assert conn.execute("SELECT count(*) FROM fhir_resource").fetchone()[0] == 0          # xoá nguồn → xoá bản ghi
    run(a.aclose())
    run(b.aclose())


def test_users_admin_only_management(db):
    a, b = LocalStore("nha_a"), LocalStore("nha_b")
    assert run(a.me())["role"] == "admin" and run(b.me())["role"] == "user"
    assert [u["username"] for u in run(a.list_users())] == ["nha_a", "nha_b"]
    assert all("password_hash" not in u for u in run(a.list_users()))
    with pytest.raises(StoreError):
        run(b.list_users())
    with pytest.raises(StoreError):
        run(b.create_user(username="x1", password="12345678", full_name="", role="admin"))
    run(a.create_user(username="ong_ba", password="12345678", full_name="Ông bà", role="user"))
    with pytest.raises(StoreError):
        run(a.create_user(username="ong_ba", password="12345678", full_name="", role="user"))   # trùng
    with pytest.raises(StoreError):
        run(LocalStore("").query_all("Patient"))                                                # chưa gắn tài khoản


def test_password_hashing_and_validation(db):
    h = users.hash_password("bí-mật-123")
    assert h.startswith("scrypt$") and users.verify_password("bí-mật-123", h) and not users.verify_password("sai", h)
    assert users.hash_password("x" * 8) != users.hash_password("x" * 8)                       # muối ngẫu nhiên
    assert not users.verify_password("x", "rác")
    with ledger.connect() as conn:
        assert users.authenticate(conn, "nha_a", "matkhau-a1")["username"] == "nha_a"
        assert users.authenticate(conn, "nha_a", "sai-mat-khau") is None
        assert users.authenticate(conn, "khong_co", "matkhau-a1") is None
        for bad_name in ("a", "có dấu", "a b", "-abc"):
            with pytest.raises(ValueError):
                users.create(conn, bad_name, "12345678")
        with pytest.raises(ValueError):
            users.create(conn, "ngan", "1234567")                                               # < 8 ký tự
        users.set_password(conn, "nha_b", "mat-khau-moi")
        assert users.authenticate(conn, "nha_b", "mat-khau-moi")


# ------------------------------------------------------------------ dùng cho nghiệp vụ hiện có
def test_health_records_and_import_commit_on_local_store(db, tmp_path, monkeypatch):
    from health_finwealth.vn_import import importer
    from health_finwealth.vn_import.schema import ExtractedDocument
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    store = LocalStore("nha_a")
    doc = ExtractedDocument.model_validate({
        "document_kind": "xet_nghiem", "document_date": "2026-11-12", "facility": "BV A",
        "patient": {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"},
        "lab_results": [{"name": "Glucose (lúc đói)", "value": "8,4", "unit": "mmol/L", "reference_range": "3,9 - 6,4"}]})
    member = {"name": "Nguyễn Văn Bình", "birth_date": "1960-03-05", "gender": "male"}
    draft = importer.create_draft(doc, member, [], mode="tay", owner="nha_a")
    out = run(importer.commit(store, draft["id"], owner="nha_a"))
    assert out["resources_sent"] >= 3
    records = HealthRecords(store)
    members = run(records.members())
    assert [m["name"] for m in members] == ["Nguyễn Văn Bình"]
    trend = run(records.lab_trend(members[0]["id"], "glucose"))
    assert trend["series"][0]["points"][0]["date"] == "2026-11-12"
    assert run(HealthRecords(LocalStore("nha_b")).members()) == []                              # nhà khác không thấy


# ------------------------------------------------------------------ mã hoá
def test_db_key_without_sqlcipher_fails_loudly(tmp_path, monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_sqlcipher(name, *a, **kw):
        if name.startswith("sqlcipher3"):
            raise ImportError(name)
        return real_import(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", no_sqlcipher)
    monkeypatch.setenv("HF_DB_KEY", "k" * 32)
    with pytest.raises(errors.DatabaseLocked, match="sqlcipher3-binary"):
        ledger.open_db(tmp_path / "x.db")                                    # có khoá mà thiếu thư viện → KHÔNG lặng lẽ ghi rõ


def test_encrypted_db_needs_the_right_key(tmp_path, monkeypatch):
    pytest.importorskip("sqlcipher3")
    path = tmp_path / "enc.db"
    monkeypatch.setenv("HF_DB_KEY", "khoa-dung-" + "x" * 20)
    with ledger.connect(path) as conn:
        users.create(conn, "nha_a", "matkhau-a1")
    assert b"nha_a" not in path.read_bytes() and not path.read_bytes().startswith(b"SQLite format 3")
    monkeypatch.setenv("HF_DB_KEY", "khoa-sai-" + "x" * 20)
    with pytest.raises(errors.DatabaseLocked):
        ledger.open_db(path)
    monkeypatch.delenv("HF_DB_KEY")
    with pytest.raises(errors.DatabaseLocked):
        ledger.open_db(path)


# ------------------------------------------------------------------ cả giao diện chạy trên kho riêng
def test_web_app_end_to_end_on_local_store(db, tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod, auth
    from health_finwealth.vn_import import importer
    monkeypatch.setattr(importer, "DRAFT_DIR", tmp_path / "drafts")
    settings = Settings(http_host="testserver", http_port=80, mcp_auth_token="tok", allowed_hosts=["testserver"], mcp_owner="nha_a")
    enc = {"resourceType": "Encounter", "id": "e1", "period": {"start": "2026-11-12"}, "serviceProvider": {"display": "BV A"},
           "participant": [{"individual": {"reference": "urn:uuid:p1", "display": "BS. An"}}]}
    prac = {"resourceType": "Practitioner", "id": "p1", "name": [{"text": "BS. Nguyễn Văn An"}]}
    sid = run(LocalStore("nha_a").upload_bundle(bundle(PATIENT, enc, prac, obs("o1", "2026-05-02", 7.2),
                                                       obs("o2", "2026-11-12", 8.4))))["source_id"]
    client = TestClient(appmod.build(settings), base_url="http://testserver")
    r = client.post("/dang-nhap", data={"username": "nha_a", "password": "sai-mat-khau"}, follow_redirects=False)
    assert r.status_code == 200 and "Sai tên đăng nhập" in r.text
    r = client.post("/dang-nhap", data={"username": "nha_a", "password": "matkhau-a1"}, follow_redirects=False)
    assert r.status_code == 303 and auth.COOKIE in r.cookies
    mid = run(HealthRecords(LocalStore("nha_a")).members())[0]["id"]
    for url in ["/", f"/thanh-vien/{mid}", f"/thanh-vien/{mid}/tien-su", f"/thanh-vien/{mid}/xet-nghiem",
                f"/thanh-vien/{mid}/xet-nghiem/14749-6", f"/thanh-vien/{mid}/dong-thoi-gian", "/bac-si", "/nhap-phieu",
                f"/nguon/{sid}", f"/ban-ghi/{sid}/o2", f"/ban-ghi/{sid}/e1", "/nguoi-dung", "/khac", "/nhac-thuoc"]:
        resp = client.get(url, follow_redirects=False)
        assert resp.status_code == 200, (url, resp.status_code, resp.text[:300])
    up = client.post("/nhap-phieu", files={"files": ("them.json", bundle(obs("o9", "2026-11-18", 6.0)), "application/json")},
                     follow_redirects=False)
    assert up.status_code == 303 and len(run(LocalStore("nha_a").list_sources())) == 2
    old = client.get("/nguon", follow_redirects=False)                      # đường dẫn cũ chuyển về trang Nhập hồ sơ
    assert old.status_code == 303 and old.headers["location"].startswith("/nhap-phieu")
    mixed = client.post("/nhap-phieu", data={"member": "__new__", "new_name": "X"}, follow_redirects=False,
                        files=[("files", ("a.json", bundle(obs("o8", "2026-11-18", 5.0)), "application/json")),
                               ("files", ("b.pdf", b"%PDF-1.4 x", "application/pdf"))])
    assert mixed.status_code == 400 and "một loại" in mixed.text and len(run(LocalStore("nha_a").list_sources())) == 2
    r = client.post("/nguoi-dung", data={"username": "chau", "password": "12345678", "password2": "12345678",
                                         "full_name": "Cháu"}, follow_redirects=False)
    assert r.status_code == 303 and any(u["username"] == "chau" for u in run(LocalStore("nha_a").list_users()))
