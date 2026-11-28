import { get } from "../api.js";
import { debounce, fmtDateTime, h } from "../dom.js";
import { busy, empty, errorMessage, skeletons } from "../ui.js";

const ENTITIES = [["", "Semua"], ["order", "Pesanan"], ["payment", "Pembayaran"], ["product", "Produk"], ["user", "Pengguna"], ["service_request", "Jasa"], ["knowledge", "Pengetahuan"]];

export async function render({ view }) {
  const state = { entity: "", action: "", rows: [], cursor: null, loading: false };
  let alive = true;
  const host = h("div");
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Filter entitas" });
  const action = h("input", { class: "input", type: "search", placeholder: "Filter aksi, mis. order.refunded", "aria-label": "Filter aksi", autocomplete: "off",
    oninput: debounce(() => { state.action = action.value.trim(); reload(); }, 300) });

  const drawChips = () => chips.replaceChildren(...ENTITIES.map(([v, l]) => h("button", { type: "button", "aria-pressed": String(state.entity === v), onclick: () => { state.entity = v; drawChips(); reload(); } }, l)));

  function paint() {
    if (!state.rows.length) return host.replaceChildren(empty("clock", "Belum ada catatan", "Setiap tindakan admin dan sistem tercatat di sini."));
    host.replaceChildren(h("div", { class: "card table-card" }, h("div", { class: "table-wrap" }, h("table", { class: "t" },
      h("thead", {}, h("tr", {}, h("th", { text: "Waktu" }), h("th", { text: "Aktor" }), h("th", { text: "Aksi" }), h("th", { text: "Entitas" }), h("th", { class: "hide-sm", text: "Data" }))),
      h("tbody", {}, ...state.rows.map((r) => {
        const data = r.data ? JSON.stringify(r.data) : "";
        return h("tr", {},
          h("td", { class: "nowrap muted", text: fmtDateTime(r.at) }),
          h("td", { class: "nowrap", text: r.actor }),
          h("td", {}, h("code", { text: r.action })),
          h("td", { class: "nowrap", text: `${r.entity} ${r.entity_id}` }),
          h("td", { class: "clip hide-sm muted", title: data, text: data }));
      })))),
    h("div", { class: "table-foot" }, h("span", { class: "muted", text: `${state.rows.length} catatan ditampilkan` }),
      state.cursor ? h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, () => load(false)) }, "Muat lebih banyak") : null)));
  }

  async function load(reset) {
    if (state.loading) return;
    state.loading = true;
    try {
      const res = await get("/audit", { limit: 50, entity: state.entity, action: state.action, before_id: reset ? "" : state.cursor });
      if (!alive) return;
      state.rows = reset ? res.data : state.rows.concat(res.data);
      state.cursor = res.meta.next_cursor;
      paint();
    } catch (e) {
      if (alive) host.replaceChildren(empty("alert", "Gagal memuat log", errorMessage(e)));
    } finally {
      state.loading = false;
    }
  }
  const reload = () => load(true);

  view.replaceChildren(h("div", { class: "greeting" }, h("h1", { text: "Log audit" }), h("p", { class: "muted", text: "Jejak tindakan admin, pembayaran, dan sistem. Tidak bisa diubah dari dasbor." })),
    h("div", { class: "toolbar" }, h("div", { class: "field" }, action)), chips, host);
  drawChips();
  host.replaceChildren(...skeletons(1));
  await load(true);
  return () => { alive = false; };
}
