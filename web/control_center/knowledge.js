"use strict";
// The knowledge graph and the identity engine: see it, correct it, delete it.
Object.assign(T.en, { graph:"Knowledge", identity:"Identity", add:"Add", entity_name:"Name", relation_name:"Relation (e.g. works_at)",
  suggest_links:"Suggest links from memories", confirm_it:"Confirm", reject_it:"Reject", ended:"No longer true",
  remove:"Delete", conflicts:"Conflicts to settle", export_json:"Export", guess:"guess", tidy:"Forget ended and unanswered (30+ days)",
  who_about:"Only what you state or accept is used. 'Shareable' items may be sent to an outside AI service.",
  suggest_me:"Suggest from my writing", enabled_:"In use", disabled_:"Off", shareable:"shareable", local_only:"local only", save:"Save" });
Object.assign(T.ar, { graph:"المعرفة", identity:"الهوية", add:"ضيف", entity_name:"الاسم", relation_name:"العلاقة (مثلا works_at)",
  suggest_links:"اقترح روابط من الذاكرة", confirm_it:"أكد", reject_it:"ارفض", ended:"مبقتش صح", remove:"امسح",
  conflicts:"تعارضات محتاجة قرارك", export_json:"تصدير", guess:"تخمين", tidy:"انسى المنتهي واللي من غير رد (+30 يوم)",
  who_about:"بيتستخدم بس اللي بتقوله أو بتقبله. العناصر 'القابلة للمشاركة' ممكن تتبعت لخدمة ذكاء اصطناعي خارجية.",
  suggest_me:"اقترح من كتابتي", enabled_:"مستخدم", disabled_:"متوقف", shareable:"قابل للمشاركة", local_only:"محلي بس", save:"احفظ" });

