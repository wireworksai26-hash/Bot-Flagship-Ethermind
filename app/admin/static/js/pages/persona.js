import { get, post, put } from "../api.js";
import { h, icon } from "../dom.js";
import { busy, confirmAction, empty, errorMessage, skeletons, toast } from "../ui.js";

const FORMALITY = [["formal", "Formal"], ["santai_profesional", "Santai profesional"], ["akrab", "Akrab"]];
const LENGTH = [["singkat", "Singkat (1 sampai 2 kalimat)"], ["sedang", "Sedang (2 sampai 4 kalimat)"]];
const EMOJI = [["tidak", "Tanpa emoji"], ["sedikit", "Boleh sedikit"]];
const HUMANIZE = [
  ["variasi_ritme", "Variasi ritme kalimat", "Campur kalimat pendek dan panjang supaya tidak monoton."],
  ["bahasa_natural", "Bahasa lisan yang wajar", "Boleh \"nggak\" atau \"bisa banget\" sesuai formalitas, dan sesekali kalimat tanya."],
  ["analogi_konkret", "Analogi sehari-hari", "Menjelaskan dengan contoh konkret, bukan teori."],
  ["tawarkan_bantuan", "Tawarkan bantuan lanjutan", "Menutup dengan satu tawaran bantuan yang singkat."],
];
const MODE = { llm: ["Dijawab AI", "ok"], extractive: ["Kutipan dokumen", "warn"], handoff: ["Diteruskan ke admin", "info"] };
const lines = (text) => text.split("\n").map((l) => l.trim()).filter(Boolean);

