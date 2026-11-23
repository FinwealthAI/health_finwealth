"""Tài khoản CHỈ XEM: mỗi tài khoản chỉ thấy đúng những người được cấp trong kho của quản trị viên (ông bà nội không
thấy ông bà ngoại, con chỉ thấy con), không sửa được gì, mọi trang ngoài VIEWER_PAGES bị chặn; quản trị viên sửa quyền
xem, đặt lại mật khẩu, khoá / mở khoá; DB cũ được thêm cột."""
import asyncio
import base64
import html
import json
import re
import sqlite3

import pytest
from starlette.routing import Route
from starlette.testclient import TestClient

from health_finwealth import errors, ledger
from health_finwealth.records import HealthRecords, visible_members
from health_finwealth.store import users
from health_finwealth.store.local import LocalStore

run = asyncio.run
FAMILY = {   # khoá → (tên, ngày sinh)
    "ong_noi": ("Trần Văn Nội", "1958-02-01"), "ba_noi": ("Lê Thị Nội", "1960-03-02"),
    "ong_ngoai": ("Phạm Văn Ngoại", "1957-04-03"), "ba_ngoai": ("Đỗ Thị Ngoại", "1962-05-04"),
    "bo": ("Trần Văn Bố", "1990-06-05"), "be": ("Trần Bé Con", "2024-07-06"),
}


