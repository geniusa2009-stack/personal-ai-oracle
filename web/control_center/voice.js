"use strict";
// Voice workspace. The microphone is opened only by an explicit press, only when voice settings allow it,
// and is released on release, on leaving the workspace and on closing the page.
Object.assign(T.en, { voice:"Voice", talk:"Hold to talk", listening:"Listening…", wake_start:"Start wake-word listening",
  wake_stop:"Stop listening", stop_speaking:"Stop speaking", clear:"Clear conversation", type:"Or type a command",
  send:"Send", you:"You", oracle:"Oracle", run_it:"Confirm", voice_settings:"Voice settings", mic_enabled:"Allow the microphone",
  wake_word_enabled:"Allow wake-word listening (keeps the microphone open while on)", wake_phrase:"Wake phrase",
  model:"Recognition model", spoken:"Spoken language", auto:"Detect automatically", speak_replies:"Speak replies",
  voice_en:"English voice", voice_ar:"Arabic voice", allow_external_ai:"Allow my spoken words to go to an outside AI service",
  idle_unload_seconds:"Free the model after this many idle seconds", input_device:"Microphone", output_device:"Speaker",
  system_default:"System default", fallback_voice:"Used the system voice", models:"Models", mic_off:"The microphone is off. Turn it on in voice settings below.",
  not_ready:"Speech recognition is not set up yet", free_memory:"Free memory", size:"Download", ram:"Memory (* estimate)", auto_model:"Automatic", allow_fallback:"Use the small model when memory is short", in_use:"would use",
  license:"License", state:"State", ready:"ready" });
Object.assign(T.ar, { voice:"الصوت", talk:"اضغط واتكلم", listening:"بسمعك…", wake_start:"ابدأ الاستماع لكلمة التنبيه",
  wake_stop:"وقّف الاستماع", stop_speaking:"اسكت", clear:"امسح المحادثة", type:"أو اكتب أمر", send:"أرسل", you:"أنت",
  oracle:"أوراكل", run_it:"تأكيد", voice_settings:"إعدادات الصوت", mic_enabled:"اسمح بالميكروفون",
  wake_word_enabled:"اسمح بكلمة التنبيه (الميكروفون بيفضل مفتوح وهي شغالة)", wake_phrase:"كلمة التنبيه",
  model:"نموذج التعرف", spoken:"لغة الكلام", auto:"اكتشاف تلقائي", speak_replies:"انطق الردود", voice_en:"الصوت الإنجليزي",
  voice_ar:"الصوت العربي", allow_external_ai:"اسمح إن كلامي يتبعت لخدمة ذكاء اصطناعي خارجية",
  idle_unload_seconds:"فضّي النموذج بعد كام ثانية خمول", input_device:"الميكروفون", output_device:"السماعة",
  system_default:"الافتراضي", fallback_voice:"استخدمت صوت النظام", models:"النماذج", mic_off:"الميكروفون مقفول. افتحه من إعدادات الصوت تحت.",
  not_ready:"التعرف على الكلام لسه مش متجهز", free_memory:"الذاكرة المتاحة", size:"حجم التحميل", ram:"الذاكرة (* تقديري)", auto_model:"تلقائي", allow_fallback:"استخدم النموذج الصغير لما الذاكرة تقل", in_use:"هيستخدم",
  license:"الرخصة", state:"الحالة", ready:"جاهز" });

// Set in the Voice Studio; this form passes them through unchanged.
const CLONE_KEYS = ["voice_mode", "voice_profile", "accept_noncommercial_license", "clone_speed_percent", "clone_steps",
  "clone_guidance_tenths"];

