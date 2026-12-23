"use strict";
// Voice Studio: record or upload your own voice, review it, choose it, delete it. Recordings go only to this Mac.
Object.assign(T.en, { studio:"Voice Studio", own_voice:"This is my own voice, and I want Oracle to copy it",
  consent_read:"To create a profile, record yourself reading this sentence", profile_name:"Profile name",
  record:"Record", stop_record:"Stop recording", upload:"Or upload an audio file", create_profile:"Create profile",
  add_sample:"Add sample", sample_text:"What the recording says (empty = recognise it)", recorded:"Ready",
  reference:"Reference for cloning", use_reference:"Use as reference", delete_sample:"Delete sample",
  delete_profile:"Delete profile and samples", delete_all:"Delete all voice data", sure:"Press again to delete",
  voice_choice:"Oracle speaks with", system_voice:"the system voice", my_voice:"my voice", speed:"Speed (%)",
  steps:"Quality steps (more is slower)", guidance:"Closeness to the reference (10-40)", accept:"I accept these non-commercial terms",
  save_voice:"Save voice choice", try_text:"Text to speak", play:"Play", export:"Export AI-labelled file",
  no_tune:"Pitch and emotion controls are not offered by this engine. Tags such as [laughter] or [sigh] work in the text." });
Object.assign(T.ar, { studio:"استوديو الصوت", own_voice:"ده صوتي أنا، وعايز أوراكل يعمل نسخة منه",
  consent_read:"علشان تعمل ملف صوت، سجل نفسك وانت بتقرا الجملة دي", profile_name:"اسم الملف", record:"سجل",
  stop_record:"وقف التسجيل", upload:"أو ارفع ملف صوت", create_profile:"اعمل ملف الصوت", add_sample:"ضيف عينة",
  sample_text:"الكلام اللي في التسجيل (فاضي = يتعرف عليه)", recorded:"جاهز", reference:"المرجع للنسخ",
  use_reference:"استخدمه كمرجع", delete_sample:"امسح العينة", delete_profile:"امسح الملف وعيناته",
  delete_all:"امسح كل بيانات الصوت", sure:"اضغط تاني للمسح", voice_choice:"أوراكل يتكلم بـ", system_voice:"صوت النظام",
  my_voice:"صوتي", speed:"السرعة (%)", steps:"خطوات الجودة (أكتر = أبطأ)", guidance:"القرب من المرجع (10-40)",
  accept:"أوافق على شروط الاستخدام غير التجاري", save_voice:"احفظ اختيار الصوت", try_text:"النص المطلوب نطقه",
  play:"شغل", export:"صدّر ملف عليه علامة ذكاء اصطناعي",
  no_tune:"المحرك ده مفيهوش تحكم في الطبقة أو المشاعر. علامات زي [laughter] أو [sigh] بتشتغل في النص." });

