# Quy tắc bắt buộc cho AI agent (Claude Code, Antigravity…)

## Không đọc database thật

Dự án này chứa dữ liệu tài chính / sức khoẻ của gia đình. KHÔNG đọc, ghi, sao chép hay truy vấn:

- `health-finwealth/mcp/data/`, `health-finwealth/mcp/drafts/`
- `private_finance/firefly-iii/import/db/`, `private_finance/firefly-iii/import/backups/`
- file `*.db`, `*.sqlite`, `*.dump` trong hai dự án; bản sao lưu `~/backups/health_finwealth*`
- MariaDB của Firefly (volume và container `firefly_iii_db`), kể cả qua `docker exec` / `docker compose exec`

Không dùng đường vòng (script Python/Node, gọi hàm đọc dữ liệu của app trên database thật, đổi tên đường dẫn,
wildcard). Bị chặn thì dừng lại và báo người dùng, không tìm cách khác.

Thay vào đó:
- Xem dữ liệu thật: qua MCP của dự án (đã ẩn danh).
- Hiểu cấu trúc bảng: đọc mã nguồn (`db.js`, `ledger.py`, `store/`).
- Chạy / kiểm thử: dùng database giả trong thư mục tạm, như các test hiện có.

## Không ghi dữ liệu cá nhân vào log

- Không ghi log tên người, số tiền, số tài khoản / thẻ, chẩn đoán hay nội dung chứng từ; log chỉ ghi id nội bộ, số đếm, trạng thái.
- Không commit dữ liệu thật hay bí mật; ví dụ và test dùng tên, số giả.
