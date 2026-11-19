# Health Finwealth — chi tiết kỹ thuật

Một dịch vụ Python (Starlette + Jinja2): giao diện web ở `/` và MCP server ở `/mcp`, cùng một tiến trình, chạy
trong mạng Tailscale nội bộ. Dữ liệu nằm trong **một file SQLite** `data/family.db`, được mã hoá cả file bằng
SQLCipher (`HF_DB_KEY`).

## Cài đặt

```bash
cd mcp
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env       # điền MCP_AUTH_TOKEN, HF_DB_KEY, MCP_OWNER, khoá AI (tuỳ chọn)
.venv/bin/python -m health_finwealth.store user add <tên> --admin --name "Họ tên"
.venv/bin/python -m pytest -q tests
../start.sh                                   # bật web + MCP (cổng MCP_PORT)
```
⚠️ **Mất `HF_DB_KEY` là mất dữ liệu.** Hãy cất một bản sao khoá ở nơi an toàn. Sao lưu = chép file `data/family.db`
(file đã mã hoá) cùng thư mục `data/files/`.

Quản trị: `python -m health_finwealth.store user add|passwd|list`, `stats`, `encrypt-db` (mã hoá một file DB cũ chưa mã
hoá). Đổi mật khẩu sẽ đăng xuất mọi phiên của tài khoản đó.

## Cấu trúc

| Thư mục / file | Vai trò |
|---|---|
| `health_finwealth/store/` | Kho hồ sơ FHIR: `fhir_source` (mỗi lần nhập là một nguồn), `fhir_resource` (JSON gốc + `sort_date`/`sort_title`), tài khoản scrypt. Mọi truy vấn đều giới hạn theo tài khoản |
| `health_finwealth/ledger.py` | Mở DB (SQLCipher), schema; sổ bảo hiểm & bồi thường |
| `health_finwealth/records.py` | Thành viên (gộp các nguồn theo tên bỏ dấu + ngày sinh), tra hồ sơ |
| `health_finwealth/web/` | Các trang, theo dõi từng người (`watch.py`), tiền sử (`history.py`), nhắc thuốc, danh bạ bác sĩ, biểu đồ |
| `health_finwealth/vn_import/` | Nhập phiếu khám Việt Nam: bản nháp → kiểm tra → bundle FHIR; AI đọc phiếu |
| `health_finwealth/server.py` | MCP tools |

## Giao diện web

| Trang | Việc |
|---|---|
| `/` Tổng quan | **Theo dõi từng người** ở đầu trang: trạng thái (Cần chú ý / Nên theo dõi / Thiếu số liệu mới / Ổn định), lý do, ô chỉ số so với ngưỡng; bảng điều khiển tuỳ biến bên dưới |
| `/thanh-vien/<id>` | Dị ứng, khối Theo dõi, thuốc & nhắc uống, tiêm chủng, lần khám, bảo hiểm |
| `…/tien-su` · `…/xet-nghiem` · `…/dong-thoi-gian` · `…/tai-lieu` | Tiền sử theo bệnh, xét nghiệm + biểu đồ, dòng thời gian, tài liệu gốc |
| `/nhap-phieu` Nhập hồ sơ | Một chỗ cho nhập, xem, sửa, xoá: ảnh/PDF → AI đọc → tự nhận người bệnh theo tên + năm sinh trên phiếu (chịu được AI sót dấu; khớp 1 người thì chọn, không khớp thì gợi ý người mới, mơ hồ thì hỏi) → soát cạnh ảnh gốc → ghi; file FHIR (JSON/XML) → ghi thẳng. Dưới đó là phiếu chưa lưu (sửa/xoá) và các lần đã lưu (xem/xoá) |
| `/nhac-thuoc` · `/bac-si` · `/boi-thuong` · `/nguoi-dung` | Nhắc uống thuốc (`.ics`), danh bạ bác sĩ, bồi thường, tài khoản |

**Ngưỡng của chỉ số** lấy theo thứ tự: đánh giá ghi trên phiếu → khoảng tham chiếu trên phiếu → ngưỡng tham khảo
chung cho người lớn (huyết áp dưới 140/90; BMI theo chuẩn châu Á; HbA1c; mỡ máu; đường huyết lúc đói). Giao diện
luôn ghi rõ ngưỡng lấy từ đâu. Số liệu chỉ để theo dõi, không thay chẩn đoán.

