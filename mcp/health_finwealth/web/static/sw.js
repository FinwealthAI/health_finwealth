// Health Finwealth — service worker TỐI THIỂU cho app cài lên màn hình chính (Android / iPhone).
// KHÔNG lưu hồ sơ hay trang nào vào máy: mọi request đi thẳng tới server như trên trình duyệt. Việc duy nhất: khi mở
// trang mà không tới được server (chưa bật Tailscale, mất mạng) thì hiện hướng dẫn thay cho trang lỗi của trình duyệt.
// Phục vụ ở /sw.js (không phải /static/) để có phạm vi cả app.
const OFFLINE = `<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="light dark">
<title>Chưa kết nối · Health Finwealth</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
background:#f5f7fa;color:#17202f}.c{max-width:360px;margin:24px;padding:24px;border-radius:16px;background:#fff;
box-shadow:0 1px 3px rgba(0,0,0,.08)}h1{font-size:20px;margin:0 0 8px}ol{padding-left:20px;margin:12px 0}
a{display:inline-block;margin-top:8px;padding:10px 18px;border-radius:10px;background:#0f766e;color:#fff;text-decoration:none;font-weight:600}
@media (prefers-color-scheme:dark){body{background:#0e1116;color:#e6e9ef}.c{background:#161b22}a{background:#2dd4bf;color:#04201d}}</style>
</head><body><div class="c"><h1>Chưa kết nối được</h1>
<p>Không tới được máy chủ Health Finwealth. Kiểm tra:</p>
<ol><li>Điện thoại đang có mạng (Wi‑Fi hoặc 4G).</li><li>App <b>Tailscale</b> đang bật (hiện <b>Connected</b>).</li></ol>
<a href="">Thử lại</a></div></body></html>`;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.mode !== "navigate" || req.method !== "GET") return;   // ảnh, CSS, form gửi đi…: để trình duyệt tự xử lý
  event.respondWith(fetch(req).catch(() => new Response(OFFLINE, {
    status: 503, headers: {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}})));
});
