// Health Finwealth — service worker TỐI THIỂU cho app cài lên màn hình chính (Android / iPhone).
// KHÔNG lưu hồ sơ hay trang nào vào máy: mọi request đi thẳng tới server như trên trình duyệt. Hai việc:
//  1. Mở app mà máy chủ chưa trả trang ngay (Tailscale mới bật, mạng chậm) → hiện màn hình "Đang tải…" thay cho màn
//     hình tối/trắng trống trơn. Trang thật vẫn là request đang chạy, KHÔNG gửi lần hai (xem PENDING).
//  2. Không tới được server (chưa bật Tailscale, mất mạng) → hiện hướng dẫn thay cho trang lỗi của trình duyệt.
// Phục vụ ở /sw.js (không phải /static/) để có phạm vi cả app.
const CSS = `body{margin:0;min-height:100vh;display:grid;place-items:center;font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
background:#f5f7fa;color:#17202f}
@media (prefers-color-scheme:dark){body{background:#0e1116;color:#e6e9ef}}`;

const OFFLINE = `<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="light dark">
<title>Chưa kết nối · Health Finwealth</title>
<style>${CSS}.c{max-width:360px;margin:24px;padding:24px;border-radius:16px;background:#fff;
box-shadow:0 1px 3px rgba(0,0,0,.08)}h1{font-size:20px;margin:0 0 8px}ol{padding-left:20px;margin:12px 0}
a{display:inline-block;margin-top:8px;padding:10px 18px;border-radius:10px;background:#0f766e;color:#fff;text-decoration:none;font-weight:600}
@media (prefers-color-scheme:dark){.c{background:#161b22}a{background:#2dd4bf;color:#04201d}}</style>
</head><body><div class="c"><h1>Chưa kết nối được</h1>
<p>Không tới được máy chủ Health Finwealth. Kiểm tra:</p>
<ol><li>Điện thoại đang có mạng (Wi‑Fi hoặc 4G).</li><li>App <b>Tailscale</b> đang bật (hiện <b>Connected</b>).</li></ol>
<a href="">Thử lại</a></div></body></html>`;

// Màn hình chờ lúc mở app: biểu tượng app "thở" nhẹ + thanh chạy. Script tải lại ĐÚNG địa chỉ này sau khi màn hình chờ
// đã hiện; service worker trả cho lần tải đó chính response đang tải (PENDING) — trình duyệt giữ màn hình chờ tới khi
// trang thật về. reload() chứ không location.replace(href): href có #… thì replace chỉ cuộn trang, không tải → kẹt.
// Quá 6 giây mới hiện gợi ý kiểm tra Tailscale.
const LOADING = `<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><meta name="color-scheme" content="light dark">
<meta name="theme-color" content="#f5f7fa" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0e1116" media="(prefers-color-scheme: dark)">
<title>Sức khoẻ nhà</title>
<style>${CSS}.c{display:flex;flex-direction:column;align-items:center;gap:14px;padding:24px;text-align:center}
.ic{width:76px;height:76px;border-radius:18px;box-shadow:0 6px 18px rgba(15,118,110,.28);animation:breathe 1.6s ease-in-out infinite}
.n{font-weight:650;font-size:18px;margin-top:4px}
.bar{width:148px;height:4px;border-radius:4px;background:rgba(15,118,110,.16);overflow:hidden}
.bar i{display:block;width:40%;height:100%;border-radius:4px;background:#0f766e;animation:run 1.1s ease-in-out infinite}
.m{font-size:14px;color:#5b6576;margin:0}.h{max-width:280px;font-size:13.5px;color:#5b6576;margin:6px 0 0;opacity:0;transition:opacity .4s}
.h.on{opacity:1}
@keyframes breathe{0%,100%{transform:scale(1)}50%{transform:scale(1.06)}}
@keyframes run{0%{transform:translateX(-110%)}100%{transform:translateX(260%)}}
@media (prefers-color-scheme:dark){.bar{background:rgba(45,212,191,.18)}.bar i{background:#2dd4bf}.m,.h{color:#9aa4b2}
.ic{box-shadow:0 6px 18px rgba(0,0,0,.45)}}
@media (prefers-reduced-motion:reduce){.ic{animation:none}.bar i{animation-duration:2.4s}}</style>
</head><body><div class="c" role="status" aria-live="polite">
<svg class="ic" viewBox="0 0 512 512" aria-hidden="true"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="#14b8a6"/><stop offset="1" stop-color="#0f766e"/></linearGradient></defs>
<rect width="512" height="512" rx="113" fill="url(#g)"/><g transform="translate(112.64 105.47) scale(11.9467)" fill="none"
stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20s-7-4.4-9-9a4.8 4.8 0 0 1 9-3 4.8 4.8 0 0 1 9 3c-2 4.6-9 9-9 9z"/></g></svg>
<div class="n">Sức khoẻ nhà</div><div class="bar"><i></i></div><p class="m">Đang tải…</p>
<p class="h" id="h">Mạng đang chậm. Nếu chờ lâu, kiểm tra app <b>Tailscale</b> đang bật (Connected).</p></div>
<script>requestAnimationFrame(function(){setTimeout(function(){location.reload()},0)});
setTimeout(function(){document.getElementById("h").className="h on"},6000)</script></body></html>`;

const HTML = {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"};
const SPLASH_AFTER_MS = 300;   // trang về trong khoảng này → vào thẳng, không loé màn hình chờ
// địa chỉ → response trang thật đang tải, chờ màn hình chờ gọi lại để nhận (mỗi response chỉ dùng được một lần)
const PENDING = new Map();

const offline = () => new Response(OFFLINE, {status: 503, headers: HTML});

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.mode !== "navigate" || req.method !== "GET") return;   // ảnh, CSS, form gửi đi…: để trình duyệt tự xử lý
  const waiting = PENDING.get(req.url);
  if (waiting) {                       // màn hình chờ gọi lại → trả response đang tải, không gửi request mới
    PENDING.delete(req.url);
    event.respondWith(waiting.catch(offline));
    return;
  }
  const net = fetch(req);
  event.respondWith(respond(req, net));
  event.waitUntil(net.catch(() => {}));   // giữ service worker sống tới khi trang thật về (màn hình chờ còn cần nó)
});

async function respond(req, net) {
  // Chỉ lúc MỞ app (chưa có cửa sổ nào của app): chuyển trang bên trong app thì trình duyệt vẫn giữ trang cũ, app.js
  // hiện thanh tải trên đỉnh — không thay trang đang xem bằng màn hình chờ.
  const open = req.destination === "document"
    && (await self.clients.matchAll({type: "window", includeUncontrolled: true})).length === 0;
  if (!open) return net.catch(offline);
  const first = await Promise.race([net.then(() => "net", () => "net"),
                                    new Promise((ok) => setTimeout(() => ok("slow"), SPLASH_AFTER_MS))]);
  if (first === "net") return net.catch(offline);
  PENDING.set(req.url, net);
  setTimeout(() => { if (PENDING.get(req.url) === net) PENDING.delete(req.url); }, 120000);
  return new Response(LOADING, {status: 200, headers: HTML});
}
