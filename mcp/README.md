# Health Finwealth — chi tiết kỹ thuật

Một dịch vụ Python (Starlette + Jinja2): giao diện web ở `/` và MCP server ở `/mcp`, cùng một tiến trình, chạy
trong mạng Tailscale nội bộ. Dữ liệu nằm trong **một file SQLite** `data/family.db`, được mã hoá cả file bằng
SQLCipher (`HF_DB_KEY`). File nằm ngoài DB — ảnh/PDF phiếu gốc (`data/files/`) và bản nháp nhập phiếu (`drafts/`) — cũng
được mã hoá bằng khoá đó (AES-256-GCM, `sealed.py`).

## Cài đặt

```bash
cd mcp
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && chmod 600 .env       # điền MCP_AUTH_TOKEN, HF_DB_KEY, MCP_OWNER, khoá AI (tuỳ chọn)
.venv/bin/python -m health_finwealth.store user add <tên> --admin --name "Họ tên"
.venv/bin/python -m pytest -q tests
../start.sh                                   # bật web + MCP (cổng MCP_PORT)
```
⚠️ **Mất `HF_DB_KEY` là mất dữ liệu — cả các bản sao lưu.** Khoá cất trong trình quản lý mật khẩu, KHÔNG đi kèm bản
sao lưu. Đối chiếu khoá đã cất: `store key-info` in dấu vân tay; tự tính trên máy mình bằng
`read -rs K; printf %s "$K" | sha256sum | cut -c1-8; unset K`.

Dữ liệu mẫu (toàn bộ bịa, SQLite thường, không đụng `data/`): `python3 scripts/tao_db_mau.py [--out /tmp/hf-mau]` tạo `family.db`, `vi-mau.json` (bảo hiểm / BHXH giả theo định dạng MCP của Ví) và `env.sh` để chạy web / MCP thử; số bảo hiểm cần bật MCP Ví giả `python3 scripts/vi_mcp_mau.py /tmp/hf-mau/vi-mau.json` (đăng nhập `nha_mau` / `matkhau-mau-1`, chỉ xem `xem_mau` / `matkhau-xem-1`).

Quản trị: `python -m health_finwealth.store user add|passwd|list`, `stats`, `encrypt-db` (mã hoá một file DB cũ chưa mã
hoá), `seal-files`, `backup`, `rekey`, `key-info` (xem dưới). Đổi mật khẩu sẽ đăng xuất mọi phiên của tài khoản đó.

### Sao lưu & khôi phục

Cùng cơ chế với Ví (home-wallet, trước là private_finance): máy chủ tự sao lưu mỗi đêm, laptop kéo về bằng systemd timer.

- **Máy chủ** — crontab user `bot`:
  `20 2 * * * cd ~/health_finwealth/mcp && .venv/bin/python -m health_finwealth.store backup >> ~/logs/health_finwealth-backup.log 2>&1`
  Ghi vào `~/backups/health_finwealth_nightly/`: `db/family-<ngày-giờ>-k<vân tay khoá>.db` (bản chụp nhất quán, mã hoá,
  **mở thử bằng khoá mỗi đêm**, giữ 7 bản) + `files/`, `drafts/` (đồng bộ, đã mã hoá). Không kèm `.env`. Mỗi đêm một
  dòng `OK …` trong log; lỗi thì dòng `Lỗi: …`. (Bản `pre-deploy-*.tar.gz` của tự deploy vẫn giữ riêng để quay lại.)
- **Laptop** — `~/.config/systemd/user/hf-server-backup.{service,timer}`, 03:45 mỗi ngày: `rsync` thư mục trên về
  `~/backups/health_finwealth_server/` **không xoá theo máy chủ** (máy chủ bị xoá / mã độc thì laptop vẫn còn); bản DB
  trên laptop quá 14 ngày tự xoá (~0,25 GB mỗi bản). Xem: `systemctl --user list-timers hf-server-backup.timer`,
  `journalctl --user -u hf-server-backup`.
- **Khôi phục**: dừng web, chép `db/family-….db` → `data/family.db`, `files/` → `data/files/`, `drafts/` → `drafts/`,
  đặt `HF_DB_KEY` có đúng vân tay `k…` trong tên file vào `.env`, bật web. Thử trước không đụng bản thật:
  `LEDGER_DB=/tmp/thu.db .venv/bin/python -m health_finwealth.store stats` (sau khi chép bản sao vào `/tmp/thu.db`).

### Đổi khoá (`store rekey`)

Chỉ khi nghi khoá bị lộ. Đổi cả DB (PRAGMA rekey) lẫn mọi file mã hoá; bản chụp DB bằng khoá cũ để ở
`~/backups/health_finwealth_nightly/db/pre-rekey-…-k<vân tay cũ>.db`. Bị ngắt giữa chừng thì chạy lại `rekey` — nó đọc
khoá mới từ `.env.rekey-pending` và làm tiếp.

