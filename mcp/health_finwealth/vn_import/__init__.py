"""Nhập hồ sơ khám Việt Nam (ảnh/PDF phiếu) vào hồ sơ.

Một lõi, hai lối vào:
- Mode API: `python -m health_finwealth.vn_import extract <file>` → Gemini đọc file → bản nháp.
- Mode MCP: AI client tự đọc file rồi gọi tool `prepare_import` → bản nháp.
Cả hai đều phải `commit` bản nháp (sau khi người soát) mới ghi vào hồ sơ.
"""
