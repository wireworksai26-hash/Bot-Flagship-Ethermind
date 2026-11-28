import { get, patch } from "../api.js";
import { badge, fmtDateTime, h, icon, idr, relTime, SERVICE_STATUS, SERVICE_TRANSITIONS } from "../dom.js";
import { busy, closeDrawer, drawerHeader, empty, errorMessage, openDrawer, setDrawer, skeletons, toast } from "../ui.js";

const FILTERS = [["", "Semua"], ["new", "Baru"], ["quoted", "Dikutip"], ["accepted", "Diterima"], ["in_progress", "Dikerjakan"], ["done", "Selesai"], ["cancelled", "Dibatalkan"]];
const ACTION_LABEL = { quoted: "Tandai dikutip", accepted: "Tandai diterima", in_progress: "Mulai kerjakan", done: "Tandai selesai", cancelled: "Batalkan" };

export async function render({ view, params, navigate, refreshBell }) {
  const state = { status: "", rows: [] };
  let alive = true;
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Filter status" });
  const host = h("div");

  const drawChips = () => chips.replaceChildren(...FILTERS.map(([v, l]) => h("button", { type: "button", "aria-pressed": String(state.status === v), onclick: () => { state.status = v; drawChips(); load(); } }, l)));

  function paint() {
    if (!state.rows.length) return host.replaceChildren(empty("briefcase", "Belum ada permintaan jasa", "Permintaan dari menu Pesan jasa di bot akan tampil di sini."));
    host.replaceChildren(h("div", { class: "card table-card" }, h("div", { class: "table-wrap" }, h("table", { class: "t" },
      h("thead", {}, h("tr", {}, h("th", { text: "Kode" }), h("th", { text: "Judul" }), h("th", { class: "hide-sm", text: "Kategori" }), h("th", { class: "num hide-sm", text: "Anggaran" }), h("th", { text: "Status" }), h("th", { class: "hide-sm", text: "Masuk" }))),
      h("tbody", {}, ...state.rows.map((r) => h("tr", {},
        h("td", { class: "nowrap" }, h("button", { type: "button", class: "linkbtn", onclick: () => openRequest(r.id) }, r.id)),
        h("td", { class: "clip", title: r.title, text: r.title }),
        h("td", { class: "hide-sm", text: r.category_label }),
        h("td", { class: "num nowrap hide-sm", text: r.budget_idr ? idr(r.budget_idr) : "-" }),
        h("td", {}, badge(SERVICE_STATUS, r.status)),
        h("td", { class: "nowrap muted hide-sm", text: relTime(r.created_at) }))))))));
  }

  async function load() {
    try {
      const res = await get("/service-requests", { limit: 100, status: state.status });
      if (alive) { state.rows = res.data; paint(); }
    } catch (e) {
      if (alive) host.replaceChildren(empty("alert", "Gagal memuat permintaan", errorMessage(e)));
    }
  }

  async function openRequest(id) {
    openDrawer(h("div", { class: "stack" }, ...skeletons(2)), { onClose: () => navigate("services", "", true) });
    navigate("services", id, true);
    await paintRequest(id);
  }

  async function paintRequest(id) {
    let r;
    try {
      r = (await get(`/service-requests/${encodeURIComponent(id)}`)).data;
    } catch (e) {
      return setDrawer([drawerHeader("Permintaan tidak ditemukan"), empty("alert", "Tidak dapat memuat", errorMessage(e))]);
    }
    const note = h("textarea", { class: "input", id: "svc-note", rows: 3, placeholder: "Catatan atau harga kutipan yang dikirim ke pembeli (opsional)", "aria-label": "Catatan untuk pembeli" });
    const next = SERVICE_TRANSITIONS[r.status] || [];
    const change = (status) => (e) => busy(e.currentTarget, async () => {
      await patch(`/service-requests/${encodeURIComponent(r.id)}`, { status, note: note.value.trim() || null });
      toast("Status diperbarui dan pembeli diberi tahu");
      await paintRequest(id);
      await load();
      refreshBell();
    });

    setDrawer([
      drawerHeader(r.title, `${r.id} · ${fmtDateTime(r.created_at)}`, badge(SERVICE_STATUS, r.status)),
      h("dl", { class: "kv" },
        h("dt", { text: "Kategori" }), h("dd", { text: r.category_label }),
        h("dt", { text: "Anggaran" }), h("dd", { text: r.budget_idr ? idr(r.budget_idr) : "Belum ditentukan" }),
        h("dt", { text: "Kontak" }), h("dd", { text: r.contact }),
        h("dt", { text: "Pembeli" }), h("dd", { text: `${r.buyer.username ? `@${r.buyer.username} · ` : ""}ID ${r.buyer.tg_id}` }),
        h("dt", { text: "Diperbarui" }), h("dd", { text: fmtDateTime(r.updated_at) })),
      h("hr", { class: "divider" }),
      h("h3", { text: "Kebutuhan pembeli" }),
      h("div", { class: "pre", text: r.details }),
      r.admin_note ? [h("h3", { text: "Catatan terakhir Anda" }), h("div", { class: "pre", text: r.admin_note })] : null,
      next.length ? [
        h("hr", { class: "divider" }),
        h("div", { class: "field" }, h("label", { for: "svc-note", text: "Pesan untuk pembeli" }), note, h("p", { class: "help", text: "Dikirim lewat bot bersama pembaruan status." })),
        h("div", { class: "actions" }, ...next.map((s) => h("button", { type: "button", class: `btn${s === "cancelled" ? " danger" : ""}`, onclick: change(s) }, ACTION_LABEL[s]))),
      ] : h("p", { class: "muted", text: "Permintaan ini sudah final, tidak ada perubahan status lagi." }),
    ]);
  }

  view.replaceChildren(
    h("div", { class: "greeting" }, h("h1", { text: "Permintaan jasa" }), h("p", { class: "muted", text: "Pesanan jasa dari pembeli beserta data pemesan." })), chips, host);
  drawChips();
  host.replaceChildren(...skeletons(1));
  await load();
  if (params[0]) openRequest(params[0]);
  return () => { alive = false; closeDrawer(true); };
}
