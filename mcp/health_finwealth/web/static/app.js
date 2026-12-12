// Health Finwealth — vài hành vi nhỏ, không phụ thuộc thư viện ngoài. Không có JS trang vẫn dùng được (form thường).

// Nút con mắt ở ô mật khẩu (templates/_forms.html): để hidden trong HTML, JS chạy được mới hiện
function revealPassword(eye, show) {
  const input = eye.parentElement.querySelector("input");
  const typing = document.activeElement === input;
  input.type = show ? "text" : "password";
  eye.setAttribute("aria-pressed", String(show));
  eye.title = show ? "Ẩn mật khẩu" : "Hiện mật khẩu";
  // Đổi kiểu ô làm Chrome đưa con trỏ về đầu (sau khi hàm này chạy xong) → khung hình sau mới đặt về cuối, gõ tiếp được
  if (typing) requestAnimationFrame(() => { const n = input.value.length; input.setSelectionRange(n, n); });
}
document.querySelectorAll(".pw-eye").forEach((eye) => { eye.hidden = false; });
// Bấm con mắt không lấy mất con trỏ khỏi ô (điện thoại: bàn phím không bị đóng)
document.addEventListener("mousedown", (ev) => { if (ev.target.closest(".pw-eye")) ev.preventDefault(); });

// Nút "Quay lại": đến từ một trang trong app → về đúng trang đó (như nút Back); mở thẳng link → theo href (trang cha)
function cameFromApp() {
  try {
    const r = new URL(document.referrer);
    return r.origin === location.origin && r.href !== location.href && !r.pathname.startsWith("/dang-nhap") && history.length > 1;
  } catch (e) { return false; }
}

document.addEventListener("click", (ev) => {
  const back = ev.target.closest("[data-back]");
  if (back) {
    if (cameFromApp()) { ev.preventDefault(); history.back(); }
    return;
  }
  const eye = ev.target.closest(".pw-eye");
  if (eye) {
    revealPassword(eye, eye.getAttribute("aria-pressed") !== "true");
    return;
  }
  // Thêm dòng (xét nghiệm, thuốc…): nhân bản dòng mẫu, đánh lại chỉ số trong tên ô
  const add = ev.target.closest("[data-add-row]");
  if (add) {
    ev.preventDefault();
    const box = document.getElementById(add.dataset.addRow);
    const tpl = box.querySelector("template");
    const idx = box.querySelectorAll(".rowedit, .med-row").length;
    const node = tpl.content.cloneNode(true);
    node.querySelectorAll("[name]").forEach((el) => { el.name = el.name.replace("__i__", idx); });
    box.querySelector(".rows").appendChild(node);
    const n = box.querySelector("input[name=n]");
    if (n) n.value = idx + 1;
    return;
  }
  // Xác nhận trước thao tác không hoàn tác được
  const confirmBtn = ev.target.closest("[data-confirm]");
  if (confirmBtn && !window.confirm(confirmBtn.dataset.confirm)) ev.preventDefault();
});

// Tạo tài khoản (trang Người dùng): danh sách người chỉ dùng cho "Chỉ xem"; chỉ xem mà chưa tick ai → báo ngay tại danh
// sách, không gửi đi (gửi đi thì phải gõ lại mật khẩu)
const accountForm = document.getElementById("create-account");
if (accountForm) {
  const people = accountForm.querySelector("[data-people]");
  const firstPick = () => accountForm.querySelector("input[name=member_ids]");
  accountForm.addEventListener("change", (ev) => {
    if (ev.target.name === "kind") people.hidden = ev.target.value !== "viewer";
    // tick một người hoặc đổi loại tài khoản → bỏ báo lỗi (ô bị ẩn mà còn lỗi thì trình duyệt chặn gửi form)
    if ((ev.target.name === "kind" || ev.target.name === "member_ids") && firstPick()) firstPick().setCustomValidity("");
  });
  accountForm.addEventListener("submit", (ev) => {
    const kind = accountForm.querySelector("input[name=kind]:checked");
    const pick = firstPick();
    if (!kind || kind.value !== "viewer" || !pick || accountForm.querySelector("input[name=member_ids]:checked")) return;
    ev.preventDefault();
    ev.stopImmediatePropagation();
    pick.setCustomValidity(accountForm.dataset.needPeople);
    pick.reportValidity();
  });
}

// Chọn "người mới" thì hiện ô nhập thông tin người mới
document.addEventListener("change", (ev) => {
  if (ev.target.matches("select[data-new-toggle]")) {
    const box = document.getElementById(ev.target.dataset.newToggle);
    if (box) box.hidden = ev.target.value !== "__new__";
  }
  // Bỏ chọn một thuốc → làm mờ dòng đó
  if (ev.target.matches(".med-row input[type=checkbox]")) {
    ev.target.closest(".med-row").classList.toggle("off", !ev.target.checked);
  }
});

