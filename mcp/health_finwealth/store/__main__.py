"""Quản trị kho riêng (chạy trong thư mục mcp/):

  python -m health_finwealth.store user add <tên> [--admin] [--name "Họ tên"]     tạo tài khoản (hỏi mật khẩu)
  python -m health_finwealth.store user passwd <tên>                                đặt lại mật khẩu
  python -m health_finwealth.store user list                                        loại tài khoản, khoá hay không
  python -m health_finwealth.store stats                                            số nguồn / bản ghi theo tài khoản
  python -m health_finwealth.store encrypt-db                                       mã hoá file DB cũ bằng HF_DB_KEY
  python -m health_finwealth.store seal-files                                       mã hoá file gốc + bản nháp còn để trần
  python -m health_finwealth.store backup [--dir D] [--keep 7]                      sao lưu hằng đêm (crontab máy chủ)
  python -m health_finwealth.store rekey (--generate | < khoá-mới)                  đổi HF_DB_KEY: DB + mọi file
  python -m health_finwealth.store key-info                                         dấu vân tay khoá, file còn trần

Mật khẩu: hỏi trên terminal; chạy không có terminal thì thêm --password-stdin và đưa mật khẩu qua stdin.

Sao lưu (`backup`, crontab 02:20 trên máy chủ; laptop kéo về bằng systemd timer — README "Sao lưu & khôi phục"):
  <dir>/db/family-<ngày-giờ>-k<vân tay>.db   bản chụp DB nhất quán, mã hoá bằng HF_DB_KEY, đã mở thử bằng khoá
  <dir>/files/, <dir>/drafts/                 bản sao đồng bộ file gốc + bản nháp (đã mã hoá, sealed.py)
KHÔNG kèm .env: khoá cất riêng (trình quản lý mật khẩu). `k<vân tay>` cho biết bản đó cần khoá nào.
"""
from __future__ import annotations

import argparse
import getpass
import os
import secrets
import shutil
import socket
import sys
import time
from pathlib import Path

from .. import ledger, sealed
from ..config import ENV_FILE, env, load_env
from ..errors import USER_ERRORS, DatabaseLocked
from . import users

BACKUP_DIR = Path.home() / "backups" / "health_finwealth_nightly"
KEEP = 7


def _password(args, prompt: str = "Mật khẩu: ", confirm: bool = True) -> str:
    if args.password_stdin or not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    pw = getpass.getpass(prompt)
    if confirm and getpass.getpass("Nhập lại: ") != pw:
        raise SystemExit("Hai lần nhập không khớp.")
    return pw


def cmd_user(args) -> None:
    with ledger.connect() as conn:
        if args.action == "list":
            for u in users.list_all(conn):
                kind = f"chỉ xem kho {u['vault']} ({len(u['member_ids'])} người)" if u["vault"] else u["role"]
                print(f"{u['username']:<24} {kind:<34} {'ĐÃ KHOÁ ' if u['locked'] else ''}{u['full_name']}")
            return
        if not args.username:
            raise SystemExit("Thiếu tên đăng nhập.")
        if args.action == "add":
            u = users.create(conn, args.username, _password(args), full_name=args.name or "",
                             role="admin" if args.admin else "user")
            print(f"Đã tạo tài khoản {u['username']} ({u['role']}).")
        elif args.action == "passwd":
            users.set_password(conn, args.username, _password(args, "Mật khẩu mới: "))
            print("Đã đặt lại mật khẩu.")


def cmd_stats(_args) -> None:
    with ledger.connect() as conn:
        print(f"{ledger.DB_PATH}  ·  mã hoá: {'có' if env('HF_DB_KEY') else 'KHÔNG'}")
        for r in conn.execute("SELECT s.owner, count(DISTINCT s.id) n_src, count(r.resource_id) n_res "
                              "FROM fhir_source s LEFT JOIN fhir_resource r ON r.source_id = s.id GROUP BY s.owner"):
            print(f"  {r['owner']:<24} {r['n_src']} nguồn, {r['n_res']} bản ghi")
        print(f"  tài khoản: {', '.join(u['username'] for u in users.list_all(conn)) or '(chưa có)'}")


