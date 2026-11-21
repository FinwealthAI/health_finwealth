"""LocalStore: kho hồ sơ (query / query_all / get_resource / upload_bundle / nguồn / người dùng), dữ liệu trong SQLite. MỌI truy vấn giới hạn theo tài khoản `owner` (join fhir_source.owner) — giống
mỗi gia đình một kho. Một LocalStore = một kết nối DB, đóng bằng aclose() (như client HTTP)."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .. import ledger
from ..dates import now_iso
from ..errors import StoreError
from ..lite import lite_json
from . import users
from .fhir_index import parse_bundle

logger = logging.getLogger(__name__)

DATE_VALUE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
DATE_OPS = {"ge": ">=", "le": "<=", "gt": ">", "lt": "<", "eq": "=", "ne": "!="}


def _row(r: sqlite3.Row) -> dict:
    """Một dòng bản ghi: id nguồn, loại, id, ngày/nhãn sắp xếp, JSON gốc."""
    return {"source_id": r["source_id"], "source_resource_type": r["resource_type"],
            "source_resource_id": r["resource_id"], "sort_date": r["sort_date"], "sort_title": r["sort_title"],
            "resource_raw": json.loads(r["raw"])}


def date_clause(value: str) -> tuple[str, str]:
    """'ge2026-01-01' → ('substr(r.sort_date,1,10) >= ?', '2026-01-01'). So theo ĐỘ CHÍNH XÁC của giá trị (cả ngày,
    cả tháng…): 'le2026-03-31' gồm cả bản ghi lúc 15h ngày 31/3 — như tìm kiếm FHIR."""
    op = value[:2] if value[:2] in DATE_OPS else "eq"
    day = value[2:] if value[:2] in DATE_OPS else value
    if not DATE_VALUE_RE.match(day):
        raise ValueError(f"Điều kiện ngày không hợp lệ: '{value}' (vd ge2026-01-01).")
    return f"substr(r.sort_date, 1, {len(day)}) {DATE_OPS[op]} ?", day


class LocalStore:
    def __init__(self, owner: str, path: Path | None = None):
        self.owner = (owner or "").strip()
        self._path = path
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ kết nối
    @property
    def conn(self) -> sqlite3.Connection:
        if not self.owner:
            raise StoreError("Chưa gắn tài khoản cho kho (MCP: đặt MCP_OWNER trong mcp/.env).")
        if self._conn is None:
            self._conn = ledger.open_db(self._path)
        return self._conn

    async def aclose(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _own_source(self, source_id: str) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM fhir_source WHERE id=? AND owner=?", (source_id, self.owner)).fetchone()
        if row is None:
            raise StoreError("Không có nguồn hồ sơ này.")
        return row

    # ------------------------------------------------------------------ người dùng
    async def me(self) -> dict:
        u = users.get(self.conn, self.owner)
        if not u:
            raise StoreError(f"Tài khoản '{self.owner}' không còn trong kho.")
        return u

    async def _require_admin(self) -> None:
        if (await self.me())["role"] != "admin":
            raise StoreError("Chỉ quản trị viên mới làm được việc này.")

    async def list_users(self) -> list[dict]:
        await self._require_admin()
        return users.list_all(self.conn)

    async def create_user(self, *, username: str, password: str, full_name: str, role: str, email: str = "") -> dict:
        await self._require_admin()
        try:
            u = users.create(self.conn, username, password, full_name=full_name, role=role, email=email)
        except ValueError as exc:
            raise StoreError(str(exc)) from exc
        self.conn.commit()
        return u

    # ------------------------------------------------------------------ nguồn
    async def list_sources(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT id, platform_type, label, created_at FROM fhir_source WHERE owner=? ORDER BY created_at DESC",
            (self.owner,))]

    async def source_summary(self, source_id: str) -> dict:
        src = self._own_source(source_id)
        counts = [{"resource_type": t, "count": n} for t, n in self.conn.execute(
            "SELECT resource_type, count(*) FROM fhir_resource WHERE source_id=? GROUP BY resource_type ORDER BY 2 DESC",
            (source_id,))]
        pat = self.conn.execute("SELECT * FROM fhir_resource WHERE source_id=? AND resource_type='Patient' LIMIT 1",
                                (source_id,)).fetchone()
        return {"source": dict(src), "resource_type_counts": counts, "patient": _row(pat) if pat else None}

    async def delete_source(self, source_id: str) -> dict:
        self._own_source(source_id)
        n = self.conn.execute("SELECT count(*) FROM fhir_resource WHERE source_id=?", (source_id,)).fetchone()[0]
        self.conn.execute("DELETE FROM fhir_source WHERE id=? AND owner=?", (source_id, self.owner))  # bản ghi xoá theo (CASCADE)
        self.conn.commit()
        return {"deleted_resources": n}

    async def upload_bundle(self, payload: bytes, filename: str = "bundle.json") -> dict:
        """Một lần tải = MỘT nguồn mới . Trả danh sách bản ghi đã ghi."""
        try:
            items = parse_bundle(payload)
        except ValueError as exc:
            raise StoreError(f"Không đọc được {filename}: {exc}") from exc
        sid, now = str(uuid.uuid4()), now_iso()
        conn = self.conn
        try:
            conn.execute("INSERT INTO fhir_source (id, owner, platform_type, label, created_at) VALUES (?,?,?,?,?)",
                         (sid, self.owner, "manual", filename[:200], now))
            conn.executemany(
                "INSERT INTO fhir_resource (source_id, resource_type, resource_id, sort_date, sort_title, raw, updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                [(sid, it["type"], it["id"], it["sort_date"], it["sort_title"], json.dumps(it["raw"], ensure_ascii=False),
                  now) for it in items])
            # bản nhẹ cho bản ghi có tệp nhúng lớn (ảnh / PDF phiếu): trang danh sách khỏi giải mã cả tệp (lite.py)
            conn.executemany("INSERT OR REPLACE INTO fhir_resource_lite VALUES (?,?,?,?)",
                             [(sid, it["type"], it["id"], lite) for it in items if (lite := lite_json(it["raw"]))])
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return {"source_id": sid, "TotalResources": len(items),
                "UpdatedResources": [f"{it['type']}/{it['id']}" for it in items]}

    # ------------------------------------------------------------------ bản ghi
    async def get_resource(self, source_id: str, resource_id: str) -> dict:
        r = self.conn.execute(
            "SELECT r.* FROM fhir_resource r JOIN fhir_source s ON s.id = r.source_id "
            "WHERE r.source_id=? AND r.resource_id=? AND s.owner=? LIMIT 1", (source_id, resource_id, self.owner)).fetchone()
        return _row(r) if r else {}

    def _select(self, resource_type: str, where: dict | None) -> tuple[str, list[Any]]:
        # Danh sách đọc BẢN NHẸ khi có (tệp nhúng thay bằng dấu — lite.py); COALESCE không đọc tới cột raw lớn khi đã có
        # bản nhẹ. Xem / tải tệp dùng get_resource (bản đầy đủ).
        sql = ["SELECT r.source_id, r.resource_type, r.resource_id, r.sort_date, r.sort_title, COALESCE(l.raw, r.raw) AS raw "
               "FROM fhir_resource r JOIN fhir_source s ON s.id = r.source_id "
               "LEFT JOIN fhir_resource_lite l ON l.source_id = r.source_id AND l.resource_type = r.resource_type "
               "AND l.resource_id = r.resource_id "
               "WHERE s.owner = ? AND r.resource_type = ?"]
        args: list[Any] = [self.owner, resource_type]
        for key, value in (where or {}).items():
            if key == "source_id":   # một lần nhập, hoặc danh sách (records.rows: mọi lần nhập của một người, 1 truy vấn)
                ids = list(value) if isinstance(value, (list, tuple, set)) else [value]
                sql.append(f"AND r.source_id IN ({','.join('?' * len(ids))})" if ids else "AND 0")
                args.extend(ids)
            elif key == "date":
                for v in value if isinstance(value, list) else [value]:
                    clause, day = date_clause(str(v))
                    sql.append("AND r.sort_date IS NOT NULL AND " + clause)
                    args.append(day)
            else:  # báo rõ thay vì lặng lẽ bỏ điều kiện và trả SAI kết quả
                raise StoreError(f"Kho chưa hỗ trợ điều kiện truy vấn '{key}'.")
        # mới → cũ; không có ngày xếp cuối. Cùng ngày → theo thứ tự GHI VÀO (rowid): giữ thứ tự trên phiếu
        # (chẩn đoán chính trước); rowid duy nhất nên phân trang không lặp/sót.
        sql.append("ORDER BY r.sort_date IS NULL, r.sort_date DESC, r.rowid")
        return " ".join(sql), args

    async def query(self, resource_type: str, where: dict | None = None, limit: int | None = None,
                    offset: int | None = None) -> list[dict]:
        sql, args = self._select(resource_type, where)
        if limit is not None or offset is not None:
            sql += " LIMIT ? OFFSET ?"
            args += [limit if limit is not None else -1, offset or 0]
        return [_row(r) for r in self.conn.execute(sql, args)]

    async def query_all(self, resource_type: str, where: dict | None = None, max_rows: int = 2000) -> list[dict]:
        rows = await self.query(resource_type, where, limit=max_rows)
        if len(rows) >= max_rows:
            logger.warning("[store] %s chạm trần %d dòng, kết quả có thể thiếu", resource_type, max_rows)
        return rows