// Trang Nhập hồ sơ: chọn file FHIR (.json/.xml) thì không cần chọn người hay AI (người bệnh nằm trong file)
document.addEventListener("change", (ev) => {
  if (!ev.target.matches("#import-form input[type=file]")) return;
  const form = ev.target.form;
  const names = [...ev.target.files].map((f) => f.name.toLowerCase());
  const fhir = names.length > 0 && names.every((n) => n.endsWith(".json") || n.endsWith(".xml"));
  form.querySelectorAll("[data-for=paper]").forEach((box) => { box.hidden = fhir; });
  const sel = form.querySelector("#member");
  if (sel) sel.required = !fhir;
});

// Nút gửi: chống bấm hai lần khi AI đang đọc phiếu
document.addEventListener("submit", (ev) => {
  // Mật khẩu đang hiện → che lại trước khi gửi, để trình quản lý mật khẩu nhận ra ô mật khẩu mà đề nghị lưu
  ev.target.querySelectorAll(".pw-eye[aria-pressed=true]").forEach((eye) => revealPassword(eye, false));
  const btn = ev.submitter;
  if (btn && btn.dataset.busy) {
    setTimeout(() => { btn.disabled = true; btn.textContent = btn.dataset.busy; }, 0);
  }
});

// Biểu đồ rộng hơn màn hình (điện thoại): cuộn sẵn tới mép phải — nơi có dữ liệu mới nhất
const toEnd = () => document.querySelectorAll(".scroll-end").forEach((el) => { el.scrollLeft = el.scrollWidth; });
toEnd();
window.addEventListener("load", toEnd);
window.addEventListener("resize", toEnd);   // xoay ngang/dọc điện thoại: giữ mép phải (dữ liệu mới nhất)

// ------------------------------------------------------------------ tooltip + đường dóng cho biểu đồ
// Phần tử có data-v (giá trị, đậm) / data-l (nhãn) / data-rows (JSON [{name,value,slot}]) / data-cx (toạ độ đường dóng).
// Nhãn là dữ liệu hồ sơ → chỉ gán bằng textContent.
const tip = document.getElementById("tip");

function place(ev, el) {
  let x, y;
  if (ev && typeof ev.clientX === "number" && ev.type && ev.type.startsWith("pointer")) { x = ev.clientX; y = ev.clientY; }
  else { const r = el.getBoundingClientRect(); x = r.left + r.width / 2; y = r.top; }
  const w = tip.offsetWidth, h = tip.offsetHeight;
  let left = x + 14, top = y - h - 12;
  if (left + w > window.innerWidth - 8) left = x - w - 14;
  if (top < 8) top = y + 18;
  tip.style.left = Math.max(8, left) + "px";
  tip.style.top = Math.max(8, top) + "px";
}

function crosshair(el, on) {
  const svg = el.ownerSVGElement || el.closest("svg");
  const xh = svg && svg.querySelector(".xhair");
  if (!xh) return;
  if (on && el.dataset.cx) { xh.setAttribute("x1", el.dataset.cx); xh.setAttribute("x2", el.dataset.cx); }
  xh.classList.toggle("on", !!on && !!el.dataset.cx);
}

function showTip(el, ev) {
  if (!tip) return;
  tip.replaceChildren();
  const v = document.createElement("span");
  v.className = "v";
  v.textContent = el.dataset.v || "";
  tip.append(v);
  if (el.dataset.l) {
    const l = document.createElement("span");
    l.className = "l";
    l.textContent = el.dataset.l;
    tip.append(l);
  }
  if (el.dataset.rows) {
    let rows = [];
    try { rows = JSON.parse(el.dataset.rows); } catch (e) { rows = []; }
    for (const r of rows) {
      const row = document.createElement("span");
      row.className = "row";
      const key = document.createElement("span");
      key.className = "key bg-" + String(r.slot || "other").replace(/[^a-z0-9]/g, "");
      const name = document.createElement("span");
      name.textContent = r.name;
      const val = document.createElement("b");
      val.textContent = r.value;
      row.append(key, name, val);
      tip.append(row);
    }
  }
  tip.hidden = false;
  place(ev, el);
  crosshair(el, true);
}

function hideTip(el) {
  if (tip) tip.hidden = true;
  if (el) crosshair(el, false);
}

