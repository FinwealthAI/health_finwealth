# Quy tắc bắt buộc cho AI agent (Claude Code, Antigravity…)

## Không đọc database thật

Dự án này chứa dữ liệu tài chính / sức khoẻ của gia đình. KHÔNG đọc, ghi, sao chép hay truy vấn:

- `health-finwealth/mcp/data/`, `health-finwealth/mcp/drafts/`
- `home-wallet/firefly-iii/import/db/`, `home-wallet/firefly-iii/import/backups/` (cùng thư mục dưới tên cũ `private_finance/`)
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

## Chỉ nói chuyện với dự án khác qua API / MCP

Bốn dự án (central-brain, comm-radar, home-wallet / Ví (trước là private_finance), health_finwealth) là các thành phần riêng. Một thành phần
chỉ lấy hay gửi dữ liệu của thành phần khác qua API / MCP mà bên kia mở ra, có token riêng và quyền tối thiểu.
KHÔNG mở DB, file cấu hình, thư mục dữ liệu hay volume của dự án khác, kể cả chỉ đọc, kể cả làm "đường dự phòng".
Cần dữ liệu mà bên kia chưa có API: thêm API bên đó (chỉ đọc, đúng phạm vi cần) rồi gọi, không đọc thẳng file.
Ở đây: Health lấy bảo hiểm, BHXH và tham số luật BHXH của Ví chỉ qua MCP `get_health_insurance_data`
(`FINWEALTH_MCP_URL` / `FINWEALTH_MCP_TOKEN`), không mở `wallet-ui.db` hay `health-config.json` của Ví, không ghi bảo hiểm.
