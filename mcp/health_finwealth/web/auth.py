"""Đăng nhập Health Finwealth bằng tài khoản trong kho (bảng app_user, mật khẩu scrypt — store/users.py).

Trình duyệt chỉ giữ id phiên ngẫu nhiên (HttpOnly, SameSite=Strict); DB chỉ lưu SHA-256 của id phiên.
Tick "Duy trì đăng nhập 30 ngày" → cookie + phiên giữ 30 ngày; bỏ tick → cookie mất khi đóng trình duyệt và DB cắt phiên
sau 12 giờ (máy dùng chung). App không lưu mật khẩu ở đâu — "nhớ mật khẩu" là việc của trình quản lý mật khẩu của máy.
Đổi / đặt lại mật khẩu hay bị khoá → mọi phiên của tài khoản bị huỷ (users.set_password, users.set_locked); phiên của
tài khoản bị khoá cũng không còn được nhận. Đăng xuất = xoá phiên.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import time

from .. import ledger
from ..dates import now_iso
from ..errors import LoginError
from ..store import users

COOKIE = "hf_session"
SESSION_DAYS = 30
SESSION_SECONDS = SESSION_DAYS * 86400          # tick "Duy trì đăng nhập"
SHORT_SESSION_SECONDS = 12 * 3600               # không tick: trần phía server, kể cả khi trình duyệt không xoá cookie

__all__ = ["COOKIE", "SESSION_SECONDS", "SHORT_SESSION_SECONDS", "LoginError", "change_password", "login", "logout",
           "remembered", "session"]


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _check(username: str, password: str) -> dict | None:
    with ledger.connect() as conn:
        return users.authenticate(conn, username, password)


async def login(username: str, password: str, remember: bool = True) -> tuple[str, str]:
    """→ (session_id cho cookie, username). remember = tick "Duy trì đăng nhập". Sai tài khoản → LoginError."""
    user = await asyncio.to_thread(_check, username, password)  # scrypt chậm có chủ đích — đừng chặn vòng sự kiện
    if not user:
        raise LoginError("Sai tên đăng nhập hoặc mật khẩu")
    return _new_session(user["username"], remember)


def _new_session(username: str, remember: bool = True) -> tuple[str, str]:
    sid = secrets.token_urlsafe(32)
    lifetime = SESSION_SECONDS if remember else SHORT_SESSION_SECONDS
    with ledger.connect() as conn:
        conn.execute("DELETE FROM web_session WHERE expires_at < ?", (int(time.time()),))
        conn.execute("INSERT INTO web_session (id_hash, username, created_at, expires_at, persistent) VALUES (?,?,?,?,?)",
                     (_hash(sid), username, now_iso(), int(time.time()) + lifetime, int(remember)))
    return sid, username


def remembered(sid: str | None) -> bool:
    """Phiên này có tick "Duy trì đăng nhập" không — để phiên mới (sau đổi mật khẩu) giữ đúng lựa chọn cũ."""
    if not sid:
        return True
    with ledger.connect() as conn:
        row = conn.execute("SELECT persistent FROM web_session WHERE id_hash=?", (_hash(sid),)).fetchone()
    return bool(row[0]) if row else True


def session(sid: str | None) -> dict | None:
    """Tài khoản của phiên (users.public) — khi phiên còn hạn VÀ tài khoản còn tồn tại, không bị khoá. Đọc lại mỗi
    request, nên quyền xem vừa sửa hay khoá vừa đặt có hiệu lực ngay."""
    if not sid:
        return None
    with ledger.connect() as conn:
        row = conn.execute("SELECT u.* FROM web_session s JOIN app_user u ON u.username = s.username "
                           "WHERE s.id_hash=? AND s.expires_at>=? AND u.locked_at IS NULL",
                           (_hash(sid), int(time.time()))).fetchone()
    return users.public(row) if row else None


def _change(username: str, current: str, new: str) -> None:
    with ledger.connect() as conn:
        if not users.authenticate(conn, username, current):
            raise LoginError("Mật khẩu hiện tại không đúng.")
        users.set_password(conn, username, new)   # kiểm độ dài + huỷ MỌI phiên của tài khoản


async def change_password(username: str, current: str, new: str, confirm: str, remember: bool = True) -> str:
    """Người dùng tự đổi mật khẩu. → id phiên MỚI cho trình duyệt đang dùng (các thiết bị khác bị đăng xuất), cùng
    kiểu "Duy trì đăng nhập" với phiên cũ. Sai mật khẩu hiện tại → LoginError; mật khẩu mới không hợp lệ → ValueError."""
    if new != confirm:
        raise ValueError("Hai lần nhập mật khẩu mới không khớp.")
    if new == current:
        raise ValueError("Mật khẩu mới phải khác mật khẩu hiện tại.")
    await asyncio.to_thread(_change, username, current, new)   # scrypt chậm — đừng chặn vòng sự kiện
    sid, _ = _new_session(username, remember)
    return sid


async def logout(sid: str | None) -> None:
    if sid:
        with ledger.connect() as conn:
            conn.execute("DELETE FROM web_session WHERE id_hash=?", (_hash(sid),))