def cmd_encrypt_db(_args) -> None:
    """Mã hoá file DB chưa mã hoá (sqlcipher_export sang file mới rồi đổi chỗ). Dừng web trước khi chạy."""
    key = env("HF_DB_KEY")
    if not key:
        raise SystemExit("Đặt HF_DB_KEY (chuỗi ngẫu nhiên dài, vd `openssl rand -hex 32`) trong mcp/.env trước.")
    path = ledger.DB_PATH
    if not path.exists():
        print("Chưa có file DB — file mới sẽ được tạo ở dạng mã hoá.")
        return
    try:
        ledger.open_db(path).close()
        print("File DB đã được mã hoá bằng HF_DB_KEY — không cần làm gì.")
        return
    except DatabaseLocked:
        pass
    from sqlcipher3 import dbapi2  # type: ignore[import-not-found]  (open_db ở trên đã báo nếu thiếu)
    tmp = path.with_name(path.name + ".encrypting")
    tmp.unlink(missing_ok=True)
    plain = dbapi2.connect(path)
    try:
        try:
            plain.execute("SELECT count(*) FROM sqlite_master").fetchone()   # đúng là file SQLite chưa mã hoá
        except dbapi2.DatabaseError:
            raise SystemExit("File DB đã được mã hoá bằng một khoá KHÁC HF_DB_KEY hiện tại — kiểm tra lại khoá "
                             "(không thay đổi gì).") from None
        plain.execute("ATTACH DATABASE ? AS enc KEY ?", (str(tmp), key))
        plain.execute("SELECT sqlcipher_export('enc')")
        plain.execute("DETACH DATABASE enc")
    finally:
        plain.close()
    os.chmod(tmp, 0o600)
    backup = path.with_name(f"{path.name}.plain-{time.strftime('%Y%m%d-%H%M%S')}")
    path.rename(backup)
    tmp.rename(path)
    ledger.open_db(path).close()  # mở thử bằng khoá
    print(f"Đã mã hoá {path}.\nBản CHƯA mã hoá: {backup}\n→ chạy web kiểm tra xong thì xoá hẳn: shred -u '{backup}'")


# ------------------------------------------------------------------ mã hoá file, sao lưu, đổi khoá
def _trees() -> dict[str, Path]:
    """Thư mục file của app nằm ngoài DB: file gốc phiếu khám (data/files) và bản nháp nhập phiếu (drafts/)."""
    from ..vn_import import importer
    return {"files": ledger.DB_PATH.parent / "files", "drafts": importer.DRAFT_DIR}


def _need_key() -> str:
    key = env("HF_DB_KEY")
    if not key:
        raise SystemExit("Chưa đặt HF_DB_KEY trong mcp/.env — DB và file đang KHÔNG mã hoá.")
    return key


def cmd_seal_files(_args) -> None:
    """Mã hoá file gốc + bản nháp còn để trần (file có từ trước khi có sealed.py). Chạy được khi web đang chạy."""
    key = _need_key()
    for name, root in _trees().items():
        done, same = sealed.reseal_tree(root, None, key)
        print(f"{name}: mã hoá {done} file, {same} file đã mã hoá sẵn ({root})")


def _mirror(src: Path, dst: Path) -> int:
    """Đồng bộ thư mục src → dst: chép file mới / đổi (giữ giờ sửa để lần sau khỏi chép lại), xoá file không còn."""
    copied, seen = 0, set()
    if src.is_dir():
        for f in src.rglob("*"):
            if not f.is_file() or ".tmp-" in f.name:
                continue
            rel = f.relative_to(src)
            seen.add(rel)
            t, st = dst / rel, f.stat()
            if t.is_file() and t.stat().st_size == st.st_size and int(t.stat().st_mtime) == int(st.st_mtime):
                continue
            t.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copy2(f, t)
            os.chmod(t, 0o600)
            copied += 1
    if dst.is_dir():
        for t in sorted(dst.rglob("*"), reverse=True):        # con trước cha
            if t.is_file() and t.relative_to(dst) not in seen:
                t.unlink()
            elif t.is_dir() and not any(t.iterdir()):
                t.rmdir()
    return copied