function ownerView(workspace, render) {                 // shared plumbing: post, redraw, report
  let panel = null, panelLang = "";
  const note = (text) => { $("#notice").textContent = text; };
  async function post(path, data) {
    const res = await fetch(`/api/${workspace}/${path}`, { method: "POST",
      headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" }, body: JSON.stringify(data || {}) });
    if (res.status === 401) { signedOut(); throw new Error("401"); }
    const body = await res.json();
    if (!res.ok) throw new Error(body.detail || String(res.status));
    return body;
  }
  const act = (label, path, data) => el("button", { type: "button", onclick: async () => {
    try { note(""); await post(path, typeof data === "function" ? data() : data); await redraw(); note(`${t("done")} ✓`); }
    catch (e) { note(`${t("failed")}: ${e.message}`); }
  } }, label);
  async function redraw() { panel.replaceChildren(...render(await api(workspace), act).filter(Boolean)); }
  return { async content() {
    if (!panel || panelLang !== lang) { panel = el("div", {}); panelLang = lang; await redraw(); }
    return { data: { panel: lang }, nodes: [panel] };
  } };
}

const field = (label) => el("input", { type: "text", dir: "auto", "aria-label": label, placeholder: label });
const choose = (label, options) => el("select", { "aria-label": label }, ...options.map(([value, text]) => el("option", { value }, text)));

function picture(entities, relations) {                  // a plain circular layout; labels are text nodes, never markup
  const NS = "http://www.w3.org/2000/svg", size = 620, c = size / 2;
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${size} ${size}`); svg.setAttribute("width", "100%"); svg.setAttribute("role", "img");
  const shown = entities.slice(0, 40);
  const at = new Map(shown.map((e, i) => { const a = 2 * Math.PI * i / Math.max(1, shown.length);
    return [e.id, [c + 230 * Math.cos(a), c + 230 * Math.sin(a)]]; }));
  const add = (tag, attrs, text) => { const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text !== undefined) n.textContent = text; svg.append(n); };
  for (const r of relations) {
    const a = at.get(r.source_entity_id), b = at.get(r.target_entity_id);
    if (!a || !b || r.status === "rejected") continue;
    add("line", { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: "currentColor", "stroke-opacity": "0.35",
      ...(r.status === "hypothesis" ? { "stroke-dasharray": "4 4" } : {}) });
  }
  for (const e of shown) {
    const [x, y] = at.get(e.id);
    add("circle", { cx: x, cy: y, r: 5, fill: "currentColor" });
    add("text", { x, y: y - 9, "text-anchor": "middle", "font-size": "12", fill: "currentColor" }, e.name.slice(0, 24));
  }
  return svg;
}

const Graph = ownerView("graph", (g, act) => {
  const name = field(t("entity_name")), type = choose("type", g.types.map((x) => [x, x]));
  const entities = g.entities.map((e) => [String(e.id), e.name]);
  const source = choose("source", entities), target = choose("target", entities), relation = field(t("relation_name"));
  const download = el("button", { type: "button", onclick: () => {
    const link = el("a", { href: URL.createObjectURL(new Blob([JSON.stringify({ entities: g.entities, relations: g.relations }, null, 2)],
      { type: "application/json" })), download: "oracle-knowledge.json" });
    link.click();
  } }, t("export_json"));
  return [
    el("div", { class: "card row" }, name, type, act(t("add"), "entity", () => ({ name: name.value, type: type.value }))),
    el("div", { class: "card row" }, source, relation, target, act(t("add"), "relation", () => ({ source: Number(source.value), target: Number(target.value), relation: relation.value }))),
    el("div", { class: "row" }, act(t("suggest_links"), "action", { action: "discover" }), act(t("tidy"), "action", { action: "forget_stale", id: 30 }), download),
    picture(g.entities, g.relations),
    ...(g.conflicts.length ? [el("h2", {}, t("conflicts")), ...g.conflicts.map((c) => el("div", { class: "card bad" },
      el("span", { dir: "auto" }, `${c.entity} ${c.relation}: ${c.options.map((o) => o.target).join(" / ")}`)))] : []),
    ...g.relations.map((r) => el("div", { class: "card" },
      el("div", { class: "text", dir: "auto" }, `${r.source_name} — ${r.relation_type} → ${r.target_name}`),
      el("div", { class: "meta", dir: "ltr" }, [r.status === "hypothesis" ? t("guess") : r.status, r.source, r.evidence,
        r.valid_from, r.valid_to].filter(Boolean).join(" · ")),
      el("div", { class: "row" },
        ...(r.status === "hypothesis" ? [act(t("confirm_it"), "action", { action: "confirm", id: r.id }),
          act(t("reject_it"), "action", { action: "reject", id: r.id })] : [act(t("ended"), "action", { action: "end", id: r.id })]),
        act(t("remove"), "action", { action: "delete_relation", id: r.id })))),
    ...g.entities.map((e) => el("div", { class: "row" }, el("span", { dir: "auto" }, `${e.name} (${e.type})`),
      act(t("remove"), "action", { action: "delete_entity", id: e.id }))),
  ];
});

const Identity = ownerView("identity", (info, act) => {
  const category = choose("category", info.categories.map((x) => [x, x])), value = field(t("entity_name"));
  const visibility = choose("visibility", [["local", t("local_only")], ["shareable", t("shareable")]]);
  return [
    el("p", { class: "meta" }, t("who_about")),
    el("div", { class: "card row" }, category, value, visibility,
      act(t("add"), "add", () => ({ category: category.value, value: value.value, visibility: visibility.value }))),
    act(t("suggest_me"), "suggest", {}),
    ...info.attributes.map((a) => {
      const text = field(a.category); text.value = a.value;
      return el("div", { class: "card" }, el("div", { class: "meta", dir: "ltr" },
          `${a.category} · ${a.source} · ${Math.round(a.confidence * 100)}% · ${new Date(a.updated_at * 1000).toLocaleDateString()}`),
        text, el("div", { class: "row" },
          act(t("save"), "change", () => ({ id: a.id, value: text.value })),
          act(a.enabled ? t("enabled_") : t("disabled_"), "change", { id: a.id, enabled: !a.enabled }),
          act(a.visibility === "local" ? t("local_only") : t("shareable"), "change", { id: a.id, visibility: a.visibility === "local" ? "shareable" : "local" }),
          act(t("remove"), "change", { id: a.id, delete: true })));
    }),
  ];
});