```bash
~/bin/health_finwealth-auto-deploy.sh pause && ./start.sh stop     # watchdog sẽ bật lại web nếu không tạm ngưng
cd mcp && .venv/bin/python -m health_finwealth.store rekey --generate
cd .. && ./start.sh && ~/bin/health_finwealth-auto-deploy.sh resume
```
Rồi chép khoá mới từ `mcp/.env` vào trình quản lý mật khẩu (lệnh in sẵn vân tay để đối chiếu). **Giữ khoá cũ** tới khi
mọi bản sao lưu `k<vân tay cũ>` hết hạn (7 đêm trên máy chủ, 14 ngày trên laptop, 14 bản pre-deploy). Bản sao lưu cũ
vẫn mở được bằng khoá cũ — khoá lộ thì xoá luôn các bản đó.

**Đăng nhập**:
- Nút con mắt để xem lại mật khẩu đang gõ.
- Ô **Duy trì đăng nhập 30 ngày** được tick sẵn. Bỏ tick (máy dùng chung) thì đóng trình duyệt là đăng xuất, và server
  cũng cắt phiên sau 12 giờ.
- App không lưu mật khẩu. Việc nhớ mật khẩu là của trình quản lý mật khẩu trên máy (iCloud Keychain / Google, mở bằng
  Face ID / vân tay): form khai báo `autocomplete` đúng, và che lại ô mật khẩu trước khi gửi để máy nhận ra mà đề nghị
  lưu.

**Tài khoản chỉ xem** (cho ông bà, con cái…): quản trị viên tạo ở trang Người dùng, tick những người tài khoản đó được
xem trong kho của mình. Tài khoản chỉ xem thấy đúng hồ sơ những người đó (tổng quan, xét nghiệm, dòng thời gian, tiền sử,
tài liệu, bản ghi gốc, thẻ bảo hiểm, uống thuốc, lịch tái khám), không nhập hay sửa được gì. Trang Tổng quan của họ là bảng cố định
(`dashboard.viewer_layout`): việc cần làm, sức khoẻ từng người được xem, uống thuốc hôm nay, lịch tái khám — dựng từ hồ sơ
của họ; không có việc trong sổ của chủ kho (bồi thường, phiếu chưa lưu, đặt nhắc), không tuỳ chỉnh được. Lịch nhắc thuốc là của chủ kho nhưng họ chỉ thấy lịch của người được xem
(`Ctx.meds_scope`), và **thao tác ghi duy nhất** của họ là đánh dấu "đã uống" cho những người đó (chủ kho thấy ngay);
sửa / dừng / xoá / lập lịch vẫn bị chặn; mọi trang khác bị chặn, kể cả trang thêm sau này
(`web/app.VIEWER_PAGES`). Quản trị viên đổi người được xem, đặt lại mật khẩu, khoá / mở khoá ngay trên trang đó; thay
đổi có hiệu lực từ lần mở trang kế tiếp. Quyền gắn với người trong hồ sơ (tên + ngày sinh): phiếu mới ghi khác tên hoặc
ngày sinh thành "người" khác, tài khoản chỉ xem không thấy cho tới khi được tick.

## Cài app lên điện thoại (Android / iPhone)

App là trang web cài lên màn hình chính (PWA): có icon "Sức khoẻ nhà", mở toàn màn hình, tự cập nhật mỗi lần server
deploy, không qua App Store / Google Play. Vẫn chỉ mở trong mạng Tailscale. Điện thoại chỉ cài được khi trang chạy
HTTPS, nên đi qua `tailscale serve` (chứng chỉ do Tailscale cấp, tự gia hạn):

1. Một lần: trang quản trị Tailscale → DNS → bật **HTTPS Certificates**; trên server chạy
   `sudo tailscale serve --bg http://<MCP_HOST>:<MCP_PORT>` → app có địa chỉ `https://<tên máy>.<tailnet>.ts.net`.
2. Mỗi điện thoại: cài app Tailscale và đăng nhập. Người nhà dùng tài khoản Tailscale riêng: trang quản trị →
   Machines → máy chủ → **Share** → gửi lời mời (họ chỉ thấy đúng máy này).
3. Mở địa chỉ `https://….ts.net` → Android (Chrome): ⋮ → **Cài đặt ứng dụng** / **Thêm vào màn hình chính**;
   iPhone (Safari): nút Chia sẻ → **Thêm vào MH chính**. Đăng nhập một lần, để tick **Duy trì đăng nhập 30 ngày**.

`/sw.js` (service worker) không lưu hồ sơ nào trên máy; chỉ hiện trang "Chưa kết nối được" khi không tới được server
(chưa bật Tailscale, mất mạng). Icon trong `web/static/icons/` dựng từ `icon.svg`.

## Cấu trúc

