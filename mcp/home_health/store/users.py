"""Tài khoản đăng nhập của kho riêng. Mật khẩu băm bằng scrypt (thư viện chuẩn Python, chậm có chủ đích để chống
dò mật khẩu), so sánh thời gian hằng. Chuỗi lưu: scrypt$<log2 n>$<r>$<p>$<salt b64>$<hash b64>.

Ba loại tài khoản: quản trị (`role='admin'`, kho riêng, quản lý tài khoản), thành viên (kho riêng) và CHỈ XEM
(`vault` = tài khoản có kho được xem, `member_ids` = id các thành viên được thấy). Bị khoá (`locked_at`) thì không
đăng nhập được và mọi phiên bị huỷ."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3

from ..dates import now_iso
from ..errors import LoginError

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{1,63}$")
MEMBER_ID_RE = re.compile(r"^[0-9a-f]{8}$")   # records.member_id()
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


def public(row) -> dict:
    """Một dòng app_user → thông tin tài khoản (không kèm mật khẩu)."""
    viewer = bool(row["vault"])
    return {"username": row["username"], "full_name": row["full_name"], "email": row["email"], "role": row["role"],
            "created_at": row["created_at"], "vault": row["vault"] if viewer else None,
            "member_ids": json.loads(row["member_ids"] or "[]") if viewer else [],
            "locked": bool(row["locked_at"]), "locked_at": row["locked_at"]}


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
                 (username, full_name.strip(), email.strip(), role, hash_password(password), now_iso()))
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
    if role == "admin":   # quản trị viên luôn có kho riêng, không bao giờ là tài khoản chỉ xem
        conn.execute("UPDATE app_user SET vault=NULL, member_ids=NULL WHERE username=?", (username,))


def set_access(conn: sqlite3.Connection, username: str, vault: str, member_ids: list[str]) -> None:
    """Đặt `username` thành tài khoản CHỈ XEM kho của `vault`, chỉ thấy các thành viên `member_ids` (id 8 ký tự).
    Danh sách rỗng = không thấy ai. Có hiệu lực từ request kế tiếp, không cần đăng nhập lại."""
    u = get(conn, username)
    if not u:
        raise ValueError(f"Không có tài khoản '{username}'.")
    if u["role"] == "admin":
        raise ValueError("Tài khoản quản trị không thể là tài khoản chỉ xem.")
    owner = get(conn, vault) if vault != username else None
    if not owner or owner["vault"]:
        raise ValueError("Kho được xem phải là kho riêng của một tài khoản khác.")
    ids = sorted({str(i) for i in member_ids})
    if not all(MEMBER_ID_RE.match(i) for i in ids):
        raise ValueError("Mã thành viên không hợp lệ.")
    conn.execute("UPDATE app_user SET vault=?, member_ids=? WHERE username=?", (vault, json.dumps(ids), username))


def set_locked(conn: sqlite3.Connection, username: str, locked: bool) -> None:
    """Khoá: không đăng nhập được nữa và bị đăng xuất khỏi mọi thiết bị ngay. Mở khoá: dùng lại được, mật khẩu như cũ."""
    if not get(conn, username):
        raise ValueError(f"Không có tài khoản '{username}'.")
    conn.execute("UPDATE app_user SET locked_at=? WHERE username=?", (now_iso() if locked else None, username))
    if locked:
        conn.execute("DELETE FROM web_session WHERE username=?", (username,))


def get(conn: sqlite3.Connection, username: str) -> dict | None:
    row = conn.execute("SELECT * FROM app_user WHERE username=?", (username,)).fetchone()
    return public(row) if row else None


def list_all(conn: sqlite3.Connection) -> list[dict]:
    return [public(r) for r in conn.execute("SELECT * FROM app_user ORDER BY username")]


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> dict | None:
    """Đúng mật khẩu → tài khoản; sai → None. Đúng mật khẩu nhưng tài khoản đang bị khoá → LoginError (chỉ người biết
    mật khẩu mới biết tài khoản bị khoá)."""
    row = conn.execute("SELECT * FROM app_user WHERE username=?", ((username or "").strip(),)).fetchone()
    ok = verify_password(password or "", row["password_hash"] if row else _DUMMY)
    if not (row and ok):
        return None
    if row["locked_at"]:
        raise LoginError("Tài khoản này đang bị khoá — nhờ người quản trị mở lại.")
    return public(row)
