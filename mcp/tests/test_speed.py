"""Tốc độ app trên điện thoại: mở DB mã hoá không tính lại khoá mỗi lần (~190ms/lần, 3–4 lần mỗi trang), mỗi loại hồ
sơ của một người lấy bằng MỘT truy vấn, trang nén gzip, CSS/JS có phiên bản được giữ hẳn trong cache."""
import asyncio
import json
import time

import pytest
from starlette.testclient import TestClient

from health_finwealth import errors, ledger
from health_finwealth.records import HealthRecords
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore

sqlcipher = pytest.importorskip("sqlcipher3")


@pytest.fixture
def encrypted(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_DB_KEY", "khoa-thu-nghiem-1")
    monkeypatch.setattr(ledger, "_raw_keys", {})
    path = tmp_path / "family.db"
    with ledger.connect(path) as conn:                                          # tạo mới (mã hoá)
        conn.execute("CREATE TABLE IF NOT EXISTS t (x)")
        conn.execute("INSERT INTO t VALUES (42)")
    return path


def timed_open(path) -> float:
    t = time.perf_counter()
    with ledger.connect(path) as conn:
        assert conn.execute("SELECT x FROM t").fetchone()[0] == 42
    return time.perf_counter() - t


def test_encrypted_db_derives_its_key_once_then_opens_fast(encrypted):
    first = timed_open(encrypted)                                               # mở bằng HF_DB_KEY + tính khoá thô một lần
    raw = ledger._raw_keys[(str(encrypted.resolve()), "khoa-thu-nghiem-1")]
    assert raw.startswith("x'") and len(raw) == 2 + 64 + 32 + 1                 # khoá 32 byte + salt 16 byte
    later = min(timed_open(encrypted) for _ in range(3))
    assert later < first / 3                                                    # không tính lại PBKDF2 mỗi lần
    assert encrypted.read_bytes()[:16] != b"SQLite format 3\x00"               # file vẫn mã hoá như cũ


def test_replaced_db_file_falls_back_to_the_passphrase(encrypted, tmp_path):
    timed_open(encrypted)
    other = tmp_path / "other.db"                                               # cùng HF_DB_KEY, salt khác
    with ledger.connect(other) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS t (x)")
        conn.execute("INSERT INTO t VALUES (42)")
    other.replace(encrypted)                                                    # khoá thô cũ không còn đúng
    assert timed_open(encrypted) > 0                                            # vẫn mở được (quay về HF_DB_KEY)
    assert ledger._raw_keys[(str(encrypted.resolve()), "khoa-thu-nghiem-1")].endswith(
        encrypted.read_bytes()[:16].hex() + "'")                                # đã tính lại theo salt mới


def test_wrong_key_is_still_refused(encrypted, monkeypatch):
    timed_open(encrypted)
    monkeypatch.setenv("HF_DB_KEY", "sai-khoa")
    with pytest.raises(errors.DatabaseLocked):
        ledger.open_db(encrypted)


def test_one_query_per_record_type_for_a_person_with_many_imports(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    store = LocalStore("nha")
    for i in range(3):                                                          # ba lần nhập, cùng một người
        asyncio.run(store.upload_bundle(json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [
            {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p", "name": [{"text": "Trần Văn A"}],
                                                   "birthDate": "1960-01-01"}},
            {"fullUrl": f"urn:uuid:o{i}", "resource": {"resourceType": "Observation", "id": f"o{i}",
                                                       "code": {"text": "Glucose"}, "subject": {"reference": "urn:uuid:p"},
                                                       "effectiveDateTime": f"2026-0{i + 1}-01",
                                                       "valueQuantity": {"value": 5 + i, "unit": "mmol/L"}}}]}).encode()))
    rec = HealthRecords(store)
    m = asyncio.run(rec.members())[0]
    assert len(m["source_ids"]) == 3
    calls = []
    real = store.query_all

    async def counting(*a, **k):
        calls.append(a)
        return await real(*a, **k)
    store.query_all = counting
    rows = asyncio.run(rec.rows(m, "Observation"))
    assert len(calls) == 1 and [r["sort_date"][:7] for r in rows] == ["2026-03", "2026-02", "2026-01"]


def test_pages_are_gzipped_and_versioned_static_files_cached_for_good(tmp_path, monkeypatch):
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin")
    c = TestClient(appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t",
                                         allowed_hosts=["testserver"])), base_url="http://testserver")
    c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1", "remember": "1"})
    page = c.get("/khac", headers={"Accept-Encoding": "gzip"})
    assert page.headers.get("content-encoding") == "gzip"
    css = appmod.static_url("app.css")
    r = c.get(css)
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert "immutable" not in c.get("/static/app.css").headers.get("cache-control", "")   # không phiên bản: như cũ
    assert c.get("/sw.js").headers["cache-control"] == "no-cache"              # service worker luôn hỏi lại


# ------------------------------------------------------------------ bản nhẹ: danh sách không giải mã ảnh / PDF phiếu
import base64  # noqa: E402