def bundle(*resources) -> bytes:
    return json.dumps({"resourceType": "Bundle", "type": "transaction", "entry": [
        {"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in resources]}, ensure_ascii=False).encode()


def person_bundle(key: str) -> bytes:
    name, birth = FAMILY[key]
    ref = {"reference": f"urn:uuid:{key}"}
    return bundle(
        {"resourceType": "Patient", "id": key, "name": [{"text": name}], "birthDate": birth},
        {"resourceType": "Observation", "id": f"{key}-o", "code": {"text": "Glucose", "coding": [{"code": "14749-6"}]},
         "valueQuantity": {"value": 6.1, "unit": "mmol/L"}, "effectiveDateTime": "2026-11-01", "subject": ref},
        {"resourceType": "DocumentReference", "id": f"{key}-d", "subject": ref, "content": [{"attachment": {
            "contentType": "text/plain", "title": "phieu.txt", "data": base64.b64encode(b"noi dung phieu").decode()}}]})


@pytest.fixture
def family(tmp_path, monkeypatch):
    """Kho của quản trị viên 'nha' có cả nhà, mỗi người một lần nhập. → {khoá: {id, sid, name}}"""
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "nha", "matkhau-nha1", role="admin", full_name="Quản trị")
        users.create(conn, "rieng", "matkhau-rieng1", full_name="Kho riêng")
    sids = {k: run(LocalStore("nha").upload_bundle(person_bundle(k)))["source_id"] for k in FAMILY}
    members = run(HealthRecords(LocalStore("nha")).members())
    by_name = {m["name"]: m for m in members}
    return {k: {"id": by_name[name]["id"], "sid": sids[k], "name": name} for k, (name, _) in FAMILY.items()}


def app():
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    return appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="tok",
                                 allowed_hosts=["testserver"], mcp_owner="nha"))


def login(asgi, username, password) -> TestClient:
    c = TestClient(asgi, base_url="http://testserver")
    r = c.post("/dang-nhap", data={"username": username, "password": password}, follow_redirects=False)
    assert r.status_code == 303, r.text[:300]
    return c


def make_viewer(admin: TestClient, username: str, *people: dict, password="matkhau-xem1"):
    r = admin.post("/nguoi-dung", follow_redirects=False, data={
        "action": "create", "kind": "viewer", "username": username, "full_name": username, "password": password,
        "password2": password, "member_ids": [p["id"] for p in people]})
    assert r.status_code == 303, r.text[:400]


# ------------------------------------------------------------------ quy tắc ai thấy ai
def test_visible_members_keeps_granted_people_and_hides_shared_imports():
    members = [{"id": "aaaaaaaa", "name": "A", "source_ids": ["s1", "s_chung"]},
               {"id": "bbbbbbbb", "name": "B", "source_ids": ["s2", "s_chung"]},
               {"id": "cccccccc", "name": "C", "source_ids": ["s3"]}]
    seen = visible_members(members, ["aaaaaaaa", "cccccccc"])
    assert [(m["id"], m["source_ids"]) for m in seen] == [("aaaaaaaa", ["s1"]), ("cccccccc", ["s3"])]
    both = visible_members(members, ["aaaaaaaa", "bbbbbbbb"])   # cả hai người được xem → lần nhập chung hiện lại
    assert [m["source_ids"] for m in both] == [["s1", "s_chung"], ["s2", "s_chung"]]
    assert visible_members(members, []) == []


def test_access_rules_in_store(family):
    with ledger.connect() as conn:
        with pytest.raises(ValueError, match="quản trị"):
            users.set_access(conn, "nha", "rieng", [])                          # quản trị viên không thể chỉ xem
        with pytest.raises(ValueError, match="kho riêng"):
            users.set_access(conn, "rieng", "rieng", [])                        # không tự xem kho của mình
        with pytest.raises(ValueError, match="kho riêng"):
            users.set_access(conn, "rieng", "khong_co", [])
        with pytest.raises(ValueError, match="không hợp lệ"):
            users.set_access(conn, "rieng", "nha", ["'; DROP"])
        users.set_access(conn, "rieng", "nha", [family["be"]["id"], family["be"]["id"]])
        u = users.get(conn, "rieng")
        assert u["vault"] == "nha" and u["member_ids"] == [family["be"]["id"]] and not u["locked"]
        users.create(conn, "xem2", "matkhau-xem2")
        with pytest.raises(ValueError, match="kho riêng"):
            users.set_access(conn, "xem2", "rieng", [])                         # kho được xem không được là tài khoản chỉ xem
        users.set_role(conn, "rieng", "admin")                                  # lên quản trị → bỏ quyền chỉ xem
        assert users.get(conn, "rieng")["vault"] is None


# ------------------------------------------------------------------ ông bà nội chỉ thấy ông bà nội
def test_viewer_sees_only_granted_people_and_cannot_change_anything(family):
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_noi", family["ong_noi"], family["ba_noi"])
    noi = login(asgi, "ongba_noi", "matkhau-xem1")

    home = noi.get("/", follow_redirects=False)                                 # Tổng quan dựng từ người được xem
    assert home.status_code == 200 and "Trần Văn Nội" in home.text and "Lê Thị Nội" in home.text
    for other in ("Ngoại", "Trần Bé", "Trần Văn Bố"):
        assert other not in home.text
    track = noi.get("/theo-doi").text
    assert "Trần Văn Nội" in track and "Lê Thị Nội" in track
    for other in ("Ngoại", "Trần Bé", "Trần Văn Bố"):
        assert other not in track
    assert 'href="/nhap-phieu' not in track and 'href="/boi-thuong' not in track   # menu chỉ còn Hồ sơ, Khác

    mine, other = family["ong_noi"], family["ong_ngoai"]
    for sub in ("", "/tien-su", "/xet-nghiem", "/xet-nghiem/14749-6", "/dong-thoi-gian", "/tai-lieu", "/tiem-chung"):
        assert noi.get(f"/thanh-vien/{mine['id']}{sub}").status_code == 200, sub
        r = noi.get(f"/thanh-vien/{other['id']}{sub}")
        assert r.status_code == 400 and "Ngoại" not in r.text, sub              # báo lỗi không lộ tên người khác
    assert noi.get("/thanh-vien/Ngoại").status_code == 400                      # tìm theo tên cũng chỉ trong người được xem
    page = noi.get(f"/thanh-vien/{mine['id']}").text
    assert "Nhập phiếu cho" not in page and "Thêm thẻ" not in page and "Tạo lịch" not in page

    assert noi.get(f"/ban-ghi/{mine['sid']}/ong_noi-o").status_code == 200
    assert noi.get(f"/ban-ghi/{mine['sid']}/ong_noi-d/tep/0").content == b"noi dung phieu"
    assert noi.get(f"/ban-ghi/{other['sid']}/ong_ngoai-o").status_code == 404
    assert noi.get(f"/ban-ghi/{other['sid']}/ong_ngoai-d/tep/0").status_code == 404

    for url in ("/nhap-phieu", "/boi-thuong", "/bac-si", "/nhac-thuoc/tao", "/nguoi-dung", f"/nguon/{mine['sid']}"):
        assert noi.get(url).status_code == 403, url
    for url, data in [(f"/thanh-vien/{mine['id']}/bao-hiem", {"kind": "bhyt", "insurer": "BHYT"}),
                      (f"/nguon/{mine['sid']}/xoa", {}), ("/bang-dieu-khien", {"action": "reset"}),
                      ("/nhac-thuoc/1", {"action": "delete"}), ("/nhac-thuoc/tao", {"member": "x", "n": "0"}),
                      ("/nguoi-dung", {"action": "create", "kind": "admin", "username": "chiem", "password": "12345678",
                                       "password2": "12345678"})]:
        assert noi.post(url, data=data).status_code == 403, url
    with ledger.connect() as conn:
        assert users.get(conn, "chiem") is None and ledger.coverages(conn, owner="nha") == []
    assert len(run(LocalStore("nha").list_sources())) == len(FAMILY)

    more = noi.get("/khac").text                                                # tài khoản của CHÍNH mình, không phải chủ kho
    assert "@ongba_noi" in more and "@nha" not in more and "Hồ sơ bạn được xem" in more and "MCP" not in more
    assert noi.get("/doi-mat-khau").status_code == 200


def test_every_page_outside_viewer_pages_is_blocked(family):
    """Chặn mặc định: trang nào chưa ghi vào VIEWER_PAGES (kể cả trang thêm sau này) đều trả 403 cho tài khoản chỉ xem."""
    from health_finwealth.web.app import VIEWER_PAGES
    asgi = app()
    make_viewer(login(asgi, "nha", "matkhau-nha1"), "con", family["be"])
    con = login(asgi, "con", "matkhau-xem1")
    checked = 0
    for r in asgi.routes:
        if not isinstance(r, Route) or r.path in ("/dang-nhap", "/dang-xuat", "/sw.js"):   # trang công khai, không dữ liệu
            continue
        url = re.sub(r"\{(\w+)(:\w+)?\}", lambda m: "1" if m.group(2) == ":int" else "x", r.path)
        for method in sorted(r.methods - {"HEAD"}):
            if method in VIEWER_PAGES.get(r.path, ()):
                continue
            assert con.request(method, url, follow_redirects=False).status_code == 403, (method, r.path)
            checked += 1
    assert checked >= 22   # đủ trang để chắc vòng lặp có chạy (mở thêm trang cho người chỉ xem thì số này giảm)


# ------------------------------------------------------------------ quản trị viên quản lý tài khoản
def test_admin_widens_access_later_and_it_applies_immediately(family):
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "con", family["be"])
    con = login(asgi, "con", "matkhau-xem1")
    home = con.get("/", follow_redirects=False)                                 # một người: Tổng quan của riêng người đó
    assert home.status_code == 200 and "Trần Bé Con" in home.text and "Trần Văn Bố" not in home.text
    assert con.get(f"/thanh-vien/{family['bo']['id']}").status_code == 400

    r = admin.post("/nguoi-dung", follow_redirects=False, data={
        "action": "access", "username": "con", "member_ids": [family["be"]["id"], family["bo"]["id"]]})
    assert r.status_code == 303
    assert "Được xem hồ sơ của" in admin.get("/nguoi-dung").text
    assert con.get(f"/thanh-vien/{family['bo']['id']}").status_code == 200       # cùng phiên, không cần đăng nhập lại
    assert con.get(f"/ban-ghi/{family['bo']['sid']}/bo-o").status_code == 200

    admin.post("/nguoi-dung", data={"action": "access", "username": "con", "member_ids": [family["be"]["id"]]})
    assert con.get(f"/thanh-vien/{family['bo']['id']}").status_code == 400      # thu hồi cũng có hiệu lực ngay
    r = admin.post("/nguoi-dung", data={"action": "access", "username": "rieng", "member_ids": [family["be"]["id"]]})
    assert r.status_code == 400 and "chỉ xem kho của bạn" in r.text             # tài khoản kho riêng: không đổi qua đây


