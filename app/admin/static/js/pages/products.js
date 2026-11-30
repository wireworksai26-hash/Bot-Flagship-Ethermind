import { del, get, post } from "../api.js";
import { badge, h, icon, idr, KIND_LABEL } from "../dom.js";
import { busy, closeDrawer, confirmAction, drawerHeader, empty, errorMessage, openDrawer, setDrawer, skeletons, toast } from "../ui.js";

const ACTIVE = { on: ["Aktif", "ok"], off: ["Nonaktif", ""] };
const PAYLOAD_LABEL = { link: ["Tautan unduhan atau akses", "https://..."], file: ["Telegram file_id", "BQACAgIAAxkBA..."], manual: null, key: null };

export async function render({ view, params, navigate }) {
  let alive = true;
  let products = [];
  const host = h("div");

  function stockCell(p) {
    if (p.kind !== "key") return h("span", { class: "muted", text: "Tidak dibatasi" });
    const low = p.stock <= 3;
    const fill = h("i");
    fill.style.setProperty("--w", `${Math.min(100, Math.round((Math.min(p.stock, 20) / 20) * 100))}%`);
    return h("div", { class: "row" }, h("div", { class: `meter${low ? " low" : ""}`, role: "img", "aria-label": `Stok ${p.stock}` }, fill), h("strong", { class: "tnum", text: String(p.stock) }));
  }

  const payload = (p) => ({
    sku: p.sku, name: p.name, description: p.description, price_idr: p.price_idr, price_stars: p.price_stars, kind: p.kind,
    payload: p.payload, max_per_order: p.max_per_order, is_active: p.is_active, sort_order: p.sort_order,
  });

  function paint() {
    if (!products.length) return host.replaceChildren(empty("box", "Belum ada produk", "Buat produk pertama Anda untuk mulai berjualan."));
    host.replaceChildren(h("div", { class: "card table-card" }, h("div", { class: "table-wrap" }, h("table", { class: "t" },
      h("thead", {}, h("tr", {}, h("th", { text: "Produk" }), h("th", { class: "hide-sm", text: "Jenis" }), h("th", { class: "num", text: "Harga" }), h("th", { text: "Stok" }), h("th", { text: "Status" }), h("th", { text: "Aksi" }))),
      h("tbody", {}, ...products.map((p) => h("tr", {},
        h("td", {}, h("div", { class: "stack" }, h("button", { type: "button", class: "linkbtn", onclick: () => openProduct(p.sku) }, p.name), h("span", { class: "muted", text: p.sku }))),
        h("td", { class: "hide-sm" }, h("span", { class: "badge", text: KIND_LABEL[p.kind] || p.kind })),
        h("td", { class: "num nowrap" }, p.price_idr ? idr(p.price_idr) : "-", p.price_stars ? h("div", { class: "muted", text: `${p.price_stars} Stars` }) : null),
        h("td", {}, stockCell(p)),
        h("td", {}, badge(ACTIVE, p.is_active ? "on" : "off")),
        h("td", {}, h("div", { class: "actions" },
          h("button", { type: "button", class: "btn soft sm", onclick: () => openProduct(p.sku) }, "Ubah"),
          h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, async () => {
            await post("/products", { ...payload(p), is_active: !p.is_active });
            toast(p.is_active ? "Produk dinonaktifkan" : "Produk diaktifkan");
            await load();
          }) }, p.is_active ? "Nonaktifkan" : "Aktifkan"),
          h("button", { type: "button", class: "btn danger sm", "aria-label": `Hapus ${p.name}`, onclick: (e) => busy(e.currentTarget, () => removeProduct(p)) }, "Hapus"))))))))));
  }

  async function removeProduct(p) {
    const ok = await confirmAction({
      title: `Hapus produk ${p.name}?`,
      message: "Produk dan semua stok kuncinya dihapus permanen. Produk yang sudah pernah dipesan tidak bisa dihapus; nonaktifkan saja.",
      confirmLabel: "Hapus produk",
      danger: true,
    });
    if (!ok) return;
    await del(`/products/${encodeURIComponent(p.sku)}`);
    toast("Produk dihapus");
    closeDrawer(true);
    await load();
  }

  async function load() {
    try {
      const { data } = await get("/products");
      if (alive) { products = data; paint(); }
    } catch (e) {
      if (alive) host.replaceChildren(empty("alert", "Gagal memuat produk", errorMessage(e)));
    }
  }

  function numberOrNull(v) { const t = String(v).trim(); return t === "" ? null : Number(t); }

  async function openProduct(sku) {
    const existing = sku ? products.find((p) => p.sku === sku) : null;
    if (sku && !existing) { toast("Produk tidak ditemukan", "error"); return; }
    if (sku) navigate("products", sku, true);
    const p = existing || { sku: "", name: "", description: "", price_idr: null, price_stars: null, kind: "link", payload: "", max_per_order: 5, is_active: true, sort_order: 0 };

    const f = {
      sku: h("input", { class: "input", id: "p-sku", value: p.sku, readonly: !!existing, maxlength: 40, placeholder: "KODE-PRODUK" }),
      name: h("input", { class: "input", id: "p-name", value: p.name, maxlength: 120 }),
      description: h("textarea", { class: "input", id: "p-desc", rows: 3 }),
      kind: h("select", { class: "input", id: "p-kind" }, ...Object.entries(KIND_LABEL).map(([v, l]) => h("option", { value: v, selected: v === p.kind }, l))),
      price_idr: h("input", { class: "input", id: "p-idr", type: "number", min: 1, step: 1, inputmode: "numeric", value: p.price_idr ?? "" }),
      price_stars: h("input", { class: "input", id: "p-stars", type: "number", min: 1, step: 1, inputmode: "numeric", value: p.price_stars ?? "" }),
      payload: h("input", { class: "input", id: "p-payload", value: p.payload || "" }),
      max: h("input", { class: "input", id: "p-max", type: "number", min: 1, max: 100, value: p.max_per_order }),
      sort: h("input", { class: "input", id: "p-sort", type: "number", value: p.sort_order }),
      active: h("input", { type: "checkbox", id: "p-active", checked: p.is_active }),
    };
    f.description.value = p.description || "";
    const payloadLabel = h("label", { for: "p-payload" });
    const payloadHelp = h("p", { class: "help" });
    const payloadField = h("div", { class: "field full" }, payloadLabel, f.payload, payloadHelp);
    const syncKind = () => {
      const meta = PAYLOAD_LABEL[f.kind.value];
      payloadField.hidden = !meta;
      if (meta) { payloadLabel.textContent = meta[0]; f.payload.placeholder = meta[1]; }
      payloadHelp.textContent = f.kind.value === "key" ? "" : "Dikirim ke pembeli setelah pembayaran terkonfirmasi.";
    };
    f.kind.addEventListener("change", syncKind);
    syncKind();

    const err = h("p", { class: "error-text", role: "alert", hidden: true });
    const save = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, async () => {
      err.hidden = true;
      const body = {
        sku: f.sku.value.trim(), name: f.name.value.trim(), description: f.description.value.trim(), kind: f.kind.value,
        price_idr: numberOrNull(f.price_idr.value), price_stars: numberOrNull(f.price_stars.value),
        payload: f.payload.value.trim() || null, max_per_order: Number(f.max.value), sort_order: Number(f.sort.value) || 0, is_active: f.active.checked,
      };
      if ([body.price_idr, body.price_stars, body.max_per_order].some((n) => n !== null && !Number.isInteger(n))) { err.textContent = "Harga dan jumlah maksimal harus bilangan bulat."; err.hidden = false; return; }
      try {
        await post("/products", body);
      } catch (ex) { err.textContent = errorMessage(ex); err.hidden = false; return; }
      toast(existing ? "Produk diperbarui" : "Produk dibuat");
      await load();
      if (existing) await openProduct(body.sku); else closeDrawer();
    }) }, existing ? "Simpan perubahan" : "Buat produk");

    const nodes = [
      drawerHeader(existing ? p.name : "Produk baru", existing ? p.sku : "Isi detail produk yang dijual lewat bot dan mini app."),
      h("div", { class: "form-grid" },
        h("div", { class: "field" }, h("label", { for: "p-sku", text: "Kode (SKU)" }), f.sku, existing ? h("p", { class: "help", text: "Kode tidak bisa diubah." }) : h("p", { class: "help", text: "Huruf, angka, - dan _." })),
        h("div", { class: "field" }, h("label", { for: "p-kind", text: "Jenis" }), f.kind),
        h("div", { class: "field full" }, h("label", { for: "p-name", text: "Nama produk" }), f.name),
        h("div", { class: "field full" }, h("label", { for: "p-desc", text: "Deskripsi" }), f.description),
        h("div", { class: "field" }, h("label", { for: "p-idr", text: "Harga (Rupiah)" }), f.price_idr, h("p", { class: "help", text: "Kosongkan jika tidak dijual lewat QRIS." })),
        h("div", { class: "field" }, h("label", { for: "p-stars", text: "Harga (Stars)" }), f.price_stars, h("p", { class: "help", text: "Kosongkan jika tidak dijual lewat Stars." })),
        payloadField,
        h("div", { class: "field" }, h("label", { for: "p-max", text: "Maksimal per pesanan" }), f.max),
        h("div", { class: "field" }, h("label", { for: "p-sort", text: "Urutan tampil" }), f.sort),
        h("label", { class: "check full", for: "p-active" }, f.active, h("span", { text: "Produk aktif dan tampil di katalog" }))),
      err, h("div", { class: "row end" }, save),
    ];
    if (existing) nodes.push(h("div", { class: "row end" }, h("button", { type: "button", class: "btn danger", onclick: (e) => busy(e.currentTarget, () => removeProduct(existing)) }, "Hapus produk")));
    if (existing && existing.kind === "key") nodes.push(h("hr", { class: "divider" }), h("div", { id: "stock-host", class: "stack" }, ...skeletons(1)));
    openDrawer(nodes, { onClose: () => navigate("products", "", true) });
    if (existing && existing.kind === "key") await paintStock(existing.sku);
  }

  async function paintStock(sku) {
    const hostEl = document.getElementById("stock-host");
    if (!hostEl) return;
    let s;
    try { s = (await get(`/products/${encodeURIComponent(sku)}/stock`)).data; } catch (e) { hostEl.replaceChildren(h("p", { class: "error-text", text: errorMessage(e) })); return; }
    const area = h("textarea", { class: "input", id: "stock-lines", rows: 6, placeholder: "Satu kunci per baris", "aria-label": "Daftar kunci baru" });
    const result = h("p", { class: "muted", role: "status" });
    const add = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, async () => {
      const lines = area.value.split("\n").map((l) => l.trim()).filter(Boolean);
      if (!lines.length) { toast("Isi minimal satu kunci", "error"); return; }
      const { data } = await post(`/products/${encodeURIComponent(sku)}/stock`, { secrets: lines });
      result.textContent = `Ditambahkan ${data.added}, duplikat ${data.duplicates}, ditolak ${data.rejected}. Tersedia sekarang: ${data.available}.`;
      area.value = "";
      toast(`${data.added} kunci ditambahkan`);
      await load();
      await paintStock(sku);
    }) }, [icon("plus"), "Tambahkan stok"]);
    let items = [];
    try { items = (await get(`/products/${encodeURIComponent(sku)}/stock/items`)).data; } catch (_) { /* daftar item opsional */ }
    const STOCK = { available: ["Tersedia", "ok"], reserved: ["Dipesan", "warn"], sold: ["Terjual", ""] };
    const itemList = items.length
      ? h("ul", { class: "list" }, ...items.slice(0, 50).map((it) => h("li", {},
        h("div", { class: "grow" }, h("code", { text: it.preview })),
        badge(STOCK, it.status),
        it.status === "available"
          ? h("button", { type: "button", class: "btn soft sm", "aria-label": `Hapus kunci ${it.preview}`, onclick: (e) => busy(e.currentTarget, async () => {
            await del(`/products/${encodeURIComponent(sku)}/stock/${it.id}`);
            toast("Kunci dihapus");
            await load();
            await paintStock(sku);
          }) }, "Hapus")
          : null)))
      : h("p", { class: "muted", text: "Belum ada kunci." });
    hostEl.replaceChildren(
      h("h3", { text: "Stok kunci" }),
      h("div", { class: "kpis three" }, ...[["Tersedia", s.available], ["Dipesan", s.reserved], ["Terjual", s.sold]].map(([l, v]) => h("div", { class: "kpi" }, h("span", { class: "label", text: l }), h("span", { class: "value", text: String(v) })))),
      h("div", { class: "field" }, h("label", { for: "stock-lines", text: "Tambah kunci baru" }), area, h("p", { class: "help", text: "Maksimal 1000 baris. Duplikat dilewati otomatis." })),
      h("div", { class: "row end" }, add), result,
      h("h3", { text: "Daftar kunci" }), h("p", { class: "muted", text: "Kunci disamarkan. Hanya kunci berstatus tersedia yang bisa dihapus." }), itemList);
  }

  view.replaceChildren(
    h("div", { class: "page-head" }, h("div", { class: "greeting" }, h("h1", { text: "Produk" }), h("p", { class: "muted", text: "Katalog, harga, dan stok kunci lisensi." })),
      h("button", { type: "button", class: "btn", onclick: () => openProduct() }, [icon("plus"), "Produk baru"])), host);
  host.replaceChildren(...skeletons(1));
  await load();
  if (params[0]) openProduct(params[0]);
  return () => { alive = false; closeDrawer(true); };
}
