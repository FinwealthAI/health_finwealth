"""Quản trị kho riêng (chạy trong thư mục mcp/):

  python -m health_finwealth.store user add <tên> [--admin] [--name "Họ tên"]     tạo tài khoản (hỏi mật khẩu)
  python -m health_finwealth.store user passwd <tên>                                đặt lại mật khẩu
  python -m health_finwealth.store user list                                        loại tài khoản, khoá hay không
  python -m health_finwealth.store stats                                            số nguồn / bản ghi theo tài khoản
  python -m health_finwealth.store encrypt-db                                       mã hoá file DB cũ bằng HF_DB_KEY

Mật khẩu: hỏi trên terminal; chạy không có terminal thì thêm --password-stdin và đưa mật khẩu qua stdin.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
import time

from .. import ledger
from ..config import env, load_env
from ..errors import USER_ERRORS, DatabaseLocked
from . import users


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
    args = p.parse_args(argv)
    try:
        if args.cmd == "user":
            cmd_user(args)
        elif args.cmd == "stats":
            cmd_stats(args)
        elif args.cmd == "encrypt-db":
            cmd_encrypt_db(args)
    except USER_ERRORS as exc:
        raise SystemExit(f"Lỗi: {exc}") from None


if __name__ == "__main__":
    main()
