"""Mã hoá file của app trên đĩa — ảnh/PDF phiếu gốc (data/files/) và bản nháp nhập phiếu (drafts/) — bằng HF_DB_KEY.

DB đã mã hoá cả nội dung phiếu (SQLCipher), nhưng file gốc và bản nháp nằm NGOÀI DB nên trước đây để trần trên đĩa và
trong mọi bản sao lưu. Giờ mọi lần ghi đi qua ledger.write_private → seal(): AES-256-GCM với khoá riêng cho file, sinh
từ HF_DB_KEY bằng HKDF-SHA256 (khác khoá của DB). Dạng file: MAGIC (4 byte) + nonce (12) + bản mã + tag (16).

Đọc qua read(path): file có MAGIC → giải mã; không có → trả nguyên (file có từ trước khi mã hoá — `store seal-files`
mã hoá nốt). Không đặt HF_DB_KEY (máy thử, test) → ghi trần, giống DB. Đổi khoá (`store rekey`) mã hoá lại mọi file.
"""
from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import env

MAGIC = b"HFS1"
NONCE = 12
_keys: dict[str, bytes] = {}


class SealError(ValueError):
    """File đã mã hoá mà không mở được (thiếu / sai HF_DB_KEY, file hỏng) — ValueError nên web báo lỗi tiếng Việt."""


def _secret(secret: str | None) -> str:
    return env("HF_DB_KEY") if secret is None else secret


def file_key(secret: str) -> bytes:
    """Khoá AES-256 cho file: HKDF-SHA256 (RFC 5869, một khối) của HF_DB_KEY — không trùng khoá SQLCipher của DB."""
    if secret not in _keys:
        # Hằng số HKDF giữ nguyên tên cũ để file đã mã hoá vẫn mở được.
        prk = hmac.new(b"health-finwealth/sealed", secret.encode(), hashlib.sha256).digest()
        _keys[secret] = hmac.new(prk, b"files v1\x01", hashlib.sha256).digest()
    return _keys[secret]


def fingerprint(secret: str | None = None) -> str:
    """Dấu vân tay 8 ký tự của khoá (sha256) — để đối chiếu khoá cất ngoài máy chủ / biết bản sao lưu cần khoá nào,
    không lộ khoá. Cùng cách tính: printf %s '<khoá>' | sha256sum | cut -c1-8"""
    return hashlib.sha256(_secret(secret).encode()).hexdigest()[:8]


def is_sealed(blob: bytes) -> bool:
    return blob[:len(MAGIC)] == MAGIC


def seal(data: bytes, secret: str | None = None) -> bytes:
    """Mã hoá (đã mã hoá rồi thì giữ nguyên). Không có khoá → trả nguyên."""
    secret = _secret(secret)
    if not secret or is_sealed(data):
        return data
    nonce = os.urandom(NONCE)
    return MAGIC + nonce + AESGCM(file_key(secret)).encrypt(nonce, data, MAGIC)


def unseal(blob: bytes, secret: str | None = None) -> bytes:
    """Giải mã; file chưa mã hoá → trả nguyên."""
    if not is_sealed(blob):
        return blob
    secret = _secret(secret)
    if not secret:
        raise SealError("File đã mã hoá nhưng máy này chưa đặt HF_DB_KEY.")
    try:
        return AESGCM(file_key(secret)).decrypt(blob[len(MAGIC):len(MAGIC) + NONCE], blob[len(MAGIC) + NONCE:], MAGIC)
    except InvalidTag as exc:
        raise SealError("Không giải mã được file — sai HF_DB_KEY hoặc file đã hỏng.") from exc


def read(path: str | Path, secret: str | None = None) -> bytes:
    return unseal(Path(path).read_bytes(), secret)


def write_atomic(path: Path, data: bytes) -> None:
    """Ghi đè an toàn (file tạm cùng thư mục rồi đổi chỗ, quyền 600) — dùng khi mã hoá lại file đang có."""
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def reseal_tree(root: Path, old: str | None, new: str) -> tuple[int, int]:
    """Mã hoá (lại) mọi file dưới `root` bằng khoá `new`: file trần → mã hoá; file mã hoá bằng `old` → giải bằng `old`,
    mã hoá bằng `new`. Bỏ qua file tạm. → (số file đã ghi, số file giữ nguyên vì đã đúng khoá mới)."""
    done = same = 0
    if not root.is_dir():
        return done, same
    for f in sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".") and ".tmp-" not in p.name):
        blob = f.read_bytes()
        if is_sealed(blob):
            try:
                unseal(blob, new)
                same += 1
                continue
            except SealError:
                if not old:
                    raise
            data = unseal(blob, old)
        else:
            data = blob
        write_atomic(f, seal(data, new))
        done += 1
    return done, same
