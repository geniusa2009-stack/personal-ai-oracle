"use strict";
// MCP servers: look, review, activate one tool at a time, revoke, or stop everything.
Object.assign(T.en, { mcp:"MCP", mcp_stop:"Emergency stop", mcp_resume:"Lift emergency stop", mcp_stopped:"All MCP calls are blocked.",
  mcp_file:"Servers are added by editing this file:", mcp_discover:"Discover tools", mcp_revoke_all:"Revoke server",
  mcp_activate:"Activate", mcp_revoke:"Revoke", mcp_what:"What this tool does (your judgement, not the server's)",
  mcp_say:"Spoken name (one word, optional)", mcp_untrusted:"Text from the server. Treat it as a claim, not a fact.",
  mcp_search:"Search the official registry", mcp_search_note:"Only the search words are sent. Nothing is installed.",
  mcp_history:"Recent calls", mcp_blocked:"blocked", mcp_active:"active", mcp_changed:"changed - review again" });
Object.assign(T.ar, { mcp:"MCP", mcp_stop:"إيقاف طوارئ", mcp_resume:"رفع إيقاف الطوارئ", mcp_stopped:"كل استدعاءات MCP موقوفة.",
  mcp_file:"السيرفرات بتتضاف بتعديل الملف ده:", mcp_discover:"اكتشف الأدوات", mcp_revoke_all:"اسحب صلاحية السيرفر",
  mcp_activate:"فعّل", mcp_revoke:"اسحب الصلاحية", mcp_what:"الأداة دي بتعمل إيه (بتقديرك انت مش السيرفر)",
  mcp_say:"اسم منطوق (كلمة واحدة، اختياري)", mcp_untrusted:"الكلام ده من السيرفر. اعتبره ادعاء مش حقيقة.",
  mcp_search:"دور في السجل الرسمي", mcp_search_note:"كلمات البحث بس هي اللي بتتبعت. مفيش حاجة بتتثبت.",
  mcp_history:"آخر الاستدعاءات", mcp_blocked:"موقوفة", mcp_active:"مفعلة", mcp_changed:"اتغيرت - راجعها تاني" });

const Mcp = (() => {
  let panel = null, panelLang = "";
  const note = (text) => { $("#notice").textContent = text; };

  async function post(path, data) {
    const res = await fetch("/api/mcp/" + path, { method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: JSON.stringify(data) });
    if (res.status === 401) { signedOut(); throw new Error("401"); }
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || String(res.status));
    return body;
  }

  const act = (label, work) => el("button", { type: "button", onclick: async () => {
    try { note(""); await work(); } catch (e) { note(`${t("failed")}: ${e.message}`); }
  } }, t(label));

  function toolCard(server, tool, refresh) {
    const boxes = ["read", "write", "delete", "exec", "external", "unknown"].map((name) => {
      const box = el("input", { type: "checkbox", value: name });
      box.checked = tool.effects.includes(name);
      return box;
    });
    const say = el("input", { type: "text", maxlength: "32", dir: "auto", "aria-label": t("mcp_say"), placeholder: t("mcp_say") });
    say.value = tool.say;
    const card = el("div", { class: "card" }, el("strong", {}, `${tool.tool} · ${t("mcp_" + tool.state)}`),
      el("div", { class: "meta" }, t("mcp_untrusted")), el("div", { class: "text", dir: "auto" }, tool.description),
      el("pre", { dir: "ltr" }, JSON.stringify(tool.schema, null, 1).slice(0, 1500)));
    if (tool.supported) {
      card.append(el("p", {}, t("mcp_what")), el("div", { class: "row" }, ...boxes.map((b) => el("label", { class: "check" }, b, b.value))),
        say, el("div", { class: "row" },
          act("mcp_activate", async () => {
            await post("activate", { server, tool: tool.tool, effects: boxes.filter((b) => b.checked).map((b) => b.value), say: say.value });
            await refresh(); note(`${t("done")} ✓`);
          }),
          act("mcp_revoke", async () => { await post("revoke", { server, tool: tool.tool }); await refresh(); note(`${t("done")} ✓`); })));
    }
    return card;
  }

  function serverCard(s) {
    const tools = el("div", {});
    const show = async () => {
      const found = await post("discover", { server: s.server });
      tools.replaceChildren(el("p", { class: "meta", dir: "ltr" }, `${found.name} ${found.version} · MCP ${found.protocol}`),
        ...found.tools.map((x) => toolCard(s.server, x, show)));
    };
    return el("section", { class: "card" }, el("h2", {}, s.server),
      el("div", { class: "meta", dir: "ltr" }, [s.program, s.pinned_version && `v${s.pinned_version}`,
        `${s.health.last} (${s.health.ok}/${s.health.total}, ${s.health.average_ms} ms)`,
        s.active_tools.join(", ")].filter(Boolean).join(" · ")),
      el("div", { class: "row" },
        act("mcp_discover", show),
        act("mcp_revoke_all", async () => { await post("revoke", { server: s.server }); await redraw(); })),
      tools);
  }

  function registry() {
    const term = el("input", { type: "text", maxlength: "60", "aria-label": t("mcp_search"), placeholder: t("mcp_search") });
    const results = el("div", {});
    return el("section", {}, el("h2", {}, t("mcp_search")), el("p", { class: "meta" }, t("mcp_search_note")), term,
      act("mcp_search", async () => {
        const found = await post("registry", { term: term.value });
        results.replaceChildren(...found.servers.map((s) => el("div", { class: "card" }, el("strong", { dir: "ltr" }, `${s.name} ${s.version}`),
          el("div", { class: "text", dir: "auto" }, s.description), el("div", { class: "meta", dir: "ltr" }, s.repository))));
      }), results);
  }

  async function redraw() {
    const info = await api("mcp");
    panel.replaceChildren(
      el("p", { class: "bad" }, info.stopped ? t("mcp_stopped") : ""),
      act(info.stopped ? "mcp_resume" : "mcp_stop", async () => { await post("stop", { on: !info.stopped }); await redraw(); }),
      el("p", { class: "meta" }, t("mcp_file"), " ", el("span", { dir: "ltr" }, info.config_file)),
      ...info.servers.map(serverCard), registry(),
      el("h2", {}, t("mcp_history")),
      ...info.history.map((c) => el("div", { class: "meta", dir: "ltr" }, `${c.server}.${c.tool || "(connect)"} · ${c.status} · ${c.ms} ms`)));
  }

  async function content() {
    // the app refreshes views on a timer; redrawing then would throw away a tool list being reviewed
    if (!panel || panelLang !== lang) { panel = el("div", {}); panelLang = lang; await redraw(); }
    return { data: { panel: lang }, nodes: [panel] };
  }

  return { content };
})();
