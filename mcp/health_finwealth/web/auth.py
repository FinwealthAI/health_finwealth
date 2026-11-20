"""Đăng nhập Health Finwealth bằng tài khoản trong kho (bảng app_user, mật khẩu scrypt — store/users.py).

Trình duyệt chỉ giữ id phiên ngẫu nhiên (HttpOnly, SameSite=Strict); DB chỉ lưu SHA-256 của id phiên.
Đổi mật khẩu → mọi phiên của tài khoản bị huỷ (users.set_password). Đăng xuất = xoá phiên.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
from datetime import datetime, timezone

from .. import ledger

COOKIE = "hf_session"
SESSION_DAYS = 30


class LoginError(Exception):
    pass


def _hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


def _check(username: str, password: str) -> dict | None:
    from ..store import users
    with ledger.connect() as conn:
        return users.authenticate(conn, username, password)


async def login(settings, username: str, password: str) -> tuple[str, str]:
    """→ (session_id cho cookie, username). Sai tài khoản → LoginError."""
    user = await asyncio.to_thread(_check, username, password)  # scrypt chậm có chủ đích — đừng chặn vòng sự kiện
    if not user:
        raise LoginError("Sai tên đăng nhập hoặc mật khẩu")
    return _new_session(user["username"])


def _new_session(username: str) -> tuple[str, str]:
    sid = secrets.token_urlsafe(32)
    with ledger.connect() as conn:
        conn.execute("DELETE FROM web_session WHERE expires_at < ?", (int(time.time()),))
        conn.execute("INSERT INTO web_session (id_hash, username, created_at, expires_at) VALUES (?,?,?,?)",
                     (_hash(sid), username, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                      int(time.time()) + SESSION_DAYS * 86400))
    return sid, username


def local_user_exists(username: str) -> bool:
    with ledger.connect() as conn:
        return conn.execute("SELECT 1 FROM app_user WHERE username=?", (username,)).fetchone() is not None


def session(sid: str | None) -> dict | None:
    """Phiên còn hạn VÀ tài khoản còn tồn tại."""
    if not sid:
        return None
    with ledger.connect() as conn:
        row = conn.execute("SELECT s.* FROM web_session s JOIN app_user u ON u.username = s.username "
                           "WHERE s.id_hash=? AND s.expires_at>=?",
                           (_hash(sid), int(time.time()))).fetchone()
    return dict(row) if row else None


def _change(username: str, current: str, new: str) -> None:
    from ..store import users
    with ledger.connect() as conn:
        if not users.authenticate(conn, username, current):
            raise LoginError("Mật khẩu hiện tại không đúng.")
        users.set_password(conn, username, new)   # kiểm độ dài + huỷ MỌI phiên của tài khoản


async def change_password(username: str, current: str, new: str, confirm: str) -> str:
    """Người dùng tự đổi mật khẩu. → id phiên MỚI cho trình duyệt đang dùng (các thiết bị khác bị đăng xuất).
    Sai mật khẩu hiện tại → LoginError; mật khẩu mới không hợp lệ → ValueError."""
    if new != confirm:
        raise ValueError("Hai lần nhập mật khẩu mới không khớp.")
    if new == current:
        raise ValueError("Mật khẩu mới phải khác mật khẩu hiện tại.")
    await asyncio.to_thread(_change, username, current, new)   # scrypt chậm — đừng chặn vòng sự kiện
    sid, _ = _new_session(username)
    return sid


async def logout(settings, sid: str | None) -> None:
    if sid:
        with ledger.connect() as conn:
            conn.execute("DELETE FROM web_session WHERE id_hash=?", (_hash(sid),))
