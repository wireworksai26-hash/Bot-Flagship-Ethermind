import { ApiError } from "./api.js";
import { h, icon } from "./dom.js";

const $ = (id) => document.getElementById(id);

// ---- Tema ----
const store = {
  get: (k) => { try { return localStorage.getItem(k); } catch (_) { return null; } },
  set: (k, v) => { try { localStorage.setItem(k, v); } catch (_) { /* penyimpanan tidak tersedia */ } },
};

export function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const btn = $("theme-toggle");
  btn.replaceChildren(icon(theme === "dark" ? "sun" : "moon"));
  btn.setAttribute("aria-label", theme === "dark" ? "Pakai tema terang" : "Pakai tema gelap");
}

export function initTheme() {
  const system = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  applyTheme(store.get("admin-theme") || system);
  $("theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    store.set("admin-theme", next);
    applyTheme(next);
  });
}

// ---- Toast ----
let toastTimer = null;
export function toast(message, type = "info") {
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
  }, type === "error" ? 6000 : 3200);
}

export const errorMessage = (e) => (e instanceof ApiError ? e.message : "Terjadi kesalahan yang tidak terduga.");

/** Jalankan aksi pada tombol: nonaktifkan selama berjalan, tampilkan galat sebagai toast. Mengembalikan hasil atau undefined. */
export async function busy(button, fn) {
  if (button) button.disabled = true;
  try {
    return await fn();
  } catch (e) {
    toast(errorMessage(e), "error");
    return undefined;
  } finally {
    if (button) button.disabled = false;
  }
}

// ---- Keadaan muat dan kosong ----
export const skeletons = (n = 2) => Array.from({ length: n }, () => h("div", { class: "skeleton" }));
export const empty = (iconName, title, hint) =>
  h("div", { class: "card empty" }, icon(iconName), h("h2", { text: title }), hint ? h("p", { class: "muted", text: hint }) : null);

// ---- Drawer ----
const drawer = $("drawer");
const drawerBody = $("drawer-body");
let drawerClosed = null;

const flat = (nodes) => [nodes].flat(Infinity).filter((n) => n != null && n !== false);

export function openDrawer(nodes, { onClose } = {}) {
  drawerBody.replaceChildren(...flat(nodes));
  drawerClosed = onClose || null;
  if (!drawer.open) drawer.showModal();
}
export const setDrawer = (nodes) => drawerBody.replaceChildren(...flat(nodes));
export const closeDrawer = (skipCallback = false) => {
  if (skipCallback) drawerClosed = null;
  if (drawer.open) drawer.close();
};
export const drawerOpen = () => drawer.open;
drawer.addEventListener("close", () => { const cb = drawerClosed; drawerClosed = null; if (cb) cb(); });
drawer.addEventListener("click", (e) => { if (e.target === drawer) drawer.close(); });

export const drawerHeader = (title, subtitle, right) =>
  h("div", { class: "row top-aligned" },
    h("div", { class: "stack" }, h("h2", { id: "drawer-title", tabindex: "-1", autofocus: true, text: title }), subtitle ? h("p", { class: "muted", text: subtitle }) : null),
    h("div", { class: "row" }, right || null, h("button", { type: "button", class: "icon-btn", "aria-label": "Tutup panel", onclick: () => closeDrawer() }, icon("x"))));

// ---- Modal konfirmasi dan formulir kecil ----
const modal = $("modal");
const modalForm = $("modal-form");

/**
 * fields: [{name, label, type: "text"|"textarea"|"checkbox", required, placeholder, help, value}]
 * run(values) dipanggil saat OK; jika melempar, galat ditampilkan di modal dan modal tetap terbuka.
 * Mengembalikan hasil run (atau true) bila sukses, null bila dibatalkan.
 */
export function openModal({ title, message, fields = [], confirmLabel = "Ya", danger = false, run }) {
  return new Promise((resolve) => {
    $("modal-title").textContent = title;
    const content = $("modal-content");
    const inputs = {};
    const nodes = [];
    if (message) nodes.push(h("p", { class: "muted", text: message }));
    for (const f of fields) {
      const id = `mf-${f.name}`;
      if (f.type === "checkbox") {
        const input = h("input", { type: "checkbox", id });
        inputs[f.name] = input;
        nodes.push(h("label", { class: "check", for: id }, input, h("span", { text: f.label })));
        continue;
      }
      const input = f.type === "textarea"
        ? h("textarea", { class: "input", id, rows: 4, placeholder: f.placeholder || "" })
        : h("input", { class: "input", id, type: "text", placeholder: f.placeholder || "", autocomplete: "off" });
      if (f.value) input.value = f.value;
      inputs[f.name] = input;
      nodes.push(h("div", { class: "field" }, h("label", { for: id, text: f.label }), input, f.help ? h("p", { class: "help", text: f.help }) : null));
    }
    content.replaceChildren(...nodes);
    const err = $("modal-error");
    err.hidden = true;
    const ok = $("modal-ok");
    ok.textContent = confirmLabel;
    ok.className = `btn${danger ? " accent" : ""}`;
    ok.disabled = false;

    const values = () => Object.fromEntries(fields.map((f) => [f.name, f.type === "checkbox" ? inputs[f.name].checked : inputs[f.name].value.trim()]));
    let done = false;
    const finish = (result) => {
      if (done) return;
      done = true;
      modalForm.removeEventListener("submit", onSubmit);
      $("modal-cancel").removeEventListener("click", onCancel);
      modal.removeEventListener("cancel", onCancel);
      if (modal.open) modal.close();
      resolve(result);
    };
    const onCancel = (e) => { if (e) e.preventDefault(); finish(null); };
    const onSubmit = async (e) => {
      e.preventDefault();
      err.hidden = true;
      const v = values();
      for (const f of fields) {
        if (f.required && f.type !== "checkbox" && !v[f.name]) {
          err.textContent = `${f.label} wajib diisi.`;
          err.hidden = false;
          inputs[f.name].focus();
          return;
        }
      }
      ok.disabled = true;
      try {
        finish(run ? await run(v) : true);
      } catch (ex) {
        err.textContent = errorMessage(ex);
        err.hidden = false;
        ok.disabled = false;
      }
    };
    modalForm.addEventListener("submit", onSubmit);
    $("modal-cancel").addEventListener("click", onCancel);
    modal.addEventListener("cancel", onCancel);
    modal.showModal();
    const first = Object.values(inputs)[0];
    (first || ok).focus();
  });
}

export const confirmAction = (opts) => openModal(opts).then((r) => r !== null);