from health_finwealth.lite import MIN_DATA, STRIPPED, lite_json  # noqa: E402

PHOTO = bytes(range(256)) * 40                                                  # ~10 KB "ảnh phiếu"


def doc_bundle(text_note=b"ghi chu ngan"):
    ref = {"reference": "urn:uuid:p"}
    return json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p", "name": [{"text": "Trần Văn A"}],
                                               "birthDate": "1960-01-01"}},
        {"fullUrl": "urn:uuid:d", "resource": {"resourceType": "DocumentReference", "id": "d", "subject": ref,
                                               "date": "2026-11-03", "type": {"text": "Phiếu khám"}, "content": [
            {"attachment": {"contentType": "image/png", "title": "phieu.png", "data": base64.b64encode(PHOTO).decode()}},
            {"attachment": {"contentType": "text/plain", "title": "ghichu.txt", "data": base64.b64encode(text_note).decode()}}]}},
        {"fullUrl": "urn:uuid:o", "resource": {"resourceType": "Observation", "id": "o", "subject": ref, "code": {"text": "Glucose"},
                                               "effectiveDateTime": "2026-11-03", "valueQuantity": {"value": 6, "unit": "mmol/L"}}},
    ]}).encode()


def test_lite_json_strips_only_big_embedded_files():
    raw = json.loads(doc_bundle())["entry"][1]["resource"]
    lite = json.loads(lite_json(raw))
    big, small = (c["attachment"] for c in lite["content"])
    assert big["data"] == STRIPPED and big["size"] == len(PHOTO) and big["title"] == "phieu.png"
    assert small["data"] == raw["content"][1]["attachment"]["data"]            # chữ ngắn: giữ để hiện ngay
    assert raw["content"][0]["attachment"]["data"] != STRIPPED                  # không sửa bản gốc
    assert lite_json({"resourceType": "Observation", "id": "o"}) is None and len(base64.b64encode(PHOTO)) > MIN_DATA


@pytest.fixture
def web(tmp_path, monkeypatch):
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin")
    sid = asyncio.run(LocalStore("nha").upload_bundle(doc_bundle()))["source_id"]
    c = TestClient(appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t",
                                         allowed_hosts=["testserver"])), base_url="http://testserver")
    c.post("/dang-nhap", data={"username": "nha", "password": "matkhau-nha1", "remember": "1"})
    return c, sid


def test_lists_read_the_lite_copy_but_files_open_in_full(web):
    c, sid = web
    store = LocalStore("nha")
    listed = asyncio.run(store.query_all("DocumentReference"))[0]["resource_raw"]["content"][0]["attachment"]
    full = asyncio.run(store.get_resource(sid, "d"))["resource_raw"]["content"][0]["attachment"]
    assert listed["data"] == STRIPPED and base64.b64decode(full["data"]) == PHOTO
    r = c.get(f"/ban-ghi/{sid}/d/tep/0")                                         # tải tệp: đủ từng byte
    assert r.status_code == 200 and r.content == PHOTO
    mid = asyncio.run(HealthRecords(store).members())[0]["id"]
    docs = c.get(f"/thanh-vien/{mid}/tai-lieu").text                            # danh sách tài liệu: vẫn có nút mở
    assert f'/ban-ghi/{sid}/d/tep/0' in docs and "phieu.png" in docs
    rec = c.get(f"/ban-ghi/{sid}/o").text                                       # phiếu gốc kèm bản ghi xét nghiệm
    assert f"/ban-ghi/{sid}/d/tep/0" in rec and STRIPPED not in rec
    assert "ghi chu ngan" in c.get(f"/ban-ghi/{sid}/d").text                    # trang bản ghi: tệp chữ hiện tại chỗ
    for page in (f"/thanh-vien/{mid}", f"/thanh-vien/{mid}/tien-su", f"/thanh-vien/{mid}/dong-thoi-gian", "/nhac-thuoc"):
        r = c.get(page)
        assert r.status_code == 200 and STRIPPED not in r.text, page


def test_deleting_an_import_removes_its_lite_copies(web):
    c, sid = web
    with ledger.connect() as conn:
        assert conn.execute("SELECT count(*) FROM fhir_resource_lite").fetchone()[0] == 1
    asyncio.run(LocalStore("nha").delete_source(sid))
    with ledger.connect() as conn:
        assert conn.execute("SELECT count(*) FROM fhir_resource_lite").fetchone()[0] == 0


def test_existing_database_gets_lite_copies_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    sid = asyncio.run(LocalStore("nha").upload_bundle(doc_bundle()))["source_id"]
    with ledger.connect() as conn:                                              # giả lập DB trước khi có bản nhẹ
        conn.execute("DELETE FROM fhir_resource_lite")
        conn.execute("DELETE FROM ledger_meta")
    ledger._schema_ready.discard(str(ledger.DB_PATH))
    with ledger.connect() as conn:
        rows = conn.execute("SELECT source_id, resource_id FROM fhir_resource_lite").fetchall()
        assert [tuple(r) for r in rows] == [(sid, "d")]
        assert conn.execute("SELECT value FROM ledger_meta WHERE key='lite_v1'").fetchone()


