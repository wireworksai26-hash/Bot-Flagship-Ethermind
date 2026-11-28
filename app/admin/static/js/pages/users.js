import { get, post } from "../api.js";
import { badge, debounce, fmtDateTime, h, icon, idr, relTime } from "../dom.js";
import { busy, closeDrawer, confirmAction, empty, errorMessage, openModal, skeletons, toast } from "../ui.js";

const FILTERS = [["", "Semua"], ["false", "Aktif"], ["true", "Diblokir"]];

export async function render({ view, refreshBell }) {
  const state = { q: "", banned: "", rows: [], cursor: null, loading: false };
  let alive = true;

  const search = h("input", { class: "input", type: "search", placeholder: "Cari nama, @username, atau ID Telegram", "aria-label": "Cari pembeli", autocomplete: "off",
    oninput: debounce(() => { state.q = search.value; reload(); }, 300) });
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Filter status akun" });
  const host = h("div");

  const drawChips = () => chips.replaceChildren(...FILTERS.map(([v, l]) => h("button", { type: "button", "aria-pressed": String(state.banned === v), onclick: () => { state.banned = v; drawChips(); reload(); } }, l)));

  function actions(u) {
    const ban = h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, async () => {
      const next = !u.is_banned;
      const ok = await confirmAction({
        title: next ? `Blokir ${u.name || u.username || u.tg_id}?` : "Buka blokir pengguna ini?",
        message: next ? "Pengguna tidak bisa lagi memakai bot maupun mini app." : "Pengguna dapat memakai bot kembali.",
        confirmLabel: next ? "Blokir" : "Buka blokir", danger: next,
      });
      if (!ok) return;
      await post(`/users/${u.tg_id}/ban`, { banned: next });
      toast(next ? "Pengguna diblokir" : "Blokir dibuka");
      await reload();
    }) }, u.is_banned ? "Buka blokir" : "Blokir");

    const erase = h("button", { type: "button", class: "btn danger sm", onclick: () => openModal({
      title: "Hapus data pribadi pengguna?",
      message: "Nama, username, isi pertanyaan, kontak, dan poin dihapus permanen. Catatan pesanan dan pembayaran tetap disimpan tanpa identitas. Ditolak bila masih ada pesanan berjalan.",
      fields: [{ name: "confirm", type: "text", label: "Ketik HAPUS untuk melanjutkan", required: true }],
      confirmLabel: "Hapus data", danger: true,
      run: async (v) => {
        if (v.confirm !== "HAPUS") throw new Error("Ketik HAPUS (huruf besar) untuk mengonfirmasi.");
        await post(`/users/${u.tg_id}/anonymize`);
        toast("Data pribadi pengguna dihapus");
        await reload();
        refreshBell();
        return true;
      },
    }) }, "Hapus data");
    return h("div", { class: "actions" }, ban, erase);
  }

  function row(u) {
    const name = u.name || "(tanpa nama)";
    return h("tr", {},
      h("td", {}, h("div", { class: "stack" }, h("strong", { text: name }), u.username ? h("span", { class: "muted", text: `@${u.username}` }) : null)),
      h("td", { class: "nowrap hide-sm", text: String(u.tg_id) }),
      h("td", { class: "num", text: String(u.orders) }),
      h("td", { class: "num nowrap", text: idr(u.spend_idr) }),
      h("td", { class: "num hide-sm", text: String(u.points) }),
      h("td", { class: "nowrap muted hide-sm", title: fmtDateTime(u.last_seen_at), text: relTime(u.last_seen_at) }),
      h("td", {}, u.is_banned ? h("span", { class: "badge bad", text: "Diblokir" }) : u.blocked_bot ? h("span", { class: "badge warn", text: "Bot diblokir" }) : badge({ ok: ["Aktif", "ok"] }, "ok")),
      h("td", {}, actions(u)));
  }

  function paint() {
    if (!state.rows.length) return host.replaceChildren(empty("users", "Tidak ada pembeli", state.q || state.banned ? "Coba ubah filter atau kata kunci." : "Pembeli muncul setelah memakai bot."));
    host.replaceChildren(h("div", { class: "card table-card" },
      h("div", { class: "table-wrap" }, h("table", { class: "t" },
        h("thead", {}, h("tr", {}, h("th", { text: "Pembeli" }), h("th", { class: "hide-sm", text: "ID Telegram" }), h("th", { class: "num", text: "Pesanan" }), h("th", { class: "num", text: "Belanja (IDR)" }), h("th", { class: "num hide-sm", text: "Poin" }), h("th", { class: "hide-sm", text: "Terakhir aktif" }), h("th", { text: "Status" }), h("th", { text: "Aksi" }))),
        h("tbody", {}, ...state.rows.map(row)))),
      h("div", { class: "table-foot" }, h("span", { class: "muted", text: `${state.rows.length} pembeli ditampilkan` }),
        state.cursor ? h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, () => load(false)) }, "Muat lebih banyak") : null)));
  }

  async function load(reset) {
    if (state.loading) return;
    state.loading = true;
    try {
      const res = await get("/users", { limit: 25, q: state.q, banned: state.banned, before_id: reset ? "" : state.cursor });
      if (!alive) return;
      state.rows = reset ? res.data : state.rows.concat(res.data);
      state.cursor = res.meta.next_cursor;
      paint();
    } catch (e) {
      if (alive) host.replaceChildren(empty("alert", "Gagal memuat pembeli", errorMessage(e)));
    } finally {
      state.loading = false;
    }
  }
  const reload = () => load(true);

  view.replaceChildren(
    h("div", { class: "greeting" }, h("h1", { text: "Pembeli" }), h("p", { class: "muted", text: "Data pemesan, riwayat belanja, dan pengelolaan akun." })),
    h("div", { class: "toolbar" }, h("div", { class: "search" }, icon("search"), search)), chips, host);
  drawChips();
  host.replaceChildren(...skeletons(1));
  await load(true);
  return () => { alive = false; closeDrawer(true); };
}