def cmd_backup(args) -> None:
    """Sao lưu hằng đêm: mã hoá nốt file trần → chụp DB (mở thử bằng khoá = thử khôi phục) → đồng bộ file gốc + bản nháp
    → giữ args.keep bản DB gần nhất. Một dòng kết quả cho log; lỗi → mã thoát khác 0."""
    key = _need_key()
    out = Path(args.dir).expanduser()
    (out / "db").mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    for root in _trees().values():
        sealed.reseal_tree(root, None, key)                 # không bao giờ chép file trần ra ngoài
    name = f"family-{time.strftime('%Y%m%d-%H%M')}-k{sealed.fingerprint(key)}.db"
    n = ledger.snapshot(out / "db" / name)
    copied = {k: _mirror(v, out / k) for k, v in _trees().items()}
    snaps = sorted((out / "db").glob("family-*.db"))
    for old in snaps[:-args.keep]:
        old.unlink()
    for p in [out, *out.rglob("*")]:                       # cron không đặt umask: chỉ chủ đọc được (700 / 600)
        os.chmod(p, 0o700 if p.is_dir() else 0o600)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"{time.strftime('%F %T')} OK {name} (mở thử bằng khoá: {n} bản ghi) · chép {copied['files']} file gốc, "
          f"{copied['drafts']} bản nháp · giữ {min(len(snaps), args.keep)} bản DB · {size / 1e9:.2f} GB")


def _web_running() -> bool:
    try:
        with socket.create_connection((env("MCP_HOST", "127.0.0.1"), int(env("MCP_PORT", "8765"))), timeout=1):
            return True
    except OSError:
        return False


