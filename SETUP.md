# Cài home-health từ đầu

Đi từ lúc clone code đến lúc chạy được, kèm cách nối với 3 dự án còn lại. Chi tiết kỹ thuật (sao lưu, đổi khoá, app
điện thoại, AI đọc phiếu, bảo mật) ở [mcp/README.md](mcp/README.md). Cài cả hệ 4 dự án theo đúng thứ tự thì xem
`docs/SYSTEM.md` trong repo central-brain.

home-health chạy **một tiến trình Python**: giao diện web và MCP cùng một cổng (mặc định `8765`, MCP ở `/mcp`).
Nó đọc bảo hiểm từ ví (home-wallet) qua MCP của ví, và mở MCP của mình cho central-brain.

## 0. Cần gì

| Thứ | Để làm gì | Bắt buộc? |
|---|---|---|
| Linux hoặc macOS, git, Python 3.12+ | chạy app | có |
| home-wallet đang chạy, có token dịch vụ | nhập hợp đồng, bồi thường, BHXH | nên có (thiếu thì dùng sổ riêng của app) |
| LM Studio (model đọc ảnh) hoặc khoá OpenRouter / Gemini | AI đọc phiếu khám | tuỳ chọn |
| Tailscale | mở từ điện thoại, cho central-brain ở máy khác gọi MCP | nên có |

Không cần Docker.

## 1. Clone

```bash
mkdir -p ~/workspace && cd ~/workspace
git clone https://github.com/<your-org>/home_health.git
cd home-health
```

Nhánh có tách phần cấu hình cá nhân đang là `tach-cau-hinh-ca-nhan`. Chưa gộp vào `main` thì thêm `-b tach-cau-hinh-ca-nhan`
vào lệnh clone.

## 2. Cài thư viện và tạo file riêng (không commit)

```bash
cd mcp
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env
```

Sinh mỗi bí mật bằng `openssl rand -hex 32` (mỗi lần một giá trị khác nhau).

| Biến trong `mcp/.env` | Điền gì |
|---|---|
| `HF_DB_KEY` | bí mật mới. Khoá mã hoá DB và file gốc: **mất là mất dữ liệu, cả bản sao lưu**. Cất vào trình quản lý mật khẩu |
| `MCP_AUTH_TOKEN` | bí mật mới. Đọc + ghi, cho bạn (Claude/Cursor). **Đưa cho central-brain** (`HEALTH_WRITE_MCP_TOKEN`) nếu muốn trợ lý ghi |
| `MCP_READ_TOKEN` | bí mật mới, khác `MCP_AUTH_TOKEN`. Chỉ đọc. **Đưa cho central-brain** (`HEALTH_MCP_TOKEN`) |
| `MCP_OWNER` | tên tài khoản quản trị bạn tạo ở mục 4 |
| `MCP_HOST`, `MCP_PORT` | `127.0.0.1` (hoặc IP Tailscale) và `8765` |
| `MCP_ALLOWED_HOSTS` | khi mở trên IP Tailscale: `<IP>:8765,<tên máy>:8765` |
| `WALLET_MCP_URL` | MCP của ví: `http://127.0.0.1:8082/mcp` (cùng máy) |
| `WALLET_MCP_TOKEN` | **lấy từ ví**: token dịch vụ (mục 6) |
| `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `LOCAL_LLM_*` | AI đọc phiếu, tuỳ chọn |
| `ORGAN_AI_MODEL`, `ORGAN_AI_TIMEOUT` | AI trên máy gợi ý cơ quan cho chỉ số lạ (trang Xem theo cơ quan), tuỳ chọn; chỉ dùng model trên máy |
| `IMAGE_MODE` | `local`, `cloud` hoặc `auto` (bắt buộc chọn, xem dưới) |

**Chọn `IMAGE_MODE` (ảnh, PDF phiếu khám bạn nhập):**

- `local`: ảnh không bao giờ rời máy. Cần model đọc ảnh chạy trong LM Studio (`LOCAL_LLM_*`). Máy không đủ mạnh hoặc
  model chưa chạy thì trang Nhập phiếu báo là chưa đọc được và chỉ biến cần đổi. Bỏ trống cũng là `local`.
- `cloud`: gửi ảnh lên OpenRouter hoặc Gemini, máy không có AI riêng vẫn dùng được. Đổi lại, mọi chữ in trong phiếu
  (họ tên, ngày sinh, số thẻ BHYT, chẩn đoán) tới nhà cung cấp đó nguyên văn, vì không thể che chữ trong ảnh. Nên dùng
  khoá trả phí và tắt cho phép lưu hoặc huấn luyện dữ liệu ở trang cài đặt của nhà cung cấp.
- `auto`: dùng model trên máy khi nó đang chạy, không thì gửi lên đám mây. Log ghi lần nào đi đường nào.

## 3. Thử nhanh bằng dữ liệu mẫu (không cần tài khoản, không cần ví thật)

Dữ liệu bịa, SQLite thường, không đụng `mcp/data/`. Làm sau bước cài thư viện ở mục 2.

```bash
cd mcp
.venv/bin/python scripts/tao_db_mau.py --out /tmp/hf-mau                 # thư mục chưa có hoặc rỗng
.venv/bin/python scripts/vi_mcp_mau.py /tmp/hf-mau/vi-mau.json &          # MCP ví giả, cổng 8792
(set -a; . /tmp/hf-mau/env.sh; set +a; .venv/bin/python -m home_health.web)   # cổng 8799
```

Mở `http://127.0.0.1:8799`, đăng nhập `nha_mau` / `matkhau-mau-1` (quản trị) hoặc `xem_mau` / `matkhau-xem-1` (chỉ
xem). Trang Bồi thường có số bảo hiểm lấy từ MCP ví giả. Kiểm MCP ở cửa sổ khác:

