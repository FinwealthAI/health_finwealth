"""Màn hình đăng nhập: con mắt xem mật khẩu, ô "Duy trì đăng nhập 30 ngày" (tick sẵn) và để trình quản lý mật khẩu của
máy nhớ mật khẩu. Bỏ tick → cookie mất khi đóng trình duyệt và server cắt phiên sau 12 giờ; đổi mật khẩu giữ lựa chọn;
app không giữ mật khẩu ở đâu."""
import re
import sqlite3
import time

import pytest
from starlette.testclient import TestClient

from health_finwealth import ledger
from health_finwealth.store import users
from health_finwealth.web import auth

PASSWORD = "matkhau-dung1"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from health_finwealth.config import Settings
    from health_finwealth.web import app as appmod
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "family.db")
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    with ledger.connect() as conn:
        users.create(conn, "me", PASSWORD, role="admin", full_name="Mẹ")
    asgi = appmod.build(Settings(http_host="testserver", http_port=80, mcp_auth_token="t", allowed_hosts=["testserver"]))
    return TestClient(asgi, base_url="http://testserver")


def log_in(c: TestClient, remember: bool, password: str = PASSWORD):
    data = {"username": "me", "password": password, "next": "/"}
    if remember:
        data["remember"] = "1"                                                 # ô không tick thì trình duyệt không gửi
    return c.post("/dang-nhap", data=data, follow_redirects=False)


def session_cookie(r) -> str:
    return next(h for h in r.headers.get_list("set-cookie") if h.startswith(auth.COOKIE + "="))


def stored(sid: str) -> tuple[int, int]:
    with ledger.connect() as conn:
        row = conn.execute("SELECT expires_at, persistent FROM web_session WHERE id_hash=?", (auth._hash(sid),)).fetchone()
    return row["expires_at"], row["persistent"]


def test_login_page_has_eye_button_remember_box_and_password_manager_fields(client):
    page = client.get("/dang-nhap").text
    assert 'autocomplete="username"' in page and 'autocomplete="current-password"' in page   # máy biết ô nào để lưu
    assert re.search(r'<input type="checkbox" name="remember" value="1" checked>', page)      # tick sẵn
    assert "Duy trì đăng nhập 30 ngày" in page
    eye = re.search(r'<button type="button" class="pw-eye"[^>]*>', page).group(0)
    assert "hidden" in eye and 'aria-pressed="false"' in eye        # không JS thì không có nút bấm không ăn
    assert re.search(r'<div class="pw">\s*<input type="password" name="password" id="p"', page)


def test_remembered_login_lasts_30_days(client):
    r = log_in(client, remember=True)
    assert r.status_code == 303
    cookie = session_cookie(r)
    assert f"Max-Age={auth.SESSION_SECONDS}" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    expires, persistent = stored(client.cookies[auth.COOKIE])
    assert persistent == 1 and abs(expires - (time.time() + 30 * 86400)) < 60


def test_unticked_login_ends_with_the_browser_and_server_cuts_it_after_12_hours(client, monkeypatch):
    r = log_in(client, remember=False)
    assert r.status_code == 303
    cookie = session_cookie(r).lower()
    assert "max-age" not in cookie and "expires" not in cookie                  # cookie phiên: đóng trình duyệt là mất
    sid = client.cookies[auth.COOKIE]
    expires, persistent = stored(sid)
    assert persistent == 0 and abs(expires - (time.time() + 12 * 3600)) < 60
    assert client.get("/", follow_redirects=False).status_code == 200
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 12 * 3600 + 5)             # trình duyệt không xoá cookie vẫn hết hạn
    assert auth.session(sid) is None
    assert client.get("/", follow_redirects=False).headers["location"].startswith("/dang-nhap")


def test_wrong_password_keeps_username_and_choice_but_never_the_password(client):
    r = log_in(client, remember=False, password="sai-mat-khau-zz")
    assert r.status_code == 200 and "Sai tên đăng nhập hoặc mật khẩu" in r.text
    assert 'name="username" value="me"' in r.text
    assert not re.search(r'name="remember" value="1" checked', r.text)          # không tự tick lại sau khi đã bỏ
    assert "sai-mat-khau-zz" not in r.text
    assert auth.COOKIE not in client.cookies


@pytest.mark.parametrize("remember", [True, False])
def test_changing_password_keeps_the_remember_choice(client, remember):
    log_in(client, remember=remember)
    r = client.post("/doi-mat-khau", follow_redirects=False, data={
        "current": PASSWORD, "password": "matkhau-moi22", "password2": "matkhau-moi22"})
    assert r.status_code == 303
    cookie = session_cookie(r)
    assert ("Max-Age=" in cookie) is remember
    expires, persistent = stored(client.cookies[auth.COOKIE])
    assert persistent == int(remember)
    assert abs(expires - time.time() - (auth.SESSION_SECONDS if remember else auth.SHORT_SESSION_SECONDS)) < 60
    assert client.get("/", follow_redirects=False).status_code == 200


def test_every_password_box_has_the_eye_button(client):
    log_in(client, remember=True)
    for path in ("/doi-mat-khau", "/nguoi-dung"):
        page = client.get(path).text
        boxes = re.findall(r'<input type="password"', page)
        assert boxes and len(boxes) == page.count('class="pw-eye"'), path


def test_old_sessions_table_gets_persistent_column_and_old_sessions_stay_30_days(tmp_path, monkeypatch):
    monkeypatch.delenv("HF_DB_KEY", raising=False)
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE web_session (id_hash TEXT PRIMARY KEY, username TEXT NOT NULL, created_at TEXT NOT NULL, "
                "expires_at INTEGER NOT NULL)")
    old.execute("INSERT INTO web_session VALUES ('h', 'cu', '2026-11-01', ?)", (int(time.time()) + 86400,))
    old.commit()
    old.close()
    with ledger.connect(path) as conn:
        assert conn.execute("SELECT persistent FROM web_session WHERE id_hash='h'").fetchone()[0] == 1