| Thư mục / file | Vai trò |
|---|---|
| `health_finwealth/store/` | Kho hồ sơ FHIR: `fhir_source` (mỗi lần nhập là một nguồn), `fhir_resource` (JSON gốc + `sort_date`/`sort_title`), tài khoản scrypt. Mọi truy vấn đều giới hạn theo tài khoản |
| `health_finwealth/ledger.py` | Mở DB (SQLCipher), schema; sổ bảo hiểm & bồi thường; thư mục / ghi file gốc (`files_dir`, `write_private`) |
| `health_finwealth/records.py` | Thành viên (gộp các nguồn theo tên bỏ dấu + ngày sinh), tra hồ sơ — web, MCP, trình nhập đều đọc qua `HealthRecords` |
| `health_finwealth/analytes.py` | **Danh mục xét nghiệm duy nhất** (tên, mã LOINC, đơn vị, quy đổi) + chỉ số sinh tồn (`VITALS`); `identify`/`key` lúc đọc, `loinc_for` lúc nhập |
| `health_finwealth/labvalues.py` | Đọc giá trị xét nghiệm: số kiểu VN, khoảng tham chiếu, đánh giá H/L/Cao/Thấp → trạng thái chuẩn, kết quả định tính, huyết áp |
| `health_finwealth/compact.py` | Rút gọn FHIR cho model; quy ước trạng thái (bệnh đang có, thuốc còn dùng, dị ứng) và khoá một lần khám (`visit_key`) |
| `health_finwealth/conditions.py` | Bệnh **nguy hiểm cao** / **cần theo dõi** (theo ICD-10 rồi tên trên phiếu, kể cả viết tắt THA, ĐTĐ, VGB…), gộp theo bệnh, hạn khám định kỳ |
| `health_finwealth/fmt.py` · `dates.py` | Hiển thị kiểu VN (ngày, số, tiền) · ngày ISO, dấu thời gian, kiểm tra ngày |
| `health_finwealth/dosage.py` · `text.py` | Đọc cách dùng trên đơn thuốc (buổi, số lần, số ngày của đợt) · bỏ dấu để so khớp (`fold`) |
| `health_finwealth/errors.py` · `config.py` | Lỗi người dùng (`AppError`, `USER_ERRORS`) · biến môi trường (`env`, `env_flag`) |
| `health_finwealth/web/` | Các trang, theo dõi từng người (`watch.py`), tiền sử (`history.py`), nhắc thuốc, danh bạ bác sĩ, biểu đồ |
| `health_finwealth/vn_import/` | Nhập phiếu khám Việt Nam: bản nháp → kiểm tra → bundle FHIR; AI đọc phiếu |
| `health_finwealth/organs.py` · `web/organ_view.py` | **Xem theo cơ quan** (gan, thận, tim mạch, phổi…): bảng cơ quan ↔ xét nghiệm, mã ICD-10, từ khoá; phần xếp tay và gợi ý của AI trên máy (bảng `organ_map`) · gom dữ liệu cho trang và tool `get_organ_summary` |
| `health_finwealth/evidence.py` | Chứng từ của câu trả lời MCP: mã `evidence` trên từng mục, `evidence_index`, tool `get_evidence` |
| `health_finwealth/server.py` · `mcp_privacy.py` | MCP tools; `http_app()` dùng chung cho `--http` và dịch vụ web; lớp ẩn danh & lọc PII (`MCP_PRIVACY_MODE`) |

### Quy ước dùng chung (một quy tắc — một nơi)

Nhập phiếu, các trang web và MCP phải hiểu dữ liệu giống nhau, nên mỗi quy tắc chỉ nằm ở MỘT chỗ — sửa ở đó, không
viết lại ở nơi dùng (`tests/test_consistency.py` khoá các điểm này):