## AI đọc phiếu

Người dùng chọn AI ngay trên trang Nhập phiếu và trang soát phiếu; app nhớ lựa chọn lần trước.

| Lựa chọn | Cấu hình | Ghi chú |
|---|---|---|
| Model trên máy (LM Studio) | tự dò `http://127.0.0.1:1234`; `LOCAL_LLM_URL`, `LOCAL_LLM_MODEL` | ảnh **không rời khỏi máy**; khoảng 1–2 phút một phiếu |
| OpenRouter | `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | mặc định chặn nhà cung cấp lưu hay dùng dữ liệu; bản `:free` cần `OPENROUTER_ALLOW_DATA_COLLECTION=1` |
| Gemini | `GEMINI_API_KEY` | |

Lược đồ JSON được đưa thẳng vào lời nhắc, vì `response_format` chỉ ép khuôn đầu ra chứ model không nhìn thấy nó.
PDF được đổi sang ảnh ngay trên máy bằng `pdftoppm`. Sau khi đọc, app làm sạch định dạng: đổi ngày kiểu Việt Nam
sang ISO, tách cờ H/L đang dính vào giá trị. Nếu AI lỗi, ảnh vẫn được giữ trong bản nháp. Chỉ nhận ảnh hoặc PDF
thật (kiểm tra theo nội dung file).

Kiểm tra trước khi ghi:
- ⛔ chặn (chỉ ghi được với force): khác người hoặc năm sinh, ngày ở tương lai, file đã nhập rồi (xét riêng từng tài khoản), phiếu trống;
- ⚠️ cần xem: cờ mâu thuẫn với số, thiếu đơn vị, dấu thập phân mơ hồ.

Dòng lệnh: `python -m health_finwealth.vn_import extract|list|show|commit|discard`.

## MCP

`http://<MCP_HOST>:<MCP_PORT>/mcp`, bắt buộc header `Authorization: Bearer $MCP_AUTH_TOKEN`. Host lạ bị chặn (421).
Server đọc và ghi trong tài khoản `MCP_OWNER`.

```bash
claude mcp add --transport http family-health http://100.x.y.z:8765/mcp --header "Authorization: Bearer <MCP_AUTH_TOKEN>"
# hoặc stdio: claude mcp add family-health -- /đường/dẫn/mcp/.venv/bin/python -m health_finwealth.server
```
Các tool: `list_family_members`, `get_health_overview`, `get_records`, `list_lab_tests`, `get_lab_trend`,
`prepare_import` / `extract_document` / `commit_import` (chỉ ghi khi người dùng đồng ý), các tool bảo hiểm và bồi
thường. Kết quả trả về là bản rút gọn, không có địa chỉ, số điện thoại hay số BHYT. Nội dung tool trả về vẫn được gửi
lên nhà cung cấp model mà client đang dùng. claude.ai web/mobile không vào được địa chỉ Tailscale.

## Bảo hiểm & bồi thường

- **BHYT** thanh toán trực tiếp tại viện.
- **Bảo hiểm tư nhân**: mỗi kỳ hợp đồng là một bản ghi. Nhập hoá đơn có tiền gia đình trả, khi hợp đồng còn hiệu lực
  vào ngày khám, thì app tự mở hồ sơ bồi thường (hạn nộp, danh sách giấy tờ). Hoá đơn trùng số không bị cộng hai lần.
- Trạng thái: Chưa nộp → Đã nộp → Chờ bổ sung → Đã chi trả / Bị từ chối / Không nộp. Hạn mức còn lại tính theo kỳ hợp đồng.

## Bảo mật

Dịch vụ chỉ gắn IP Tailscale. POST kiểm tra Origin; cookie đặt SameSite=Strict và HttpOnly; CSP chỉ cho chạy script
từ chính trang; file đính kèm được phục vụ kèm CSP sandbox và nosniff. Dữ liệu tách theo tài khoản ở mọi truy vấn.
DB được mã hoá cả file. Thư mục `data/` và `drafts/` cùng file `.env` có quyền 700/600 và đã gitignore.