def test_create_viewer_needs_people_from_admins_own_store(family):
    admin = login(app(), "nha", "matkhau-nha1")
    base = {"action": "create", "kind": "viewer", "username": "xem", "password": "matkhau-xem1", "password2": "matkhau-xem1"}
    r = admin.post("/nguoi-dung", data=base)
    assert r.status_code == 400 and "Chọn ít nhất một người" in r.text
    r = admin.post("/nguoi-dung", data={**base, "member_ids": ["deadbeef"]})    # id không có trong kho → bị bỏ
    assert r.status_code == 400
    r = admin.post("/nguoi-dung", data={**base, "password2": "khac-nhau-1", "member_ids": [family["be"]["id"]]})
    assert r.status_code == 400 and "không khớp" in r.text
    with ledger.connect() as conn:
        assert users.get(conn, "xem") is None                                    # lỗi → không tạo dở dang


def test_admin_resets_password_and_locks_account(family):
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_ngoai", family["ong_ngoai"], family["ba_ngoai"])
    ngoai = login(asgi, "ongba_ngoai", "matkhau-xem1")

    r = admin.post("/nguoi-dung", data={"action": "password", "username": "ongba_ngoai",
                                        "password": "matkhau-moi1", "password2": "matkhau-moi2"})
    assert r.status_code == 400 and "không khớp" in r.text
    r = admin.post("/nguoi-dung", follow_redirects=False, data={
        "action": "password", "username": "ongba_ngoai", "password": "matkhau-moi1", "password2": "matkhau-moi1"})
    assert r.status_code == 303
    assert ngoai.get("/theo-doi", follow_redirects=False).status_code == 303    # thiết bị cũ bị đăng xuất
    login(asgi, "ongba_ngoai", "matkhau-moi1")

    ngoai = login(asgi, "ongba_ngoai", "matkhau-moi1")
    assert admin.post("/nguoi-dung", data={"action": "lock", "username": "ongba_ngoai"}).status_code == 200
    assert ngoai.get("/theo-doi", follow_redirects=False).status_code == 303    # bị khoá → hết phiên ngay
    c = TestClient(asgi, base_url="http://testserver")
    r = c.post("/dang-nhap", data={"username": "ongba_ngoai", "password": "matkhau-moi1"}, follow_redirects=False)
    assert r.status_code == 200 and "đang bị khoá" in r.text
    r = c.post("/dang-nhap", data={"username": "ongba_ngoai", "password": "sai-mat-khau"}, follow_redirects=False)
    assert "đang bị khoá" not in r.text and "Sai tên đăng nhập" in r.text      # sai mật khẩu: không lộ chuyện bị khoá
    assert "Đã khoá" in admin.get("/nguoi-dung").text

    admin.post("/nguoi-dung", data={"action": "unlock", "username": "ongba_ngoai"})
    login(asgi, "ongba_ngoai", "matkhau-moi1")

    r = admin.post("/nguoi-dung", data={"action": "lock", "username": "nha"})
    assert r.status_code == 400 and "chính mình" in r.text                      # không tự khoá mình
    rieng = login(asgi, "rieng", "matkhau-rieng1")                              # tài khoản thường không quản lý được ai
    r = rieng.post("/nguoi-dung", data={"action": "lock", "username": "ongba_ngoai"})
    assert r.status_code == 400 and "Chỉ quản trị viên" in r.text
    with ledger.connect() as conn:
        assert not users.get(conn, "ongba_ngoai")["locked"]


