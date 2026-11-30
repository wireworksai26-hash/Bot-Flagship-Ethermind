import { get } from "../api.js";
import { revenueChart } from "../chart.js";
import { compactIdr, h, icon, idr, relTime } from "../dom.js";
import { empty, errorMessage, skeletons, toast } from "../ui.js";

const KIND_UI = {
  order_review: ["alert", "bad"], order_refund: ["alert", "warn"], delivery: ["truck", "bad"], ticket: ["chat", "info"], service: ["briefcase", "info"],
};

const greeting = () => {
  const hr = new Date().getHours();
  return hr < 11 ? "Selamat pagi" : hr < 15 ? "Selamat siang" : hr < 19 ? "Selamat sore" : "Selamat malam";
};

export async function render({ view, navigate, refreshBell }) {
  let days = 14;
  let timer = null;
  let alive = true;

  const head = h("div", { class: "greeting" }, h("h1", { text: `${greeting()}, Admin` }), h("p", { class: "muted", text: "Pantau penjualan, pembayaran, dan antrean yang perlu Anda tangani." }));
  const stamp = h("p", { class: "muted", text: "" });
  head.append(stamp);
  const body = h("div", { class: "stack" });
  view.replaceChildren(head, body);
  body.replaceChildren(...skeletons(3));

  function kpi(label, value, sub, alert) {
    return h("div", { class: `kpi${alert ? " alert" : ""}` }, h("span", { class: "label", text: label }), h("span", { class: "value", text: value }), sub ? h("span", { class: "muted", text: sub }) : h("span", { class: "muted", text: " " }));
  }

  function attentionList(items) {
    if (!items.length) return h("div", { class: "empty" }, icon("check"), h("h2", { text: "Semua beres" }), h("p", { class: "muted", text: "Tidak ada pembayaran, pengiriman, tiket, atau permintaan yang menunggu." }));
    return h("ul", { class: "list" }, ...items.map((it) => {
      const [ic, tone] = KIND_UI[it.kind] || ["alert", ""];
      return h("li", {},
        h("span", { class: `kind ${tone}` }, icon(ic)),
        h("div", { class: "grow" }, h("strong", { text: it.title }), h("span", { text: `${it.detail} · ${relTime(it.at)}` })),
        h("button", { type: "button", class: "btn soft sm", onclick: () => navigate(it.page, it.page === "tickets" ? "" : it.ref) }, "Buka"));
    }));
  }

  function paint(d) {
    stamp.textContent = `Versi aplikasi: build ${d.build || "tidak diketahui"}`;
    const r = d.revenue;
    const hero = h("section", { class: "hero span-4" },
      h("span", { class: "label", text: "Pendapatan 30 hari" }),
      h("div", { class: "big tnum", text: idr(r.d30.idr) }),
      h("div", { class: "pills" }, h("span", { class: "pill", text: `Hari ini ${idr(r.today.idr)}` }), h("span", { class: "pill", text: `7 hari ${idr(r.d7.idr)}` }),
        r.d30.xtr ? h("span", { class: "pill", text: `${r.d30.xtr.toLocaleString("id-ID")} Stars` }) : null));

    const conv = d.conversion_30d == null ? "Belum ada pesanan" : `Konversi ${(d.conversion_30d * 100).toFixed(0)}% dibayar`;
    const kpis = h("section", { class: "card span-4" }, h("div", { class: "kpis" },
      kpi("Pesanan 30 hari", String(d.orders_30d), conv),
      kpi("Menunggu bayar", String(d.counts.pending_orders), "Belum kedaluwarsa"),
      kpi("Pembeli", String(d.counts.users), "Terdaftar di bot"),
      kpi("Perlu tindakan", String(d.attention_total), d.attention_total ? "Lihat daftar di bawah" : "Tidak ada", d.attention_total > 0)));

    const seg = h("div", { class: "segment", role: "group", "aria-label": "Rentang grafik" },
      ...[14, 30, 60].map((n) => h("button", { type: "button", "aria-pressed": String(n === days), onclick: () => { days = n; load(); } }, `${n} hari`)));
    const chart = h("section", { class: "card span-4" },
      h("div", { class: "row wrap" }, h("div", { class: "stack" }, h("h2", { text: "Pendapatan harian" }), h("p", { class: "muted", text: "Rupiah dari pesanan yang dibayar" })), seg),
      revenueChart(d.series),
      h("div", { class: "legend" }, h("span", {}, h("i"), "Pendapatan IDR")),
      h("p", { class: "sr-only", text: `Total ${days} hari terakhir: ${idr(d.series.reduce((a, x) => a + x.revenue_idr, 0))}` }));

    const attention = h("section", { class: "card span-5" },
      h("div", { class: "row" }, h("h2", { text: "Perlu tindakan" }), d.attention_total ? h("span", { class: "badge bad", text: `${d.attention_total} item` }) : h("span", { class: "badge ok", text: "Bersih" })),
      attentionList(d.attention));

    const top = h("section", { class: "card span-4" }, h("h2", { text: "Produk teratas 30 hari" }),
      d.top_products.length
        ? h("ul", { class: "list" }, ...d.top_products.map((p, i) => h("li", {}, h("span", { class: "rank", text: String(i + 1) }),
          h("div", { class: "grow" }, h("strong", { text: p.name }), h("span", { text: `${p.qty} terjual` })),
          h("strong", { class: "tnum", text: p.currency === "XTR" ? `${p.revenue} Stars` : compactIdr(p.revenue) }))))
        : h("p", { class: "muted", text: "Belum ada penjualan dalam 30 hari terakhir." }));

    const low = h("section", { class: "card span-3" }, h("h2", { text: "Stok menipis" }),
      d.low_stock.length
        ? h("ul", { class: "list" }, ...d.low_stock.map((p) => h("li", {}, h("div", { class: "grow" }, h("strong", { text: p.name }), h("span", { text: p.sku })),
          h("span", { class: `badge ${p.available === 0 ? "bad" : "warn"}`, text: p.available === 0 ? "Habis" : `${p.available} sisa` }))))
        : h("p", { class: "muted", text: "Semua stok aman." }));

    body.replaceChildren(h("div", { class: "grid" }, hero, kpis, chart), h("div", { class: "grid" }, attention, top, low));
    refreshBell(d.attention_total);
  }

  async function load() {
    try {
      const { data } = await get("/overview", { days });
      if (alive) paint(data);
    } catch (e) {
      if (alive) { body.replaceChildren(empty("alert", "Gagal memuat ringkasan", errorMessage(e))); toast(errorMessage(e), "error"); }
    }
  }

  await load();
  timer = setInterval(() => { if (!document.hidden) load(); }, 20000);
  return () => { alive = false; clearInterval(timer); };
}
