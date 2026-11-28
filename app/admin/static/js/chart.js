import { compactIdr, h, idr, svgEl } from "./dom.js";

let uid = 0;

function niceMax(v) {
  if (v <= 0) return 1;
  const pow = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * pow >= v) return m * pow;
  return 10 * pow;
}

/**
 * Grafik batang SVG: batang bergaris diagonal, tooltip, dapat difokus dengan keyboard.
 * Digambar ulang sesuai lebar wadah sehingga teks sumbu selalu berukuran asli (tidak ikut mengecil).
 */
export function revenueChart(series, { valueKey = "revenue_idr", format = idr, axisFormat = compactIdr } = {}) {
  const wrap = h("div", { class: "chart" });
  const tip = h("div", { class: "tip", role: "presentation" });
  const id = `stripes-${++uid}`;
  let lastWidth = 0;

  function draw() {
    const W = Math.max(280, Math.round(wrap.clientWidth || 600));
    if (W === lastWidth) return;
    lastWidth = W;
    const H = Math.round(Math.max(200, Math.min(260, W * 0.46)));
    const L = 58, R = 6, T = 10, B = 28;
    const plotW = W - L - R, plotH = H - T - B;
    const max = niceMax(Math.max(0, ...series.map((d) => d[valueKey])));
    const svg = svgEl("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": "Grafik pendapatan harian" });
    svg.append(svgEl("defs", {}, svgEl("pattern", { id, width: 7, height: 7, patternUnits: "userSpaceOnUse", patternTransform: "rotate(42)" },
      svgEl("rect", { width: 7, height: 7, fill: "#D9461B" }), svgEl("line", { x1: 0, y1: 0, x2: 0, y2: 7, stroke: "#FF835B", "stroke-width": 2.6 }))));

    for (let i = 0; i <= 4; i++) {
      const y = T + plotH - (plotH * i) / 4;
      svg.append(svgEl("line", { class: "grid-line", x1: L, x2: W - R, y1: y, y2: y }));
      const label = svgEl("text", { class: "axis", x: L - 8, y: y + 4, "text-anchor": "end" });
      label.textContent = axisFormat((max * i) / 4);
      svg.append(label);
    }

    const slot = plotW / series.length;
    const bw = Math.max(5, Math.min(34, slot * 0.62));
    const labelEvery = Math.max(1, Math.ceil(series.length / Math.max(2, Math.floor(plotW / 56))));

    series.forEach((d, i) => {
      const value = d[valueKey];
      const bh = value > 0 ? Math.max(3, (value / max) * plotH) : 0;
      const x = L + slot * i + (slot - bw) / 2;
      const date = new Date(`${d.date}T00:00:00`);
      const label = date.toLocaleDateString("id-ID", { day: "numeric", month: "short" });
      if (i % labelEvery === 0) {
        const tx = svgEl("text", { class: "axis", x: x + bw / 2, y: H - 8, "text-anchor": "middle" });
        tx.textContent = label;
        svg.append(tx);
      }
      const summary = `${label}: ${format(value)}, ${d.paid_orders} pesanan dibayar dari ${d.orders} pesanan baru`;
      const bar = svgEl("rect", {
        class: "bar", x, y: T + plotH - (bh || 2), width: bw, height: bh || 2, rx: 4,
        fill: bh ? `url(#${id})` : "var(--stripe-b)", tabindex: 0, role: "img", "aria-label": summary,
      });
      const show = () => {
        const box = wrap.getBoundingClientRect();
        const r = bar.getBoundingClientRect();
        tip.replaceChildren(h("strong", { text: label }), h("div", { text: format(value) }), h("div", { text: `${d.paid_orders} dibayar / ${d.orders} baru` }));
        tip.style.left = `${r.left - box.left + r.width / 2}px`;
        tip.style.top = `${r.top - box.top}px`;
        tip.dataset.show = "true";
      };
      const hide = () => { tip.dataset.show = "false"; };
      bar.addEventListener("pointerenter", show);
      bar.addEventListener("pointerleave", hide);
      bar.addEventListener("focus", show);
      bar.addEventListener("blur", hide);
      svg.append(bar);
    });
    wrap.replaceChildren(svg, tip);
  }

  if ("ResizeObserver" in window) new ResizeObserver(draw).observe(wrap);
  else requestAnimationFrame(draw);
  return wrap;
}
