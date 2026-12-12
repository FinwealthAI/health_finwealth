"""Bản "nhẹ" của bản ghi FHIR có tệp nhúng (ảnh / PDF phiếu dạng base64 trong attachment.data, Binary.data…).

Ảnh phiếu chiếm gần hết DB (vài trăm bản ghi tài liệu ≈ 230 MB / 240 MB). Trang danh sách / tiền sử / dòng thời gian chỉ
cần biết CÓ tệp (tên, loại, cỡ) — đọc bản đầy đủ là giải mã hàng chục MB mỗi lần mở trang. Bản nhẹ giữ nguyên JSON, chỉ
thay nội dung tệp lớn bằng dấu STRIPPED (vẫn "có dữ liệu" khi kiểm tra) và ghi `size` nếu thiếu. Xem / tải tệp luôn
đọc bản đầy đủ (LocalStore.get_resource). Tệp nhỏ (< MIN_DATA, vd. vài KB chữ) giữ nguyên để trang vẫn hiện được ngay.
"""
from __future__ import annotations

import copy
import json

STRIPPED = "hf:stripped"
MIN_DATA = 2048


def _strip(node) -> bool:
    changed = False
    if isinstance(node, dict):
        data = node.get("data")
        if isinstance(data, str) and len(data) >= MIN_DATA:
            # cỡ tệp (base64 → byte, trừ ký tự đệm "=") để trang vẫn ghi "… KB"
            node.setdefault("size", len(data) * 3 // 4 - (len(data) - len(data.rstrip("="))))
            node["data"] = STRIPPED
            changed = True
        for value in node.values():
            if isinstance(value, (dict, list)):
                changed |= _strip(value)
    elif isinstance(node, list):
        for value in node:
            changed |= _strip(value)
    return changed


def lite_json(raw: dict | str) -> str | None:
    """JSON bản nhẹ, hoặc None khi bản ghi không có tệp nhúng lớn (khỏi lưu bản nhẹ — đọc thẳng bản gốc)."""
    if isinstance(raw, str):
        if '"data"' not in raw:
            return None
        obj = json.loads(raw)
    else:
        obj = copy.deepcopy(raw)
    return json.dumps(obj, ensure_ascii=False) if _strip(obj) else None