def test_session_of_locked_account_is_refused_even_if_not_deleted(family):
    """Lớp thứ hai: khoá đặt thẳng trong DB (không qua set_locked, phiên còn nguyên) thì phiên cũng không còn được nhận."""
    asgi = app()
    make_viewer(login(asgi, "nha", "matkhau-nha1"), "con", family["be"])
    con = login(asgi, "con", "matkhau-xem1")
    assert con.get("/khac", follow_redirects=False).status_code == 200
    with ledger.connect() as conn:
        conn.execute("UPDATE app_user SET locked_at='2026-11-21T08:00:00+07:00' WHERE username='con'")
        assert conn.execute("SELECT count(*) FROM web_session WHERE username='con'").fetchone()[0] == 1
    r = con.get("/khac", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/dang-nhap")


def test_locked_account_cannot_authenticate():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(ledger.SCHEMA)
    users.create(conn, "a1", "matkhau-a1")
    users.set_locked(conn, "a1", True)
    assert users.authenticate(conn, "a1", "sai-mat-khau") is None
    with pytest.raises(errors.LoginError, match="khoá"):
        users.authenticate(conn, "a1", "matkhau-a1")
    users.set_locked(conn, "a1", False)
    assert users.authenticate(conn, "a1", "matkhau-a1")["username"] == "a1"


# ------------------------------------------------------------------ DB đang chạy (tạo trước khi có cột mới)
def test_old_database_gets_new_account_columns(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE app_user (username TEXT PRIMARY KEY, full_name TEXT NOT NULL DEFAULT '', email TEXT NOT "
                "NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')), password_hash "
                "TEXT NOT NULL, created_at TEXT NOT NULL)")
    old.execute("INSERT INTO app_user VALUES ('cu', '', '', 'admin', ?, '2026-01-01')", (users.hash_password("matkhau-cu1"),))
    old.commit()
    old.close()
    with ledger.connect(path) as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(app_user)")}
        assert {"vault", "member_ids", "locked_at"} <= cols
        u = users.authenticate(conn, "cu", "matkhau-cu1")
        assert u["role"] == "admin" and u["vault"] is None and u["member_ids"] == [] and not u["locked"]
    ledger._schema_ready.discard(str(path))
    with ledger.connect(path):                                                  # mở lại: không thêm cột lần nữa
        pass


def crawl_viewer(viewer: TestClient, start: list[str], limit: int = 500) -> tuple[set, list, list]:
    """Đi theo MỌI liên kết trong app trên các trang tài khoản chỉ xem thấy. → (trang đã mở, liên kết hỏng/bị chặn, form
    gửi tới chỗ không được phép)."""
    seen, queue, bad_links, bad_forms = set(), list(start), [], []
    while queue and len(seen) < limit:
        url = queue.pop()
        if url in seen:
            continue
        seen.add(url)
        r = viewer.get(url)
        if r.status_code != 200:
            bad_links.append((url, r.status_code))
            continue
        if not r.headers["content-type"].startswith("text/html"):
            continue
        for tag in re.findall(r"<form\b[^>]*>", r.text):
            if 'method="post"' in tag:
                action = re.search(r'action="([^"]*)"', tag)
                target = html.unescape(action.group(1)) if action else url.split("?")[0]
                if target not in ("/dang-xuat", "/doi-mat-khau", "/nhac-thuoc/uong"):   # đánh dấu đã uống: ghi duy nhất
                    bad_forms.append((url, target))
        queue += [html.unescape(h) for h in re.findall(r'href="(/[^"#]*)"', r.text)
                  if not h.startswith(("/static/", "//"))]
    return seen, bad_links, bad_forms


def test_viewer_never_sees_a_menu_link_or_button_for_what_they_cannot_do(family):
    """Không có quyền nhập / sửa thì không hiện mục đó luôn (Nhập hồ sơ, Bồi thường, Bác sĩ, sửa lịch thuốc…): mọi
    liên kết trên mọi trang của tài khoản chỉ xem đều mở được; form chỉ có Đăng xuất, Đổi mật khẩu, Đánh dấu đã uống."""
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ong_ba", family["ong_noi"], family["ba_noi"])
    make_viewer(admin, "con", family["be"])                                     # một người → vào thẳng hồ sơ
    with ledger.connect() as conn:                                              # bị bỏ hết quyền xem
        users.create(conn, "trong", "matkhau-xem1")
        users.set_access(conn, "trong", "nha", [])
    for username in ("ong_ba", "con", "trong"):
        seen, bad_links, bad_forms = crawl_viewer(login(asgi, username, "matkhau-xem1"),
                                                  ["/", "/theo-doi", "/khac", "/doi-mat-khau"])
        assert not bad_links, (username, bad_links)
        assert not bad_forms, (username, bad_forms)
        if username != "trong":
            assert any(u.startswith("/ban-ghi/") for u in seen), username       # đã đi tới tận bản ghi gốc
    # quản trị viên vẫn thấy đủ mục (để chắc test trên không đúng chỉ vì trang trống)
    more = admin.get("/khac").text
    assert all(f'href="{h}"' in more for h in ("/nhap-phieu", "/boi-thuong", "/bac-si", "/nhac-thuoc"))


def test_failed_create_keeps_what_admin_typed_except_passwords(family):
    """Tạo tài khoản lỗi (chưa tick ai, mật khẩu không khớp…) → form giữ họ tên, tên đăng nhập, loại tài khoản, người đã
    tick; mật khẩu không bao giờ in lại. Trước đây form bị xoá trắng nên không biết mình đã tick hay chưa."""
    admin = login(app(), "nha", "matkhau-nha1")
    base = {"action": "create", "full_name": "Ông Nội", "username": "ongnoi", "password": "matkhau-bi-mat1"}
    r = admin.post("/nguoi-dung", data={**base, "kind": "viewer", "password2": "matkhau-bi-mat1"})
    assert r.status_code == 400 and "Chọn ít nhất một người" in r.text
    assert 'value="Ông Nội"' in r.text and 'value="ongnoi"' in r.text and "matkhau-bi-mat1" not in r.text
    assert re.search(r'value="viewer" checked', r.text) and re.search(r'<div class="wide" data-people>', r.text)

    ids = [family["ong_noi"]["id"], family["ba_noi"]["id"]]
    r = admin.post("/nguoi-dung", data={**base, "kind": "viewer", "password2": "khac-nhau-123", "member_ids": ids})
    assert r.status_code == 400 and "không khớp" in r.text
    ticked = set(re.findall(r'name="member_ids" value="([^"]+)" checked', r.text))
    assert ticked == set(ids)                                                   # chỉ ở form tạo (chưa có tài khoản khác)

    r = admin.post("/nguoi-dung", data={**base, "kind": "user", "password2": "khac-nhau-123"})
    assert re.search(r'value="user" checked', r.text) and re.search(r'data-people hidden', r.text)
    with ledger.connect() as conn:
        assert users.get(conn, "ongnoi") is None                               # lỗi thì không tạo gì
    assert 'value="Ông Nội"' not in admin.get("/nguoi-dung").text               # mở lại trang: form trống như mới


def test_viewer_dashboard_is_built_only_from_granted_records_and_cannot_be_customised(family):
    """Tổng quan của tài khoản chỉ xem: việc cần làm, sức khoẻ từng người được xem, uống thuốc hôm nay, lịch tái khám —
    dựng từ hồ sơ của họ. Lịch thuốc là của chủ kho nhưng chỉ của người được xem; không có bồi thường / phiếu chưa lưu /
    đặt nhắc (sổ của chủ kho), không tuỳ chỉnh."""
    from health_finwealth.web import dashboard, reminders
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_noi", family["ong_noi"], family["ba_noi"])
    members = {m["id"]: m for m in run(HealthRecords(LocalStore("nha")).members())}
    with ledger.connect() as conn:                                              # sổ của chủ kho, cho đúng người được xem
        reminders.create(conn, owner="nha", member=members[family["ong_noi"]["id"]], med_name="ThuocCuaOngNoi",
                         times=["00:01"], start="2026-01-01", end=None)         # 00:01: luôn "quá giờ" nếu chưa đánh dấu
        reminders.create(conn, owner="nha", member=members[family["ong_ngoai"]["id"]], med_name="ThuocNguoiKhac",
                         times=["07:00", "12:00", "19:00"], start="2026-01-01", end=None)
    noi = login(asgi, "ongba_noi", "matkhau-xem1")
    for url in ("/", "/?sua=1"):
        page = noi.get(url).text
        sections = re.findall(r'<section class="w [^"]*" id="w-([^"]+)"[^>]*aria-label="([^"]+)"', page)
        titles = [t for _, t in sections]
        assert titles == ["Việc cần làm", "Sức khoẻ cả nhà", "Uống thuốc hôm nay", "Lịch tái khám"]
        assert page.count('class="card hcard') == 2                             # mỗi người được xem một thẻ
        assert "1 liều thuốc đã quá giờ, chưa uống" in page and "Thuốc hôm nay 0/1" in page   # họ tự đánh dấu được
        assert "Đặt nhắc uống thuốc" not in page and "phiếu chưa lưu" not in page   # việc trong sổ của chủ kho
        assert "Lần khám 12 tháng qua" not in page and "Hồ sơ được xem" not in page
        assert "ThuocCuaOngNoi" in page and "ThuocNguoiKhac" not in page and "Bồi thường" not in page
        assert "Tuỳ chỉnh bảng" not in page and "/bang-dieu-khien" not in page and "wtools" not in page
        for name in ("Trần Văn Nội", "Lê Thị Nội"):
            assert name in page
        for other in ("Ngoại", "Trần Bé", "Trần Văn Bố"):
            assert other not in page
    assert {w["kind"] for w in dashboard.viewer_layout()} <= dashboard.VIEWER_KINDS
    assert "meds_today" in dashboard.VIEWER_KINDS and not dashboard.VIEWER_KINDS & {"claims", "meds"}
    assert "1 liều thuốc hôm nay đã quá giờ chưa uống" in noi.get("/theo-doi").text   # họ tự đánh dấu → "quá giờ" có nghĩa
    tabs = re.search(r'<nav class="tabbar".*?</nav>', noi.get("/").text, re.S).group(0)
    assert re.findall(r'<a href="([^"]+)"', tabs) == ["/", "/theo-doi", "/nhac-thuoc", "/khac"]
    assert noi.post("/bang-dieu-khien", data={"action": "reset"}).status_code == 403


def test_viewer_ticks_doses_of_granted_people_only_and_cannot_edit_schedules(family):
    """Tab Uống thuốc của tài khoản chỉ xem: lịch nhắc + đơn thuốc của ĐÚNG người được xem (sổ của chủ kho), file lịch
    .ics cũng vậy. Thao tác ghi DUY NHẤT: đánh dấu "đã uống" cho người được xem (chủ kho thấy ngay); liều của người khác
    hay lịch không gắn người → "không tìm thấy"; không sửa / dừng / xoá / lập lịch."""
    from datetime import date
    from health_finwealth.web import reminders
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    make_viewer(admin, "ongba_noi", family["ong_noi"], family["ba_noi"])
    members = {m["id"]: m for m in run(HealthRecords(LocalStore("nha")).members())}
    today = date.today().isoformat()
    with ledger.connect() as conn:
        mine = reminders.create(conn, owner="nha", member=members[family["ong_noi"]["id"]], med_name="ThuocCuaOngNoi",
                                times=["00:01", "20:00"], start=today, end=None)
        other = reminders.create(conn, owner="nha", member=members[family["ong_ngoai"]["id"]], med_name="ThuocCuaOngNgoai",
                                 times=["00:01"], start=today, end=None)
        nobody = conn.execute("INSERT INTO med_reminder (owner, member_key, member_name, member_id, med_name, times, "
                              "start_date, active, created_at) VALUES ('nha', 'k', 'Không rõ', NULL, 'ThuocKhongGanNguoi', "
                              "'[\"00:01\"]', ?, 1, ?) RETURNING id", (today, today)).fetchone()[0]
    noi = login(asgi, "ongba_noi", "matkhau-xem1")
    page = noi.get("/nhac-thuoc").text
    assert "ThuocCuaOngNoi" in page and "check-btn" in page
    assert "ThuocCuaOngNgoai" not in page and "ThuocKhongGanNguoi" not in page and "Ngoại" not in page
    assert set(re.findall(r'<form[^>]*method="post"[^>]*action="([^"]+)"', page)) == {"/dang-xuat", "/nhac-thuoc/uong"}
    assert "Thêm thuốc" not in page and "Lập lịch nhắc" not in page and "Sửa / dừng" not in page

    tick = lambda rid: noi.post("/nhac-thuoc/uong", follow_redirects=False,  # noqa: E731
                                data={"rid": str(rid), "day": today, "slot": "00:01", "on": "1", "back": "/nhac-thuoc"})
    assert tick(mine).status_code == 303
    with ledger.connect() as conn:                                              # chủ kho thấy ngay
        assert reminders.doses_for_day(conn, "nha", today)["taken"] == 1
    for rid in (other, nobody):
        r = tick(rid)
        assert r.status_code == 400 and "Không tìm thấy lịch nhắc này" in r.text and "Ngoại" not in r.text
    with ledger.connect() as conn:
        assert reminders.doses_for_day(conn, "nha", today)["taken"] == 1        # không ghi gì thêm
    assert noi.post(f"/nhac-thuoc/{mine}", data={"action": "delete"}).status_code == 403
    assert noi.post(f"/nhac-thuoc/{mine}", data={"action": "save", "times": "09:00"}).status_code == 403

    ics = noi.get("/nhac-thuoc/lich.ics").text
    assert "ThuocCuaOngNoi" in ics and "ThuocCuaOngNgoai" not in ics and "ThuocKhongGanNguoi" not in ics
    assert noi.get(f"/nhac-thuoc/lich.ics?member={family['ong_ngoai']['id']}").status_code == 404
    assert "ThuocCuaOngNgoai" in admin.get("/nhac-thuoc").text                  # quản trị viên vẫn thấy đủ


def test_every_sub_page_has_a_clear_back_button(family):
    """Trên app cài màn hình chính không có nút Back của trình duyệt: trang con nào cũng có nút "Quay lại" trên thanh
    trên cùng (về trang vừa xem, mở thẳng link thì về trang cha); 4 tab chính thì không."""
    from health_finwealth.web.app import back_of
    mid = family["ong_noi"]["id"]
    assert back_of(f"/thanh-vien/{mid}") == "/theo-doi"
    assert back_of(f"/thanh-vien/{mid}/xet-nghiem/14749-6") == f"/thanh-vien/{mid}/xet-nghiem"
    assert back_of(f"/thanh-vien/{mid}/nhom-xet-nghiem/mo-mau") == f"/thanh-vien/{mid}/xet-nghiem"
    assert back_of(f"/thanh-vien/{mid}/tien-su") == f"/thanh-vien/{mid}"
    assert back_of("/ban-ghi/s/r", {"id": mid}) == f"/thanh-vien/{mid}" and back_of("/ban-ghi/s/r") == "/theo-doi"
    assert back_of("/nguon/abc") == "/nhap-phieu" and back_of("/nhac-thuoc/tao") == "/nhac-thuoc"
    assert back_of("/boi-thuong") == back_of("/doi-mat-khau") == "/khac"
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    backbtn = re.compile(r'<a class="backbtn" href="([^"]+)" data-back>')
    for url in ("/", "/theo-doi", "/nhac-thuoc", "/khac"):
        assert not backbtn.search(admin.get(url).text), url
    for url, parent in ((f"/thanh-vien/{mid}", "/theo-doi"), (f"/thanh-vien/{mid}/xet-nghiem", f"/thanh-vien/{mid}"),
                        (f"/ban-ghi/{family['ong_noi']['sid']}/ong_noi-o", f"/thanh-vien/{mid}"),
                        ("/nguoi-dung", "/khac"), ("/boi-thuong", "/khac"), ("/nhap-phieu", "/khac")):
        assert backbtn.search(admin.get(url).text).group(1) == parent, url
    make_viewer(admin, "con", family["be"])                                     # xem đúng một người: hồ sơ người đó là
    con = login(asgi, "con", "matkhau-xem1")                                    # trang chính → quay lại Tổng quan
    assert backbtn.search(con.get(f"/thanh-vien/{family['be']['id']}").text).group(1) == "/"


def test_calendar_download_opens_inline_and_explains_when_there_is_nothing_to_add(family):
    """iPhone (app cài màn hình chính) báo "Safari không thể tải tệp này về" với file lịch rỗng / tải dạng attachment:
    không có lịch nhắc đang chạy → không hiện nút, mở link thì có trang giải thích; có lịch → file mở tại chỗ (inline)."""
    from datetime import date
    from health_finwealth.web import reminders
    asgi = app()
    admin = login(asgi, "nha", "matkhau-nha1")
    page = admin.get("/nhac-thuoc").text
    assert "Thêm lịch nhắc vào điện thoại" not in page and "Chưa có lịch nhắc nào đang chạy" in page
    r = admin.get("/nhac-thuoc/lich.ics")
    assert r.status_code == 404 and "Chưa có lịch nhắc nào đang chạy để tải về" in r.text and "text/html" in r.headers["content-type"]
    members = {m["id"]: m for m in run(HealthRecords(LocalStore("nha")).members())}
    with ledger.connect() as conn:
        reminders.create(conn, owner="nha", member=members[family["ong_noi"]["id"]], med_name="Amlodipin 5mg",
                         times=["07:00"], start=date.today().isoformat(), end=None)
    assert "Thêm lịch nhắc vào điện thoại" in admin.get("/nhac-thuoc").text
    r = admin.get("/nhac-thuoc/lich.ics")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert r.headers["content-disposition"].startswith("inline") and r.text.count("BEGIN:VEVENT") == 1