| Việc | Nơi duy nhất |
|---|---|
| Nhận ra một xét nghiệm, gán mã LOINC lúc nhập, quy đổi đơn vị, nhóm xét nghiệm | `analytes.py` (nhóm hiển thị: `web/panels.py`) |
| Đọc số, khoảng tham chiếu, cờ cao/thấp, kết quả định tính | `labvalues.py` |
| Bệnh đang có / thuốc còn dùng (tính tới hôm nay theo ngày uống cuối của đợt, `medication_status`) / dị ứng còn hiệu lực; gộp nhiều phiếu thành một lần khám | `compact.py` |
| Số ngày của một đợt thuốc, ngày uống cuối (trang Thuốc, nhắc uống, thuốc còn dùng của MCP) | `dosage.py` |
| Hẹn tái khám đã đi hay quá hẹn (quay lại đúng nơi hẹn, hoặc có lần khám đúng ngày hẹn) | `web/health_view.followed_up` |
| Trường nào của phiếu có trên trang soát (lấy từ lược đồ; `tests/test_review_form.py` mở-rồi-lưu không mất gì) | `web/forms.py` |
| Diễn biến lần khám: tình huống, triệu chứng, lời bác sĩ, lời dặn trên phiếu (`Encounter.extension`) | `compact.VISIT_NOTES` |
| Bệnh nào nguy hiểm cao, bệnh nào cần theo dõi, bao lâu nên khám lại | `conditions.py` |
| Việc cần làm trên Tổng quan (chỉ ghép từ các nơi trên, không đặt quy tắc riêng) | `web/actions.py` |
| Ghép tiền theo lần khám (hoá đơn, BHYT, bồi thường Finwealth / sổ của app, tự trả) | `web/costs.py` |
| Ngưỡng chung khi phiếu không ghi ngưỡng, trạng thái từng người | `web/watch.py` |
| Tên tiếng Việt của loại hồ sơ FHIR | `web/fhir_view.TYPE_LABEL` |
| Ngày dd/mm/yyyy, số dấu phẩy, tiền | `fmt.py` (bộ lọc template `dmy`, `num`, `vnd`) |
| Mức cảnh báo bản nháp (⛔ / ⚠️ / ℹ️) | `vn_import/validate.py` (`BLOCKING`, `CHECK`, `INFO`, `LEVELS`) |
| Lỗi báo cho người dùng | `errors.py` — web, MCP, dòng lệnh cùng bắt `USER_ERRORS` |
| Khoá thành viên trong sổ | `HealthRecords.ledger_key()` (web: `ctx.key(m)`) |
| Tài khoản chỉ xem thấy ai, vào được trang nào | `records.visible_members()` (web: `ctx.members()`) · `web/app.VIEWER_PAGES` |

## Giao diện web

| Trang | Việc |
|---|---|
| `/` Tổng quan | Chỉ thông tin **có hành động**. **Việc cần làm** (làm ngay → trong tuần → nên làm): quá hẹn / sắp tái khám (kèm nơi khám, khám lại bệnh gì, mang theo kết quả nào), liều thuốc quá giờ, thuốc bệnh mạn sắp hết / đã hết, đơn chưa đặt nhắc, chỉ số ngoài ngưỡng chưa có lịch khám → hỏi bác sĩ, chỉ số cũ → đo lại, bệnh cần theo dõi lâu chưa khám lại, mũi tiêm đã hẹn, hạn nộp bồi thường, phiếu chưa lưu. **Sức khoẻ cả nhà**: mỗi người một thẻ — bệnh nguy hiểm cao, bệnh cần theo dõi, chỉ số ngoài ngưỡng, dị ứng, hẹn sắp tới. Rồi Uống thuốc hôm nay, **Lịch tái khám** (`/tai-kham.ics`: điện thoại tự nhắc trước 1 ngày). Bảng tuỳ biến được; bố cục cũ có ô số đếm tự đổi sang ô mới |
| `/theo-doi` | Theo dõi từng người: trạng thái (Cần chú ý / Nên theo dõi / Thiếu số liệu mới / Ổn định), lý do, ô chỉ số so với ngưỡng |
| `/thanh-vien/<id>` | Ba tầng: (1) cần chú ý: dị ứng, khối Theo dõi, thuốc & lịch hẹn; (2) **lưới cơ quan** có dữ liệu (cơ quan có chỉ số ngoài ngưỡng lên trước), lối vào chính; (3) các cách xem khác (xét nghiệm, lần khám, tiền sử, tiêm chủng, dinh dưỡng, tài liệu, chi phí), lần khám gần đây và bảo hiểm thu gọn. Ô **tìm** trên cùng |
| `…/tim?q=` | Tìm trong hồ sơ một người, không cần dấu: "gan", "ALT", "siêu âm", tên thuốc → cơ quan, chỉ số, bệnh, phiếu kết quả, thuốc khớp |
| `…/tien-su` · `…/xet-nghiem` · `…/dong-thoi-gian` · `…/tai-lieu` | Tiền sử theo bệnh, xét nghiệm + biểu đồ, dòng thời gian, tài liệu gốc |
| `/nhap-phieu` Nhập hồ sơ | Một chỗ cho nhập, xem, sửa, xoá: ảnh/PDF → AI đọc → tự nhận người bệnh theo tên + năm sinh trên phiếu (chịu được AI sót dấu; khớp 1 người thì chọn, không khớp thì gợi ý người mới, mơ hồ thì hỏi) → soát cạnh ảnh gốc → ghi; file FHIR (JSON/XML) → ghi thẳng. Dưới đó là phiếu chưa lưu (sửa/xoá) và các lần đã lưu (xem/xoá) |
| `/nhac-thuoc` Uống thuốc | Trên cùng là mục **Đang uống**: liều hôm nay, lịch nhắc đang chạy, đơn còn trong đợt chưa đặt nhắc. Dưới là **đơn thuốc theo lần khám**, mỗi lần một thẻ: buổi uống kèm liều đúng như ghi trên đơn, số ngày, còn / hết đợt. Lọc theo người; xuất lịch `.ics`. Đơn đã hết đợt không bị nhắc lập lịch |
| `/boi-thuong` Chi phí khám & bồi thường | Theo năm, lọc theo người: **chi phí từng lần khám** — tổng chi phí, BHYT trả, bảo hiểm tư nhân trả, tự trả, tình trạng hồ sơ bồi thường; tổng theo người. Lần khám có tiền mà chưa có hồ sơ (người có hợp đồng còn hiệu lực) ghi "Chưa có hồ sơ bồi thường". Bên dưới là hồ sơ cần xử lý / đã xong |
| `…/co-quan` · `…/co-quan/<cơ quan>` (vd `gan`, `than`, `phoi`) | **Xem theo cơ quan**: mỗi cơ quan một thẻ (số chỉ số, số chỉ số ngoài ngưỡng, bệnh đang có). Mở một cơ quan thấy bệnh liên quan, chỉ số chính kèm biểu đồ, kết quả siêu âm / chụp, thuốc, chỉ số liên quan. Bác sĩ hỏi về gan thì mở thẻ Gan. Chỉ số chưa xếp được thì xếp tay, hoặc bấm nhờ AI trên máy gợi ý rồi duyệt. Nút **Đi khám** (`…/co-quan/<cơ quan>/in`): bản tóm tắt một trang để in / lưu PDF đưa bác sĩ (dị ứng, bệnh, 3 lần đo gần nhất của chỉ số chính, kết luận siêu âm / chụp, thuốc) |
| `/bac-si` · `/nguoi-dung` | Danh bạ bác sĩ, tài khoản (tạo, chọn người được xem, đặt lại mật khẩu, khoá) |

