import { del, get, post, put } from "../api.js";
import { badge, fmtDateTime, h, icon, relTime } from "../dom.js";
import { busy, closeDrawer, confirmAction, drawerHeader, empty, errorMessage, openDrawer, skeletons, toast } from "../ui.js";

const TICKET_STATUS = { open: ["Terbuka", "warn"], answered: ["Dijawab", "ok"], closed: ["Ditutup", ""] };

export async function render({ view, refreshBell }) {
  const state = { status: "open" };
  let alive = true;
  const ticketHost = h("div", { class: "stack" });
  const kbHost = h("div", { class: "stack" });
  const statusHost = h("div", { class: "stack" });

  async function loadStatus() {
    try {
      const { data: a } = await get("/ai/status");
      if (!alive) return;
      const notes = [];
      if (!a.feature) notes.push(["bad", "Fitur AI mati", "Nyalakan dengan TIER=pro/flagship atau FEATURE_AI=true di variabel server."]);
      if (a.docs === 0 && a.products === 0) notes.push(["bad", "Tidak ada sumber jawaban", "Basis pengetahuan kosong dan belum ada produk aktif, jadi setiap pertanyaan diteruskan ke admin. Tambahkan dokumen FAQ di kanan."]);
      else if (a.docs === 0) notes.push(["warn", "Basis pengetahuan kosong", `Asisten hanya menjawab dari ${a.products} produk aktif (nama, harga, deskripsi). Tambahkan FAQ untuk pertanyaan lain: jam operasional, refund, cara bayar.`]);
      if (a.provider === "extractive") notes.push(["info", "Mode kutipan (tanpa model AI)", "Jawaban berupa kutipan dokumen apa adanya. Untuk jawaban yang lebih natural, set AI_PROVIDER=orchestrated beserta kunci GROQ_API_KEY atau GEMINI_API_KEY."]);
      else if (!a.llm_ready) notes.push(["bad", "Model AI belum siap", "AI_PROVIDER aktif tetapi kunci API tidak terbaca. Cek variabel server."]);
      if (!notes.length) notes.push(["ok", "Asisten AI siap", `${a.docs} dokumen, ${a.chunks} potongan, ${a.products} produk aktif. Penyedia: ${a.provider}.`]);
      statusHost.replaceChildren(...notes.map(([tone, title, text]) => h("div", { class: `inset notice-${tone}`, role: "status" }, h("strong", { text: title }), h("p", { class: "muted", text }))));
    } catch (_) { /* status opsional */ }
  }

  const seg = h("div", { class: "segment", role: "group", "aria-label": "Filter tiket" },
    ...[["open", "Terbuka"], ["all", "Semua"]].map(([v, l]) => h("button", { type: "button", "aria-pressed": String(state.status === v), onclick: () => { state.status = v; seg.querySelectorAll("button").forEach((b, i) => b.setAttribute("aria-pressed", String(["open", "all"][i] === v))); loadTickets(); } }, l)));

  function ticketCard(t) {
    const answer = h("textarea", { class: "input", rows: 3, placeholder: "Tulis jawaban untuk pembeli", "aria-label": `Jawaban untuk tiket ${t.id}` });
    const send = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, async () => {
      const text = answer.value.trim();
      if (text.length < 2) { toast("Jawaban terlalu pendek", "error"); return; }
      const res = await post(`/tickets/${t.id}/answer`, { answer: text });
      toast(res.meta.notified ? "Jawaban terkirim ke pembeli" : "Jawaban tersimpan, tetapi pembeli tidak dapat dihubungi", res.meta.notified ? "info" : "error");
      await loadTickets();
      refreshBell();
    }) }, [icon("send"), "Kirim jawaban"]);
    return h("article", { class: "card" },
      h("div", { class: "row" }, h("strong", { text: `Tiket #${t.id}` }), badge(TICKET_STATUS, t.status)),
      h("p", { class: "muted", text: `${t.buyer.username ? `@${t.buyer.username}` : `ID ${t.buyer.tg_id}`} · ${relTime(t.created_at)}` }),
      h("div", { class: "pre", text: t.question }),
      t.status === "open" ? [answer, h("div", { class: "row end" }, send)] : [h("p", { class: "label-text", text: "Jawaban Anda" }), h("div", { class: "pre", text: t.answer || "-" })]);
  }

  async function loadTickets() {
    try {
      const res = await get("/tickets", { status: state.status, limit: 50 });
      if (!alive) return;
      ticketHost.replaceChildren(...(res.data.length ? res.data.map(ticketCard) : [empty("chat", state.status === "open" ? "Tidak ada pertanyaan terbuka" : "Belum ada tiket", "Pertanyaan yang tidak bisa dijawab asisten AI akan masuk ke sini.")]));
    } catch (e) {
      if (alive) ticketHost.replaceChildren(empty("alert", "Gagal memuat tiket", errorMessage(e)));
    }
  }

  // ---- Basis pengetahuan ----
  async function loadKb() {
    try {
      const { data } = await get("/knowledge");
      if (!alive) return;
      kbHost.replaceChildren(h("section", { class: "card" },
        h("div", { class: "row wrap" }, h("div", { class: "stack" }, h("h2", { text: "Basis pengetahuan asisten AI" }), h("p", { class: "muted", text: "Asisten hanya menjawab dari dokumen ini. Pertanyaan di luar dokumen masuk ke tiket." })),
          h("button", { type: "button", class: "btn", onclick: () => editDoc() }, [icon("plus"), "Dokumen baru"])),
        data.length ? h("ul", { class: "list" }, ...data.map((d) => h("li", {},
          h("span", { class: "kind info" }, icon("book")),
          h("div", { class: "grow" }, h("strong", { text: d.title }), h("span", { text: `${d.chunks} potongan · ${fmtDateTime(d.created_at)}` })),
          h("button", { type: "button", class: "btn soft sm", onclick: () => editDoc(d.id) }, "Buka"),
          h("button", { type: "button", class: "btn danger sm", "aria-label": `Hapus ${d.title}`, onclick: (e) => busy(e.currentTarget, async () => {
            const ok = await confirmAction({ title: `Hapus "${d.title}"?`, message: "Asisten tidak lagi menjawab dari dokumen ini.", confirmLabel: "Hapus", danger: true });
            if (!ok) return;
            await del(`/knowledge/${d.id}`);
            toast("Dokumen dihapus");
            await loadKb();
          }) }, "Hapus"))))
          : h("p", { class: "muted", text: "Belum ada dokumen. Tambahkan FAQ, kebijakan refund, jam operasional, dan sejenisnya." })));
    } catch (e) {
      if (alive) kbHost.replaceChildren(empty("alert", "Gagal memuat basis pengetahuan", errorMessage(e)));
    }
  }

  async function editDoc(id) {
    let doc = { title: "", content: "" };
    if (id) {
      try { doc = (await get(`/knowledge/${id}`)).data; } catch (e) { toast(errorMessage(e), "error"); return; }
    }
    const title = h("input", { class: "input", id: "kb-title", value: doc.title, placeholder: "Contoh: FAQ pembayaran", maxlength: 160 });
    const content = h("textarea", { class: "input", id: "kb-content", rows: 14, placeholder: "Pisahkan topik dengan baris kosong. Satu paragraf = satu jawaban." });
    content.value = doc.content;
    const err = h("p", { class: "error-text", role: "alert", hidden: true });
    const save = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, async () => {
      err.hidden = true;
      try {
        const body = { title: title.value.trim(), content: content.value.trim() };
        if (id) await put(`/knowledge/${id}`, body); else await post("/knowledge", body);
      } catch (ex) { err.textContent = errorMessage(ex); err.hidden = false; return; }
      toast("Dokumen disimpan");
      closeDrawer();
      await loadKb();
    }) }, "Simpan dokumen");
    openDrawer([
      drawerHeader(id ? "Ubah dokumen" : "Dokumen baru"),
      h("div", { class: "field" }, h("label", { for: "kb-title", text: "Judul" }), title, h("p", { class: "help", text: id ? "Mengubah judul tidak membuat dokumen baru." : "Judul yang sama memperbarui dokumen yang ada." })),
      h("div", { class: "field" }, h("label", { for: "kb-content", text: "Isi" }), content, h("p", { class: "help", text: "Minimal 20 karakter." })),
      err, h("div", { class: "row end" }, save),
    ]);
  }

  view.replaceChildren(
    h("div", { class: "page-head" }, h("div", { class: "greeting" }, h("h1", { text: "Tiket AI" }), h("p", { class: "muted", text: "Jawab pertanyaan yang tidak bisa dijawab asisten, dan kelola dokumen yang dibacanya." })), seg),
    statusHost,
    h("div", { class: "grid" }, h("div", { class: "span-7 stack" }, ticketHost), h("div", { class: "span-5 stack" }, kbHost)));
  ticketHost.replaceChildren(...skeletons(2));
  kbHost.replaceChildren(...skeletons(1));
  await Promise.all([loadTickets(), loadKb(), loadStatus()]);
  return () => { alive = false; closeDrawer(true); };
}