const Studio = (() => {
  const RATE = 24000, LIMIT = 30;
  let panel = null, panelLang = "", info = null, recorder = null, take = null, player = null;
  const note = (text) => { $("#notice").textContent = text; };
  const fail = (e) => note(`${t("failed")}: ${e.message}`);

  async function post(path, data) {
    const res = await fetch("/api/" + path, { method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: JSON.stringify(data) });
    if (res.status === 401) { signedOut(); throw new Error("401"); }
    if (!res.ok && res.status !== 202) throw new Error((await res.json()).detail || String(res.status));
    return res;
  }

  function wav(chunks) {                                    // PCM16 chunks -> base64 WAV
    const size = chunks.reduce((n, c) => n + c.byteLength, 0), bytes = new Uint8Array(44 + size), v = new DataView(bytes.buffer);
    const tag = (at, s) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
    tag(0, "RIFF"); v.setUint32(4, 36 + size, true); tag(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true);
    v.setUint16(22, 1, true); v.setUint32(24, RATE, true); v.setUint32(28, RATE * 2, true); v.setUint16(32, 2, true);
    v.setUint16(34, 16, true); tag(36, "data"); v.setUint32(40, size, true);
    let at = 44;
    for (const c of chunks) { bytes.set(new Uint8Array(c), at); at += c.byteLength; }
    let text = "";
    for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(text);
  }

  async function fromFile(file) {                           // whatever the browser can decode becomes 24 kHz mono
    const context = new AudioContext();
    try {
      const audio = await context.decodeAudioData(await file.arrayBuffer());
      if (audio.duration > LIMIT) throw new Error(`> ${LIMIT}s`);
      const offline = new OfflineAudioContext(1, Math.ceil(audio.duration * RATE), RATE), source = offline.createBufferSource();
      source.buffer = audio; source.connect(offline.destination); source.start();
      const data = (await offline.startRendering()).getChannelData(0);
      return wav([Int16Array.from(data, (x) => Math.max(-1, Math.min(1, x)) * 0x7fff).buffer]);
    } finally { context.close(); }
  }

  function release() {
    if (!recorder) return;
    const done = recorder;
    recorder = null;
    clearTimeout(done.timer);
    done.stream.getTracks().forEach((track) => track.stop());
    done.context.close();
    done.button.textContent = t("record");
    if (done.chunks.length) take = wav(done.chunks);
  }

  async function record(button, status) {
    if (recorder) { release(); status.textContent = take ? t("recorded") : ""; return; }
    const voice = await api("voice");
    if (!voice.settings.mic_enabled) { note(t("mic_off")); return; }
    take = null;
    const device = localStorage.getItem("voice.input");
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: false,
      noiseSuppression: false, autoGainControl: false, ...(device ? { deviceId: { exact: device } } : {}) } });
    const context = new AudioContext();
    const mine = recorder = { stream, context, button, chunks: [] };
    await context.resume();
    await context.audioWorklet.addModule("/voice-capture.js");
    const node = new AudioWorkletNode(context, "oracle-capture", { processorOptions: { rate: RATE } });
    context.createMediaStreamSource(stream).connect(node);
    node.port.onmessage = (e) => { if (recorder === mine) mine.chunks.push(e.data); };
    mine.timer = setTimeout(() => { release(); status.textContent = t("recorded"); }, LIMIT * 1000);
    button.textContent = t("stop_record"); status.textContent = t("listening");
  }

  // Record or upload, confirm ownership, then run ``submit`` with the base64 WAV.
  function capture(label, fields, submit) {
    const status = el("span", { class: "meta" });
    const button = el("button", { type: "button", onclick: () => record(button, status).catch(fail) }, t("record"));
    const file = el("input", { type: "file", accept: "audio/*" });
    file.addEventListener("change", async () => {
      if (!file.files[0]) return;
      try { release(); take = await fromFile(file.files[0]); status.textContent = t("recorded"); } catch (e) { fail(e); }
    });
    const own = el("input", { type: "checkbox" });
    const form = el("form", { class: "card prefs" }, ...fields, el("div", { class: "row" }, button, status),
      el("label", {}, t("upload"), file), el("label", { class: "check" }, own, t("own_voice")),
      el("button", { type: "submit" }, t(label)));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      release();
      if (!take) return;
      try { await submit(take, own.checked); take = null; await redraw(); note(`${t("done")} ✓`); } catch (err) { fail(err); }
    });
    return form;
  }

  function confirmButton(label, action) {                    // deleting takes two presses
    const button = el("button", { type: "button" }, t(label));
    button.addEventListener("click", async () => {
      if (button.textContent !== t("sure")) { button.textContent = t("sure"); setTimeout(() => { button.textContent = t(label); }, 4000); return; }
      try { await action(); await redraw(); note(`${t("done")} ✓`); } catch (e) { fail(e); }
    });
    return button;
  }

  function profileCard(p) {
    const rows = p.samples.map((s) => el("div", { class: "card" },
      el("div", { class: "text", dir: "auto" }, s.transcript),
      el("div", { class: "meta" }, [`${s.seconds}s`, `${s.pitch_hz} Hz (${s.pitch_low_hz}-${s.pitch_high_hz})`,
        `${s.words_per_minute} wpm`, `${s.pause_percent}% pause`, s.id === p.reference_id ? t("reference") : ""].filter(Boolean).join(" · ")),
      el("div", { class: "row" },
        el("button", { type: "button", onclick: async () => { try { await post("studio/reference", { profile_id: p.id, sample_id: s.id }); await redraw(); } catch (e) { fail(e); } } }, t("use_reference")),
        confirmButton("delete_sample", () => post("studio/delete", { sample_id: s.id })))));
    const text = el("input", { type: "text", dir: "auto", "aria-label": t("sample_text"), placeholder: t("sample_text") });
    return el("section", {}, el("h2", {}, p.name), ...rows,
      capture("add_sample", [text], (audio, own) => post("studio/sample", { profile_id: p.id, wav: audio, own_voice: own, transcript: text.value })),
      confirmButton("delete_profile", () => post("studio/delete", { profile_id: p.id })));
  }

  function choiceForm() {
    const s = info.settings;
    const pick = el("select", { "aria-label": t("voice_choice") }, el("option", { value: "" }, t("system_voice")),
      ...info.profiles.map((p) => el("option", { value: p.id }, `${t("my_voice")}: ${p.name}`)));
    pick.value = s.voice_mode === "personal" ? s.voice_profile : "";
    const number = (key, label) => { const i = el("input", { type: "number", name: key }); i.value = s[key]; return el("label", {}, t(label), i); };
    const accept = el("input", { type: "checkbox" }); accept.checked = s.accept_noncommercial_license;
    const form = el("form", { class: "card prefs" }, el("label", {}, t("voice_choice"), pick), number("clone_speed_percent", "speed"),
      number("clone_steps", "steps"), number("clone_guidance_tenths", "guidance"), el("p", { class: "meta" }, t("no_tune")),
      el("p", { class: "meta", dir: "ltr" }, info.license), el("label", { class: "check" }, accept, t("accept")),
      el("button", { type: "submit" }, t("save_voice")));
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const f = form.elements;
      try {
        await post("voice/settings", { ...(await api("voice")).settings, voice_mode: pick.value ? "personal" : "system",
          voice_profile: pick.value, accept_noncommercial_license: accept.checked,
          clone_speed_percent: Number(f.clone_speed_percent.value), clone_steps: Number(f.clone_steps.value),
          clone_guidance_tenths: Number(f.clone_guidance_tenths.value) });
        await redraw(); note(`${t("done")} ✓`);
      } catch (err) { fail(err); }
    });
    return form;
  }

  function tryForm() {
    const text = el("textarea", { rows: "2", dir: "auto", "aria-label": t("try_text"), placeholder: t("try_text") });
    const play = el("button", { type: "button", onclick: async () => {
      try {
        const res = await post("voice/speak", { text: text.value });
        const why = res.headers.get("X-Oracle-Voice-Fallback");
        note(why ? `${t("fallback_voice")}: ${why}` : "");
        if (player) player.pause();
        player = new Audio(URL.createObjectURL(await res.blob()));
        await player.play();
      } catch (e) { fail(e); }
    } }, t("play"));
    const save = el("button", { type: "button", onclick: async () => {
      try {
        const res = await post("studio/export", { text: text.value, profile_id: info.settings.voice_profile });
        if (res.status === 202) { note((await res.json()).detail); return; }
        const link = el("a", { href: URL.createObjectURL(await res.blob()), download: "oracle-AI-generated-voice.wav" });
        link.click();
      } catch (e) { fail(e); }
    } }, t("export"));
    return el("div", { class: "card" }, text, el("div", { class: "row" }, play, save));
  }

  async function redraw() {
    info = await api("studio");
    const name = el("input", { type: "text", maxlength: "40", "aria-label": t("profile_name"), placeholder: t("profile_name") });
    const sentence = info.consent[lang];
    panel.replaceChildren(
      el("p", { class: "bad" }, info.engine_problem), choiceForm(), tryForm(),
      ...info.profiles.map(profileCard),
      el("h2", {}, t("create_profile")), el("p", {}, t("consent_read")), el("p", { class: "card", dir: "auto" }, sentence),
      capture("create_profile", [name], (audio, own) => post("studio/profile", { name: name.value, language: lang, wav: audio, own_voice: own })),
      confirmButton("delete_all", () => post("studio/delete", {})));
  }

  async function content() {
    if (!panel || panelLang !== lang) {
      release();
      panel = el("div", {}); panelLang = lang;
      await redraw();
    }
    return { data: { panel: lang }, nodes: [panel] };
  }

  function leave() { release(); take = null; if (player) player.pause(); }
  addEventListener("pagehide", leave);
  return { content, leave };
})();