```bash
. /tmp/hf-mau/env.sh
curl -s -H "Authorization: Bearer $MCP_READ_TOKEN" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' http://127.0.0.1:8799/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"thu","version":"0"}}}' | head -c 300; echo
```

Dừng: Ctrl+C, rồi `kill %1` cho MCP ví giả. Chạy test: `.venv/bin/python -m pytest -q tests`.

## 4. Chạy thật

```bash
cd mcp
.venv/bin/python -m home_health.store user add <tên> --admin --name "Họ tên"   # tên này điền vào MCP_OWNER
cd .. && ./start.sh                                                                # bật web + MCP nền
```

`./start.sh stop` để dừng. Sau khi khởi động lại máy thì chạy lại `./start.sh` (hoặc đặt vào crontab `@reboot`).
Tài khoản chỉ xem cho người nhà: tạo trong giao diện web hoặc `store user add <tên>` (không `--admin`).

## 5. Kiểm tra chạy đúng

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8765/dang-nhap     # 200
mcp/.venv/bin/python -m home_health.store key-info                      # dấu vân tay khoá, so với bản đã cất
```

Lệnh `curl … /mcp` ở mục 3 (đổi cổng thành 8765, token từ `mcp/.env`) trả về `instructions` là MCP dùng được.

Chứng từ: mỗi câu trả lời qua MCP kèm mã chứng từ (`evidence`) và danh sách phiếu gốc (`evidence_index`); tool
`get_evidence` mở nguyên văn phiếu. Đặt `HF_WEB_URL=http://<MCP_HOST>:8765` trong `mcp/.env` để link mở phiếu bấm được.
Ở chế độ `strict`, ảnh/PDF gốc không gửi qua MCP trừ khi đặt `MCP_EVIDENCE_FILES=1` (xem `mcp/README.md`, mục Chứng từ). Trang
Bồi thường không báo lỗi đỏ về Ví là token ví đúng.

## 6. Nối với các dự án khác

| Hướng | Lấy gì | Dán vào |
|---|---|---|
| ví → health | trên máy ví: `docker exec -it wallet_mcp node mcp-admin.js service --email <email-chủ> --label "Home Health" --tools get_health_insurance_data` | `WALLET_MCP_TOKEN` trong `mcp/.env` (và `WALLET_MCP_URL`) |
| health → central-brain, đọc | `MCP_READ_TOKEN` trong `mcp/.env` | `HEALTH_MCP_TOKEN` trong `central-brain/.env` |
| health → central-brain, ghi | `MCP_AUTH_TOKEN` trong `mcp/.env` | `HEALTH_WRITE_MCP_TOKEN` trong `central-brain/.env` |
| URL cho central-brain | `http://<MCP_HOST>:8765/mcp` | `HEALTH_MCP_URL` trong `central-brain/.env` |
| comm-radar → health (bảng bí danh chung, tuỳ chọn) | `ALIASES_READ_TOKEN` trong `.env` của comm-radar | `COMM_RADAR_ALIASES_TOKEN` trong `mcp/.env`, cùng `COMM_RADAR_ALIASES_URL=http://127.0.0.1:8710/internal/aliases` (máy khác: IP Tailscale) |

central-brain ở máy khác thì đặt `MCP_HOST` là IP Tailscale và thêm đúng `host:cổng` mà central-brain dùng vào
`MCP_ALLOWED_HOSTS`, rồi `./start.sh`. Email dùng tạo token ví phải đã đăng nhập web ví một lần.

Bảo hiểm chỉ ghi ở ví. App này chỉ đọc lại qua MCP của ví, không mở DB hay file của ví.

Bí danh của cả 4 dự án nằm ở comm-radar (trang `/aliases`). Health đọc qua API, giữ bản sao khi comm-radar tắt. Bí danh cũ
trong `MCP_MEMBER_ALIASES`: dán nguyên giá trị vào ô "Nhập danh sách có sẵn" ở `/aliases` (mục khoá bằng id 8 ký tự cứ để
lại trong biến này). Thứ tự che tên: 1) bảng bí danh chung; 2) không có trong bảng thì `MCP_MEMBER_ALIASES`;
3) không ai đặt bí danh thì giữ tên thật: **tên không có bí danh được gửi nguyên văn tới AI
trên mây** khi bạn nối MCP vào đó; muốn che tên nào thì đặt bí danh cho tên đó. Trùng tên thì bảng chung thắng. Che ngày sinh,
số thẻ BHYT, mã bồi thường, SĐT, CCCD vẫn giữ.

## 7. Sự cố hay gặp

- `./start.sh` báo "chưa lên": xem `run-local/web.log`. Hay gặp nhất là thiếu `HF_DB_KEY` hoặc sai khoá.
- MCP trả `421`: host đang dùng chưa có trong `MCP_ALLOWED_HOSTS`.
- Trang Bồi thường báo lỗi Ví: token ví sai hoặc hết hạn (tạo lại token dịch vụ), hoặc ví không chạy. App vẫn dùng số đọc
  được gần nhất trong 6 giờ.
- Quên mật khẩu tài khoản web: `store user passwd <tên>`.