document.addEventListener("pointerover", (ev) => { const el = ev.target.closest("[data-v]"); if (el) showTip(el, ev); });
document.addEventListener("pointermove", (ev) => {
  const el = ev.target.closest("[data-v]");
  if (el && tip && !tip.hidden) place(ev, el);
});
document.addEventListener("pointerout", (ev) => {
  const el = ev.target.closest("[data-v]");
  if (el && !(ev.relatedTarget && el.contains(ev.relatedTarget))) hideTip(el);
});
// Nút ⓘ giải thích chỉ số: trên điện thoại không có "rê chuột" (tooltip vừa hiện đã tắt khi nhấc tay) → chạm thì
// ghim tooltip lại, chạm chỗ khác thì tắt.
let pinned = null;
document.addEventListener("click", (ev) => {
  const el = ev.target.closest(".about-i");
  if (el) { ev.preventDefault(); showTip(el, ev); pinned = el; return; }
  if (pinned) { hideTip(pinned); pinned = null; }
});
document.addEventListener("focusin", (ev) => { const el = ev.target.closest("[data-v]"); if (el) showTip(el, ev); });
document.addEventListener("focusout", (ev) => { const el = ev.target.closest("[data-v]"); if (el) hideTip(el); });
window.addEventListener("scroll", () => { if (tip && !tip.hidden) tip.hidden = true; }, { passive: true });

// ------------------------------------------------------------------ bảng điều khiển: kéo-thả sắp xếp ô
const dash = document.querySelector(".dash.edit");
if (dash) {
  let dragged = null;
  const saveOrder = () => {
    const fd = new FormData();
    fd.append("action", "reorder");
    fd.append("order", [...dash.querySelectorAll(":scope > .w")].map((w) => w.dataset.wid).join(","));
    fetch("/bang-dieu-khien", { method: "POST", body: fd, credentials: "same-origin",
                                headers: { "X-Requested-With": "fetch" } })
      .then((r) => { if (r.redirected || r.status !== 204) location.reload(); })
      .catch(() => location.reload());
  };
  // Chỉ kéo được khi nắm tay cầm — để chọn chữ / bấm ô chọn bên trong ô vẫn bình thường
  dash.addEventListener("pointerdown", (ev) => {
    const grip = ev.target.closest(".grip");
    if (grip) grip.closest(".w").setAttribute("draggable", "true");
  });
  dash.addEventListener("dragstart", (ev) => {
    const w = ev.target.closest(".w");
    if (!w || w.getAttribute("draggable") !== "true") return;
    dragged = w;
    w.classList.add("dragging");
    ev.dataTransfer.effectAllowed = "move";
    ev.dataTransfer.setData("text/plain", w.dataset.wid);
  });
  dash.addEventListener("dragover", (ev) => {
    if (!dragged) return;
    ev.preventDefault();
    const over = ev.target.closest(".w");
    if (!over || over === dragged || over.parentElement !== dash) return;
    const items = [...dash.querySelectorAll(":scope > .w")];
    if (items.indexOf(dragged) < items.indexOf(over)) over.after(dragged); else over.before(dragged);
  });
  dash.addEventListener("drop", (ev) => { if (dragged) ev.preventDefault(); });
  dash.addEventListener("dragend", () => {
    if (!dragged) return;
    dragged.classList.remove("dragging");
    dragged.removeAttribute("draggable");
    dragged = null;
    saveOrder();
  });
  document.addEventListener("pointerup", () => {
    dash.querySelectorAll(".w[draggable]").forEach((w) => { if (w !== dragged) w.removeAttribute("draggable"); });
  });
}

// ------------------------------------------------------------------ uống thuốc: đánh dấu không tải lại trang
function paintDoseCount(el, done, all) {
  el.querySelectorAll("[data-dose-taken]").forEach((n) => { n.textContent = done; });
  el.querySelectorAll(".meter").forEach((m) => {
    const pct = all ? Math.round((done / all) * 100) : 0;
    m.querySelector("span").style.width = pct + "%";
    m.classList.toggle("done", all > 0 && done === all);
    m.setAttribute("aria-valuenow", String(pct));
  });
}

function refreshDoseCounters(box) {
  if (!box) return;
  const all = box.querySelectorAll(".dose").length;
  const done = box.querySelectorAll(".dose.taken").length;
  paintDoseCount(box, done, all);
  // ô số liệu "Uống thuốc hôm nay" trên Tổng quan đếm đúng các liều này → cập nhật cùng lúc, không cần tải lại trang
  document.querySelectorAll("[data-doses-mirror]").forEach((el) => paintDoseCount(el, done, all));
}

