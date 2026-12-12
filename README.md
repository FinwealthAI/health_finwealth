# Health Finwealth

Hồ sơ sức khoẻ gia đình cho người Việt, tự host trong mạng nội bộ (Tailscale):

- **Theo dõi từng người**: ai cần chú ý, vì sao, các chỉ số chính so với ngưỡng, xu hướng tốt lên hay xấu đi.
- **Nhập phiếu khám**: chụp ảnh hoặc tải PDF, AI đọc phiếu (model chạy trên máy qua LM Studio, OpenRouter hoặc
  Gemini), người dùng soát cạnh ảnh gốc rồi mới ghi.
- Tiền sử theo từng bệnh, xét nghiệm có biểu đồ, dòng thời gian, tài liệu gốc, danh bạ bác sĩ.
- Nhắc uống thuốc theo đơn, xuất file lịch `.ics`.
- Sổ bảo hiểm y tế và bồi thường bảo hiểm tư nhân.
- **Tài khoản chỉ xem** cho ông bà, con cái: mỗi tài khoản chỉ thấy hồ sơ những người được chọn.
- **App trên điện thoại** (Android, iPhone): cài lên màn hình chính từ trình duyệt (xem `mcp/README.md`).
- **MCP server** để Claude, Cursor… tra cứu hồ sơ và nhập phiếu.

Dữ liệu lưu theo chuẩn FHIR R4 trong một file SQLite được mã hoá (SQLCipher), tách riêng theo tài khoản.

```bash
cd mcp && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env        # điền khoá, xem mcp/README.md
.venv/bin/python -m health_finwealth.store user add <tên> --admin
cd .. && ./start.sh                            # http://<MCP_HOST>:<MCP_PORT>/
```

Từng bước từ lúc clone, kèm thử bằng dữ liệu mẫu và cách nối với ví và central-brain: [SETUP.md](SETUP.md). Chi tiết kỹ
thuật ở [mcp/README.md](mcp/README.md).

Phần mềm nội bộ của Finwealth — xem [LICENSE.md](LICENSE.md).
