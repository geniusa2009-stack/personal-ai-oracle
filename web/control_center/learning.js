"use strict";
// What has been measured, what learning proposes, and the way back.
Object.assign(T.en, { learning:"Learning", run_eval:"Run evaluation", regressions:"Regressions", no_runs:"Not evaluated yet.",
  rewrites:"Drafts you corrected", rewritten:"Share rewritten, latest 10 / the 10 before", profiles:"Writing profiles",
  active:"Active", use_version:"Use", candidate:"Candidate distance / current (lower is closer to your newest replies)",
  promote:"Promote candidate", not_better:"The candidate is not better, so nothing is offered." });
Object.assign(T.ar, { learning:"التعلم", run_eval:"شغل التقييم", regressions:"تراجعات", no_runs:"لسه مفيش تقييم.",
  rewrites:"مسودات صححتها", rewritten:"نسبة اللي اتعدل، آخر ١٠ / اللي قبلهم", profiles:"ملفات أسلوب الكتابة",
  active:"المفعل", use_version:"استخدم", candidate:"مسافة المرشح / الحالي (الأقل أقرب لأحدث ردودك)",
  promote:"اعتمد المرشح", not_better:"المرشح مش أحسن، فمفيش حاجة معروضة." });

const Learning = (() => {
  let panel = null, panelLang = "";
  const note = (text) => { $("#notice").textContent = text; };

  async function post(path, data) {
    const res = await fetch("/api/learning/" + path, { method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: JSON.stringify(data || {}) });
    if (res.status === 401) { signedOut(); throw new Error("401"); }
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || String(res.status));
    return body;
  }

  const act = (label, work) => el("button", { type: "button", onclick: async (e) => {
    e.target.disabled = true;
    try { note(""); await work(); await redraw(); note(`${t("done")} ✓`); }
    catch (err) { note(`${t("failed")}: ${err.message}`); e.target.disabled = false; }
  } }, label);

  async function redraw() {
    const info = await api("learning"), c = info.corrections, last = info.runs[0];
    const share = (x) => (x === null ? "-" : `${Math.round(x * 100)}%`);
    panel.replaceChildren(
      act(t("run_eval"), () => post("run")),
      ...(last ? [el("div", { class: "card", dir: "ltr" },
        el("div", {}, Object.entries(last.scores).map(([k, v]) => `${k} ${v[0]}/${v[1]}`).join(" · ")),
        el("div", { class: "meta" }, `${new Date(last.at * 1000).toLocaleString()} · ${last.version}`),
        el("div", { class: last.regressions.length ? "bad" : "meta" }, `${t("regressions")}: ${last.regressions.join(", ") || "0"}`),
        el("div", { class: "meta" }, last.failed.join(", ")))] : [el("p", {}, t("no_runs"))]),
      el("h2", {}, t("rewrites")),
      el("p", {}, `${c.count} · ${t("rewritten")}: ${share(c.rewritten_recent)} / ${share(c.rewritten_before)}`),
      el("h2", {}, t("profiles")),
      ...info.profiles.map((p) => el("div", { class: "card" }, el("strong", { dir: "ltr" }, p.content_type),
        el("div", { class: "row" }, ...p.versions.map((v) => v === p.active ? el("span", {}, `${t("active")}: v${v}`)
          : act(`${t("use_version")} v${v}`, () => post("activate", { content_type: p.content_type, version: v })))),
        ...(p.proposal ? [el("div", { class: "meta" }, `${t("candidate")}: ${p.proposal.candidate_distance} / ${p.proposal.current_distance}`),
          p.proposal.better ? act(t("promote"), () => post("promote", { content_type: p.content_type, version: p.proposal.current_version }))
            : el("div", { class: "meta" }, t("not_better"))] : []))));
  }

  async function content() {
    if (!panel || panelLang !== lang) { panel = el("div", {}); panelLang = lang; await redraw(); }
    return { data: { panel: lang }, nodes: [panel] };
  }

  return { content };
})();