**Ngưỡng của chỉ số** lấy theo thứ tự: đánh giá ghi trên phiếu → khoảng tham chiếu trên phiếu → ngưỡng tham khảo
chung cho người lớn (huyết áp dưới 140/90; BMI theo chuẩn châu Á; HbA1c; mỡ máu; đường huyết lúc đói). Giao diện
luôn ghi rõ ngưỡng lấy từ đâu. Số liệu chỉ để theo dõi, không thay chẩn đoán.

## Xem theo cơ quan (`organs.py`)

- Việc xếp chỉ số vào cơ quan làm bằng **code**: bảng cố định chỉ số → cơ quan (ALT/AST/GGT/bilirubin → Gan; creatinin/eGFR/ure
  → Thận…), bệnh theo mã ICD-10 rồi theo tên trên phiếu, siêu âm / chụp theo từ khoá (có chặn các chữ dễ nhầm như "thần kinh",
  "phối hợp"). Kết quả ổn định, giống nhau mỗi lần.
- Chỉ số code chưa biết hiện ở mục **Chỉ số chưa xếp vào cơ quan**. Có hai cách: chọn cơ quan bằng tay, hoặc bấm
  **Nhờ AI trên máy gợi ý**. AI chỉ nhận **tên chỉ số** (không tên người, không kết quả, không ngày), chỉ chạy model trên máy
  (`LOCAL_LLM_URL`, đổi model bằng `ORGAN_AI_MODEL`, chờ tối đa `ORGAN_AI_TIMEOUT` giây, mặc định 180). Gợi ý của AI **chờ duyệt**,
  chưa duyệt thì không đổi trang nào. Lựa chọn lưu ở bảng `organ_map` của sổ cái, theo chủ tài khoản, bỏ được bất cứ lúc nào.
- Tài khoản chỉ xem đọc được trang cơ quan nhưng không xếp, không gọi AI.

## AI đọc phiếu

Người dùng chọn AI ngay trên trang Nhập phiếu và trang soát phiếu; app nhớ lựa chọn lần trước.

