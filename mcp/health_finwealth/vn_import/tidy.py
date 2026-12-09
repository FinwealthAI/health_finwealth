"""Làm sạch định dạng sau khi đọc phiếu (AI, MCP hay nhập tay) — KHÔNG đổi nội dung y khoa:

- ngày kiểu Việt Nam '16/07/1961', '03-11-2026', '2026/11/03' → '1961-07-16' (lược đồ yêu cầu YYYY-MM-DD; bước kiểm tra
  lấy 4 ký tự đầu làm năm, nên '16/07/1961' bị hiểu là năm "16/0" và báo ⛔ sai người)
- giá trị dính chữ cờ '8,4 H', '3.22 L', '264 ↑' → giá trị '8,4' + cờ cao/thấp (nếu phiếu chưa có cờ)

Số giữ nguyên văn (không đổi dấu phẩy/chấm, không làm tròn) — việc đọc số là của validate.to_number.
"""
from __future__ import annotations

import re
from datetime import date

from .. import labvalues
from .schema import ExtractedDocument

DMY = re.compile(r"^\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\s*$")
YMD = re.compile(r"^\s*(\d{4})[/.](\d{1,2})[/.](\d{1,2})\s*$")
VALUE_FLAG = re.compile(r"^\s*([<>≤≥]?\s*-?\d+(?:[.,]\d+)?)\s*(HH|LL|H|L|↑|↓)\s*$")


def iso_date(text: str | None) -> str | None:
    """Ngày kiểu VN → YYYY-MM-DD; đã đúng dạng / chỉ có năm / không hiểu được → giữ nguyên (bước kiểm tra sẽ báo)."""
    if not text:
        return text
    m = DMY.match(text) or None
    if m:
        d, mo, y = (int(x) for x in m.groups())
    else:
        m = YMD.match(text)
        if not m:
            return text
        y, mo, d = (int(x) for x in m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return text


def tidy(doc: ExtractedDocument) -> ExtractedDocument:
    doc = doc.model_copy(deep=True)
    doc.document_date = iso_date(doc.document_date)
    doc.follow_up_date = iso_date(doc.follow_up_date)
    if doc.patient:
        doc.patient.birth_date = iso_date(doc.patient.birth_date)
    if doc.billing:
        doc.billing.invoice_date = iso_date(doc.billing.invoice_date)
    for v in doc.immunizations:          # ngày hẹn mũi kế tiếp → nhắc tiêm trên Tổng quan (so chuỗi ISO)
        v.date = iso_date(v.date)
        v.next_due = iso_date(v.next_due)
    shot_days = {v.date for v in doc.immunizations if v.date}
    if not doc.document_date and len(shot_days) == 1:   # chỉ có mũi tiêm (nhập tay / phiếu không in ngày): ngày tiêm
        doc.document_date = shot_days.pop()            # là ngày của lần tiêm — khỏi trống ngày trên dòng thời gian
    for r in doc.lab_results:
        m = VALUE_FLAG.match(str(r.value or ""))
        if m:
            r.value = m.group(1).replace(" ", "")
            r.flag = r.flag or labvalues.STATUS_FLAG[labvalues.interp_status(m.group(2))]
    return doc
