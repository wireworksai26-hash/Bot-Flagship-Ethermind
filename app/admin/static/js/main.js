import { auth, checkSession, get, login, logout } from "./api.js";
import { h, icon } from "./dom.js";
import { closeDrawer, empty, errorMessage, initTheme, skeletons, toast } from "./ui.js";

const $ = (id) => document.getElementById(id);
const PAGES = [["overview", "Ringkasan"], ["orders", "Pesanan"], ["users", "Pembeli"], ["services", "Jasa"], ["tickets", "Tiket AI"], ["persona", "Persona AI"], ["products", "Produk"], ["audit", "Audit"]];
const SUPER_PAGES = [["packages", "Paket & File"]];
const pagesFor = () => (auth.role === "super" ? [...PAGES, ...SUPER_PAGES] : PAGES);
const LOADERS = {
  overview: () => import("./pages/overview.js"), orders: () => import("./pages/orders.js"), users: () => import("./pages/users.js"),
  services: () => import("./pages/services.js"), tickets: () => import("./pages/tickets.js"), persona: () => import("./pages/persona.js"), products: () => import("./pages/products.js"), audit: () => import("./pages/audit.js"),
  packages: () => import("./pages/packages.js"),
};

const view = $("view");
let cleanup = null;
let ignoreHash = false;
let renderToken = 0;
let bellTimer = null;
const baseTitle = "Ethermind Admin";

// ---- Lonceng "perlu tindakan" ----
let lastCount = null;
let bellItems = [];
const BELL_KIND = { order_claim: ["alert", "warn"], order_review: ["alert", "bad"], order_refund: ["alert", "warn"], delivery: ["truck", "bad"], ticket: ["chat", "info"], service: ["briefcase", "info"] };

function setBell(count, items) {
  if (Array.isArray(items)) bellItems = items;
  const dot = $("bell-dot");
  dot.hidden = !count;
  dot.textContent = count > 99 ? "99+" : String(count || "");
  $("bell").setAttribute("aria-label", count ? `Perlu tindakan: ${count} item` : "Tidak ada yang perlu ditindak");
  document.title = count ? `(${count}) ${baseTitle}` : baseTitle;
  if (lastCount !== null && count > lastCount) toast(`${count - lastCount} item baru perlu tindakan`);
  lastCount = count;
  if (!$("bell-panel").hidden) drawBellPanel();
}

function drawBellPanel() {
  const panel = $("bell-panel");
  const body = bellItems.length
    ? h("ul", { class: "list" }, ...bellItems.map((it) => {
      const [ic, tone] = BELL_KIND[it.kind] || ["alert", ""];
      return h("li", {},
        h("span", { class: `kind ${tone}` }, icon(ic)),
        h("div", { class: "grow" }, h("strong", { text: it.title }), h("span", { text: it.detail })),
        h("button", { type: "button", class: "btn soft sm", onclick: () => { closeBell(); navigate(it.page, it.page === "tickets" ? "" : it.ref); } }, "Buka"));
    }))
    : h("div", { class: "empty" }, icon("check"), h("h2", { text: "Semua beres" }), h("p", { class: "muted", text: "Tidak ada yang menunggu tindakan." }));
  panel.replaceChildren(h("h2", { text: "Perlu tindakan" }), body);
}

function closeBell() { $("bell-panel").hidden = true; $("bell").setAttribute("aria-expanded", "false"); }

async function refreshBell(count) {
  if (typeof count === "number") return setBell(count);
  try {
    const { data } = await get("/overview", { days: 7 });
    setBell(data.attention_total, data.attention);
  } catch (_) { /* lonceng dilewati bila gagal */ }
}

// ---- Rute ----
function parseHash() {
  const [page, ...params] = window.location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const allowed = pagesFor().some(([id]) => id === page);
  return { page: allowed ? page : "overview", params: params.filter(Boolean) };
}

