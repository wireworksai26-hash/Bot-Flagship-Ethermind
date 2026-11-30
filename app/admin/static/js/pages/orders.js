import { get, post } from "../api.js";
import { badge, buyerName, DELIVERY_STATUS, debounce, fmtDateTime, h, icon, money, ORDER_STATUS, PAYMENT_STATUS, relTime } from "../dom.js";
import { busy, closeDrawer, confirmAction, drawerHeader, empty, errorMessage, openDrawer, openModal, setDrawer, skeletons, toast } from "../ui.js";

const FILTERS = [["", "Semua"], ["claimed", "Menunggu konfirmasi"], ["needs_review", "Perlu tinjauan"], ["pending", "Menunggu bayar"], ["paid", "Dibayar"], ["fulfilled", "Selesai"], ["refunded", "Refund"], ["expired", "Kedaluwarsa"], ["cancelled", "Dibatalkan"]];

export async function render({ view, params, navigate, refreshBell }) {
  const state = { status: "", q: "", refundOnly: false, rows: [], cursor: null, loading: false };
  let alive = true;

  const search = h("input", { class: "input", type: "search", placeholder: "Cari kode, nama, atau @username", "aria-label": "Cari pesanan", autocomplete: "off",
    oninput: debounce(() => { state.q = search.value; reload(); }, 300) });
  const chips = h("div", { class: "chips", role: "group", "aria-label": "Filter status" });
  const refundToggle = h("button", { type: "button", class: "btn soft sm", "aria-pressed": "false", onclick: () => { state.refundOnly = !state.refundOnly; refundToggle.setAttribute("aria-pressed", String(state.refundOnly)); refundToggle.className = `btn ${state.refundOnly ? "" : "soft "}sm`.trim(); reload(); } }, "Perlu refund");
  const tableHost = h("div");

  // Konfirmasi pembayaran QRIS manual (admin sudah mengecek mutasi merchant).
  async function markPaid(o) {
    const ok = await confirmAction({
      title: "Pembayaran sudah masuk?",
      message: `Pastikan mutasi merchant menunjukkan ${money(o.total, o.currency)} untuk pesanan ${o.id}. Pesanan dianggap lunas dan produk dikirim ke pembeli.`,
      confirmLabel: "Tandai lunas",
    });
    if (!ok) return false;
    await post(`/orders/${encodeURIComponent(o.id)}/mark-paid`);
    toast(`Pesanan ${o.id} ditandai lunas`);
    return true;
  }

  async function cancelOrder(o) {
    const ok = await confirmAction({
      title: "Batalkan pesanan ini?",
      message: `Pesanan ${o.id} dibatalkan dan stoknya dilepas. Pembeli perlu membuat pesanan baru.`,
      confirmLabel: "Batalkan pesanan",
      danger: true,
    });
    if (!ok) return false;
    await post(`/orders/${encodeURIComponent(o.id)}/cancel`);
    toast(`Pesanan ${o.id} dibatalkan`);
    return true;
  }

  function drawChips() {
    chips.replaceChildren(...FILTERS.map(([value, label]) => h("button", { type: "button", "aria-pressed": String(state.status === value), onclick: () => { state.status = value; drawChips(); reload(); } }, label)));
  }

  function row(o) {
    const items = o.lines.map((l) => `${l.name} x${l.qty}`).join(", ");
    return h("tr", {},
      h("td", { class: "nowrap" }, h("button", { type: "button", class: "linkbtn", onclick: () => openOrder(o.id) }, o.id)),
      h("td", {}, buyerName(o.buyer)),
      h("td", { class: "clip hide-sm", title: items, text: items }),
      h("td", { class: "num nowrap", text: money(o.total, o.currency) }),
      h("td", {}, badge(ORDER_STATUS, o.status),
        o.claimed ? h("span", { class: "badge warn", text: "Sudah klaim bayar" }) : null,
        o.needs_refund && o.status !== "needs_review" ? h("span", { class: "badge bad", text: "Refund" }) : null),
      h("td", { class: "nowrap muted hide-sm", text: relTime(o.created_at) }),
      h("td", {}, o.status === "pending"
        ? h("button", { type: "button", class: "btn sm", "aria-label": `ACC pembayaran ${o.id}`, onclick: (e) => busy(e.currentTarget, async () => {
          if (await markPaid(o)) { await reload(); refreshBell(); }
        }) }, "ACC")
        : null));
  }

  function paint() {
    if (!state.rows.length) return tableHost.replaceChildren(empty("receipt", "Tidak ada pesanan", state.q || state.status ? "Coba ubah filter atau kata kunci." : "Pesanan akan tampil di sini."));
    tableHost.replaceChildren(h("div", { class: "card table-card" },
      h("div", { class: "table-wrap" }, h("table", { class: "t" },
        h("thead", {}, h("tr", {}, h("th", { text: "Kode" }), h("th", { text: "Pembeli" }), h("th", { class: "hide-sm", text: "Item" }), h("th", { class: "num", text: "Total" }), h("th", { text: "Status" }), h("th", { class: "hide-sm", text: "Dibuat" }), h("th", { text: "Aksi" }))),
        h("tbody", {}, ...state.rows.map(row)))),
      h("div", { class: "table-foot" }, h("span", { class: "muted", text: `${state.rows.length} pesanan ditampilkan` }),
        state.cursor ? h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, () => load(false)) }, "Muat lebih banyak") : null)));
  }

  async function load(reset) {
    if (state.loading) return;
    state.loading = true;
    try {
      const res = await get("/orders", { limit: 25, status: state.status === "claimed" ? "" : state.status, claimed: state.status === "claimed" ? "true" : "", q: state.q, needs_refund: state.refundOnly ? "true" : "", before_id: reset ? "" : state.cursor });
      if (!alive) return;
      state.rows = reset ? res.data : state.rows.concat(res.data);
      state.cursor = res.meta.next_cursor;
      paint();
    } catch (e) {
      if (alive) tableHost.replaceChildren(empty("alert", "Gagal memuat pesanan", errorMessage(e)));
    } finally {
      state.loading = false;
    }
  }
  const reload = () => load(true);

  // ---- Panel detail ----
  async function openOrder(publicId) {
    openDrawer(h("div", { class: "stack" }, ...skeletons(2)), { onClose: () => navigate("orders", "", true) });
    navigate("orders", publicId, true);
    await paintOrder(publicId);
  }

  async function paintOrder(publicId) {
    let o;
    try {
      o = (await get(`/orders/${encodeURIComponent(publicId)}`)).data;
    } catch (e) {
      return setDrawer([drawerHeader("Pesanan tidak ditemukan"), empty("alert", "Tidak dapat memuat", errorMessage(e))]);
    }
    const stars = o.provider === "stars";
    const refresh = async () => { await paintOrder(publicId); await reload(); refreshBell(); };

    const received = (o.payments || []).filter((p) => ["mismatch", "confirmed", "late"].includes(p.status) && p.currency === o.currency).reduce((a, p) => a + p.amount, 0);
    const short = o.status === "needs_review" ? Math.max(0, o.total - received) : 0;
    const extra = o.status === "needs_review" ? Math.max(0, received - o.total) : 0;
    const advice = short > 0
      ? `Dibayar ${money(received, o.currency)} dari ${money(o.total, o.currency)} (kurang ${money(short, o.currency)}). Pesanan kurang bayar tidak bisa disetujui: lakukan refund.`
      : extra > 0 ? `Dibayar ${money(received, o.currency)} untuk total ${money(o.total, o.currency)} (lebih ${money(extra, o.currency)}). Setujui bila sudah sesuai, lalu kembalikan selisih secara manual.` : "";
    const alertBox = o.review_reason || o.needs_refund
      ? h("div", { class: "inset" }, h("strong", { text: o.status === "needs_review" ? "Perlu tinjauan admin" : "Perlu refund" }),
        h("p", { class: "muted", text: o.review_reason || "Terdapat pembayaran ganda atau selisih jumlah yang perlu dikembalikan." }),
        advice ? h("p", { text: advice }) : null)
      : null;

    const payments = (o.payments || []).map((p) => h("div", { class: "inset" },
      h("div", { class: "row" }, h("strong", { text: `${p.provider} · ${money(p.amount, p.currency)}` }), badge(PAYMENT_STATUS, p.status)),
      h("p", { class: "muted" }, "Event ", h("code", { text: p.event_id })),
      p.status === "duplicate_charge" ? h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, async () => {
        const ok = await confirmAction({ title: "Pembayaran ganda sudah direfund?", message: "Tandai hanya setelah dana pembayaran kedua benar-benar dikembalikan ke pembeli.", confirmLabel: "Sudah direfund" });
        if (!ok) return;
        await post(`/payments/${p.id}/duplicate-refunded`);
        toast("Pembayaran ganda ditandai sudah direfund");
        await refresh();
      }) }, "Tandai sudah direfund") : null));

    const approve = h("button", { type: "button", class: "btn", disabled: short > 0, title: short > 0 ? "Kurang bayar: tidak bisa disetujui" : "", onclick: (e) => busy(e.currentTarget, async () => {
      const ok = await confirmAction({ title: "Setujui pembayaran ini?", message: `Pesanan ${o.id} akan dianggap lunas dan produk dikirim ke pembeli.`, confirmLabel: "Setujui dan kirim" });
      if (!ok) return;
      await post(`/orders/${encodeURIComponent(o.id)}/approve`);
      toast("Pesanan disetujui, produk dikirim");
      await refresh();
    }) }, [icon("check"), "Setujui dan kirim"]);

    const refund = h("button", { type: "button", class: "btn danger", onclick: () => openModal({
      title: `Refund pesanan ${o.id}?`,
      message: stars ? "Dana Stars dikembalikan lewat Telegram, lalu pesanan ditandai refund dan stok yang belum terjual dilepas."
        : "Gateway ini tidak bisa merefund otomatis. Kembalikan dana lewat dashboard gateway, lalu centang kotak di bawah.",
      fields: stars ? [] : [{ name: "manual", type: "checkbox", label: "Saya sudah mengembalikan dana secara manual" }],
      confirmLabel: "Refund pesanan", danger: true,
      run: async (v) => { await post(`/orders/${encodeURIComponent(o.id)}/refund`, { manual_done: stars ? false : v.manual }); toast("Pesanan ditandai refund"); await refresh(); return true; },
    }) }, "Refund");

    const fulfill = h("button", { type: "button", class: "btn soft", onclick: (e) => busy(e.currentTarget, async () => {
      await post(`/orders/${encodeURIComponent(o.id)}/fulfill`);
      toast("Pesanan ditandai selesai");
      await refresh();
    }) }, "Tandai selesai");

    const markPaidBtn = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, async () => {
      if (await markPaid(o)) await refresh();
    }) }, [icon("check"), "ACC: tandai lunas"]);
    const cancelBtn = h("button", { type: "button", class: "btn danger", onclick: (e) => busy(e.currentTarget, async () => {
      if (await cancelOrder(o)) await refresh();
    }) }, "Batalkan pesanan");

    const hasManual = o.lines.some((l) => l.kind === "manual");
    const actions = h("div", { class: "actions" },
      o.status === "needs_review" ? approve : null,
      o.status === "pending" ? markPaidBtn : null,
      o.status === "pending" ? cancelBtn : null,
      ["paid", "fulfilled", "needs_review"].includes(o.status) ? refund : null,
      o.status === "paid" && o.delivery && o.delivery.status === "sent" && hasManual ? fulfill : null);

    setDrawer([
      drawerHeader(`Pesanan ${o.id}`, fmtDateTime(o.created_at), badge(ORDER_STATUS, o.status)),
      alertBox,
      o.claimed && o.status === "pending" ? h("div", { class: "inset" }, h("strong", { text: "Pembeli mengaku sudah bayar" }),
        h("p", { class: "muted", text: "Cek mutasi merchant. Bila uang sudah masuk, tekan ACC agar produk dikirim." })) : null,
      actions.children.length ? actions : null,
      h("dl", { class: "kv" },
        h("dt", { text: "Pembeli" }), h("dd", { text: `${buyerName(o.buyer)}${o.buyer.username ? ` (@${o.buyer.username})` : ""}` }),
        h("dt", { text: "ID Telegram" }), h("dd", { text: String(o.buyer.tg_id) }),
        h("dt", { text: "Total" }), h("dd", { text: money(o.total, o.currency) }),
        h("dt", { text: "Dibayar" }), h("dd", { text: fmtDateTime(o.paid_at) }),
        h("dt", { text: "Selesai" }), h("dd", { text: fmtDateTime(o.fulfilled_at) }),
        h("dt", { text: "Kedaluwarsa" }), h("dd", { text: fmtDateTime(o.expires_at) }),
        h("dt", { text: "Metode" }), h("dd", { text: o.provider ? `${o.provider}${o.provider_ref ? ` · ${o.provider_ref}` : ""}` : "-" })),
      h("hr", { class: "divider" }),
      h("h3", { text: "Item" }),
      h("ul", { class: "list" }, ...o.lines.map((l) => h("li", {}, h("div", { class: "grow" }, h("strong", { text: l.name }), h("span", { text: `${l.sku} · ${l.qty} x ${money(l.unit_price, o.currency)}` })), h("strong", { class: "tnum", text: money(l.line_total, o.currency) })))),
      payments.length ? [h("hr", { class: "divider" }), h("h3", { text: "Pembayaran" }), ...payments] : null,
      o.delivery ? [h("hr", { class: "divider" }), h("h3", { text: "Pengiriman" }), h("div", { class: "inset" },
        h("div", { class: "row" }, badge(DELIVERY_STATUS, o.delivery.status), h("span", { class: "muted", text: `${o.delivery.attempts} percobaan` })),
        o.delivery.last_error ? h("p", { class: "muted", text: `Galat terakhir: ${o.delivery.last_error}` }) : null)] : null,
    ]);
  }

  view.replaceChildren(
    h("div", { class: "page-head" }, h("div", { class: "greeting" }, h("h1", { text: "Pesanan" }), h("p", { class: "muted", text: "Telusuri, tinjau, setujui, dan refund pesanan." }))),
    h("div", { class: "toolbar" }, h("div", { class: "search" }, icon("search"), search), refundToggle),
    chips, tableHost);
  drawChips();
  tableHost.replaceChildren(...skeletons(1));
  await load(true);
  if (params[0]) openOrder(params[0]);
  return () => { alive = false; closeDrawer(true); };
}
