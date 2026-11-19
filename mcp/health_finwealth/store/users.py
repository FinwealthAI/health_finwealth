"""Tài khoản đăng nhập của kho riêng. Mật khẩu băm bằng scrypt (thư viện chuẩn Python, chậm có chủ đích để chống
dò mật khẩu), so sánh thời gian hằng. Chuỗi lưu: scrypt$<log2 n>$<r>$<p>$<salt b64>$<hash b64>."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import sqlite3
from datetime import datetime, timezone

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{1,63}$")
MIN_PASSWORD = 8
_N_LOG2, _R, _P = 15, 8, 1
_MAXMEM = 64 * 1024 * 1024


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _scrypt(password: str, salt: bytes, n_log2: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2 ** n_log2, r=r, p=p, maxmem=_MAXMEM, dklen=32)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"scrypt${_N_LOG2}${_R}${_P}${_b64(salt)}${_b64(_scrypt(password, salt, _N_LOG2, _R, _P))}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n_log2, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        got = _scrypt(password, base64.b64decode(salt), int(n_log2), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, base64.b64decode(digest))


# băm sẵn để người dùng KHÔNG tồn tại cũng tốn đúng ngần ấy thời gian (không lộ tên đăng nhập nào có thật)
_DUMMY = hash_password(os.urandom(8).hex())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _public(row) -> dict:
    return {"username": row["username"], "full_name": row["full_name"], "email": row["email"], "role": row["role"],
            "created_at": row["created_at"]}


def check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Mật khẩu phải có ít nhất {MIN_PASSWORD} ký tự.")


def create(conn: sqlite3.Connection, username: str, password: str, *, full_name: str = "", role: str = "user",
           email: str = "") -> dict:
    username = (username or "").strip()
    if not USERNAME_RE.match(username):
        raise ValueError("Tên đăng nhập 2–64 ký tự: chữ, số, và . _ @ - (không dấu, không khoảng trắng).")
    if role not in ("admin", "user"):
        raise ValueError("Vai trò là admin hoặc user.")
    check_password(password)
    if get(conn, username):
        raise ValueError(f"Đã có tài khoản '{username}'.")
    conn.execute("INSERT INTO app_user (username, full_name, email, role, password_hash, created_at) VALUES (?,?,?,?,?,?)",
                 (username, full_name.strip(), email.strip(), role, hash_password(password), _now()))
    return get(conn, username)


def set_password(conn: sqlite3.Connection, username: str, password: str) -> None:
    check_password(password)
    if not get(conn, username):
        raise ValueError(f"Không có tài khoản '{username}'.")
    conn.execute("UPDATE app_user SET password_hash=? WHERE username=?", (hash_password(password), username))
    conn.execute("DELETE FROM web_session WHERE username=?", (username,))   # đổi mật khẩu → đăng xuất mọi nơi


def set_role(conn: sqlite3.Connection, username: str, role: str) -> None:
    if role not in ("admin", "user"):
        raise ValueError("Vai trò là admin hoặc user.")
    conn.execute("UPDATE app_user SET role=? WHERE username=?", (role, username))


def get(conn: sqlite3.Connection, username: str) -> dict | None:
    row = conn.execute("SELECT * FROM app_user WHERE username=?", (username,)).fetchone()
    return _public(row) if row else None


def list_all(conn: sqlite3.Connection) -> list[dict]:
    return [_public(r) for r in conn.execute("SELECT * FROM app_user ORDER BY username")]


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> dict | None:
    row = conn.execute("SELECT * FROM app_user WHERE username=?", ((username or "").strip(),)).fetchone()
    ok = verify_password(password or "", row["password_hash"] if row else _DUMMY)
    return _public(row) if row and ok else None