export function navigate(page, ref = "", silent = false) {
  const hash = `#/${page}${ref ? `/${encodeURIComponent(ref)}` : ""}`;
  if (window.location.hash === hash) return;
  ignoreHash = silent;
  window.location.hash = hash;
}

function drawNav(current) {
  $("nav").replaceChildren(...pagesFor().map(([id, label]) => {
    const b = h("button", { type: "button", onclick: () => navigate(id) }, label);
    if (id === current) b.setAttribute("aria-current", "page");
    return b;
  }));
}

async function route() {
  const { page, params } = parseHash();
  const mine = ++renderToken;
  if (cleanup) { try { cleanup(); } catch (_) { /* abaikan */ } cleanup = null; }
  closeDrawer(true);
  drawNav(page);
  view.setAttribute("aria-busy", "true");
  view.replaceChildren(...skeletons(2));
  try {
    const mod = await LOADERS[page]();
    if (mine !== renderToken) return;
    const result = await mod.render({ view, params, navigate, refreshBell });
    if (mine !== renderToken) { if (typeof result === "function") result(); return; }
    cleanup = typeof result === "function" ? result : null;
  } catch (e) {
    console.error(`Gagal memuat halaman ${page}:`, e && e.stack ? e.stack : e);
    if (mine === renderToken) view.replaceChildren(empty("alert", "Halaman gagal dimuat", errorMessage(e)));
  } finally {
    if (mine === renderToken) view.setAttribute("aria-busy", "false");
  }
}

window.addEventListener("hashchange", () => {
  if (ignoreHash) { ignoreHash = false; return; }
  if (!$("app").hidden) route();
});

// ---- Masuk dan keluar ----
function showLogin(message) {
  clearInterval(bellTimer);
  if (cleanup) { try { cleanup(); } catch (_) { /* abaikan */ } cleanup = null; }
  closeDrawer(true);
  renderToken++;
  $("app").hidden = true;
  $("login").hidden = false;
  const err = $("login-error");
  err.textContent = message || "";
  err.hidden = !message;
  const input = $("login-token");
  input.value = "";
  input.focus();
  lastCount = null;
  setBell(0);
  closeBell();
}

function showApp() {
  $("login").hidden = true;
  $("app").hidden = false;
  route();
  refreshBell();
  clearInterval(bellTimer);
  bellTimer = setInterval(() => { if (!document.hidden) refreshBell(); }, 15000);
}

auth.onExpired = () => { if (!$("app").hidden) showLogin("Sesi berakhir. Masuk kembali."); };

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const token = $("login-token").value.trim();
  const err = $("login-error");
  if (!token) { err.textContent = "Token wajib diisi."; err.hidden = false; return; }
  const btn = $("login-submit");
  btn.disabled = true;
  err.hidden = true;
  try {
    await login(token);
    showApp();
  } catch (ex) {
    err.textContent = ex.status === 401 ? "Token salah. Periksa ADMIN_API_TOKEN di server." : errorMessage(ex);
    err.hidden = false;
    $("login-token").select();
  } finally {
    btn.disabled = false;
  }
});

$("logout").addEventListener("click", async () => {
  try { await logout(); } catch (_) { /* tetap keluar di sisi klien */ }
  showLogin("");
  toast("Anda sudah keluar");
});

$("bell").addEventListener("click", async () => {
  const panel = $("bell-panel");
  if (!panel.hidden) return closeBell();
  await refreshBell();
  drawBellPanel();
  panel.hidden = false;
  $("bell").setAttribute("aria-expanded", "true");
});
document.addEventListener("click", (e) => { if (!$("bell-panel").hidden && !e.target.closest(".top-actions")) closeBell(); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("bell-panel").hidden) { closeBell(); $("bell").focus(); } });
$("bell-icon").replaceChildren(icon("bell"));

(async function boot() {
  initTheme();
  try {
    if (await checkSession()) showApp(); else showLogin("");
  } catch (e) {
    showLogin(errorMessage(e));
  }
})();
