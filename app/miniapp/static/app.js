"use strict";

(() => {
  const tg = window.Telegram && window.Telegram.WebApp;
  const API = "/api/v1/miniapp";
  const state = {
    tab: "catalog", me: null, products: [], cart: new Map(), currency: "IDR", query: "", group: "all",
    order: null, poll: null, tick: null,
  };

  const $ = (id) => document.getElementById(id);
  const view = $("view");
  const sheet = $("sheet");
  const sheetBody = $("sheet-body");

  // ---- DOM builder: teks dan atribut hanya lewat API DOM, tidak pernah sebagai markup ----
  function h(tag, props, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (v === true) el.setAttribute(k, "");
      else if (v !== false && v != null) el.setAttribute(k, v);
    }
    for (const c of children.flat()) if (c != null) el.append(c.nodeType ? c : document.createTextNode(String(c)));
    return el;
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const ICONS = {
    search: [["circle", { cx: 11, cy: 11, r: 8 }], ["path", { d: "m21 21-4.3-4.3" }]],
    bag: [["path", { d: "M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z" }], ["path", { d: "M3 6h18" }], ["path", { d: "M16 10a4 4 0 0 1-8 0" }]],
    receipt: [["path", { d: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" }], ["polyline", { points: "14 2 14 8 20 8" }]],
    star: [["path", { d: "M12 2l2.9 6.3 6.9.7-5.2 4.6 1.5 6.8L12 17l-6.1 3.4 1.5-6.8L2.2 9l6.9-.7z" }]],
    briefcase: [["rect", { x: 2, y: 7, width: 20, height: 14, rx: 2 }], ["path", { d: "M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2" }]],
    moon: [["path", { d: "M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" }]],
    user: [["path", { d: "M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" }], ["circle", { cx: 12, cy: 7, r: 4 }]],
    chat: [["path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" }]],
    sun: [["circle", { cx: 12, cy: 12, r: 4 }], ["path", { d: "M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" }]],
  };

  function icon(name) {
    const svg = document.createElementNS(SVG_NS, "svg");
    for (const [k, v] of Object.entries({ viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" })) svg.setAttribute(k, v);
    for (const [tag, attrs] of ICONS[name]) {
      const node = document.createElementNS(SVG_NS, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      svg.append(node);
    }
    return svg;
  }

  const idr = (n) => "Rp" + Number(n).toLocaleString("id-ID");
  const money = (n, cur) => (cur === "XTR" ? `${Number(n).toLocaleString("id-ID")} Stars` : idr(n));
  const STATUS = {
    pending: ["Menunggu pembayaran", "warn"], paid: ["Dibayar", "ok"], fulfilled: ["Selesai", "ok"], expired: ["Kedaluwarsa", ""],
    cancelled: ["Dibatalkan", ""], needs_review: ["Ditinjau admin", "warn"], refunded: ["Dikembalikan", ""],
  };
  const badge = (status) => {
    const [label, tone] = STATUS[status] || [status, ""];
    return h("span", { class: `badge ${tone}`.trim(), text: label });
  };

  // Pembeli sudah menekan "Saya sudah bayar": tampilkan "menunggu verifikasi admin" sampai statusnya berubah.
  const claimed = {
    has: (id) => store.get(`claimed:${id}`) === "1",
    mark: (id) => store.set(`claimed:${id}`, "1"),
  };
  const waitingVerify = (o) => o.status === "pending" && (o.claimed === true || claimed.has(o.id));
  const orderBadge = (o) => (waitingVerify(o) ? h("span", { class: "badge warn", text: "Menunggu verifikasi admin" }) : badge(o.status));

  // ---- Tema: ikut Telegram, bisa diganti, tersimpan bila penyimpanan lokal tersedia ----
  const store = {
    get: (k) => { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (_) { /* WebView tanpa penyimpanan */ } },
  };

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    const btn = $("theme-toggle");
    btn.replaceChildren(icon(theme === "dark" ? "sun" : "moon"));
    btn.setAttribute("aria-label", theme === "dark" ? "Pakai tema terang" : "Pakai tema gelap");
  }

  function initTheme() {
    const saved = store.get("theme");
    const system = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    applyTheme(saved || (tg && tg.colorScheme) || system);
    if (tg && tg.onEvent) tg.onEvent("themeChanged", () => { if (!store.get("theme")) applyTheme(tg.colorScheme || system); });
    $("theme-toggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      store.set("theme", next);
      applyTheme(next);
    });
  }

  // ---- Toast ----
  let toastTimer = null;
  function toast(message, type = "info") {
    const el = $("toast");
    el.textContent = message;
    el.dataset.type = type;
    el.setAttribute("role", type === "error" ? "alert" : "status");
    el.hidden = false;
    requestAnimationFrame(() => { el.dataset.show = "true"; });
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      el.dataset.show = "false";
      setTimeout(() => { el.hidden = true; }, 300);
    }, type === "error" ? 5000 : 3000);
  }

  // ---- API ----
  async function api(path, options = {}) {
    const init = tg && tg.initData ? tg.initData : "";
    const res = await fetch(API + path, {
      ...options,
      headers: { Authorization: "tma " + init, ...(options.body ? { "Content-Type": "application/json" } : {}), ...(options.headers || {}) },
    });
    if (options.raw) {
      if (!res.ok) throw new Error("Gagal memuat");
      return res;
    }
    let body = null;
    try { body = await res.json(); } catch (_) { /* respons non-JSON */ }
    if (!res.ok) throw new Error(body && body.error ? body.error.message : "Terjadi kesalahan. Coba lagi.");
    return body.data;
  }

  async function guarded(fn) {
    try {
      return await fn();
    } catch (e) {
      toast(e.message || "Terjadi kesalahan.", "error");
      return null;
    }
  }

  function updateCartBadge() {
    const n = [...state.cart.values()].reduce((a, b) => a + b.qty, 0);
    const el = $("cart-count");
    el.textContent = String(n);
    el.hidden = n === 0;
  }

  const empty = (iconName, title, hint) =>
    h("div", { class: "card empty" }, icon(iconName), h("h2", { text: title }), hint ? h("p", { class: "muted", text: hint }) : null);

  const skeletons = () => [h("div", { class: "skeleton" }), h("div", { class: "skeleton" })];

  // ---- Katalog ----
  const cap = (p) => (p.stock == null ? p.max_per_order : Math.max(0, Math.min(p.max_per_order, p.stock)));

  function productCard(p) {
    const max = cap(p);
    const inCart = state.cart.get(p.sku);
    let qty = inCart ? inCart.qty : 1;
    const out = h("output", { "aria-live": "polite", text: String(qty) });
    const minus = h("button", { type: "button", "aria-label": `Kurangi ${p.name}`, onclick: () => set(qty - 1) }, "−");
    const plus = h("button", { type: "button", "aria-label": `Tambah ${p.name}`, onclick: () => set(qty + 1) }, "+");
    const set = (n) => {
      qty = Math.max(1, Math.min(max, n));
      out.textContent = String(qty);
      minus.disabled = qty <= 1;
      plus.disabled = qty >= max;
    };
    set(qty);
    const prices = [p.price_idr ? idr(p.price_idr) : null, p.price_stars ? `${p.price_stars} Stars` : null].filter(Boolean);

    let meter = null;
    if (p.stock != null) {
      const low = p.stock <= 3;
      const fill = h("i");
      fill.style.setProperty("--w", `${Math.min(100, Math.round((Math.min(p.stock, 20) / 20) * 100))}%`);
      meter = h("div", { class: "meter-wrap" },
        h("div", { class: `meter${low ? " low" : ""}`, role: "img", "aria-label": `Stok tersisa ${p.stock}` }, fill),
        h("div", { class: "meter-label" }, h("span", { text: max ? `Stok tersisa ${p.stock}` : "Stok habis" }), h("span", { text: `Maks ${p.max_per_order} per pesanan` })));
    }

    return h("article", { class: "card product" },
      p.cover_url ? h("img", { class: "cover", src: p.cover_url, alt: "", width: 480, height: 270, loading: "lazy", decoding: "async" }) : null,
      h("div", { class: "product-head" },
        p.cover_url ? null : h("div", { class: "avatar", "data-kind": p.kind, "aria-hidden": "true", text: p.name.trim().charAt(0).toUpperCase() || "?" }),
        h("div", {}, h("h2", { text: p.name }), p.description ? h("p", { class: "muted", text: p.description }) : null)),
      h("div", { class: "price tnum" }, prices[0] || "-", prices[1] ? h("small", { text: ` atau ${prices[1]}` }) : null),
      meter,
      h("div", { class: "row" },
        h("div", { class: "stepper" }, minus, out, plus),
        h("button", {
          type: "button", class: "btn", disabled: !max,
          onclick: () => { state.cart.set(p.sku, { product: p, qty }); updateCartBadge(); toast(`${p.name} x${qty} masuk keranjang`); },
        }, inCart ? "Perbarui" : "Tambah")));
  }

  function renderCatalog() {
    const list = h("div", { class: "stack" });
    const draw = () => {
      const q = state.query.trim().toLowerCase();
      const inGroup = (p) => state.group === "all" || (state.group === "service" ? p.kind === "manual" : p.kind !== "manual");
      const shown = state.products.filter((p) => inGroup(p) && (!q || p.name.toLowerCase().includes(q) || (p.description || "").toLowerCase().includes(q)));
      if (!state.products.length) return list.replaceChildren(empty("bag", "Belum ada produk", "Produk akan muncul di sini setelah admin menambahkannya."));
      if (!shown.length) return list.replaceChildren(empty("search", "Tidak ditemukan", `Tidak ada produk untuk "${state.query}".`));
      list.replaceChildren(...shown.map(productCard));
    };
    const input = h("input", {
      type: "search", placeholder: "Cari produk", "aria-label": "Cari produk", value: state.query, autocomplete: "off",
      oninput: (e) => { state.query = e.target.value; draw(); },
    });
    const hasDigital = state.products.some((p) => p.kind !== "manual");
    const hasService = state.products.some((p) => p.kind === "manual");
    const chips = hasDigital && hasService
      ? h("div", { class: "chips", role: "group", "aria-label": "Kelompok produk" },
        ...[["all", "Semua"], ["digital", "Produk digital"], ["service", "Jasa dan paket"]].map(([id, label]) =>
          h("button", { type: "button", "aria-pressed": String(state.group === id), onclick: (e) => {
            state.group = id;
            chips.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", "false"));
            e.currentTarget.setAttribute("aria-pressed", "true");
            draw();
          } }, label)))
      : null;
    draw();
    view.replaceChildren(...[h("div", { class: "search" }, icon("search"), input), chips, list].filter(Boolean));
  }

  // ---- Keranjang ----
  function cartTotal(currency) {
    let total = 0;
    for (const { product, qty } of state.cart.values()) {
      const unit = currency === "XTR" ? product.price_stars : product.price_idr;
      if (unit == null) return null;
      total += unit * qty;
    }
    return total;
  }

  function renderCart() {
    if (!state.cart.size) return view.replaceChildren(empty("bag", "Keranjang masih kosong", "Tambahkan produk dari katalog."));
    const currencies = (state.me && state.me.currencies) || ["IDR"];
    if (!currencies.includes(state.currency)) state.currency = currencies[0];
    const total = cartTotal(state.currency);

    const rows = [...state.cart.values()].map(({ product, qty }) =>
      h("div", { class: "row" },
        h("div", {}, h("h3", { text: product.name }), h("p", { class: "muted tnum", text: `${qty} x ${money(state.currency === "XTR" ? product.price_stars : product.price_idr, state.currency)}` })),
        h("button", { type: "button", class: "btn soft", "aria-label": `Hapus ${product.name}`, onclick: () => { state.cart.delete(product.sku); updateCartBadge(); renderCart(); } }, "Hapus")));

    const method = h("div", { class: "segment", role: "group", "aria-label": "Metode pembayaran" },
      ...currencies.map((c) => h("button", { type: "button", "aria-pressed": String(c === state.currency), onclick: () => { state.currency = c; renderCart(); } }, c === "XTR" ? "Telegram Stars" : "QRIS")));

    const pay = h("button", {
      type: "button", class: "btn block", disabled: total == null,
      onclick: (e) => { e.currentTarget.disabled = true; guarded(checkoutNow).finally(() => { e.currentTarget.disabled = false; }); },
    }, total == null ? "Metode ini tidak tersedia untuk semua item" : `Bayar ${money(total, state.currency)}`);

    view.replaceChildren(h("section", { class: "card" }, h("h2", { text: "Ringkasan" }), h("div", { class: "stack" }, ...rows), h("hr", { class: "divider" }), method,
      h("div", { class: "row" }, h("span", { class: "muted", text: "Total" }), h("span", { class: "total tnum", text: total == null ? "-" : money(total, state.currency) })), pay));
  }

  async function checkoutNow() {
    const items = [...state.cart.values()].map(({ product, qty }) => ({ sku: product.sku, qty }));
    const order = await api("/orders", { method: "POST", body: JSON.stringify({ items, currency: state.currency }) });
    state.cart.clear();
    updateCartBadge();
    renderCart();
    openPayment(order);
  }

  // ---- Sheet pembayaran ----
  const remaining = (order) => Math.max(0, Math.floor((new Date(order.expires_at).getTime() - Date.now()) / 1000));
  const mmss = (s) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;

  function stopTimers() {
    if (state.poll) clearInterval(state.poll);
    if (state.tick) clearInterval(state.tick);
    state.poll = state.tick = null;
  }

  async function openPayment(order) {
    state.order = order;
    stopTimers();
    paintSheet();
    if (!sheet.open) sheet.showModal();
    if (order.status !== "pending") return;
    if (order.currency === "IDR" && order.payment && order.payment.has_qr) {
      const res = await guarded(() => api(`/orders/${order.id}/qr.png`, { raw: true }));
      if (res && state.order && state.order.id === order.id) {
        const img = sheetBody.querySelector("[data-qr]");
        if (img) img.src = URL.createObjectURL(await res.blob());
      }
    }
    state.tick = setInterval(tickCountdown, 1000);
    let tries = 0;
    state.poll = setInterval(async () => {
      tries += 1;
      if (tries > 120 || !sheet.open) return stopTimers();
      try {
        const fresh = await api(`/orders/${order.id}`);
        if (fresh.status !== "pending") {
          state.order = { ...state.order, ...fresh };
          stopTimers();
          paintSheet();
          toast(`Pesanan ${order.id}: ${(STATUS[fresh.status] || [fresh.status])[0]}`);
        }
      } catch (_) { /* coba lagi pada siklus berikutnya */ }
    }, 3000);
  }

  function tickCountdown() {
    const el = sheetBody.querySelector("[data-countdown]");
    if (!el || !state.order) return;
    const s = remaining(state.order);
    el.textContent = s > 0 ? mmss(s) : "Kedaluwarsa";
    if (s === 0) stopTimers();
  }

  function paintSheet() {
    const o = state.order;
    if (!o) return;
    const pending = o.status === "pending";
    const done = o.status === "paid" || o.status === "fulfilled";
    const waiting = waitingVerify(o);
    const status = h("div", { class: "status-line" }, pending ? h("span", { class: "pulse", "aria-hidden": "true" }) : null, orderBadge(o));
    const parts = [
      h("div", { class: "grabber", "aria-hidden": "true" }),
      h("div", { class: "row" }, h("h2", { id: "sheet-title", tabindex: "-1", autofocus: true, text: "Pembayaran" }), status),
      h("p", { class: "muted" }, h("span", { class: "code", text: `Pesanan ${o.id}` }), pending ? " · selesaikan sebelum waktu habis" : ""),
      h("div", { class: "inset" },
        h("div", { class: "row" }, h("span", { class: "muted", text: "Total" }), h("span", { class: "total tnum", text: money(o.total, o.currency) })),
        pending ? h("div", { class: "row" }, h("span", { class: "muted", text: "Sisa waktu" }), h("span", { class: "countdown", "data-countdown": true, text: mmss(remaining(o)) })) : null),
    ];
    if (waiting) {
      parts.push(h("div", { class: "notice", role: "status" },
        h("strong", { text: "Pembayaran Anda sedang diverifikasi admin" }),
        h("p", { class: "muted", text: "Admin sudah diberi tahu dan akan mengecek pembayaran masuk. Produk dikirim ke chat bot begitu terkonfirmasi. Jendela ini otomatis diperbarui; Anda boleh menutupnya." })));
    }
    if (!waiting && pending && o.currency === "IDR" && o.payment && o.payment.has_qr) {
      parts.push(h("img", { class: "qr", "data-qr": true, alt: "Kode QRIS untuk membayar pesanan ini", width: 260, height: 260 }));
    }
    if (o.payment && o.payment.instructions && pending) parts.push(h("p", { class: "muted", text: o.payment.instructions }));
    if (done) parts.push(h("p", { text: "Pembayaran diterima. Produk dikirim ke chat bot Telegram Anda." }));
    if (o.status === "needs_review") parts.push(h("p", { text: "Pembayaran sedang ditinjau admin. Anda akan dihubungi lewat bot." }));

    if (pending && o.payment && o.payment.provider === "qris_static") {
      if (waiting) {
        parts.push(h("button", { type: "button", class: "btn block", disabled: true }, "Menunggu verifikasi admin"));
      } else {
        parts.push(h("button", { type: "button", class: "btn block", onclick: (e) => {
          const btn = e.currentTarget;
          btn.disabled = true;
          guarded(async () => {
            await api(`/orders/${o.id}/claim-paid`, { method: "POST" });
            claimed.mark(o.id);
            paintSheet();
            toast("Admin diberi tahu");
          }).then((ok) => { if (ok === null) btn.disabled = false; });
        } }, "Saya sudah bayar"));
      }
    }
    if (pending && o.currency === "XTR") {
      parts.push(h("button", { type: "button", class: "btn block", onclick: () => guarded(() => payStars(o.id)) }, "Bayar dengan Stars"));
    }
    if (pending) {
      parts.push(h("button", { type: "button", class: "btn danger block", onclick: () => guarded(async () => { await api(`/orders/${o.id}/cancel`, { method: "POST" }); toast("Pesanan dibatalkan"); sheet.close(); }) }, "Batalkan pesanan"));
    }
    parts.push(h("button", { type: "button", class: "btn soft block", onclick: () => sheet.close() }, pending ? "Tutup, bayar nanti" : "Selesai"));
    sheetBody.replaceChildren(...parts);
  }

  async function payStars(orderId) {
    const data = await api(`/orders/${orderId}/invoice-link`, { method: "POST" });
    if (!tg || !tg.openInvoice) throw new Error("Buka mini app ini dari Telegram untuk membayar dengan Stars.");
    tg.openInvoice(data.url, (status) => { if (status === "paid") toast("Pembayaran diterima, produk sedang dikirim"); });
  }

  sheet.addEventListener("close", () => { stopTimers(); state.order = null; if (state.tab === "orders") renderOrders(); });
  sheet.addEventListener("click", (e) => { if (e.target === sheet) sheet.close(); });

  // ---- Pesanan ----
  async function renderOrders() {
    view.replaceChildren(...skeletons());
    const rows = await guarded(() => api("/orders"));
    if (!rows) return view.replaceChildren(empty("receipt", "Gagal memuat pesanan", "Coba buka ulang tab ini."));
    if (!rows.length) return view.replaceChildren(empty("receipt", "Belum ada pesanan", "Pesanan Anda akan tampil di sini."));
    view.replaceChildren(...rows.map((o) =>
      h("article", { class: "card" },
        h("div", { class: "row" }, h("h3", { text: o.id }), orderBadge(o)),
        h("ul", { class: "lines" }, ...o.lines.map((l) => h("li", {}, h("span", { text: `${l.name} x${l.qty}` }), h("span", { class: "tnum", text: money(l.line_total, o.currency) })))),
        h("hr", { class: "divider" }),
        h("div", { class: "row" }, h("span", { class: "muted", text: new Date(o.created_at).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" }) }), h("span", { class: "price tnum", text: money(o.total, o.currency) })),
        o.status === "pending" ? h("button", { type: "button", class: "btn", onclick: () => guarded(async () => openPayment(await api(`/orders/${o.id}`))) }, "Lanjutkan pembayaran") : null)));
  }

  // ---- Profil ----
  const fmtIdr = (n) => idr(n || 0);

  function avatar(user, name) {
    const initial = (name || "?").trim().charAt(0).toUpperCase() || "?";
    const fallback = h("div", { class: "avatar big", "data-kind": "link", "aria-hidden": "true", text: initial });
    if (!user || !user.photo_url) return fallback;
    const img = h("img", { class: "avatar-img", src: user.photo_url, alt: "", width: 72, height: 72, referrerpolicy: "no-referrer" });
    img.addEventListener("error", () => img.replaceWith(fallback));
    return img;
  }

  async function renderProfile() {
    view.replaceChildren(...skeletons());
    const p = await guarded(() => api("/profile"));
    if (!p) return view.replaceChildren(empty("user", "Gagal memuat profil", "Coba buka ulang tab ini."));
    const u = (tg && tg.initDataUnsafe && tg.initDataUnsafe.user) || null;
    const fullName = u ? [u.first_name, u.last_name].filter(Boolean).join(" ") : (p.name || "Pengguna");
    const username = (u && u.username) || p.username;
    const stat = (label, value) => h("div", { class: "stat" }, h("strong", { class: "tnum", text: String(value) }), h("span", { class: "muted", text: label }));
    const kv = (label, value) => h("div", { class: "row" }, h("span", { class: "muted", text: label }), h("span", { class: "tnum", text: String(value) }));
    const since = p.member_since ? new Date(p.member_since).toLocaleDateString("id-ID", { dateStyle: "long" }) : "-";
    const me = state.me || {};

    const header = h("section", { class: "card profile" },
      avatar(u, fullName),
      h("div", { class: "grow" },
        h("h2", { text: fullName || "Pengguna" }),
        username ? h("p", { class: "muted", text: `@${username}` }) : null,
        h("div", { class: "badges" },
          u && u.is_premium ? h("span", { class: "badge ok", text: "Telegram Premium" }) : null,
          p.orders_open ? h("span", { class: "badge warn", text: `${p.orders_open} menunggu bayar` }) : null)));

    const stats = h("section", { class: "card" },
      h("div", { class: "stats" },
        stat("Pesanan", p.orders_total),
        stat("Selesai dibayar", p.orders_paid),
        p.points != null ? stat("Poin", p.points) : stat("Belanja", fmtIdr(p.spent_idr))),
      p.points != null ? h("div", { class: "row" }, h("span", { class: "muted", text: "Total belanja" }), h("span", { class: "tnum", text: fmtIdr(p.spent_idr) })) : null,
      p.spent_stars ? h("div", { class: "row" }, h("span", { class: "muted", text: "Belanja dengan Stars" }), h("span", { class: "tnum", text: `${p.spent_stars} Stars` })) : null);

    const details = h("section", { class: "card" },
      h("h2", { text: "Akun Telegram" }),
      kv("ID Telegram", p.tg_id),
      kv("Bahasa", (u && u.language_code) || "-"),
      kv("Bergabung", since));

    const actions = h("section", { class: "card" },
      h("h2", { text: "Pengaturan" }),
      h("button", { type: "button", class: "btn soft block", onclick: () => setTab("orders") }, [icon("receipt"), "Pesanan saya"]),
      me.support_username ? h("button", { type: "button", class: "btn soft block", onclick: () => {
        const url = `https://t.me/${me.support_username}`;
        if (tg && tg.openTelegramLink) tg.openTelegramLink(url); else window.open(url, "_blank", "noopener");
      } }, [icon("chat"), "Hubungi admin"]) : null,
      h("button", { type: "button", class: "btn soft block", onclick: () => $("theme-toggle").click() }, [icon("moon"), "Ganti tema terang atau gelap"]),
      tg && tg.close ? h("button", { type: "button", class: "btn soft block", onclick: () => tg.close() }, "Tutup mini app") : null,
      h("p", { class: "muted", text: "Data Anda hanya dipakai untuk memproses pesanan. Untuk menghapus data, kirim /hapusdata di chat bot." }));

    view.replaceChildren(header, stats, details, actions);
  }

  // ---- Poin ----
  async function renderPoints() {
    view.replaceChildren(...skeletons());
    const board = await guarded(() => api("/leaderboard"));
    if (!board) return view.replaceChildren(empty("star", "Gagal memuat poin"));
    const points = state.me && state.me.points != null ? state.me.points : 0;
    const checkin = h("button", {
      type: "button", class: "btn",
      onclick: () => guarded(async () => {
        const r = await api("/checkin", { method: "POST" });
        toast(r.already ? "Anda sudah check-in hari ini" : `Check-in berhasil, +${r.awarded} poin`);
        await loadMe();
        renderPoints();
      }),
    }, "Check-in hari ini");
    const rows = board.length
      ? board.map((r, i) => h("div", { class: "row" }, h("div", { class: "row" }, h("span", { class: `rank${i === 0 ? " first" : ""}`, text: String(i + 1) }), h("span", { text: r.name })), h("strong", { class: "tnum", text: String(r.points) })))
      : [h("p", { class: "muted", text: "Belum ada poin. Jadilah yang pertama check-in." })];
    view.replaceChildren(
      h("section", { class: "hero" }, h("span", { class: "label", text: "Poin Anda" }), h("div", { class: "big tnum", text: String(points) }), checkin),
      h("section", { class: "card" }, h("h2", { text: "Papan poin" }), h("div", { class: "stack" }, ...rows)));
  }

  // ---- Jasa ----
  const SERVICE_STATUS = {
    new: ["Baru", ""], quoted: ["Sudah ditawar", "warn"], accepted: ["Diterima", "ok"], in_progress: ["Dikerjakan", "ok"],
    done: ["Selesai", "ok"], rejected: ["Ditolak", "bad"], cancelled: ["Dibatalkan", ""],
  };

  function field(id, label, control, help) {
    return h("div", { class: "field" }, h("label", { for: id, text: label }), control, help ? h("p", { class: "muted", text: help }) : null);
  }

  async function renderService() {
    view.replaceChildren(...skeletons());
    const cats = (state.me && state.me.service_categories) || {};
    const mine = await guarded(() => api("/service-requests"));
    if (!mine) return view.replaceChildren(empty("briefcase", "Gagal memuat", "Coba buka ulang tab ini."));

    const category = h("select", { id: "sv-category" }, ...Object.entries(cats).map(([v, l]) => h("option", { value: v, text: l })));
    const title = h("input", { id: "sv-title", type: "text", maxlength: 120, autocomplete: "off", placeholder: "Contoh: Bot toko e-book dengan QRIS" });
    const details = h("textarea", { id: "sv-details", rows: 5, maxlength: 2000, placeholder: "Ceritakan kebutuhan, jumlah produk, dan batas waktu yang Anda harapkan." });
    const budget = h("input", { id: "sv-budget", type: "text", inputmode: "numeric", autocomplete: "off", placeholder: "Contoh: 1500000" });
    const contact = h("input", { id: "sv-contact", type: "text", maxlength: 120, autocomplete: "off", placeholder: "@username, email, atau nomor" });
    const error = h("p", { class: "form-error", role: "alert", hidden: true });
    const submit = h("button", { type: "submit", class: "btn block" }, "Kirim permintaan");

    const fail = (msg) => { error.textContent = msg; error.hidden = false; };
    const form = h("form", { class: "card form", novalidate: true,
      onsubmit: async (e) => {
        e.preventDefault();
        error.hidden = true;
        const digits = budget.value.replace(/[.\s]/g, "");
        if (title.value.trim().length < 3) return fail("Judul minimal 3 karakter.");
        if (details.value.trim().length < 10) return fail("Detail minimal 10 karakter.");
        if (digits && !/^\d{1,10}$/.test(digits)) return fail("Anggaran hanya angka, tanpa huruf atau simbol.");
        if (digits && Number(digits) < 1) return fail("Anggaran harus lebih dari nol, atau kosongkan.");
        if (contact.value.trim().length < 3) return fail("Isi kontak yang bisa dihubungi.");
        submit.disabled = true;
        try {
          const r = await api("/service-requests", { method: "POST", body: JSON.stringify({
            category: category.value, title: title.value.trim(), details: details.value.trim(),
            budget_idr: digits ? Number(digits) : null, contact: contact.value.trim(),
          }) });
          toast(`Permintaan ${r.id} terkirim`);
          renderService();
        } catch (ex) {
          fail(ex.message || "Gagal mengirim. Coba lagi.");
          submit.disabled = false;
        }
      } },
      h("h2", { text: "Pesan jasa" }),
      h("p", { class: "muted", text: "Isi kebutuhan Anda. Admin akan memberi penawaran lewat bot ini atau kontak yang Anda tulis." }),
      field("sv-category", "Jenis jasa", category),
      field("sv-title", "Judul", title),
      field("sv-details", "Detail kebutuhan", details),
      field("sv-budget", "Anggaran (Rupiah, opsional)", budget),
      field("sv-contact", "Kontak", contact),
      error, submit);

    const list = mine.length
      ? mine.map((r) => h("article", { class: "card" },
        h("div", { class: "row" }, h("h3", { text: r.title }), h("span", { class: `badge ${(SERVICE_STATUS[r.status] || ["", ""])[1]}`.trim(), text: (SERVICE_STATUS[r.status] || [r.status])[0] })),
        h("p", { class: "muted", text: `${r.id} \u00b7 ${r.category_label}` }),
        h("p", { class: "muted", text: new Date(r.created_at).toLocaleDateString("id-ID", { dateStyle: "medium" }) + (r.budget_idr ? ` \u00b7 anggaran ${idr(r.budget_idr)}` : "") })))
      : [h("p", { class: "muted", text: "Belum ada permintaan." })];
    view.replaceChildren(form, h("h2", { class: "section-title", text: "Permintaan saya" }), ...list);
  }

  // ---- Navigasi ----
  const HEADINGS = {
    catalog: "Katalog produk", cart: "Keranjang", orders: "Pesanan saya", service: "Pesan jasa", points: "Poin komunitas", profile: "Profil saya",
  };

  function setTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".tab").forEach((b) => {
      if (b.dataset.tab === tab) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    $("title").textContent = HEADINGS[tab];
    view.setAttribute("aria-busy", "false");
    if (tab === "catalog") renderCatalog();
    else if (tab === "cart") renderCart();
    else if (tab === "orders") renderOrders();
    else if (tab === "service") renderService();
    else if (tab === "points") renderPoints();
    else if (tab === "profile") renderProfile();
    view.focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
  }

  async function loadMe() {
    const me = await api("/me");
    state.me = me;
    const tagline = me.tagline || "Belanja produk digital, bayar, langsung terkirim.";
    $("subtitle").textContent = me.name ? `Halo, ${me.name}. ${tagline}` : tagline;
    if (me.store_name) { $("brand-name").textContent = me.store_name; document.title = `${me.store_name} Store`; }
    const chip = $("points");
    chip.hidden = me.points == null;
    if (me.points != null) $("points-text").textContent = `${me.points} poin`;
    $("tab-points").hidden = !me.features.includes("loyalty");
    $("tab-service").hidden = !me.features.includes("service_orders");
  }

  async function boot() {
    initTheme();
    if (tg) { tg.ready(); tg.expand(); }
    document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
    if (!tg || !tg.initData) {
      view.setAttribute("aria-busy", "false");
      $("title").textContent = "Buka lewat Telegram";
      view.replaceChildren(empty("bag", "Mini app ini dibuka dari bot", "Buka tombol Mini App di bot Telegram Ethermind untuk berbelanja."));
      return;
    }
    view.replaceChildren(...skeletons());
    const ok = await guarded(async () => { await loadMe(); state.products = await api("/products"); return true; });
    if (ok) setTab("catalog");
    else { view.setAttribute("aria-busy", "false"); view.replaceChildren(empty("bag", "Gagal memuat", "Tutup lalu buka ulang mini app.")); }
  }

  boot();
})();
