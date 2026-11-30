import { del, get, post, put } from "../api.js";
import { fmtDateTime, h, icon } from "../dom.js";
import { busy, confirmAction, empty, errorMessage, skeletons, toast } from "../ui.js";

const LABEL = { basic: "Basic", pro: "Pro", flagship: "Flagship" };
const INCLUDES = { basic: "Berisi file Basic", pro: "Berisi file Basic + Pro", flagship: "Berisi semua file" };

export async function render({ view }) {
  let alive = true;
  const host = h("div", { class: "stack" });

  const select = (name, tiers, value) => {
    const el = h("select", { class: "input", name, "aria-label": "Paket" }, ...tiers.map((t) => h("option", { value: t, text: LABEL[t] })));
    if (value) el.value = value;
    return el;
  };

  function tierCard(data, tier) {
    const files = data.files.filter((f) => f.tier === tier);
    const toggle = h("input", { type: "checkbox", id: `auto-${tier}` });
    toggle.checked = !!data.auto[tier];
    toggle.addEventListener("change", () => busy(toggle, async () => {
      try {
        await put("/super/packages/auto", { tier, on: toggle.checked });
        toast(toggle.checked ? `Pengiriman otomatis ${LABEL[tier]} aktif` : `Pengiriman otomatis ${LABEL[tier]} mati`);
      } catch (e) {
        toggle.checked = !toggle.checked;
        throw e;
      }
    }));

    const rows = files.length
      ? files.map((f) => h("li", {},
        h("div", { class: "grow" },
          h("strong", { text: f.title }),
          h("span", { class: "muted", text: f.kind === "link" ? ` Tautan: ${f.url}` : " File Telegram" })),
        h("button", { type: "button", class: "btn soft sm", "aria-label": `Hapus ${f.title}`, onclick: (e) => busy(e.currentTarget, async () => {
          const ok = await confirmAction({ title: "Hapus file paket?", message: `${f.title} tidak lagi dikirim ke klien paket ${LABEL[tier]} dan di atasnya.`, confirmLabel: "Hapus", danger: true });
          if (!ok) return;
          await del(`/super/packages/files/${f.id}`);
          toast("File dihapus");
          await load();
        }) }, "Hapus")))
      : [h("li", {}, h("span", { class: "muted", text: "Belum ada file. Kirim file ke bot dengan keterangan " }), h("code", { text: `${tier} Judul file` }))];

    const title = h("input", { class: "input", type: "text", placeholder: "Judul tautan", maxlength: 120, "aria-label": `Judul tautan ${LABEL[tier]}` });
    const url = h("input", { class: "input", type: "url", placeholder: "https://...", maxlength: 1000, "aria-label": `URL tautan ${LABEL[tier]}` });
    const add = h("button", { type: "button", class: "btn soft sm", onclick: (e) => busy(e.currentTarget, async () => {
      await post("/super/packages/files", { tier, title: title.value.trim(), url: url.value.trim() });
      toast("Tautan ditambahkan");
      await load();
    }) }, [icon("plus"), "Tambah tautan"]);

    return h("section", { class: "card" },
      h("div", { class: "row" }, h("h2", { text: `Paket ${LABEL[tier]}` }), h("span", { class: "muted", text: INCLUDES[tier] })),
      h("ul", { class: "list" }, ...rows),
      h("div", { class: "toolbar" }, title, url, add),
      h("label", { class: "check", for: `auto-${tier}` }, toggle, h("span", { text: "Kirim otomatis saat pesanan paket ini lunas" })));
  }

  function sendCard(data) {
    const target = h("input", { class: "input", type: "text", placeholder: "ID Telegram klien atau kode pesanan", autocomplete: "off", "aria-label": "Tujuan pengiriman" });
    const tier = select("tier", data.tiers, "basic");
    const go = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, async () => {
      const t = target.value.trim();
      if (!t) throw new Error("Isi ID Telegram atau kode pesanan.");
      const body = /^\d+$/.test(t) ? { tg_id: Number(t), tier: tier.value } : { order_id: t, tier: tier.value };
      const ok = await confirmAction({ title: "Kirim paket sekarang?", message: `Paket ${LABEL[tier.value]} dikirim ke ${t}. Klien harus sudah menekan Start di bot.`, confirmLabel: "Kirim" });
      if (!ok) return;
      const res = await post("/super/packages/send", body);
      toast(`${res.data.files} file terkirim`);
      target.value = "";
      await load();
    }) }, [icon("send"), "Kirim paket"]);
    return h("section", { class: "card" }, h("h2", { text: "Kirim paket ke klien" }),
      h("p", { class: "muted", text: "File dikirim ke chat bot klien, sesuai paket yang dipilih." }),
      h("div", { class: "toolbar" }, target, tier, go));
  }

  function recentCard(data) {
    if (!data.recent.length) return h("section", { class: "card" }, h("h2", { text: "Riwayat pengiriman" }), h("p", { class: "muted", text: "Belum ada pengiriman." }));
    return h("section", { class: "card table-card" }, h("h2", { text: "Riwayat pengiriman" }), h("div", { class: "table-wrap" }, h("table", { class: "t" },
      h("thead", {}, h("tr", {}, h("th", { text: "Waktu" }), h("th", { text: "Klien" }), h("th", { text: "Paket" }), h("th", { text: "File" }), h("th", { text: "Oleh" }), h("th", { class: "hide-sm", text: "Pesanan" }))),
      h("tbody", {}, ...data.recent.map((r) => h("tr", {},
        h("td", { class: "nowrap muted", text: fmtDateTime(r.at) }),
        h("td", { class: "nowrap", text: String(r.tg_id) }),
        h("td", { text: LABEL[r.tier] || r.tier }),
        h("td", { class: "num", text: String(r.files) }),
        h("td", { class: "nowrap", text: r.by }),
        h("td", { class: "hide-sm", text: r.order || "-" })))))));
  }

  async function load() {
    try {
      const { data } = await get("/super/packages");
      if (!alive) return;
      host.replaceChildren(
        h("p", { class: "muted", text: data.note }),
        sendCard(data), ...data.tiers.map((t) => tierCard(data, t)), recentCard(data));
    } catch (e) {
      if (alive) host.replaceChildren(empty("alert", "Gagal memuat paket", errorMessage(e)));
    }
  }

  view.replaceChildren(
    h("div", { class: "greeting" }, h("h1", { text: "Paket dan file" }),
      h("p", { class: "muted", text: "Khusus superadmin. Atur file yang diserahkan ke klien untuk tiap paket, lalu kirim manual atau otomatis." })),
    host);
  host.replaceChildren(...skeletons(2));
  await load();
  return () => { alive = false; };
}