const Voice = (() => {
  let panel = null, panelLang = "", info = null, capture = null, player = null, session = "", queue = Promise.resolve();

  const note = (text) => { $("#notice").textContent = text; };
  const part = (name) => panel && panel.querySelector(`[data-part="${name}"]`);
  const fail = (e) => note(`${t("failed")}: ${e.message}`);

  async function post(path, body, type) {
    const res = await fetch("/api/voice/" + path, { method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": type || "application/json" }, body });
    if (res.status === 401) { signedOut(); throw new Error("401"); }
    if (!res.ok) throw new Error((await res.json()).detail || String(res.status));
    return res;
  }
  const json = async (path, data) => (await post(path, JSON.stringify(data || {}))).json();

  function hush() {
    if (player) { player.pause(); URL.revokeObjectURL(player.src); player = null; }
  }

  async function say(text) {
    if (!info.settings.speak_replies || !info.status.synthesis) return;
    const res = await post("speak", JSON.stringify({ text }));
    const why = res.headers.get("X-Oracle-Voice-Fallback");
    if (why) note(`${t("fallback_voice")}: ${why}`);
    const blob = await res.blob();
    hush();
    player = new Audio(URL.createObjectURL(blob));
    const out = localStorage.getItem("voice.output");
    if (out && player.setSinkId) await player.setSinkId(out).catch(() => {});
    await player.play().catch(() => {});
  }

  function line(who, text, confirm) {
    const box = el("div", { class: "card" }, el("div", { class: "meta" }, t(who)), el("div", { class: "text", dir: "auto" }, text));
    if (confirm) {
      const button = el("button", { type: "button", onclick: async () => {
        button.disabled = true;
        try { show(await json("confirm", { id: confirm.id })); } catch (e) { fail(e); }
      } }, `${t("run_it")}: ${confirm.value}`);
      box.append(el("div", { class: "row" }, button));
    }
    part("log").prepend(box);
  }

  async function show(reply, heard) {
    if (!panel) return;
    if (reply.intent === "interrupt") hush();
    line("oracle", reply.text, reply.confirm);
    if (heard) line("you", heard);             // newest exchange on top, question above its answer
    if (reply.intent !== "interrupt" && reply.intent !== "empty") await say(reply.text).catch(fail);
  }

  function release() {
    if (!capture) return;
    capture.stream.getTracks().forEach((track) => track.stop());
    capture.context.close();
    capture = null;
    if (panel) { part("talk").removeAttribute("aria-pressed"); part("wake").textContent = t("wake_start"); part("partial").textContent = ""; }
  }

  async function open(mode) {
    if (capture) return false;
    if (!info.settings.mic_enabled) { note(t("mic_off")); return false; }
    hush();                                      // speaking over Oracle always stops it
    const mine = capture = { stream: { getTracks: () => [] }, context: { close() {} }, mode, done: false };
    try {
      session = (await json("listen", { mode })).session;
      const device = localStorage.getItem("voice.input");
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true,
        noiseSuppression: true, ...(device ? { deviceId: { exact: device } } : {}) } });
      if (capture !== mine) { stream.getTracks().forEach((track) => track.stop()); return false; }  // released meanwhile
      const context = new AudioContext();
      mine.stream = stream; mine.context = context;
      await context.resume();                     // it starts suspended when the permission prompt took the gesture
      await context.audioWorklet.addModule("/voice-capture.js");
      const node = new AudioWorkletNode(context, "oracle-capture");
      context.createMediaStreamSource(stream).connect(node);
      const id = session;
      node.port.onmessage = (e) => {
        queue = queue.then(async () => {
          if (capture !== mine) return;
          const out = await (await post("audio/" + id, e.data, "application/octet-stream")).json();
          if (out.speaking) hush();
          if (out.partial) part("partial").textContent = out.partial;
          for (const reply of out.replies || []) await show(reply, reply.heard);
        }).catch((err) => { if (capture === mine) { release(); fail(err); } });
      };
      part("partial").textContent = t("listening");
      listDevices();                             // labels are only visible once access has been granted
      return true;
    } catch (e) { release(); fail(e); return false; }
  }

  async function talkStart() {
    if (capture && capture.mode === "wake") release();
    if (await open("ptt")) part("talk").setAttribute("aria-pressed", "true");
  }

  async function talkEnd() {
    if (!capture || capture.mode !== "ptt") return;
    const mine = capture;
    mine.stream.getTracks().forEach((track) => track.stop());      // microphone off the moment the button is released
    await queue;
    if (capture !== mine) return;
    release();
    try {
      const out = await json("stop/" + session);
      await show(out.reply, out.heard);
    } catch (e) { fail(e); }
  }

  async function wake() {
    if (capture && capture.mode === "wake") { release(); json("interrupt").catch(() => {}); return; }
    if (await open("wake")) part("wake").textContent = t("wake_stop");
  }

  async function listDevices() {
    if (!navigator.mediaDevices || !panel) return;
    const all = await navigator.mediaDevices.enumerateDevices();
    for (const [name, kind, key] of [["input", "audioinput", "voice.input"], ["output", "audiooutput", "voice.output"]]) {
      const found = all.filter((d) => d.kind === kind && d.deviceId && d.deviceId !== "default");
      const select = part(name);
      select.replaceChildren(el("option", { value: "" }, t("system_default")),
        ...found.map((d, i) => el("option", { value: d.deviceId }, d.label || `${t(name + "_device")} ${i + 1}`)));
      select.value = localStorage.getItem(key) || "";
    }
  }

  function form() {
    const s = info.settings;
    const check = (key) => { const i = el("input", { type: "checkbox", name: key }); i.checked = s[key];
      return el("label", { class: "check" }, i, t(key)); };
    const text = (key, type) => { const i = el("input", { type, name: key }); i.value = s[key]; return el("label", {}, t(key), i); };
    const pick = (key, label, options) => { const c = el("select", { name: key }, ...options.map(([v, l]) => el("option", { value: v }, l)));
      c.value = s[key]; return el("label", {}, t(label), c); };
    const node = el("form", { class: "card prefs" }, el("h2", {}, t("voice_settings")), check("mic_enabled"),
      check("wake_word_enabled"), text("wake_phrase", "text"),
      pick("model", "model", [["auto", t("auto_model")], ...info.status.models.map((m) => [m.key, m.key])]), check("allow_fallback"),
      pick("language", "spoken", [["auto", t("auto")], ["ar", "العربية"], ["en", "English"]]), check("speak_replies"),
      text("voice_en", "text"), text("voice_ar", "text"), check("allow_external_ai"), text("idle_unload_seconds", "number"),
      el("button", { type: "submit" }, t("save")));
    node.addEventListener("submit", async (e) => {
      e.preventDefault();
      const f = node.elements;
      try {
        release();
        await json("settings", { mic_enabled: f.mic_enabled.checked, wake_word_enabled: f.wake_word_enabled.checked,
          wake_phrase: f.wake_phrase.value.trim(), model: f.model.value, allow_fallback: f.allow_fallback.checked, language: f.language.value,
          speak_replies: f.speak_replies.checked, voice_en: f.voice_en.value.trim(), voice_ar: f.voice_ar.value.trim(),
          allow_external_ai: f.allow_external_ai.checked, idle_unload_seconds: Number(f.idle_unload_seconds.value),
          ...Object.fromEntries(CLONE_KEYS.map((k) => [k, info.settings[k]])) });
        await refresh(); note(`${t("done")} ✓`);
      } catch (err) { fail(err); }
    });
    return node;
  }

  function status() {
    const warning = !info.settings.mic_enabled ? t("mic_off") : info.status.problem ? `${t("not_ready")}: ${info.status.problem}` : "";
    part("status").textContent = warning;
    part("wake").hidden = !info.settings.wake_word_enabled;
    part("memory").textContent = `${t("free_memory")}: ${info.status.available_mb} MB · ${t("in_use")}: ${info.status.selected || "—"}`;
    part("models").replaceChildren(table(info.status.models.map((m) => ({ model: m.key, size: m.download_mb + " MB",
      ram: m.ram_mb + " MB" + (m.ram_measured ? "" : " *"), license: m.license, state: m.ready ? t("ready") : m.reason })),
      ["model", "size", "ram", "license", "state"]));
  }

  async function refresh() {
    info = await api("voice");
    part("form").replaceChildren(form());
    status();
  }

  function build() {
    const talk = el("button", { type: "button", class: "talk", "data-part": "talk" }, t("talk"));
    talk.addEventListener("pointerdown", (e) => { talk.setPointerCapture(e.pointerId); talkStart(); });
    talk.addEventListener("pointerup", talkEnd);
    talk.addEventListener("pointercancel", talkEnd);
    talk.addEventListener("keydown", (e) => { if ((e.key === " " || e.key === "Enter") && !e.repeat) { e.preventDefault(); talkStart(); } });
    talk.addEventListener("keyup", (e) => { if (e.key === " " || e.key === "Enter") talkEnd(); });
    const words = el("input", { type: "text", dir: "auto", "aria-label": t("type"), placeholder: t("type") });
    const typed = el("form", { class: "row typed" }, words, el("button", { type: "submit" }, t("send")));
    typed.addEventListener("submit", async (e) => {
      e.preventDefault();
      const text = words.value.trim();
      if (!text) return;
      words.value = "";
      hush();
      try { await show(await json("command", { text }), text); } catch (err) { fail(err); }
    });
    const device = (name, key) => {
      const select = el("select", { "data-part": name });
      select.addEventListener("change", () => { localStorage.setItem(key, select.value); release(); });
      return el("label", {}, t(name + "_device"), select);
    };
    return el("div", {},
      el("p", { class: "bad", "data-part": "status", role: "status" }),
      el("div", { class: "row" }, talk,
        el("button", { type: "button", "data-part": "wake", onclick: wake }, t("wake_start")),
        el("button", { type: "button", onclick: () => { hush(); json("interrupt").catch(fail); } }, t("stop_speaking")),
        el("button", { type: "button", onclick: async () => {
          release(); hush();
          try { await json("reset"); part("log").replaceChildren(); } catch (e) { fail(e); } } }, t("clear"))),
      el("p", { class: "meta", dir: "auto", "data-part": "partial", "aria-live": "polite" }),
      typed,
      el("div", { "data-part": "log", "aria-live": "polite" }),
      el("div", { class: "card prefs" }, device("input", "voice.input"), device("output", "voice.output")),
      el("div", { "data-part": "form" }),
      el("h2", {}, t("models")), el("p", { class: "meta", "data-part": "memory" }), el("div", { "data-part": "models" }));
  }

  // The panel is kept between background refreshes so a conversation or a half-edited form is never wiped.
  async function content() {
    if (!panel || panelLang !== lang) {
      release();
      panel = build(); panelLang = lang;
      await refresh();
      await listDevices();
    }
    return { data: { panel: lang }, nodes: [panel] };
  }

  function leave() { release(); hush(); }
  addEventListener("pagehide", leave);
  return { content, leave };
})();
