"""CLI nhập hồ sơ VN (mode API).

  python -m health_finwealth.vn_import extract phieu.pdf [trang2.jpg …] --member "bình"
  python -m health_finwealth.vn_import extract phieu.jpg --new-member "Nguyễn Văn Bình,1960-03-05,male"
  python -m health_finwealth.vn_import list
  python -m health_finwealth.vn_import show <draft_id>
  python -m health_finwealth.vn_import commit <draft_id> [--force] [--no-attach]
  python -m health_finwealth.vn_import discard <draft_id>
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from ..errors import StoreError
from ..config import Settings
from ..store.local import LocalStore
from ..records import HealthRecords, MemberNotFound
from . import importer
from .extract_ai import ExtractionError, extract, label


def _new_member(raw: str | None) -> dict | None:
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    return {"name": parts[0], "birth_date": parts[1] if len(parts) > 1 and parts[1] else None,
            "gender": parts[2] if len(parts) > 2 and parts[2] else None}


async def run(args) -> int:
    settings = Settings.from_env()
    client = LocalStore(settings.mcp_owner)
    try:
        owner = (await client.me()).get("username")
        if args.cmd == "extract":
            files = importer.check_files(args.files)
            member = await importer.resolve_target_member(HealthRecords(client), args.member, _new_member(args.new_member))
            print(f"Đang gửi {len(files)} file cho AI đọc ({label()})…", file=sys.stderr)
            doc, meta = extract(files, model=args.model)
            draft = importer.create_draft(doc, member, files, mode="api", meta=meta, owner=owner)
            print(importer.preview(draft))
            print(f"\n({meta['model']}, {meta['seconds']}s, token vào/ra/suy nghĩ "
                  f"{meta['input_tokens']}/{meta['output_tokens']}/{meta['thinking_tokens']})", file=sys.stderr)
            if args.yes or (sys.stdin.isatty() and input("\nGhi vào hồ sơ? [y/N] ").strip().lower() == "y"):
                print(await importer.commit(client, draft["id"], force=args.force, owner=owner))
            else:
                print(f"\nĐã lưu bản nháp. Ghi sau bằng: python -m health_finwealth.vn_import commit {draft['id']}")
        elif args.cmd == "list":
            for d in importer.list_drafts(owner):
                print(f"{d['id']}  {d['created_at'][:16]}  {d['member']:<25} {d['kind']:<28} {d['date'] or '?':<10}"
                      + (f"  ⛔{d['blocking']}" if d["blocking"] else ""))
        elif args.cmd == "show":
            print(importer.preview(importer.load_draft(args.draft_id, owner)))
        elif args.cmd == "commit":
            print(await importer.commit(client, args.draft_id, force=args.force, attach_files=not args.no_attach, owner=owner))
        elif args.cmd == "discard":
            importer.discard_draft(args.draft_id, owner)
            print("Đã bỏ bản nháp.")
        return 0
    except (importer.ImportError_, ExtractionError, StoreError, MemberNotFound) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 1
    finally:
        await client.aclose()


def main() -> None:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    ap = argparse.ArgumentParser(prog="python -m health_finwealth.vn_import", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract", help="AI đọc file (OpenRouter/Gemini) → bản nháp")
    e.add_argument("files", nargs="+")
    who = e.add_mutually_exclusive_group(required=True)
    who.add_argument("--member", help="thành viên có sẵn: id hoặc một phần tên")
    who.add_argument("--new-member", help="'Họ tên,YYYY-MM-DD,male|female'")
    e.add_argument("--model")
    e.add_argument("--yes", action="store_true", help="ghi luôn không hỏi (vẫn chặn nếu có ⛔)")
    e.add_argument("--force", action="store_true", help="ghi dù có cảnh báo ⛔ (đã tự kiểm tra)")
    sub.add_parser("list")
    for name in ("show", "discard"):
        sub.add_parser(name).add_argument("draft_id")
    c = sub.add_parser("commit")
    c.add_argument("draft_id")
    c.add_argument("--force", action="store_true")
    c.add_argument("--no-attach", action="store_true", help="không đính kèm file gốc")
    sys.exit(asyncio.run(run(ap.parse_args())))


if __name__ == "__main__":
    main()