def test_memoized_lab_identification_gives_exactly_the_direct_result():
    """Ghi nhớ phép nhận diện tên xét nghiệm (trang Tổng quan gọi ~15.000 lần cho vài trăm tên): kết quả phải y hệt
    tính trực tiếp, kể cả các ca phụ thuộc đơn vị / chữ kết quả / ghi chú mẫu bệnh phẩm."""
    from health_finwealth import analytes
    samples = [
        {"name": "Glucose", "value": {"value": 6.1, "unit": "mmol/L"}},
        {"name": "Glucose", "value": "Âm tính"},                                 # que thử nước tiểu
        {"name": "Glucose niệu", "value": {"value": 0, "unit": "mmol/L"}},
        {"name": "RDW", "code": "788-0", "value": {"value": 45, "unit": "fL"}},    # RDW-SD ghi nhầm mã RDW-CV
        {"name": "RDW", "code": "788-0", "value": {"value": 13, "unit": "%"}},
        {"name": "Bạch cầu", "note": "Soi tươi dịch âm đạo", "value": "(++)"},
        {"name": "Bạch cầu", "value": {"value": 7.2, "unit": "10^9/L"}},
        {"name": "NEU %", "value": {"value": 60, "unit": "%"}},
        {"name": "Huyết áp", "category": "vital-signs", "value": "129/81 mmHg"},
        {"name": None, "code": None},
    ]
    for o in samples * 2:                                                       # lần 2: lấy từ bộ nhớ
        assert analytes.identify(o) == analytes._identify(o), o
    assert analytes.identify(samples[0]).id != analytes.identify(samples[1]).id  # cùng tên, khác loại kết quả
    assert analytes.identify(samples[3]).id == "rdw-sd" and analytes.identify(samples[4]).id == "rdw-cv"


def test_new_upload_shows_up_immediately_even_with_warm_caches(web):
    """Câu hỏi "đăng tài liệu mới có bị cache không": mở hết các trang (cache đã nóng), nhập thêm một lần (ảnh phiếu
    mới + xét nghiệm tên chưa gặp) → mọi trang thấy ngay, tải được đúng ảnh; xoá lần nhập → biến mất ngay."""
    c, _ = web
    store = LocalStore("nha")
    mid = asyncio.run(HealthRecords(store).members())[0]["id"]
    pages = ["/", "/theo-doi", f"/thanh-vien/{mid}", f"/thanh-vien/{mid}/xet-nghiem", f"/thanh-vien/{mid}/tai-lieu",
             f"/thanh-vien/{mid}/dong-thoi-gian", f"/thanh-vien/{mid}/tien-su"]
    for p in pages:                                                              # làm nóng mọi cache
        assert c.get(p).status_code == 200
    photo2 = bytes(reversed(range(256))) * 50
    ref = {"reference": "urn:uuid:p"}
    new = json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": "urn:uuid:p", "resource": {"resourceType": "Patient", "id": "p", "name": [{"text": "Trần Văn A"}],
                                               "birthDate": "1960-01-01"}},
        {"fullUrl": "urn:uuid:d2", "resource": {"resourceType": "DocumentReference", "id": "d2", "subject": ref,
                                                "date": "2026-11-20", "type": {"text": "Phiếu xét nghiệm"}, "content": [
            {"attachment": {"contentType": "image/png", "title": "phieu-moi.png",
                            "data": base64.b64encode(photo2).decode()}}]}},
        {"fullUrl": "urn:uuid:o2", "resource": {"resourceType": "Observation", "id": "o2", "subject": ref,
                                                "code": {"text": "Chỉ số Thử Nghiệm Lạ"}, "effectiveDateTime": "2026-11-20",
                                                "valueQuantity": {"value": 42, "unit": "U/L"}}}]}).encode()
    sid2 = asyncio.run(store.upload_bundle(new))["source_id"]
    assert asyncio.run(HealthRecords(store).members())[0]["id"] == mid            # cùng người
    assert "Chỉ số Thử Nghiệm Lạ" in c.get(f"/thanh-vien/{mid}/xet-nghiem").text
    assert "phieu-moi.png" in c.get(f"/thanh-vien/{mid}/tai-lieu").text
    assert "20/11/2026" in c.get(f"/thanh-vien/{mid}/dong-thoi-gian").text
    r = c.get(f"/ban-ghi/{sid2}/d2/tep/0")
    assert r.status_code == 200 and r.content == photo2                         # đúng ảnh mới, đủ từng byte
    asyncio.run(store.delete_source(sid2))                                      # xoá lần nhập → biến mất ngay
    assert "Chỉ số Thử Nghiệm Lạ" not in c.get(f"/thanh-vien/{mid}/xet-nghiem").text
    assert "phieu-moi.png" not in c.get(f"/thanh-vien/{mid}/tai-lieu").text
    assert c.get(f"/ban-ghi/{sid2}/d2/tep/0").status_code == 404
