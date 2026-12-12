"""DB của Health Finwealth (MỘT file SQLite, quyền 600, mã hoá SQLCipher khi có HF_DB_KEY): hồ sơ FHIR (store/),
tài khoản, phiên, sổ bảo hiểm & bồi thường, nhắc thuốc, danh bạ bác sĩ, bố cục bảng điều khiển.

Sổ bảo hiểm giữ phần tiền và quy trình (chưa nộp → đã nộp → chờ bổ sung → đã trả), nối với hồ sơ y khoa bằng
`encounter_id`. Thành viên được định danh bằng `member_key` = TÀI KHOẢN | tên bỏ dấu | ngày sinh. Tài khoản đứng đầu
khoá để mọi truy vấn tự giới hạn trong kho của người đăng nhập.
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Iterator

from .compact import fold
from .config import env
from .lite import lite_json
from . import sealed
from .dates import check_day, days_between, now_iso, today_iso
from .errors import DatabaseLocked

DB_PATH = Path(env("LEDGER_DB") or Path(__file__).resolve().parents[1] / "data" / "family.db")

# Trạng thái hồ sơ bồi thường (bảo hiểm tư nhân, nộp sau khi khám)
CLAIM_STATUS = {
    "chua_nop": "Chưa nộp",
    "da_nop": "Đã nộp",
    "cho_bo_sung": "Chờ bổ sung",
    "da_tra": "Đã chi trả",
    "tu_choi": "Bị từ chối",
    "khong_nop": "Không nộp",
}
OPEN_STATUSES = ("chua_nop", "da_nop", "cho_bo_sung")

SCHEMA = """
CREATE TABLE IF NOT EXISTS coverage (
    id INTEGER PRIMARY KEY,
    member_key TEXT NOT NULL,
    member_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('bhyt', 'tu_nhan')),
    insurer TEXT NOT NULL,
    card_number TEXT,
    benefit_percent INTEGER,
    primary_facility TEXT,
    annual_limit INTEGER,
    claim_deadline_days INTEGER,
    valid_from TEXT,
    valid_to TEXT,
    note TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document (
    draft_id TEXT PRIMARY KEY,
    member_key TEXT NOT NULL,
    member_name TEXT NOT NULL,
    doc_date TEXT,
    kind TEXT NOT NULL,
    facility TEXT,
    encounter_id TEXT,
    files TEXT,
    has_meds INTEGER NOT NULL DEFAULT 0,
    has_labs INTEGER NOT NULL DEFAULT 0,
    committed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invoice (
    id INTEGER PRIMARY KEY,
    draft_id TEXT NOT NULL REFERENCES document(draft_id),
    member_key TEXT NOT NULL,
    member_name TEXT NOT NULL,
    visit_date TEXT,
    facility TEXT,
    invoice_number TEXT,
    total_amount INTEGER,
    insurance_paid INTEGER,
    patient_paid INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS claim (
    id INTEGER PRIMARY KEY,
    member_key TEXT NOT NULL,
    member_name TEXT NOT NULL,
    coverage_id INTEGER REFERENCES coverage(id),
    insurer TEXT NOT NULL,
    visit_date TEXT,
    facility TEXT,
    amount_claimed INTEGER,
    amount_paid INTEGER,
    status TEXT NOT NULL,
    deadline TEXT,
    claim_number TEXT,
    submitted_at TEXT,
    resolved_at TEXT,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (member_key, insurer, visit_date, facility)
);
-- persistent: 1 = tick "Duy trì đăng nhập" (cookie giữ 30 ngày), 0 = cookie mất khi đóng trình duyệt, phiên tối đa
-- 12 giờ (web/auth.py). Cột có sau: DB cũ được thêm ở ADDED_COLUMNS, phiên cũ = 1 (trước đây mọi phiên giữ 30 ngày).
CREATE TABLE IF NOT EXISTS web_session (
    id_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    persistent INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS claim_event (
    id INTEGER PRIMARY KEY,
    claim_id INTEGER NOT NULL REFERENCES claim(id),
    at TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT
);
-- Bố cục bảng điều khiển (trang Tổng quan) của từng tài khoản: JSON danh sách ô (web/dashboard.py)
CREATE TABLE IF NOT EXISTS dashboard (
    owner TEXT PRIMARY KEY,
    layout TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
-- Danh bạ bác sĩ (web/practitioners.py): thông tin do người dùng nhập; name_key = tên bỏ dấu, bỏ học hàm
CREATE TABLE IF NOT EXISTS practitioner_card (
    owner TEXT NOT NULL,
    name_key TEXT NOT NULL,
    name TEXT NOT NULL,
    specialty TEXT,
    workplace TEXT,
    phone TEXT,
    email TEXT,
    address TEXT,
    gender TEXT,
    note TEXT,
    favorite INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner, name_key)
);
-- Nhắc uống thuốc (web/reminders.py): source_ref = "<source_id>/<resource_id>" của MedicationRequest trong kho
CREATE TABLE IF NOT EXISTS med_reminder (
    id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL,
    member_key TEXT NOT NULL,
    member_name TEXT NOT NULL,
    member_id TEXT,
    med_name TEXT NOT NULL,
    dosage TEXT,
    times TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT,
    visit_date TEXT,
    facility TEXT,
    conditions TEXT,
    source_ref TEXT,
    note TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (owner, source_ref)
);
-- Việc cần làm đã "Bỏ qua" (web/actions.py): đã biết, không làm — không nhắc nữa ở đâu cả (Việc cần làm, Lịch tái khám,
-- thẻ sức khoẻ, file lịch). owner = chủ kho: tài khoản chỉ xem cũng không còn thấy. key gắn với DỮ LIỆU gây ra nhắc
-- (ngày hẹn + nơi hẹn, ngày đo, ngày đơn…) → có số liệu mới thì nhắc lại. Một lần bấm = các key cùng `at`.
CREATE TABLE IF NOT EXISTS action_skip (
    owner TEXT NOT NULL,
    member_id TEXT NOT NULL,
    key TEXT NOT NULL,
    title TEXT NOT NULL,
    at TEXT NOT NULL,
    PRIMARY KEY (owner, member_id, key)
);
-- Dinh dưỡng (nutrition.py): sữa, bữa ăn, món thường ăn do gia đình khai — mỗi lần cập nhật là MỘT bản mới có ngày áp
-- dụng (since), không sửa bản cũ, để đối chiếu với đường cân nặng. data: JSON (nutrition.from_form).
CREATE TABLE IF NOT EXISTS nutrition_plan (
    id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL,
    member_id TEXT NOT NULL,
    since TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS nutrition_plan_member ON nutrition_plan (owner, member_id, since);
CREATE TABLE IF NOT EXISTS med_dose (
    reminder_id INTEGER NOT NULL REFERENCES med_reminder(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    slot TEXT NOT NULL,
    taken_at TEXT NOT NULL,
    PRIMARY KEY (reminder_id, day, slot)
);
-- Xem theo cơ quan (organs.py): chỉ số NGOÀI danh mục chủ kho đã xếp vào cơ quan (status approved, source user/ai)
-- hoặc AI trên máy gợi ý đang chờ duyệt (pending). analyte_key = analytes.key; organ = khoá trong organs.ORGANS hoặc 'khac'.
CREATE TABLE IF NOT EXISTS organ_map (
    owner TEXT NOT NULL,
    analyte_key TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    organ TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved')),
    source TEXT NOT NULL DEFAULT 'user',
    reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner, analyte_key)
);
-- ================= Kho hồ sơ (store/) =================
-- Tài khoản đăng nhập. password_hash: scrypt (store/users.py)
-- vault: tài khoản CHỈ XEM — mở kho của tài khoản này, chỉ thấy các thành viên trong member_ids (JSON); NULL = kho riêng.
-- locked_at: bị khoá lúc nào (NULL = dùng được). Ba cột này có sau: DB cũ được thêm cột ở ADDED_COLUMNS.
CREATE TABLE IF NOT EXISTS app_user (
    username TEXT PRIMARY KEY,
    full_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    password_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    vault TEXT,
    member_ids TEXT,
    locked_at TEXT
);
-- Một NGUỒN = một lần tải bundle / một phiếu nhập.
CREATE TABLE IF NOT EXISTS fhir_source (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    platform_type TEXT NOT NULL DEFAULT 'manual',
    label TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS fhir_source_owner ON fhir_source (owner);
-- Bản ghi FHIR gốc (JSON) + 2 cột chỉ mục để sắp xếp/lọc (sort_date, sort_title)
CREATE TABLE IF NOT EXISTS fhir_resource (
    source_id TEXT NOT NULL REFERENCES fhir_source(id) ON DELETE CASCADE,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    sort_date TEXT,
    sort_title TEXT,
    raw TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, resource_type, resource_id)
);
CREATE INDEX IF NOT EXISTS fhir_resource_by_type ON fhir_resource (resource_type, source_id, sort_date);
CREATE INDEX IF NOT EXISTS fhir_resource_by_id ON fhir_resource (source_id, resource_id);
-- Bản nhẹ (lite.py) của bản ghi có tệp nhúng lớn: cùng JSON, nội dung tệp thay bằng dấu. Truy vấn danh sách đọc bản này
-- (không giải mã hàng chục MB ảnh mỗi trang); xem / tải tệp đọc bản đầy đủ. Chỉ có dòng cho bản ghi có tệp nhúng lớn.
CREATE TABLE IF NOT EXISTS fhir_resource_lite (
    source_id TEXT NOT NULL REFERENCES fhir_source(id) ON DELETE CASCADE,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    raw TEXT NOT NULL,
    PRIMARY KEY (source_id, resource_type, resource_id)
);
-- Đánh dấu việc chuyển đổi một lần đã làm (vd. lite_v1: đã tạo bản nhẹ cho dữ liệu có từ trước).
CREATE TABLE IF NOT EXISTS ledger_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def member_key(name: str, birth_date: str | None, owner: str) -> str:
    """Khoá thành viên trong sổ: TÀI KHOẢN | tên bỏ dấu | ngày sinh (cùng cặp tên + ngày sinh với records.member_id)."""
    if not owner:
        raise ValueError("Thiếu tài khoản sở hữu (owner)")
    return f"{owner}|{fold(name)}|{birth_date or ''}"


def files_dir(*sub: str) -> Path:
    """Thư mục file gốc cạnh DB (data/files/…), quyền 700 — tạo nếu chưa có."""
    path = DB_PATH.parent.joinpath("files", *sub)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(DB_PATH.parent / "files", 0o700)
    return path


def write_private(path: Path, data: bytes) -> None:
    """Ghi file chứa dữ liệu sức khoẻ: quyền 600 ngay từ lúc tạo (không có khoảnh khắc nào người khác đọc được), mã hoá
    bằng HF_DB_KEY (sealed.py). Đọc lại bằng sealed.read()."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(sealed.seal(data))


def _owner_clause(owner: str | None) -> tuple[str, list]:
    """Giới hạn theo tài khoản: member_key bắt đầu ĐÚNG bằng '<owner>|'. KHÔNG dùng LIKE — '_' và '%' là ký tự đại diện,
    'qa_b|%' khớp cả 'qaxb|…' → tài khoản này thấy/sửa được hồ sơ bồi thường của tài khoản khác."""
    if owner is None:
        return "", []
    prefix = owner + "|"
    return " AND substr(member_key, 1, ?) = ? ", [len(prefix), prefix]


def parse_money(text: str | int | float | None) -> int | None:
    """'1.250.000 đ' → 1250000; '1.250.000,00 đ' → 1250000; '80%' → 80. Số nguyên kiểu VN: bỏ phần lẻ thập phân 2 chữ số
    cuối (hoá đơn điện tử ghi ,00 / .00), mọi dấu . , còn lại là phân cách nghìn."""
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return int(text)
    s = re.sub(r"[.,]\d{2}(?=\s*(?:đ|d|vnd|vnđ)?\s*$)", "", str(text).strip(), flags=re.I)
    digits = re.sub(r"[^\d]", "", s)
    return int(digits) if digits else None


def _db_key() -> str:
    return env("HF_DB_KEY")


def _driver(key: str):
    """sqlite3 thường, hoặc sqlcipher3 (cùng DB-API) khi có HF_DB_KEY → cả file DB được mã hoá."""
    if not key:
        return sqlite3
    try:
        from sqlcipher3 import dbapi2  # type: ignore[import-not-found]
    except ImportError as exc:
        raise DatabaseLocked("Có HF_DB_KEY nhưng chưa cài SQLCipher: .venv/bin/pip install sqlcipher3-binary") from exc
    return dbapi2


_schema_ready: set[str] = set()

# SQLCipher dẫn xuất khoá mã hoá từ HF_DB_KEY bằng PBKDF2 (256.000 vòng, ~190ms) MỖI lần mở DB — một trang mở 3–4 lần.
# Dẫn xuất MỘT lần / tiến trình rồi mở bằng khoá thô x'<khoá><salt>' (đúng khoá đó, salt = 16 byte đầu file): file và
# cách mã hoá giữ nguyên, chỉ bỏ việc tính lại. Khoá thô không mở được (file bị thay, đã đổi khoá) → tự mở lại bằng
# HF_DB_KEY và tính lại. "" = không dùng được khoá thô cho file này (vd. có header không mã hoá) — khỏi thử lại.
_raw_keys: dict[tuple[str, str], str] = {}
_KDF_HASH = {"PBKDF2_HMAC_SHA512": "sha512", "PBKDF2_HMAC_SHA256": "sha256", "PBKDF2_HMAC_SHA1": "sha1"}


def _derive_raw_key(conn, path: Path, key: str, drv) -> str:
    """Khoá thô tương đương HF_DB_KEY cho file `path` (conn: đã mở bằng HF_DB_KEY), đã thử mở được; "" nếu không dùng được."""
    try:
        alg = str(conn.execute("PRAGMA cipher_kdf_algorithm").fetchone()[0])
        rounds = int(conn.execute("PRAGMA kdf_iter").fetchone()[0])
        if int(conn.execute("PRAGMA cipher_plaintext_header_size").fetchone()[0] or 0):
            return ""   # có header không mã hoá → salt không nằm ở 16 byte đầu
        with open(path, "rb") as f:
            salt = f.read(16)
        if len(salt) != 16 or alg not in _KDF_HASH:
            return ""
        raw = "x'" + hashlib.pbkdf2_hmac(_KDF_HASH[alg], key.encode(), salt, rounds, 32).hex() + salt.hex() + "'"
        test = drv.connect(path)
        try:
            test.execute(f'PRAGMA key = "{raw}"')
            test.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            test.close()
        return raw
    except (drv.DatabaseError, OSError, TypeError, ValueError):
        return ""


def _unlock(conn, key: str, raw: str | None) -> None:
    conn.execute(f'PRAGMA key = "{raw}"' if raw else "PRAGMA key = '" + key.replace("'", "''") + "'")
    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()   # sai khoá / file chưa mã hoá → lỗi ngay đây

# Cột thêm vào bảng ĐÃ CÓ trong DB đang chạy (CREATE TABLE IF NOT EXISTS không thêm cột vào bảng cũ). Cột mới phải có
# cả trong SCHEMA (DB tạo mới) lẫn ở đây (DB tạo trước khi có cột).
ADDED_COLUMNS = [
    ("app_user", "vault", "TEXT"),
    ("app_user", "member_ids", "TEXT"),
    ("app_user", "locked_at", "TEXT"),
    ("web_session", "persistent", "INTEGER NOT NULL DEFAULT 1"),
]


def _backfill_lite(conn) -> None:
    """MỘT lần cho DB có từ trước bản nhẹ: đọc qua mọi bản ghi, tạo bản nhẹ cho bản ghi có tệp nhúng lớn (vài giây).
    Bản ghi mới có bản nhẹ ngay khi nhập (LocalStore.upload_bundle)."""
    if conn.execute("SELECT 1 FROM ledger_meta WHERE key='lite_v1'").fetchone():
        return
    rows = []
    for sid, rtype, rid, raw in conn.execute("SELECT source_id, resource_type, resource_id, raw FROM fhir_resource"):
        lite = lite_json(raw)
        if lite:
            rows.append((sid, rtype, rid, lite))
    conn.executemany("INSERT OR REPLACE INTO fhir_resource_lite VALUES (?,?,?,?)", rows)
    conn.execute("INSERT OR REPLACE INTO ledger_meta VALUES ('lite_v1', ?)", (now_iso(),))
    conn.commit()


def _add_columns(conn, drv) -> None:
    for table, column, decl in ADDED_COLUMNS:
        if column in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        except drv.OperationalError as exc:   # tiến trình khác vừa thêm đúng cột này
            if "duplicate column" not in str(exc):
                raise


def open_db(path: Path | None = None) -> sqlite3.Connection:
    """Mở DB (tạo nếu chưa có, quyền 600), áp khoá SQLCipher nếu có, bật khoá ngoại, tạo bảng còn thiếu."""
    path = path or DB_PATH
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fresh = not path.exists()
    key = _db_key()
    drv = _driver(key)
    conn = drv.connect(path)
    if fresh:
        os.chmod(path, 0o600)
    cached = (str(path.resolve()), key)
    raw = _raw_keys.get(cached) if key and not fresh else None
    try:
        if not key:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()   # file đã mã hoá mà thiếu khoá → lỗi ở đây
        else:
            try:
                _unlock(conn, key, raw)
            except drv.DatabaseError:
                if not raw:
                    raise
                _raw_keys.pop(cached, None)      # khoá thô cũ không còn đúng → mở lại bằng HF_DB_KEY
                conn.close()
                conn = drv.connect(path)
                raw = None
                _unlock(conn, key, None)
    except drv.DatabaseError as exc:
        conn.close()
        hint = ("sai HF_DB_KEY" if key else "file đã mã hoá — đặt HF_DB_KEY") if not fresh else str(exc)
        raise DatabaseLocked(f"Không mở được {path.name}: {hint}. File cũ chưa mã hoá thì chạy: "
                             "python -m health_finwealth.store encrypt-db") from exc
    if key and not fresh and cached not in _raw_keys:
        _raw_keys[cached] = _derive_raw_key(conn, path, key, drv)
    conn.row_factory = drv.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) not in _schema_ready or fresh:
        conn.executescript(SCHEMA)
        _add_columns(conn, drv)
        _backfill_lite(conn)
        _schema_ready.add(str(path))
    return conn


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = open_db(path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ------------------------------------------------------------------ sao lưu, đổi khoá (store backup / rekey)
def verify_copy(path: Path, key: str, quiet: bool = False) -> int:
    """Mở một file DB (bản sao lưu, hoặc DB vừa đổi khoá) bằng khoá `key` y như lúc khôi phục: quick_check phải "ok"
    → số bản ghi FHIR. Không mở được / hỏng → DatabaseLocked. quiet: đang DÒ xem khoá có đúng không (rekey) — tắt log
    "hmac check failed" SQLCipher tự in ra stderr khi sai khoá."""
    drv = _driver(key)
    conn = drv.connect(path)
    try:
        if key:
            if quiet:
                conn.execute("PRAGMA cipher_log_level = NONE")
            try:
                _unlock(conn, key, None)
            finally:
                if quiet:
                    conn.execute("PRAGMA cipher_log_level = WARN")
        check = conn.execute("PRAGMA quick_check").fetchone()[0]
        if check != "ok":
            raise DatabaseLocked(f"{path.name} hỏng: {check}")
        return int(conn.execute("SELECT count(*) FROM fhir_resource").fetchone()[0])
    except drv.DatabaseError as exc:
        raise DatabaseLocked(f"Không mở được {path.name} bằng khoá này ({exc}).") from exc
    finally:
        conn.close()


def snapshot(dest: Path) -> int:
    """Bản chụp NHẤT QUÁN của DB vào `dest`, chạy được khi web đang ghi: có HF_DB_KEY → sqlcipher_export sang file mới
    mã hoá bằng CÙNG khoá (không bao giờ có bản trần); không có khoá → VACUUM INTO. Mở thử bản chụp bằng khoá, đủ số bản
    ghi mới đổi tên từ .part → trả số bản ghi FHIR. Lỗi giữa chừng không để lại file dở."""
    key = _db_key()
    tmp = dest.with_name(dest.name + ".part")
    tmp.unlink(missing_ok=True)
    conn = open_db()
    try:
        if key:
            conn.execute("ATTACH DATABASE ? AS bk KEY ?", (str(tmp), key))
            conn.execute("SELECT sqlcipher_export('bk')")
            conn.execute("DETACH DATABASE bk")
        else:
            conn.execute("VACUUM INTO ?", (str(tmp),))
        expect = int(conn.execute("SELECT count(*) FROM fhir_resource").fetchone()[0])
        os.chmod(tmp, 0o600)
        got = verify_copy(tmp, key)
        if got != expect:
            raise DatabaseLocked(f"Bản chụp thiếu dữ liệu ({got}/{expect} bản ghi).")
        os.replace(tmp, dest)
        return got
    finally:
        conn.close()
        tmp.unlink(missing_ok=True)


def rekey(new_key: str) -> None:
    """Đổi khoá DB sang `new_key` (PRAGMA rekey: mã hoá lại mọi trang trong MỘT giao dịch — hỏng giữa chừng thì DB vẫn ở
    khoá cũ). Web phải đang dừng (store rekey kiểm tra)."""
    if not _db_key():
        raise DatabaseLocked("DB chưa mã hoá — dùng encrypt-db, không phải rekey.")
    conn = open_db()
    try:
        conn.execute("PRAGMA rekey = '" + new_key.replace("'", "''") + "'")
    finally:
        conn.close()
    _raw_keys.clear()
    _schema_ready.clear()


# ------------------------------------------------------------------ bảo hiểm
def upsert_coverage(conn: sqlite3.Connection, *, owner: str, member_name: str, birth_date: str | None, kind: str,
                    insurer: str,
                    card_number: str | None = None, benefit_percent: int | None = None,
                    primary_facility: str | None = None, annual_limit: int | None = None,
                    claim_deadline_days: int | None = None, valid_from: str | None = None,
                    valid_to: str | None = None, note: str | None = None) -> int:
    if kind not in ("bhyt", "tu_nhan"):
        raise ValueError("kind là 'bhyt' hoặc 'tu_nhan'")
    if not insurer or not insurer.strip():
        raise ValueError("Cần tên đơn vị bảo hiểm")
    check_day(valid_from, "Ngày hiệu lực")   # ngày sai dạng làm phép so chuỗi (còn hiệu lực? còn hạn mức?) ra kết quả sai
    check_day(valid_to, "Ngày hết hạn")
    if valid_from and valid_to and valid_to < valid_from:
        raise ValueError("Ngày hết hạn trước ngày hiệu lực")
    key = member_key(member_name, birth_date, owner)
    # Mỗi KỲ hợp đồng là một dòng: cùng công ty gia hạn năm sau (valid_from khác) không ghi đè kỳ cũ,
    # để hồ sơ bồi thường cũ vẫn gắn đúng hợp đồng + hạn mức của kỳ đó. Đổi công ty = thêm dòng mới.
    row = conn.execute("SELECT id FROM coverage WHERE member_key=? AND kind=? AND lower(insurer)=lower(?) "
                       "AND valid_from IS ?", (key, kind, insurer.strip(), valid_from)).fetchone()
    values = (member_name, card_number, benefit_percent, primary_facility, annual_limit, claim_deadline_days,
              valid_from, valid_to, note, now_iso())
    if row:
        conn.execute("""UPDATE coverage SET member_name=?, card_number=?, benefit_percent=?, primary_facility=?,
                        annual_limit=?, claim_deadline_days=?, valid_from=?, valid_to=?, note=?, updated_at=?
                        WHERE id=?""", (*values, row["id"]))
        return row["id"]
    cur = conn.execute("""INSERT INTO coverage (member_key, kind, insurer, member_name, card_number, benefit_percent,
                          primary_facility, annual_limit, claim_deadline_days, valid_from, valid_to, note, updated_at)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", (key, kind, insurer.strip(), *values))
    return cur.lastrowid


def delete_coverage(conn: sqlite3.Connection, coverage_id: int, key: str) -> bool:
    """Xoá một thẻ của thành viên `key`. Thẻ đã gắn hồ sơ bồi thường thì giữ (hồ sơ cũ cần hợp đồng + hạn mức của kỳ đó)."""
    cur = conn.execute("DELETE FROM coverage WHERE id=? AND member_key=? AND id NOT IN "
                       "(SELECT coverage_id FROM claim WHERE coverage_id IS NOT NULL)", (coverage_id, key))
    return cur.rowcount > 0


def coverages(conn: sqlite3.Connection, key: str | None = None, *, owner: str | None = None) -> list[dict]:
    """Thẻ của một người (key) hoặc mọi thẻ của một tài khoản (owner). Không có cả hai → lỗi (tránh lộ chéo)."""
    if key:
        q, args = "SELECT * FROM coverage WHERE member_key=?", [key]
    elif owner:
        clause, args = _owner_clause(owner)
        q = "SELECT * FROM coverage WHERE 1=1" + clause
    else:
        raise ValueError("coverages() cần key hoặc owner")
    return [dict(r) for r in conn.execute(q + " ORDER BY member_name, kind", args)]


def coverage_on(conn: sqlite3.Connection, key: str, on: str | None, kind: str = "tu_nhan") -> sqlite3.Row | None:
    """Hợp đồng còn hiệu lực vào ngày `on` (ngày khám). Nhiều kỳ chồng nhau thì lấy kỳ bắt đầu muộn nhất."""
    rows = conn.execute("SELECT * FROM coverage WHERE member_key=? AND kind=? "
                        "ORDER BY COALESCE(valid_from, '') DESC, id DESC", (key, kind)).fetchall()
    for r in rows:
        if on and ((r["valid_from"] and on[:10] < r["valid_from"]) or (r["valid_to"] and on[:10] > r["valid_to"])):
            continue
        return r
    return None


# ------------------------------------------------------------------ giấy tờ, hoá đơn, bồi thường
def record_document(conn: sqlite3.Connection, *, draft_id: str, member: dict, doc_date: str | None, kind: str,
                    facility: str | None, encounter_id: str | None, files: list[str],
                    billing: dict | None, has_meds: bool = False, has_labs: bool = False) -> dict:
    """Ghi một phiếu vừa nhập vào sổ; nếu có tiền người bệnh trả và người đó có bảo hiểm tư nhân còn hạn
    → mở (hoặc cộng dồn vào) hồ sơ bồi thường của lần khám đó. Trả về {'invoice_id', 'claim_id'}."""
    key = member_key(member["name"], member.get("birth_date"), member["owner"])
    conn.execute("""INSERT OR REPLACE INTO document (draft_id, member_key, member_name, doc_date, kind, facility,
                    encounter_id, files, has_meds, has_labs, committed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                 (draft_id, key, member["name"], doc_date, kind, facility, encounter_id, "\n".join(files),
                  int(has_meds), int(has_labs), now_iso()))
    out: dict = {"invoice_id": None, "claim_id": None}
    if not billing:
        return out
    visit_date = billing.get("invoice_date") or doc_date
    total = parse_money(billing.get("total_amount"))
    ins = parse_money(billing.get("insurance_paid"))
    paid = parse_money(billing.get("patient_paid"))
    if paid is None and total is not None:
        paid = total - (ins or 0)
    if billing.get("invoice_number") and conn.execute(
            "SELECT 1 FROM invoice WHERE member_key=? AND invoice_number=? AND visit_date IS ?",
            (key, billing["invoice_number"], visit_date)).fetchone():
        return out   # cùng số hoá đơn đã ghi (nhập lại phiếu cũ) → không tính tiền / cộng bồi thường lần hai
    cur = conn.execute("""INSERT INTO invoice (draft_id, member_key, member_name, visit_date, facility, invoice_number,
                          total_amount, insurance_paid, patient_paid, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       (draft_id, key, member["name"], visit_date, facility, billing.get("invoice_number"),
                        total, ins, paid, now_iso()))
    out["invoice_id"] = cur.lastrowid
    cov = coverage_on(conn, key, visit_date)
    if cov is None or not paid:
        return out
    deadline = None
    if visit_date and cov["claim_deadline_days"]:
        deadline = (date.fromisoformat(visit_date[:10]) + timedelta(days=cov["claim_deadline_days"])).isoformat()
    existing = conn.execute("""SELECT id, amount_claimed FROM claim WHERE member_key=? AND insurer=? AND visit_date IS ?
                               AND facility IS ?""", (key, cov["insurer"], visit_date, facility)).fetchone()
    if existing:  # nhiều hoá đơn cùng một lần khám (khám + thuốc) → cộng dồn
        conn.execute("UPDATE claim SET amount_claimed=?, updated_at=? WHERE id=?",
                     ((existing["amount_claimed"] or 0) + paid, now_iso(), existing["id"]))
        out["claim_id"] = existing["id"]
        return out
    cur = conn.execute("""INSERT INTO claim (member_key, member_name, coverage_id, insurer, visit_date, facility,
                          amount_claimed, status, deadline, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                       (key, member["name"], cov["id"], cov["insurer"], visit_date, facility, paid, "chua_nop",
                        deadline, now_iso(), now_iso()))
    out["claim_id"] = cur.lastrowid
    conn.execute("INSERT INTO claim_event (claim_id, at, status, note) VALUES (?,?,?,?)",
                 (cur.lastrowid, now_iso(), "chua_nop", "Tự tạo từ hoá đơn"))
    return out


def update_claim(conn: sqlite3.Connection, claim_id: int, *, owner: str | None = None, status: str | None = None,
                 amount_paid: int | None = None, claim_number: str | None = None, note: str | None = None,
                 on: str | None = None) -> dict:
    clause, args = _owner_clause(owner)
    row = conn.execute("SELECT * FROM claim WHERE id=?" + clause, (claim_id, *args)).fetchone()
    if row is None:
        raise ValueError(f"Không có hồ sơ bồi thường #{claim_id}")
    if status and status not in CLAIM_STATUS:
        raise ValueError(f"Trạng thái là một trong: {', '.join(CLAIM_STATUS)}")
    if status == "da_tra" and amount_paid is None and row["amount_paid"] is None:
        raise ValueError("Đánh dấu 'đã chi trả' cần số tiền thực nhận (amount_paid).")
    check_day(on, "Ngày cập nhật")
    day = on or today_iso()
    fields = {"updated_at": now_iso()}
    if status:
        fields["status"] = status
        if status == "da_nop" and not row["submitted_at"]:
            fields["submitted_at"] = day
        if status in ("da_tra", "tu_choi", "khong_nop"):
            fields["resolved_at"] = day
    if amount_paid is not None:
        fields["amount_paid"] = amount_paid
    if claim_number:
        fields["claim_number"] = claim_number
    if note:
        fields["note"] = note
    conn.execute(f"UPDATE claim SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), claim_id))
    if status or note:
        conn.execute("INSERT INTO claim_event (claim_id, at, status, note) VALUES (?,?,?,?)",
                     (claim_id, now_iso(), status or row["status"], note))
    return get_claim(conn, claim_id, owner=owner)


# Giấy tờ thường cần cho hồ sơ bồi thường ngoại trú của bảo hiểm sức khoẻ tư nhân — danh sách THAM KHẢO,
# điều khoản cụ thể theo hợp đồng của từng năm (đọc lại trong app của đơn vị bảo hiểm khi nộp).
def checklist(conn: sqlite3.Connection, claim: dict) -> list[dict]:
    """Giấy tờ của LẦN KHÁM này (cùng người, cùng ngày) đã có trong hồ sơ hay chưa."""
    rows = conn.execute("SELECT kind, has_meds, has_labs FROM document WHERE member_key=? AND doc_date IS ?",
                        (claim["member_key"], claim["visit_date"])).fetchall()
    kinds = {r["kind"] for r in rows}
    has_meds = any(r["has_meds"] for r in rows)
    has_tests = any(r["has_labs"] for r in rows) or bool({"xet_nghiem", "chan_doan_hinh_anh"} & kinds)
    has_invoice = "hoa_don" in kinds or conn.execute(
        "SELECT 1 FROM invoice WHERE member_key=? AND visit_date IS ?", (claim["member_key"], claim["visit_date"])
    ).fetchone() is not None
    items = [
        {"code": "hoa_don", "label": "Hoá đơn / biên lai viện phí", "have": has_invoice},
        {"code": "kham", "label": "Phiếu khám hoặc giấy ra viện (có chẩn đoán)",
         "have": bool({"phieu_kham", "giay_ra_vien", "kham_suc_khoe"} & kinds)},
    ]
    if has_meds or "don_thuoc" in kinds:
        items.append({"code": "don_thuoc", "label": "Đơn thuốc", "have": True})
    if has_tests:
        items.append({"code": "xet_nghiem", "label": "Kết quả xét nghiệm / chẩn đoán hình ảnh", "have": True})
    return items


def get_claim(conn: sqlite3.Connection, claim_id: int, owner: str | None = None) -> dict:
    clause, args = _owner_clause(owner)
    row = conn.execute("SELECT * FROM claim WHERE id=?" + clause, (claim_id, *args)).fetchone()
    if row is None:
        raise ValueError(f"Không có hồ sơ bồi thường #{claim_id}")
    c = dict(row)
    c["status_label"] = CLAIM_STATUS[c["status"]]
    c["checklist"] = checklist(conn, c)
    paths = [f for r in conn.execute("SELECT files FROM document WHERE member_key=? AND doc_date IS ?",
                                     (c["member_key"], c["visit_date"])) for f in (r["files"] or "").split("\n") if f]
    c["files"] = [f for f in paths if os.path.isfile(f)]
    c["files_missing"] = len(paths) - len(c["files"])
    c["history"] = [dict(e) for e in conn.execute(
        "SELECT at, status, note FROM claim_event WHERE claim_id=? ORDER BY id", (claim_id,))]
    if c["deadline"] and c["status"] == "chua_nop":
        c["days_left"] = days_between(today_iso(), c["deadline"])
    return c


def claims(conn: sqlite3.Connection, *, owner: str | None, status: str | None = None, key: str | None = None,
           open_only: bool = False) -> list[dict]:
    clause, oargs = _owner_clause(owner)
    q, args = "SELECT id FROM claim WHERE 1=1" + clause, list(oargs)
    if status:
        q += " AND status=?"
        args.append(status)
    if open_only:
        q += f" AND status IN ({','.join('?' * len(OPEN_STATUSES))})"
        args += OPEN_STATUSES
    if key:
        q += " AND member_key=?"
        args.append(key)
    q += " ORDER BY CASE status WHEN 'chua_nop' THEN 0 WHEN 'cho_bo_sung' THEN 1 WHEN 'da_nop' THEN 2 ELSE 3 END, " \
         "deadline IS NULL, deadline, visit_date DESC"
    return [get_claim(conn, r["id"], owner=owner) for r in conn.execute(q, args)]


def invoices(conn: sqlite3.Connection, *, owner: str | None, start: str | None = None, end: str | None = None) -> list[dict]:
    """Hoá đơn đã nhập (mỗi phiếu có tiền một dòng) có ngày khám trong [start, end] (ISO, None = không giới hạn): tổng chi
    phí, BHYT trả, người bệnh trả — trang Bồi thường ghép theo lần khám (web/costs.py)."""
    clause, args = _owner_clause(owner)
    q = "SELECT * FROM invoice WHERE 1=1" + clause
    if start:
        q += " AND substr(visit_date, 1, 10) >= ?"
        args = [*args, start]
    if end:
        q += " AND substr(visit_date, 1, 10) <= ?"
        args = [*args, end]
    return [dict(r) for r in conn.execute(q + " ORDER BY visit_date DESC, id", args)]


def money_summary(conn: sqlite3.Connection, year: int | None = None, key: str | None = None, *,
                  owner: str | None) -> dict:
    year = year or date.today().year
    like = f"{year}-%"
    clause, oargs = _owner_clause(owner)
    where, args = "visit_date LIKE ?" + clause, [like, *oargs]
    if key:
        where += " AND member_key=?"
        args.append(key)
    inv = conn.execute(f"""SELECT COALESCE(SUM(total_amount),0) t, COALESCE(SUM(insurance_paid),0) b,
                           COALESCE(SUM(patient_paid),0) p FROM invoice WHERE {where}""", args).fetchone()
    cl = conn.execute(f"""SELECT COALESCE(SUM(CASE WHEN status='da_tra' THEN amount_paid END),0) paid,
                          COALESCE(SUM(CASE WHEN status IN ('chua_nop','da_nop','cho_bo_sung') THEN amount_claimed END),0) pending
                          FROM claim WHERE {where}""", args).fetchone()
    return {"year": year, "total_cost": inv["t"], "bhyt_paid": inv["b"], "family_paid": inv["p"],
            "private_reimbursed": cl["paid"], "private_pending": cl["pending"],
            "out_of_pocket": inv["p"] - cl["paid"]}


def private_limit_left(conn: sqlite3.Connection, key: str, on: str | None = None) -> list[dict]:
    """Hạn mức còn lại của hợp đồng tư nhân ĐANG hiệu lực (theo kỳ hợp đồng, không theo năm dương lịch)."""
    on = on or today_iso()
    out = []
    for cov in conn.execute("SELECT * FROM coverage WHERE member_key=? AND kind='tu_nhan' AND annual_limit IS NOT NULL",
                            (key,)):
        if (cov["valid_from"] and on < cov["valid_from"]) or (cov["valid_to"] and on > cov["valid_to"]):
            continue
        used = conn.execute("SELECT COALESCE(SUM(amount_paid),0) FROM claim WHERE coverage_id=? AND status='da_tra'",
                            (cov["id"],)).fetchone()[0]
        out.append({"coverage_id": cov["id"], "insurer": cov["insurer"], "valid_from": cov["valid_from"],
                    "valid_to": cov["valid_to"], "limit": cov["annual_limit"], "used": used,
                    "left": cov["annual_limit"] - used})
    return out