| Lựa chọn | Cấu hình | Ghi chú |
|---|---|---|
| Model trên máy (LM Studio) | tự dò `http://127.0.0.1:1234`; `LOCAL_LLM_URL`, `LOCAL_LLM_MODEL` | ảnh **không rời khỏi máy**; khoảng 1–2 phút một phiếu |
| OpenRouter | `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | mặc định chặn nhà cung cấp lưu hay dùng dữ liệu; bản `:free` cần `OPENROUTER_ALLOW_DATA_COLLECTION=1` |
| Gemini | `GEMINI_API_KEY` | |

`IMAGE_MODE` (tên chung với central-brain) quyết định ảnh phiếu có được rời máy không: `local` chỉ dùng model trên
máy (OpenRouter / Gemini hiện là không dùng được, máy chưa có model thì app báo rõ cách đổi), `cloud` gửi lên AI đám
mây, `auto` dùng model trên máy khi đang chạy và gửi lên đám mây khi không (ghi log đã dùng đường nào). Bỏ trống thì
giữ cách cũ. Ảnh lên đám mây đi nguyên bản, không che được chữ in trong ảnh.

Lược đồ JSON được đưa thẳng vào lời nhắc, vì `response_format` chỉ ép khuôn đầu ra chứ model không nhìn thấy nó.
PDF được đổi sang ảnh ngay trên máy bằng `pdftoppm`. Sau khi đọc, app làm sạch định dạng: đổi ngày kiểu Việt Nam
sang ISO, tách cờ H/L đang dính vào giá trị. Nếu AI lỗi, ảnh vẫn được giữ trong bản nháp. Chỉ nhận ảnh hoặc PDF
thật (kiểm tra theo nội dung file).

**Diễn biến lần khám** lưu cùng lần khám và hiện ở trang thành viên, tiền sử, bản ghi lần khám, MCP (`encounters`):
- `situation` (tình huống), `symptoms` (triệu chứng): phiếu có ghi hoặc người nhà kể.
- `doctor_notes` (lời bác sĩ nói): chỉ người nhà thuật lại. AI đọc ảnh luôn để trống, đọc lại bằng AI không xoá.
- `conclusion` (kết luận / lời dặn): chữ in hoặc viết tay trên phiếu.

Phiếu nhập trước khi có mục này không có diễn biến; lời dặn cũ chỉ nằm ở mô tả tài liệu đính kèm / phiếu kết quả.

Kiểm tra trước khi ghi:
- ⛔ chặn (chỉ ghi được với force): khác người hoặc năm sinh, ngày ở tương lai, file đã nhập rồi (xét riêng từng tài khoản), phiếu trống;
- ⚠️ cần xem: cờ mâu thuẫn với số, thiếu đơn vị, dấu thập phân mơ hồ.

Dòng lệnh: `python -m health_finwealth.vn_import extract|list|show|commit|discard`.

## MCP

`http://<MCP_HOST>:<MCP_PORT>/mcp`, bắt buộc header `Authorization: Bearer <token>`. Host lạ bị chặn (421).
Server đọc và ghi trong tài khoản `MCP_OWNER`. Hai loại token (quy ước MCP nội bộ, giống comm-radar / ví cá nhân):

| Token | Thấy gì | Cấp cho |
|---|---|---|
| `MCP_AUTH_TOKEN` | mọi tool (đọc + ghi: `set_nutrition`, nhập phiếu, bảo hiểm…) | bạn, qua Claude/Cursor |
| `MCP_READ_TOKEN` | chỉ tool `readOnlyHint` — tool ghi **không được đăng ký** trên server này, gọi thẳng cũng không có | client tự động (central-brain / OpenClaw) |

Hai token phải khác nhau; để trống token nào thì lối đó tắt. stdio chỉ đọc: `python -m health_finwealth.server --read-only`.

```bash
claude mcp add --transport http family-health http://100.x.y.z:8765/mcp --header "Authorization: Bearer <MCP_AUTH_TOKEN>"
# hoặc stdio: claude mcp add family-health -- /đường/dẫn/mcp/.venv/bin/python -m health_finwealth.server
```
Các tool: `list_family_members`, `get_health_overview`, `get_records`, `list_lab_tests`, `get_lab_trend`,
`get_nutrition` / `set_nutrition`, và nhóm bảo hiểm / chi phí (`list_insurance`, `list_claims`, `get_cost_summary`,
`get_insurance_terms` — bảng quyền lợi / điều khoản bảo hiểm sức khoẻ và nhân thọ đọc từ sổ bảo hiểm Finwealth, che số hợp
đồng, bên mua, thụ hưởng; `get_social_insurance` — BHXH bắt buộc: thời gian đóng, điều kiện và ước tính lương hưu, tính
theo tham số luật Ví gửi kèm qua MCP, chế độ riêng tư chỉ giữ NĂM nghỉ hưu), `get_organ_summary(member, organ)` (mọi thứ về một cơ quan: bệnh, chỉ số, siêu âm / chụp, thuốc, kèm chứng từ)
và `get_evidence` (mở chứng từ).

### Chứng từ đi kèm câu trả lời (`evidence.py`)

Mọi câu trả lời qua MCP phải kiểm lại được trên giấy gốc. Một phiếu = một nguồn (`fhir_source`), ảnh/PDF gốc là
`DocumentReference` cùng nguồn, nên:

- Mỗi mục lấy từ phiếu (chẩn đoán, thuốc, xét nghiệm, điểm trong chuỗi xét nghiệm, lần khám, mũi tiêm, lịch hẹn, hồ sơ
  bồi thường) mang `evidence` = mã `<phiếu 8 ký tự>/<dòng 8 ký tự>`.
- Kết quả có `evidence_index`: mỗi phiếu một dòng — loại phiếu, ngày, nơi khám, tệp ảnh/PDF (`file`, `name`, `open`),
  link mở trên web (`/nguon/<id>`; đặt `HF_WEB_URL` để link có cả địa chỉ máy chủ) — và `evidence_note` dặn AI luôn
  dẫn chứng từ. Phiếu không có tệp gốc (tải bundle, nhập tay) ghi rõ "Không có ảnh/PDF gốc".
