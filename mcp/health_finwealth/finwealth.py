"""Hồ sơ bồi thường bảo hiểm sức khoẻ tư nhân bên Finwealth (app tài chính gia đình) — CHỈ ĐỌC.

Người dùng ghi hồ sơ bồi thường ở Finwealth (Tài khoản › Bảo hiểm › hợp đồng sức khoẻ). Hai app chạy trên CÙNG máy chủ,
CÙNG người dùng hệ thống, nên app này đọc thẳng file SQLite của Finwealth ở chế độ chỉ đọc (`mode=ro`): không token,
không gọi mạng — không hỏng vì token hết hạn / bị thu hồi ("Đăng xuất mọi thiết bị" bên Finwealth từng thu hồi token cũ)
hay vì container wallet_mcp đang khởi động lại. Không ghi gì sang Finwealth: SQLite từ chối mọi lệnh ghi trên kết nối
mode=ro; file ở chế độ WAL nên Finwealth vẫn ghi bình thường trong lúc app đọc. (Token cũng không che chắn thêm được gì:
app chạy bằng đúng người dùng sở hữu file đó.)

Chỉ đọc hai bảng: insurance_contracts (kind = 'health') và insurance_claims của các hợp đồng đó (CONTRACT_SQL,
CLAIM_SQL). Finwealth đổi tên bảng / cột → status "error" kèm lời nhắn, trang Bồi thường dùng sổ của app (không hiện số
sai); tests/test_finwealth_costs.py dựng đúng các cột đang đọc.

Cấu hình (.env):
  FINWEALTH_DB   file wallet-ui.db của Finwealth (thư mục /data/db của container wallet_ui / wallet_mcp được gắn từ đây).
                 Mặc định DEFAULT_DB; "off" = tắt. Không đặt và không có file ở chỗ mặc định → "off".
Đọc mỗi lần mở trang (vài mili giây) — không bộ nhớ đệm, số liệu luôn mới.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from datetime import date
from pathlib import Path

from .compact import fold
from .config import env
from .dates import parse_day

log = logging.getLogger(__name__)

DEFAULT_DB = Path.home() / "private_finance" / "firefly-iii" / "import" / "db" / "wallet-ui.db"
APPROVED = ("approved", "partial")
STATUS_LABEL = {"approved": "Đã duyệt", "partial": "Duyệt một phần", "pending": "Đang xét", "rejected": "Từ chối"}
CONTRACT_SQL = ("SELECT id, name, insurer, insured, insured_birth, start_date, end_date, status FROM insurance_contracts "
                "WHERE kind = 'health' ORDER BY id")
CLAIM_SQL = ("SELECT contract_id, claim_no, treatment_date, end_date, approved_date, facility, diagnosis, claimed, approved, "
             "status, note FROM insurance_claims WHERE contract_id IN (SELECT id FROM insurance_contracts WHERE kind = 'health') "
             "ORDER BY contract_id, treatment_date DESC, id DESC")


class FinwealthError(Exception):
    pass


def allowed_for(user: str, fallback_owner: str = "", *, is_admin: bool = False) -> bool:
    """Chỉ ĐÚNG một tài khoản được đọc dữ liệu từ file Finwealth dùng chung của máy chủ: FINWEALTH_OWNER, mặc định
    MCP_OWNER (hoặc fallback_owner từ Settings). Nếu chưa đặt chủ sở hữu nào, chỉ tài khoản admin mới được đọc —
    tài khoản kho riêng khác không bao giờ thấy hợp đồng / hồ sơ bồi thường của người khác."""
    if not user:
        return False
    target = env("FINWEALTH_OWNER") or env("MCP_OWNER") or fallback_owner
    return user == target if target else is_admin


def off_result() -> dict:
    return {"status": "off", "error": None, "contracts": [], "claims": [], "at": None}


def db_path() -> Path | None:
    """File DB của Finwealth; None = tắt (FINWEALTH_DB=off, hoặc không đặt và không có file ở chỗ mặc định)."""
    raw = env("FINWEALTH_DB")
    if raw.lower() in ("off", "0", "false", "no"):
        return None
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_DB if DEFAULT_DB.is_file() else None


def configured() -> bool:
    return db_path() is not None


def _age(birth: str | None, today: date) -> int | None:
    b = parse_day(birth)
    return None if b is None else today.year - b.year - ((today.month, today.day) < (b.month, b.day))


def _query(path: Path) -> tuple[list[dict], list[dict]]:
    if not path.is_file():
        log.warning("finwealth: không thấy file %s", path)
        raise FinwealthError("Không thấy file dữ liệu Finwealth — kiểm tra biến môi trường FINWEALTH_DB.")
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as e:
        log.warning("finwealth: không mở được %s (%s)", path, e)
        raise FinwealthError("Không mở được file dữ liệu Finwealth — kiểm tra quyền đọc file DB.") from e
    try:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(CONTRACT_SQL)], [dict(r) for r in conn.execute(CLAIM_SQL)]
    except sqlite3.Error as e:
        log.warning("finwealth: lỗi đọc bảng từ %s (%s)", path, e)
        raise FinwealthError("Không đọc được dữ liệu bảo hiểm của Finwealth — có thể Finwealth đã đổi cấu trúc bảng.") from e
    finally:
        conn.close()


def _claim(contract: dict, r: dict) -> dict:
    status = r.get("status") or ""
    return {"source": "finwealth", "contract_id": contract["id"], "contract": contract.get("name"),
            "insurer": contract.get("insurer") or contract.get("name") or "Bảo hiểm tư nhân",
            "insured": contract.get("insured"), "insured_age": contract.get("insured_age"),
            "claim_no": r.get("claim_no") or None, "date": (r.get("treatment_date") or "")[:10] or None,
            "end": (r.get("end_date") or "")[:10] or None, "approved_date": (r.get("approved_date") or "")[:10] or None,
            "facility": r.get("facility"), "diagnosis": r.get("diagnosis"),
            "claimed": int(r.get("claimed") or 0), "approved": int(r.get("approved") or 0), "status": status,
            "status_label": STATUS_LABEL.get(status, status), "note": r.get("note")}


def read(today: date | None = None) -> dict:
    """Đọc ngay từ file của Finwealth → {status: ok|off|error, error, contracts, claims, at}."""
    path = db_path()
    if path is None:
        return off_result()
    try:
        rows, claim_rows = _query(path)
    except FinwealthError as e:
        log.warning("finwealth: %s", e)
        return {"status": "error", "error": str(e), "contracts": [], "claims": [], "at": time.time()}
    today = today or date.today()
    contracts = [{"id": r["id"], "name": r["name"], "insurer": r["insurer"], "insured": r["insured"],
                  "insured_birth": (r["insured_birth"] or "")[:10] or None, "insured_age": _age(r["insured_birth"], today),
                  "start": r["start_date"], "end": r["end_date"], "status": r["status"]} for r in rows]
    by_id = {c["id"]: c for c in contracts}
    claims = [_claim(by_id[r["contract_id"]], r) for r in claim_rows if r["contract_id"] in by_id]
    return {"status": "ok", "error": None, "contracts": contracts, "claims": claims, "at": time.time()}


async def health_claims() -> dict:
    """read() ngoài luồng chính (trang Bồi thường)."""
    return await asyncio.to_thread(read)


def person_name(insured: str | None) -> str:
    """'Phan Tấn Vinh (ba)' → 'Phan Tấn Vinh': Finwealth hay ghi vai vế / biệt danh trong ngoặc sau tên người được bảo hiểm."""
    return re.sub(r"\s*\([^)]*\)", " ", insured or "").strip()


def match_members(contracts: list[dict], members: list[dict]) -> dict:
    """Hợp đồng Finwealth → thành viên trong hồ sơ: theo họ tên bỏ dấu (bỏ ghi chú trong ngoặc); trùng tên thì theo
    ngày sinh, rồi theo tuổi. → {contract_id: member}"""
    out = {}
    for c in contracts:
        same = [m for m in members if fold(m.get("name")) == fold(person_name(c.get("insured")))]
        if len(same) > 1 and c.get("insured_birth"):
            same = [m for m in same if m.get("birth_date") == c["insured_birth"]] or same
        if len(same) > 1 and c.get("insured_age") is not None:
            same = [m for m in same if m.get("age") == c["insured_age"]] or same
        if len(same) == 1:
            out[c["id"]] = same[0]
    return out