export async function render({ view }) {
  let alive = true;
  view.replaceChildren(h("div", { class: "greeting" }, h("h1", { text: "Persona asisten AI" }), h("p", { class: "muted", text: "Atur cara asisten berbicara: nama, nada, batasan, dan kapan harus menyerahkan ke admin." })), h("div", { class: "stack" }, ...skeletons(3)));

  let data;
  try {
    data = (await get("/persona")).data;
  } catch (e) {
    view.replaceChildren(empty("alert", "Gagal memuat persona", errorMessage(e)));
    return;
  }
  if (!alive) return;

  let saved = JSON.stringify(data.persona);
  let presets = data.presets;
  const ctl = {};

  // ---- Pembantu pembuat kolom ----
  const field = (id, label, control, help) => h("div", { class: "field" }, h("label", { for: id, text: label }), control, help ? h("p", { class: "help", text: help }) : null);
  const text = (id, max, placeholder) => h("input", { class: "input", id, type: "text", maxlength: max, autocomplete: "off", placeholder: placeholder || "" });
  const area = (id, rows, placeholder) => h("textarea", { class: "input", id, rows, placeholder: placeholder || "" });
  const select = (id, options) => h("select", { class: "input", id }, ...options.map(([v, l]) => h("option", { value: v, text: l })));

  ctl.name = text("pr-name", 40, "Contoh: Mira");
  ctl.role = text("pr-role", 120, "Contoh: Asisten layanan pelanggan yang ramah");
  ctl.audience = text("pr-audience", 160, "Siapa yang biasanya bertanya?");
  ctl.address = text("pr-address", 20, "Kak, Bapak/Ibu, Anda");
  ctl.formality = select("pr-formality", FORMALITY);
  ctl.length = select("pr-length", LENGTH);
  ctl.emoji = select("pr-emoji", EMOJI);
  ctl.vocabulary = area("pr-vocab", 4, "Satu per baris. Contoh:\nbisa banget\nsiap dibantu");
  ctl.forbidden = area("pr-forbidden", 5, "Satu per baris. Contoh:\nTentu saja!\nSemoga membantu!");
  ctl.scope = area("pr-scope", 3, "Topik yang boleh dijawab asisten");
  ctl.escalation = area("pr-escalation", 5, "Satu per baris. Contoh:\nkomplain\nbicara dengan admin");
  ctl.handoff_text = area("pr-handoff", 3, "Teks yang dikirim saat pertanyaan diteruskan ke admin");
  ctl.humanize = Object.fromEntries(HUMANIZE.map(([k]) => [k, h("input", { type: "checkbox", id: `pr-h-${k}` })]));

  const examplesHost = h("div", { class: "stack" });
  let examples = [];

  function drawExamples() {
    examplesHost.replaceChildren(...examples.map((ex, i) => {
      const user = h("input", { class: "input", type: "text", maxlength: 200, value: ex.user, "aria-label": `Contoh ${i + 1}: pertanyaan pelanggan`, placeholder: "Pertanyaan pelanggan" });
      const bot = h("textarea", { class: "input", rows: 3, maxlength: 400, "aria-label": `Contoh ${i + 1}: jawaban ideal`, placeholder: "Jawaban ideal dengan gaya yang Anda mau" });
      bot.value = ex.assistant;
      user.addEventListener("input", () => { ex.user = user.value; touch(); });
      bot.addEventListener("input", () => { ex.assistant = bot.value; touch(); });
      return h("div", { class: "example" },
        h("div", { class: "row" }, h("strong", { text: `Contoh ${i + 1}` }),
          h("button", { type: "button", class: "btn soft sm", "aria-label": `Hapus contoh ${i + 1}`, onclick: () => { examples.splice(i, 1); drawExamples(); touch(); } }, [icon("x"), "Hapus"])),
        user, bot);
    }));
    addExample.hidden = examples.length >= 3;
  }
  const addExample = h("button", { type: "button", class: "btn soft sm", onclick: () => { if (examples.length >= 3) return; examples.push({ user: "", assistant: "" }); drawExamples(); touch(); } }, [icon("plus"), "Tambah contoh"]);

  // ---- Baca dan tulis form ----
  function fill(p) {
    for (const k of ["name", "role", "audience", "address", "formality", "length", "emoji", "scope", "handoff_text"]) ctl[k].value = p[k];
    for (const k of ["vocabulary", "forbidden", "escalation"]) ctl[k].value = p[k].join("\n");
    for (const [k, box] of Object.entries(ctl.humanize)) box.checked = p.humanize.includes(k);
    examples = p.examples.map((e) => ({ ...e }));
    drawExamples();
    markPreset(p.preset);
  }

  function collect() {
    const p = {
      preset: "kustom",
      name: ctl.name.value.trim(), role: ctl.role.value.trim(), audience: ctl.audience.value.trim(), address: ctl.address.value.trim(),
      formality: ctl.formality.value, length: ctl.length.value, emoji: ctl.emoji.value,
      humanize: Object.entries(ctl.humanize).filter(([, b]) => b.checked).map(([k]) => k),
      vocabulary: lines(ctl.vocabulary.value), forbidden: lines(ctl.forbidden.value),
      scope: ctl.scope.value.trim(), escalation: lines(ctl.escalation.value), handoff_text: ctl.handoff_text.value.trim(),
      examples: examples.filter((e) => e.user.trim() || e.assistant.trim()).map((e) => ({ user: e.user.trim(), assistant: e.assistant.trim() })),
    };
    for (const [key, preset] of Object.entries(presets)) {
      if (JSON.stringify({ ...preset.persona, preset: "kustom" }) === JSON.stringify(p)) p.preset = key;
    }
    return p;
  }

  // ---- Preset ----
  const presetBar = h("div", { class: "chips", role: "group", "aria-label": "Pilih gaya dasar" });
  function drawPresets() {
    presetBar.replaceChildren(...Object.entries(presets).map(([key, pr]) => h("button", { type: "button", "data-preset": key, "aria-pressed": "false", title: pr.description, onclick: () => {
      fill(pr.persona);
      touch();
      toast(`Gaya "${pr.label}" diterapkan. Simpan bila sudah cocok.`);
    } }, pr.label)));
  }
  function markPreset(current) {
    presetBar.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.preset === current)));
    presetNote.textContent = presets[current] ? presets[current].description : "Gaya kustom: Anda sudah mengubah pengaturan dari gaya dasar.";
  }
  const presetNote = h("p", { class: "help" });
  drawPresets();

  // ---- Status simpan ----
  const status = h("span", { class: "muted", role: "status" });
  const saveBtn = h("button", { type: "button", class: "btn accent", onclick: (e) => busy(e.currentTarget, save) }, [icon("check"), "Simpan persona"]);
  const resetBtn = h("button", { type: "button", class: "btn soft", onclick: (e) => busy(e.currentTarget, reset) }, "Kembalikan bawaan");

  function touch() {
    const cur = collect();
    markPreset(cur.preset);
    const dirty = JSON.stringify(cur) !== saved;
    status.textContent = dirty ? "Ada perubahan yang belum disimpan" : "Tersimpan";
    saveBtn.disabled = !dirty;
  }

  async function save() {
    try {
      const res = await put("/persona", collect());
      applySaved(res.data);
      toast("Persona disimpan. Berlaku untuk pertanyaan berikutnya.");
    } catch (e) {
      toast(errorMessage(e), "error");
    }
  }

  async function reset() {
    const ok = await confirmAction({ title: "Kembalikan persona bawaan?", message: "Pengaturan persona Anda akan diganti gaya Ramah bawaan.", confirmLabel: "Kembalikan", danger: true });
    if (!ok) return;
    try {
      const res = await post("/persona/reset");
      applySaved(res.data);
      toast("Persona dikembalikan ke bawaan");
    } catch (e) {
      toast(errorMessage(e), "error");
    }
  }

  function applySaved(d) {
    data = d;
    presets = d.presets;
    saved = JSON.stringify(d.persona);
    fill(d.persona);
    promptBox.textContent = d.prompt;
    touch();
  }

  // ---- Uji coba ----
  const question = h("input", { class: "input", id: "pr-question", type: "text", maxlength: 500, autocomplete: "off", placeholder: "Contoh: Jam buka toko kapan?" });
  const resultHost = h("div", { class: "stack" });
  const promptBox = h("pre", { class: "prompt" });
  promptBox.textContent = data.prompt;

  async function tryIt() {
    const q = question.value.trim();
    if (q.length < 3) { toast("Tulis pertanyaan uji minimal 3 karakter", "error"); return; }
    try {
      const { data: r } = await post("/persona/preview", { question: q, persona: collect() });
      if (!alive) return;
      const [label, tone] = MODE[r.mode] || [r.mode, ""];
      resultHost.replaceChildren(h("div", { class: "result" },
        h("div", { class: "row" }, h("span", { class: `badge ${tone}`.trim(), text: label }), r.source ? h("span", { class: "muted", text: `Sumber: ${r.source}` }) : null),
        h("div", { class: "pre", text: r.answer }),
        h("p", { class: "help", text: r.reason })));
      promptBox.textContent = r.prompt;
    } catch (e) {
      toast(errorMessage(e), "error");
    }
  }
  const tryBtn = h("button", { type: "button", class: "btn", onclick: (e) => busy(e.currentTarget, tryIt) }, [icon("send"), "Coba jawab"]);
  question.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); tryBtn.click(); } });

  // ---- Susun halaman ----
  const checks = h("div", { class: "stack" }, ...HUMANIZE.map(([k, label, help]) => h("label", { class: "check", for: `pr-h-${k}` }, ctl.humanize[k], h("span", {}, h("strong", { text: label }), h("br"), h("span", { class: "help", text: help })))));
  const warn = data.llm_active ? null : h("div", { class: "notice" }, icon("alert"),
    h("p", { text: "Model AI belum aktif (AI_PROVIDER masih extractive), jadi persona belum memengaruhi jawaban. Uji coba di sini memakai kutipan dokumen. Aktifkan lewat AI_PROVIDER di pengaturan server." }));

  const form = h("div", { class: "stack" },
    h("section", { class: "card" }, h("h2", { text: "Gaya dasar" }), presetBar, presetNote),
    h("section", { class: "card" }, h("h2", { text: "Identitas" }), h("div", { class: "form-grid" },
      field("pr-name", "Nama asisten", ctl.name), field("pr-address", "Sapaan untuk pelanggan", ctl.address, "Mis. Kak, Bapak/Ibu, atau Anda."),
      h("div", { class: "full" }, field("pr-role", "Peran", ctl.role)), h("div", { class: "full" }, field("pr-audience", "Siapa pelanggan Anda", ctl.audience)))),
    h("section", { class: "card" }, h("h2", { text: "Gaya bicara" }), h("div", { class: "form-grid" },
      field("pr-formality", "Formalitas", ctl.formality), field("pr-length", "Panjang jawaban", ctl.length), field("pr-emoji", "Emoji", ctl.emoji)),
      h("p", { class: "label-text", text: "Agar terdengar lebih manusiawi" }), checks),
    h("section", { class: "card" }, h("h2", { text: "Pilihan kata" }),
      field("pr-vocab", "Kosakata yang disukai", ctl.vocabulary, "Opsional, satu per baris."),
      field("pr-forbidden", "Frasa yang dilarang", ctl.forbidden, "Kalimat klise yang terdengar seperti robot. Satu per baris.")),
    h("section", { class: "card" }, h("h2", { text: "Batasan dan serah terima ke admin" }),
      field("pr-scope", "Topik yang boleh dijawab", ctl.scope),
      field("pr-escalation", "Kata pemicu serah terima", ctl.escalation, "Bila pelanggan menulis salah satu frasa ini, pertanyaan langsung diteruskan ke admin tanpa dijawab AI."),
      field("pr-handoff", "Teks saat diteruskan ke admin", ctl.handoff_text)),
    h("section", { class: "card" }, h("h2", { text: "Contoh jawaban ideal" }),
      h("p", { class: "help", text: "Maksimal 3. AI hanya meniru nada dan ritmenya. Fakta tetap diambil dari dokumen Anda." }), examplesHost, h("div", { class: "row" }, addExample)));

  const side = h("aside", { class: "stack sticky" },
    h("section", { class: "card" }, h("h2", { text: "Uji coba" }),
      h("p", { class: "help", text: "Memakai pengaturan yang sedang Anda ubah, belum perlu disimpan. Tidak membuat tiket." }),
      field("pr-question", "Pertanyaan pelanggan", question), h("div", { class: "row end" }, tryBtn), resultHost),
    h("details", { class: "card" }, h("summary", { text: "Lihat instruksi yang dikirim ke AI" }), promptBox));

  const bar = h("div", { class: "savebar" }, status, h("div", { class: "actions" }, resetBtn, saveBtn));

  view.replaceChildren(
    h("div", { class: "greeting" }, h("h1", { text: "Persona asisten AI" }), h("p", { class: "muted", text: "Atur cara asisten berbicara: nama, nada, batasan, dan kapan harus menyerahkan ke admin." })),
    warn,
    h("div", { class: "grid" }, h("div", { class: "span-7" }, form), h("div", { class: "span-5" }, side)),
    bar);

  fill(data.persona);
  form.addEventListener("input", touch);
  form.addEventListener("change", touch);
  touch();

  return () => { alive = false; };
}