- `get_evidence(ref, include_file=false)`: nguyên văn các trường đã chép từ phiếu cho dòng đó (`record.as_recorded`, như
  trang `/ban-ghi`, bỏ tên người bệnh / mã định danh / địa chỉ / liên hệ), toàn bộ nội dung đã chép của phiếu
  (`document_content`), và ảnh/PDF gốc chỉ khi `include_file=true` **và** được phép: chế độ `off` mặc định cho; chế độ
  `strict` mặc định KHÔNG gửi ảnh (ảnh không che được họ tên, số thẻ in trên giấy) — trả link web; bật bằng
  `MCP_EVIDENCE_FILES=1` nếu chấp nhận. Tệp quá 8 MB không gửi qua MCP.
- Mục không lấy từ phiếu nói rõ: dinh dưỡng (gia đình khai, đánh giá tự tính), mũi tiêm tính theo lịch chuẩn (`basis`),
  việc cần làm (`actions_basis`), bảo hiểm / BHXH (lấy từ Ví, chứng từ hợp đồng ở Ví).
- Chữ trong chứng từ (tên tệp, nơi khám, nội dung) đi qua cùng lớp che PII như phần còn lại (`mcp_privacy.py`).
Nội dung tool trả về vẫn được gửi lên nhà cung cấp model mà client đang dùng, nên **mặc định `MCP_PRIVACY_MODE=strict`
được bật** (`mcp_privacy.py`):

- **Bí danh & ẩn ngày sinh**: đổi họ tên → bí danh theo thứ tự: bảng chung của comm-radar (qua `COMM_RADAR_ALIASES_URL` /
  `COMM_RADAR_ALIASES_TOKEN`), rồi `MCP_MEMBER_ALIASES`; ai chưa có bí danh ở cả hai nơi thì giữ tên (không còn `P1`,
  `P2`); trùng tên thì bảng chung thắng; tên trong bảng chung
  không phải thành viên hồ sơ cũng được che trong ghi chú), dùng id mờ
  (`p1`, `p2`…), bỏ `birth_date` (chỉ giữ tuổi, và `age_months` với trẻ dưới 5 tuổi); từ chối tra bằng tên thật và
  không lộ tên thật trong thông báo lỗi.
- **Cắt trường hành chính / tài chính**: `list_insurance` không bao giờ trả `card_number` hay `member_key`; `list_claims`
  ẩn `claim_number`, `member_key` và đường dẫn file cục bộ (`files` → `file_count`).
- **Quét & che PII đệ quy**: tự động che họ tên thành viên (có dấu/không dấu), ngày sinh, số thẻ/mã bồi thường đã biết
  trong sổ, CCCD, SĐT VN, BHYT, email, địa chỉ và mã BN ngay cả trong ghi chú tự do (`doctor_notes`, `conclusion`,
  `note`…).
- **Chặn tool nhạy cảm**: tắt `prepare_import`, `extract_document`, `commit_import`, `list_import_drafts`,
  `discard_import` trên MCP (nhập phiếu thực hiện trên web nội bộ; `set_insurance`, `update_claim` đã tắt ở mọi chế độ vì bảo hiểm chỉ ghi ở Ví). Tuỳ chọn
  `MCP_PRIVACY_HIDE_INSURANCE=1` ẩn luôn `list_insurance`/`list_claims`/`get_cost_summary`/`get_insurance_terms`/`get_social_insurance`; `MCP_PRIVACY_HIDE_FACILITY=1`
  ẩn tên cơ sở khám. Đặt `MCP_PRIVACY_MODE=off` trong `mcp/.env` nếu muốn dùng lại đầy đủ như trước.

claude.ai web/mobile không vào được địa chỉ Tailscale.

## Bảo hiểm & bồi thường

- **BHYT** thanh toán trực tiếp tại viện.
- **Bảo hiểm tư nhân**: mỗi kỳ hợp đồng là một bản ghi. Nhập hoá đơn có tiền gia đình trả, khi hợp đồng còn hiệu lực
  vào ngày khám, thì app tự mở hồ sơ bồi thường (hạn nộp, danh sách giấy tờ). Hoá đơn trùng số không bị cộng hai lần.
- Trạng thái: Chưa nộp → Đã nộp → Chờ bổ sung → Đã chi trả / Bị từ chối / Không nộp. Hạn mức còn lại tính theo kỳ hợp đồng.

### Nối Finwealth (kết quả duyệt bảo hiểm tư nhân)

Mọi ghi bảo hiểm (hợp đồng, sao kê, hồ sơ bồi thường) làm ở Finwealth / Ví (Tài khoản › Bảo hiểm). App này **không ghi
bảo hiểm**: MCP không còn `set_insurance` và `update_claim` (bật lại tạm thời bằng `MCP_ALLOW_INSURANCE_WRITE=1`). Dữ
liệu được tự nhập từ Ví (`finwealth.py`) **chỉ qua MCP của Ví**, theo quy tắc chung của cả hệ thống: mỗi thành phần chỉ
nói chuyện với thành phần khác qua API / MCP, không mở DB, file cấu hình hay thư mục của nhau.

