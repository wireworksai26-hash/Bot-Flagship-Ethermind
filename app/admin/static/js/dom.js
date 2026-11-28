// Semua teks dinamis dipasang lewat textContent atau node teks, tidak pernah sebagai markup.
export function h(tag, props, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else if (v !== false && v != null) el.setAttribute(k, v);
  }
  for (const c of children.flat(Infinity)) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ICONS = {
  grid: [["rect", { x: 3, y: 3, width: 7, height: 7, rx: 1.5 }], ["rect", { x: 14, y: 3, width: 7, height: 7, rx: 1.5 }], ["rect", { x: 14, y: 14, width: 7, height: 7, rx: 1.5 }], ["rect", { x: 3, y: 14, width: 7, height: 7, rx: 1.5 }]],
  receipt: [["path", { d: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" }], ["polyline", { points: "14 2 14 8 20 8" }], ["path", { d: "M16 13H8M16 17H8" }]],
  users: [["path", { d: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" }], ["circle", { cx: 9, cy: 7, r: 4 }], ["path", { d: "M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75" }]],
  briefcase: [["rect", { x: 2, y: 7, width: 20, height: 14, rx: 2 }], ["path", { d: "M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2" }]],
  chat: [["path", { d: "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" }]],
  box: [["path", { d: "M21 8 12 3 3 8v8l9 5 9-5z" }], ["path", { d: "m3 8 9 5 9-5M12 13v8" }]],
  clock: [["circle", { cx: 12, cy: 12, r: 9 }], ["path", { d: "M12 7v5l3 2" }]],
  search: [["circle", { cx: 11, cy: 11, r: 8 }], ["path", { d: "m21 21-4.3-4.3" }]],
  bell: [["path", { d: "M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" }], ["path", { d: "M10.3 21a1.94 1.94 0 0 0 3.4 0" }]],
  sun: [["circle", { cx: 12, cy: 12, r: 4 }], ["path", { d: "M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" }]],
  moon: [["path", { d: "M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" }]],
  plus: [["path", { d: "M12 5v14M5 12h14" }]],
  x: [["path", { d: "M18 6 6 18M6 6l12 12" }]],
  refresh: [["path", { d: "M21 12a9 9 0 1 1-3-6.7L21 8" }], ["path", { d: "M21 3v5h-5" }]],
  alert: [["path", { d: "M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" }], ["path", { d: "M12 9v4M12 17h.01" }]],
  check: [["path", { d: "M20 6 9 17l-5-5" }]],
  send: [["path", { d: "m22 2-7 20-4-9-9-4z" }], ["path", { d: "M22 2 11 13" }]],
  truck: [["path", { d: "M1 3h15v13H1zM16 8h4l3 3v5h-7z" }], ["circle", { cx: 5.5, cy: 18.5, r: 2.5 }], ["circle", { cx: 18.5, cy: 18.5, r: 2.5 }]],
  book: [["path", { d: "M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z" }], ["path", { d: "M4 19.5V22h16v-5" }]],
};

export function icon(name) {
  const svg = document.createElementNS(SVG_NS, "svg");
  const attrs = { viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", "stroke-width": 1.9, "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true" };
  for (const [k, v] of Object.entries(attrs)) svg.setAttribute(k, v);
  for (const [tag, a] of ICONS[name] || []) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(a)) node.setAttribute(k, v);
    svg.append(node);
  }
  return svg;
}

export function svgEl(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  for (const c of children) if (c) el.append(c);
  return el;
}

export const idr = (n) => "Rp" + Number(n || 0).toLocaleString("id-ID");
export const money = (n, cur) => (cur === "XTR" ? `${Number(n || 0).toLocaleString("id-ID")} Stars` : idr(n));
export const compactIdr = (n) => {
  const v = Number(n || 0);
  if (v >= 1e9) return `Rp ${(v / 1e9).toLocaleString("id-ID", { maximumFractionDigits: 1 })} M`;
  if (v >= 1e6) return `Rp ${(v / 1e6).toLocaleString("id-ID", { maximumFractionDigits: 1 })} jt`;
  if (v >= 1e3) return `Rp ${(v / 1e3).toLocaleString("id-ID", { maximumFractionDigits: 0 })} rb`;
  return `Rp ${v}`;
};

export function fmtDateTime(iso) {
  if (!iso) return "-";
  return new Date(iso).toLocaleString("id-ID", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function relTime(iso) {
  if (!iso) return "-";
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 45) return "baru saja";
  if (s < 3600) return `${Math.round(s / 60)} mnt lalu`;
  if (s < 86400) return `${Math.round(s / 3600)} jam lalu`;
  if (s < 86400 * 7) return `${Math.round(s / 86400)} hari lalu`;
  return fmtDateTime(iso);
}

export const ORDER_STATUS = {
  pending: ["Menunggu bayar", "warn"], paid: ["Dibayar", "info"], fulfilled: ["Selesai", "ok"], expired: ["Kedaluwarsa", ""],
  cancelled: ["Dibatalkan", ""], needs_review: ["Perlu tinjauan", "bad"], refunded: ["Refund", ""],
};
export const SERVICE_STATUS = {
  new: ["Baru", "warn"], quoted: ["Dikutip", "info"], accepted: ["Diterima", "info"], in_progress: ["Dikerjakan", "info"], done: ["Selesai", "ok"], cancelled: ["Dibatalkan", ""],
};
export const SERVICE_TRANSITIONS = {
  new: ["quoted", "accepted", "cancelled"], quoted: ["accepted", "cancelled"], accepted: ["in_progress", "cancelled"], in_progress: ["done", "cancelled"], done: [], cancelled: [],
};
export const DELIVERY_STATUS = {
  pending: ["Menunggu", "warn"], sending: ["Mengirim", "info"], sent: ["Terkirim", "ok"], failed: ["Gagal", "bad"], blocked: ["Bot diblokir pembeli", "bad"],
};
export const PAYMENT_STATUS = {
  confirmed: ["Terkonfirmasi", "ok"], mismatch: ["Jumlah tidak cocok", "bad"], duplicate_charge: ["Pembayaran ganda", "bad"],
  late: ["Terlambat", "warn"], orphan: ["Tanpa pesanan", "bad"], refunded: ["Dikembalikan", ""],
};
export const KIND_LABEL = { key: "Kunci lisensi", link: "Tautan", file: "File", manual: "Manual" };

export function badge(map, key) {
  const [label, tone] = map[key] || [key, ""];
  return h("span", { class: `badge ${tone}`.trim(), text: label });
}

export function debounce(fn, ms = 300) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

export const buyerName = (b) => (b ? (b.name || (b.username ? `@${b.username}` : `ID ${b.tg_id}`)) : "-");
