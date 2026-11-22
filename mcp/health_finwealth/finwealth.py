"""Hồ sơ bồi thường bảo hiểm sức khoẻ tư nhân bên Finwealth (app tài chính gia đình) — CHỈ ĐỌC.

Người dùng ghi hồ sơ bồi thường ở Finwealth (Tài khoản › Bảo hiểm › hợp đồng sức khoẻ). App này đọc lại qua cổng MCP
của Finwealth bằng một token CHỈ ĐỌC (Finwealth tự giới hạn quyền xem theo tài khoản đã cấp token), để trang Bồi thường
biết mỗi lần khám bảo hiểm tư nhân đã duyệt bao nhiêu. Không ghi gì sang Finwealth.

Cấu hình (.env):
  FINWEALTH_MCP_URL    mặc định http://127.0.0.1:8082/mcp (hai app cùng máy chủ)
  FINWEALTH_MCP_TOKEN  tạo trên máy chủ Finwealth:
                       docker exec wallet_mcp node mcp-admin.js token --email <email> --label "Sức khoẻ nhà" --days 365
Không cấu hình → status "off": trang Bồi thường chỉ dùng sổ của app này.

Kết quả giữ trong bộ nhớ CACHE_TTL giây (mỗi lần lấy là 1 + số hợp đồng sức khoẻ lượt gọi; Finwealth giới hạn 60 lượt/phút).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import httpx

from .compact import fold
from .config import env

log = logging.getLogger(__name__)

DEFAULT_URL = "http://127.0.0.1:8082/mcp"
CACHE_TTL = 600
TIMEOUT = 10.0
PROTOCOL = "2025-06-18"          # bản không cần phiên: mỗi lệnh tools/call tự mang token
RESULT_RE = re.compile(r"<ket_qua_cong_cu[^>]*>\s*(.*?)\s*</ket_qua_cong_cu>", re.S)
APPROVED = ("approved", "partial")
STATUS_LABEL = {"approved": "Đã duyệt", "partial": "Duyệt một phần", "pending": "Đang xét", "rejected": "Từ chối"}

_cache: dict = {"at": 0.0, "data": None}
_task: asyncio.Task | None = None
_transport: httpx.AsyncBaseTransport | None = None      # test thay bằng httpx.MockTransport


class FinwealthError(Exception):
    pass


def configured() -> bool:
    return bool(env("FINWEALTH_MCP_TOKEN"))


async def _call(client: httpx.AsyncClient, name: str, arguments: dict | None = None) -> dict:
    """Một lệnh tools/call → dữ liệu JSON trong khối <ket_qua_cong_cu>."""
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}}
    try:
        r = await client.post(env("FINWEALTH_MCP_URL") or DEFAULT_URL, json=body)
    except httpx.HTTPError as e:
        raise FinwealthError("Không kết nối được Finwealth — kiểm tra dịch vụ wallet_mcp còn chạy.") from e
    if r.status_code == 401:
        raise FinwealthError("Token Finwealth không hợp lệ hoặc đã hết hạn — tạo token mới (mcp-admin.js token).")
    if r.status_code == 403:
        raise FinwealthError("Finwealth từ chối địa chỉ này (Host/Origin) — kiểm tra FINWEALTH_MCP_URL.")
    try:
        msg = r.json()
    except ValueError as e:
        raise FinwealthError(f"Finwealth trả về dữ liệu lạ (HTTP {r.status_code}).") from e
    if msg.get("error"):
        raise FinwealthError(f"Finwealth báo lỗi: {str(msg['error'].get('message'))[:160]}")
    result = msg.get("result") or {}
    text = "".join(c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text")
    if result.get("isError"):
        raise FinwealthError(f"Finwealth: {text[:200]}")
    hit = RESULT_RE.search(text)
    try:
        return json.loads(hit.group(1) if hit else text)
    except ValueError as e:
        raise FinwealthError("Không đọc được kết quả từ Finwealth.") from e


def _claim(contract: dict, c: dict) -> dict:
    status = c.get("status") or ""
    return {"source": "finwealth", "contract_id": contract.get("id"), "contract": contract.get("name"),
            "insurer": contract.get("insurer") or contract.get("name") or "Bảo hiểm tư nhân",
            "insured": contract.get("insured"), "insured_age": contract.get("insuredAge"),
            "claim_no": c.get("claimNo"), "date": (c.get("treatmentDate") or "")[:10] or None,
            "end": (c.get("endDate") or "")[:10] or None, "approved_date": (c.get("approvedDate") or "")[:10] or None,
            "facility": c.get("facility"), "diagnosis": c.get("diagnosis"),
            "claimed": int(c.get("claimed") or 0), "approved": int(c.get("approved") or 0), "status": status,
            "status_label": STATUS_LABEL.get(status, status), "note": c.get("note")}


async def fetch() -> dict:
    """Đọc ngay từ Finwealth → {status: ok|off|error, error, contracts, claims, at}."""
    if not configured():
        return {"status": "off", "error": None, "contracts": [], "claims": [], "at": None}
    headers = {"Authorization": f"Bearer {env('FINWEALTH_MCP_TOKEN')}", "Accept": "application/json",
               "MCP-Protocol-Version": PROTOCOL}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=headers, transport=_transport) as client:
            overview = await _call(client, "get_insurance")
            health = [c for c in overview.get("contracts") or [] if c.get("kind") == "health" and c.get("id")]
            details = await asyncio.gather(*[_call(client, "get_insurance_contract", {"contract_id": int(c["id"])})
                                             for c in health])
    except FinwealthError as e:
        log.warning("finwealth: %s", e)
        return {"status": "error", "error": str(e), "contracts": [], "claims": [], "at": time.time()}
    contracts = [{"id": c.get("id"), "name": c.get("name"), "insurer": c.get("insurer"), "insured": c.get("insured"),
                  "insured_age": c.get("insuredAge"), "start": c.get("startDate"), "end": c.get("endDate"),
                  "status": c.get("status")} for c in health]
    claims = [_claim({**c, **d}, x) for c, d in zip(health, details) for x in d.get("claims") or []]
    return {"status": "ok", "error": None, "contracts": contracts, "claims": claims, "at": time.time()}


async def health_claims(refresh: bool = False) -> dict:
    """Như fetch(), qua bộ nhớ đệm CACHE_TTL giây (refresh=True: đọc lại ngay)."""
    fresh = _cache["data"] is not None and time.monotonic() - _cache["at"] < CACHE_TTL
    if refresh or not fresh:
        _cache["data"], _cache["at"] = await fetch(), time.monotonic()
    return _cache["data"]


def warm() -> None:
    """Bản trong bộ nhớ đã cũ → đọc lại TRONG NỀN (trang Tổng quan dùng peek(), không chờ Finwealth)."""
    global _task
    if not configured() or (_task is not None and not _task.done()):
        return
    if _cache["data"] is not None and time.monotonic() - _cache["at"] < CACHE_TTL:
        return
    _task = asyncio.get_running_loop().create_task(health_claims())


def peek() -> dict | None:
    """Bản đã có trong bộ nhớ (không gọi mạng) — cho trang Tổng quan, không để trang chính chờ Finwealth."""
    return _cache["data"]


def clear_cache() -> None:
    _cache["data"], _cache["at"] = None, 0.0


def person_name(insured: str | None) -> str:
    """'Phan Tấn Vinh (ba)' → 'Phan Tấn Vinh': Finwealth hay ghi vai vế / biệt danh trong ngoặc sau tên người được bảo hiểm."""
    return re.sub(r"\s*\([^)]*\)", " ", insured or "").strip()


def match_members(contracts: list[dict], members: list[dict]) -> dict:
    """Hợp đồng Finwealth → thành viên trong hồ sơ: theo họ tên bỏ dấu (bỏ ghi chú trong ngoặc); trùng tên thì theo tuổi.
    → {contract_id: member}"""
    out = {}
    for c in contracts:
        same = [m for m in members if fold(m.get("name")) == fold(person_name(c.get("insured")))]
        if len(same) > 1 and c.get("insured_age") is not None:
            same = [m for m in same if m.get("age") == c["insured_age"]] or same
        if len(same) == 1:
            out[c["id"]] = same[0]
    return out