- Một lệnh `get_health_insurance_data` trả hợp đồng (bỏ bảo hiểm xe), hồ sơ bồi thường, quyền lợi, số duyệt phân bổ vào
  quyền lợi, giá trị tài khoản, BHXH và tham số luật BHXH. Kết quả giữ 60 giây.
- Token: **token dịch vụ** của Ví, chỉ đọc, chỉ mở đúng công cụ này, tạo bằng email chủ trên máy chủ:
  `docker exec -it wallet_mcp node mcp-admin.js service --email <email-chủ> --label "Health Finwealth" --tools get_health_insurance_data`,
  rồi đặt `WALLET_MCP_URL` (mặc định `http://127.0.0.1:8082/mcp`) và `WALLET_MCP_TOKEN` trong `mcp/.env`. Token này
  không bị "Đăng xuất mọi thiết bị" hay khởi động lại `wallet_mcp` thu hồi; chỉ ngừng khi hết hạn hoặc bị `revoke`.
- Ví tắt hay lỗi: trang Bồi thường và hai tool dùng số đọc được gần nhất trong 6 giờ, kèm ghi chú giờ đọc; quá 6 giờ thì
  báo lỗi rõ (token sai hay hết hạn, không kết nối được `wallet_mcp`, Ví đổi định dạng) và dùng sổ của app, không hiện số sai.
- Ghép theo người (họ tên người được bảo hiểm trùng họ tên trên phiếu khám; trùng tên thì theo ngày sinh, rồi tuổi), rồi
  theo ngày khám (nằm viện: lần khám đầu trong khoảng ngày điều trị) và nơi khám (chi nhánh cùng hệ thống là một nơi) —
  `web/costs.py`.
- Lần khám đã có hồ sơ bên Finwealth thì số tư nhân lấy từ đó, hồ sơ cùng lần trong sổ của app không bị nhắc nộp nữa
  (cả ở "Việc cần làm"). Chưa có thì dùng sổ của app.
- `get_insurance_terms` (điều khoản sức khoẻ / nhân thọ, hạn mức còn lại theo năm hợp đồng — cùng cách tính với
  `WalletUIClone/insurance.js`) và `get_social_insurance` (bản Python của `WalletUIClone/social.js`) dùng cùng dữ liệu đó,
  không lưu bản sao nào xuống đĩa. BHXH nối với thành viên bằng ngày sinh + giới tính (Finwealth không lưu họ tên ở đó);
  người không khớp hồ sơ sức khoẻ thì chỉ báo số lượng. Chỉ tài khoản `WALLET_OWNER` (mặc định `MCP_OWNER`) đọc được.
  Chế độ riêng tư KHÔNG trả ghi chú tự do của hợp đồng (thường chứa số thẻ, số hồ sơ, tên đại lý): điều khoản muốn AI
  thấy thì ghi vào điều kiện của quyền lợi. Quá 40 quyền lợi thì trả mỗi quyền lợi một dòng.
- Lịch sử: 22/11/2026 (b287e11) app đọc qua MCP của Ví bằng token thường; 23/11 (4daf946) chuyển sang đọc thẳng
  `wallet-ui.db` vì "Đăng xuất mọi thiết bị" thu hồi token đó; 12/12 quay lại chỉ dùng MCP, với token dịch vụ không bị
  thu hồi theo cách ấy, và bỏ hẳn đường đọc file.

## Bảo mật

Dịch vụ chỉ gắn IP Tailscale. POST kiểm tra Origin; cookie đặt SameSite=Strict và HttpOnly. Phiên chỉ là id ngẫu
nhiên, DB lưu bản băm của id; hạn phiên (30 ngày, hoặc 12 giờ khi không tick "Duy trì") do server kiểm tra, không dựa vào
cookie. CSP chỉ cho chạy script
từ chính trang; file đính kèm được phục vụ kèm CSP sandbox và nosniff. Dữ liệu tách theo tài khoản ở mọi truy vấn.
Tài khoản chỉ xem: chặn mặc định mọi trang ngoài `VIEWER_PAGES`, chỉ GET (trừ đổi mật khẩu), trang bản ghi kiểm lần nhập
thuộc người được xem (lần nhập lẫn hồ sơ người khác bị giấu cả). Tài khoản bị khoá: không đăng nhập được, phiên bị huỷ.
DB được mã hoá cả file; file gốc và bản nháp ngoài DB mã hoá bằng khoá riêng sinh từ `HF_DB_KEY` (HKDF → AES-256-GCM,
`sealed.py`), giải mã khi xem trên web. Thư mục `data/` và `drafts/` cùng file `.env` có quyền 700/600 và đã gitignore.