document.addEventListener("submit", (ev) => {
  const form = ev.target.closest("form[data-dose]");
  if (!form) return;
  ev.preventDefault();
  if (form.dataset.inflight === "1") return;
  form.dataset.inflight = "1";
  const fd = new FormData(form);
  const on = fd.get("on") === "1";
  const row = form.closest(".dose");
  const btn = form.querySelector("button");
  if (btn) btn.disabled = true;
  if (row && !("wasLate" in row.dataset)) row.dataset.wasLate = row.classList.contains("late") ? "1" : "0";
  fetch(form.action, { method: "POST", body: fd, credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
    .then((r) => {
      if (r.redirected || r.status !== 204) { form.submit(); return; }
      row.classList.toggle("taken", on);
      row.classList.toggle("late", !on && row.dataset.wasLate === "1");
      form.querySelector("[name=on]").value = on ? "0" : "1";
      if (btn) {
        btn.setAttribute("aria-pressed", on ? "true" : "false");
        btn.title = on ? "Bỏ đánh dấu" : "Đánh dấu đã uống";
      }
      refreshDoseCounters(form.closest("[data-doses]"));
    })
    .catch(() => form.submit())
    .finally(() => {
      delete form.dataset.inflight;
      if (btn) btn.disabled = false;
    });
});

// Thanh tải trên đỉnh: bấm link / gửi form trong app mà máy chủ chưa trả trang ngay (Tailscale, mạng 4G) → thanh chạy
// cho biết app đang tải, thay vì trang đứng im. Chỉ hiện sau 150 ms (trang về nhanh thì không loé). Trang mới thay trang
// này là thanh tự mất; quay lại bằng nút Back (trang lấy từ bộ nhớ đệm) thì tắt ở pageshow.
const navLoad = (() => {
  const bar = document.createElement("div");
  bar.className = "navload";
  bar.setAttribute("aria-hidden", "true");
  document.body.appendChild(bar);
  let show, giveUp;
  const stop = () => { clearTimeout(show); clearTimeout(giveUp); bar.classList.remove("on"); };
  return {
    stop,
    // link: không biết chắc trang có được thay không (tệp tải về) → tự tắt sau 20 giây; form (AI đọc phiếu) chờ tới cùng
    start(limit) {
      stop();
      show = setTimeout(() => bar.classList.add("on"), 150);
      if (limit) giveUp = setTimeout(stop, limit);
    },
  };
})();
window.addEventListener("pageshow", navLoad.stop);

// Link không thay trang hiện tại: mở tab khác, tải tệp về (lịch .ics, ?tai=1), chỉ nhảy tới mục trong trang
function loadsPage(a) {
  if (a.target && a.target !== "_self") return false;
  if (a.hasAttribute("download")) return false;
  const u = new URL(a.href, location.href);
  if (u.origin !== location.origin) return false;
  if (u.pathname.endsWith(".ics") || u.searchParams.get("tai") === "1") return false;
  return !(u.hash && u.pathname === location.pathname && u.search === location.search);
}

document.addEventListener("click", (ev) => {
  const a = ev.target.closest("a[href]");
  if (!a || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
  // đợi mọi bộ xử lý khác chạy xong: link do JS tự xử lý (Quay lại, xác nhận bị huỷ…) đã gọi preventDefault
  setTimeout(() => { if (!ev.defaultPrevented && loadsPage(a)) navLoad.start(20000); }, 0);
});
document.addEventListener("submit", (ev) => {
  const form = ev.target;
  setTimeout(() => {
    if (!ev.defaultPrevented && !(form.target && form.target !== "_self")) navLoad.start(0);
  }, 0);
});

// App cài lên màn hình chính: service worker (/sw.js) hiện màn hình chờ khi mở app mà máy chủ chưa trả trang ngay, và
// trang "chưa kết nối" khi không tới được máy chủ; không lưu hồ sơ vào máy. Trình duyệt chỉ cho đăng ký trên HTTPS
// (địa chỉ ….ts.net qua Tailscale).
if ("serviceWorker" in navigator && window.isSecureContext) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

// Mở mục thu gọn (<details>) chứa đích của #neo, vd quay về /thanh-vien/x#bao-hiem sau khi lưu thẻ bảo hiểm.
function openHashTarget() {
  const id = decodeURIComponent(location.hash.slice(1));
  const el = id && document.getElementById(id);
  for (let d = el; d; d = d.parentElement) if (d.tagName === "DETAILS") d.open = true;
}
document.addEventListener("DOMContentLoaded", openHashTarget);
window.addEventListener("hashchange", openHashTarget);

// Nút "In / lưu PDF" (trang Đi khám): CSP không cho script trong trang nên gắn ở đây.
document.addEventListener("click", (ev) => { if (ev.target.closest("[data-print]")) window.print(); });