def _set_env(path: Path, name: str, value: str) -> None:
    """Thay dòng NAME=… trong .env (thêm nếu chưa có), giữ nguyên các dòng khác, ghi an toàn, quyền 600."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    out, done = [], False
    for line in lines:
        if line.strip().startswith(name + "="):
            if not done:
                out.append(f"{name}={value}")
            done = True
        else:
            out.append(line)
    if not done:
        out.append(f"{name}={value}")
    sealed.write_atomic(path, ("\n".join(out) + "\n").encode("utf-8"))


def cmd_rekey(args) -> None:
    """Đổi HF_DB_KEY. Dừng web trước (watchdog của tự deploy sẽ bật lại web nên tạm ngưng nó):
         ~/bin/health_finwealth-auto-deploy.sh pause && ./start.sh stop
         .venv/bin/python -m health_finwealth.store rekey --generate
         ./start.sh && ~/bin/health_finwealth-auto-deploy.sh resume
    Thứ tự an toàn: khoá mới ghi vào .env.rekey-pending → chụp DB bằng khoá cũ → PRAGMA rekey → mã hoá lại từng file →
    ghi .env → xoá pending. Bị ngắt giữa chừng: chạy lại `rekey` (đọc khoá mới từ pending, làm tiếp phần còn thiếu)."""
    old = _need_key()
    pending = ENV_FILE.with_name(".env.rekey-pending")
    if _web_running():
        raise SystemExit("Web đang chạy — dừng trước: ~/bin/health_finwealth-auto-deploy.sh pause && ./start.sh stop")
    if pending.is_file():
        new = pending.read_text(encoding="utf-8").strip()
        print(f"Tiếp tục lần đổi khoá dở dang (khoá mới vân tay {sealed.fingerprint(new)}).")
    else:
        new = secrets.token_hex(32) if args.generate else sys.stdin.readline().strip()
        if len(new) < 32 or new == old or any(ch in new for ch in "'\"\\ \t"):
            raise SystemExit("Khoá mới phải ≥ 32 ký tự, khác khoá cũ, không có dấu nháy / khoảng trắng "
                             "(gợi ý: --generate).")
        sealed.write_atomic(pending, new.encode("utf-8"))
    try:
        ledger.verify_copy(ledger.DB_PATH, new, quiet=True)
        print("DB: đã ở khoá mới.")
    except DatabaseLocked:
        snap = Path(args.dir).expanduser() / "db" / f"pre-rekey-{time.strftime('%Y%m%d-%H%M')}-k{sealed.fingerprint(old)}.db"
        snap.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        ledger.snapshot(snap)
        ledger.rekey(new)
        print(f"DB: đã đổi khoá (bản chụp bằng khoá cũ: {snap}).")
    n = ledger.verify_copy(ledger.DB_PATH, new)
    for name, root in _trees().items():
        done, same = sealed.reseal_tree(root, old, new)
        print(f"{name}: mã hoá lại {done} file ({same} file đã ở khoá mới).")
    _set_env(ENV_FILE, "HF_DB_KEY", new)
    os.environ["HF_DB_KEY"] = new
    pending.unlink()
    print(f"Xong: DB mở được bằng khoá mới ({n} bản ghi), .env đã cập nhật.\n"
          f"  Khoá cũ: vân tay {sealed.fingerprint(old)} — GIỮ trong trình quản lý mật khẩu tới khi mọi bản sao lưu "
          f"k{sealed.fingerprint(old)} hết hạn.\n"
          f"  Khoá mới: vân tay {sealed.fingerprint(new)} — chép NGAY từ mcp/.env vào trình quản lý mật khẩu.")


def cmd_key_info(_args) -> None:
    key = env("HF_DB_KEY")
    if not key:
        print("Chưa đặt HF_DB_KEY — DB và file KHÔNG mã hoá.")
        return
    print(f"HF_DB_KEY: vân tay {sealed.fingerprint(key)}\n"
          "  Kiểm khoá đã cất (không lưu vào lịch sử lệnh): read -rs K; printf %s \"$K\" | sha256sum | cut -c1-8; unset K")
    for name, root in _trees().items():
        files = [f for f in root.rglob("*") if f.is_file()] if root.is_dir() else []
        plain = sum(1 for f in files if not sealed.is_sealed(f.read_bytes()[:4]))
        print(f"  {name}: {len(files)} file, {plain} file chưa mã hoá{' → chạy seal-files' if plain else ''}")


def main(argv: list[str] | None = None) -> None:
    load_env()
    p = argparse.ArgumentParser(prog="python -m health_finwealth.store", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("user", help="tài khoản đăng nhập")
    u.add_argument("action", choices=["add", "passwd", "list"])
    u.add_argument("username", nargs="?")
    u.add_argument("--admin", action="store_true")
    u.add_argument("--name")
    u.add_argument("--password-stdin", action="store_true")
    sub.add_parser("stats", help="thống kê kho")
    sub.add_parser("encrypt-db", help="mã hoá file DB cũ bằng HF_DB_KEY")
    sub.add_parser("seal-files", help="mã hoá file gốc + bản nháp còn để trần")
    b = sub.add_parser("backup", help="sao lưu hằng đêm (crontab máy chủ)")
    b.add_argument("--dir", default=str(BACKUP_DIR))
    b.add_argument("--keep", type=int, default=KEEP)
    r = sub.add_parser("rekey", help="đổi HF_DB_KEY (DB + mọi file); web phải đang dừng")
    r.add_argument("--generate", action="store_true", help="tự sinh khoá mới (64 ký tự hex)")
    r.add_argument("--dir", default=str(BACKUP_DIR), help="nơi để bản chụp DB bằng khoá cũ")
    sub.add_parser("key-info", help="dấu vân tay khoá, file còn chưa mã hoá")
    args = p.parse_args(argv)
    try:
        if args.cmd == "user":
            cmd_user(args)
        elif args.cmd == "stats":
            cmd_stats(args)
        elif args.cmd == "encrypt-db":
            cmd_encrypt_db(args)
        else:
            {"seal-files": cmd_seal_files, "backup": cmd_backup, "rekey": cmd_rekey, "key-info": cmd_key_info}[args.cmd](args)
    except USER_ERRORS as exc:
        raise SystemExit(f"Lỗi: {exc}") from None


if __name__ == "__main__":
    main()
