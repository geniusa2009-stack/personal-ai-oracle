"use strict";
// Everything from the server is placed with textContent: message text is other people's data, never markup.
const T = {
  en: { overview:"Today", approvals:"Approvals", commitments:"Commitments", tasks:"Tasks", audit:"Audit", system:"System",
    scan:"Scan now", lang:"العربية", theme:"Theme", skip:"Skip to content", token:"Owner token", signin:"Open",
    sends:"Messages to approve", items:"Needs attention", promises:"Confirmed commitments", empty:"Nothing here.",
    approve:"Approve", deny:"Deny", confirm:"Confirm commitment", dismissed:"Dismiss", done:"Done", cancel:"Cancel task",
    mark_sent:"It was sent", mark_not_sent:"It was not sent", approve_send:"Approve and send", confidence:"confidence",
    commitment_candidate:"Possible commitment (not confirmed)", unanswered:"Unanswered message",
    overdue_promise:"Overdue commitment", unresolved_send:"Send with unknown outcome", chain_ok:"Audit chain verified",
    chain_bad:"Audit chain FAILED verification", capabilities:"Capabilities", transports:"Transports", failed:"Not done",
    notifications:"Reminders", reminders:"Reminders", snooze_hour:"In an hour", snooze_tomorrow:"Tomorrow 9:00", dismiss:"Dismiss",
    preferences:"Notification settings", snoozed:"snoozed until", enabled:"Show Mac notifications", quiet_hours:"Quiet hours (HH:MM-HH:MM, empty = none)",
    daily_briefing:"Daily briefing time (empty = off)", weekly_briefing_day:"Weekly briefing day", off:"Off", daily_cap:"Most notifications per day",
    show_details:"Include message text in notifications (visible on the lock screen)", language:"Notification language", save:"Save" },
  ar: { overview:"اليوم", approvals:"الموافقات", commitments:"الالتزامات", tasks:"المهام", audit:"السجل", system:"النظام",
    scan:"افحص الآن", lang:"English", theme:"المظهر", skip:"انتقل للمحتوى", token:"رمز المالك", signin:"دخول",
    sends:"رسائل بانتظار موافقتك", items:"محتاج انتباهك", promises:"التزامات مؤكدة", empty:"لا يوجد شيء.",
    approve:"موافقة", deny:"رفض", confirm:"أكّد الالتزام", dismissed:"تجاهل", done:"تم", cancel:"إلغاء المهمة",
    mark_sent:"اتبعتت", mark_not_sent:"ما اتبعتتش", approve_send:"وافق وأرسل", confidence:"الثقة",
    commitment_candidate:"التزام محتمل (غير مؤكد)", unanswered:"رسالة بدون رد",
    overdue_promise:"التزام متأخر", unresolved_send:"إرسال نتيجته غير معروفة", chain_ok:"سلسلة السجل سليمة",
    chain_bad:"سلسلة السجل فشلت في التحقق", capabilities:"القدرات", transports:"قنوات الإرسال", failed:"لم يتم",
    notifications:"التذكيرات", reminders:"التذكيرات", snooze_hour:"بعد ساعة", snooze_tomorrow:"بكرة ٩ الصبح", dismiss:"تجاهل",
    preferences:"إعدادات الإشعارات", snoozed:"مؤجل لحد", enabled:"اعرض إشعارات الماك", quiet_hours:"ساعات الهدوء (HH:MM-HH:MM، فاضي = بدون)",
    daily_briefing:"وقت ملخص اليوم (فاضي = مقفول)", weekly_briefing_day:"يوم ملخص الأسبوع", off:"مقفول", daily_cap:"أقصى عدد إشعارات في اليوم",
    show_details:"اعرض نص الرسائل في الإشعار (هيظهر على شاشة القفل)", language:"لغة الإشعارات", save:"حفظ" },
};
const VIEWS = ["overview", "voice", "studio", "mcp", "learning", "graph", "identity", "team", "workbench", "memory", "privacy", "mac", "backup", "notifications", "approvals", "commitments", "tasks", "audit", "system"];
let lang = localStorage.getItem("lang") === "ar" ? "ar" : "en";
let token = sessionStorage.getItem("token") || "";
let view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "overview";
let shown = "";
const t = (k) => T[lang][k] || k;
const $ = (s) => document.querySelector(s);

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "onclick") node.addEventListener("click", v); else node.setAttribute(k, v);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined && c !== ""));
  return node;
}
const when = (ts) => ts ? new Date(ts * 1000).toLocaleString(lang === "ar" ? "ar-EG" : "en-GB") : "";

async function api(path, body) {
  const res = await fetch("/api/" + path, { method: body === undefined ? "GET" : "POST",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body) });
  if (res.status === 401) { signedOut(); throw new Error("401"); }
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || String(res.status));
  return data;
}

async function act(item, action, extra) {
  try {
    const out = await api("action", { kind: item.kind, id: item.id, action, ...extra });
    $("#notice").textContent = out.ok === false ? `${t("failed")}: ${out.error || out.state || ""}` : `${t("done")} ✓`;
  } catch (e) { $("#notice").textContent = `${t("failed")}: ${e.message}`; }
  render(true);
}

function card(item) {
  const title = item.kind === "item" ? t(item.title) : item.title;
  const meta = [item.status, when(item.created_at), item.source,
    item.confidence === null ? "" : `${t("confidence")} ${Math.round(item.confidence * 100)}%`,
    item.data.due_at ? "⏰ " + when(item.data.due_at) : item.data.due || "",
    item.data.not_before > Date.now() / 1000 ? `${t("snoozed")} ${when(item.data.not_before)}` : ""].filter(Boolean).join(" · ");
  const box = el("article", { class: "card" }, el("strong", { dir: "auto" }, title), el("div", { class: "meta", dir: "auto" }, meta));
  let editor = null;
  if (item.kind === "send" && item.actions.includes("approve")) {
    editor = el("textarea", { rows: "3", dir: "auto", "aria-label": title });
    editor.value = item.detail;
    box.append(editor);
  } else if (item.detail) box.append(el("div", { class: "text", dir: "auto" }, item.detail));
  const buttons = item.actions.map((a) => el("button", { type: "button", onclick: () =>
    act(item, a, editor ? { text: editor.value, shown_text: item.detail } : {}) }, t(editor && a === "approve" ? "approve_send" : a)));
  if (buttons.length) box.append(el("div", { class: "row" }, ...buttons));
  return box;
}

const section = (name, items) => [el("h2", {}, t(name)), ...(items.length ? items.map(card) : [el("p", { class: "meta" }, t("empty"))])];
const table = (rows, cols) => rows.length ? el("table", {},
  el("thead", {}, el("tr", {}, ...cols.map((c) => el("th", {}, c)))),
  el("tbody", {}, ...rows.map((r) => el("tr", {}, ...cols.map((c) =>
    el("td", { dir: "auto" }, ["ts", "created_at"].includes(c) ? when(r[c]) : String(r[c] ?? ""))))))) : el("p", { class: "meta" }, t("empty"));

// Monday=0 as on the server; 1 January 2024 was a Monday.
const dayName = (d) => new Date(2024, 0, 1 + d).toLocaleDateString(lang === "ar" ? "ar-EG" : "en-GB", { weekday: "long" });

function preferenceForm(prefs) {
  const check = (key) => { const i = el("input", { type: "checkbox", name: key }); i.checked = prefs[key];
    return el("label", { class: "check" }, i, t(key)); };
  const text = (key, type) => { const i = el("input", { type, name: key }); i.value = prefs[key]; return el("label", {}, t(key), i); };
  const pick = (key, options) => { const s = el("select", { name: key }, ...options.map(([v, label]) => el("option", { value: String(v) }, label)));
    s.value = String(prefs[key]); return el("label", {}, t(key), s); };
  const form = el("form", { class: "card prefs" }, el("h2", {}, t("preferences")), check("enabled"), text("quiet_hours", "text"),
    text("daily_briefing", "text"), pick("weekly_briefing_day", [[-1, t("off")], ...[0, 1, 2, 3, 4, 5, 6].map((d) => [d, dayName(d)])]),
    text("daily_cap", "number"), pick("language", [["en", "English"], ["ar", "العربية"]]), check("show_details"),
    el("button", { type: "submit" }, t("save")));
  form.addEventListener("input", () => { form.dataset.dirty = "1"; });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = form.elements;
    try {
      await api("preferences", { enabled: f.enabled.checked, quiet_hours: f.quiet_hours.value.trim(),
        daily_briefing: f.daily_briefing.value.trim(), weekly_briefing_day: Number(f.weekly_briefing_day.value),
        daily_cap: Number(f.daily_cap.value), language: f.language.value, show_details: f.show_details.checked });
      $("#notice").textContent = `${t("done")} ✓`; render(true);
    } catch (err) { $("#notice").textContent = `${t("failed")}: ${err.message}`; }
  });
  return form;
}

async function content() {
  if (view === "voice") return Voice.content();
  if (view === "studio") return Studio.content();
  if (view === "mcp") return Mcp.content();
  if (view === "learning") return Learning.content();
  if (view === "graph") return Graph.content();
  if (view === "identity") return Identity.content();
  if (view === "team") return Team.content();
  if (view === "workbench") return Workbench.content();
  if (view === "memory") return Memory.content();
  if (view === "privacy") return Privacy.content();
  if (view === "mac") return Mac.content();
  if (view === "backup") return Backup.content();
  const data = await api(view);
  if (view === "overview") {
    delete data.generated_at;
    const names = { sends: "sends", approvals: "approvals", items: "items", promises: "promises", tasks: "tasks" };
    const target = { sends: "approvals", approvals: "approvals", items: "commitments", promises: "commitments", tasks: "tasks" };
    return { data, nodes: [el("div", { class: "counts" }, ...Object.entries(data.counts).map(([k, n]) =>
      el("button", { type: "button", class: "card", onclick: () => go(target[k]) }, el("b", {}, String(n)), t(names[k]))))] };
  }
  if (view === "audit") return { data, nodes: [el("p", { class: data.chain_ok ? "" : "bad" }, t(data.chain_ok ? "chain_ok" : "chain_bad")),
    table(data.gateway, ["created_at", "tool_id", "decision", "reason", "outcome"]),
    table(data.channels, ["ts", "actor", "action", "conversation_id"])] };
  if (view === "system") return { data, nodes: [el("h2", {}, t("capabilities")),
    table(data.capabilities, ["name", "status", "health", "note"]), el("h2", {}, t("transports")),
    table(data.transports, data.transports.length ? Object.keys(data.transports[0]) : [])] };
  const nodes = Object.entries(data).flatMap(([name, items]) => section(name, items));
  if (view === "notifications") { data.prefs = await api("preferences"); nodes.push(preferenceForm(data.prefs)); }
  return { data, nodes };
}

async function render(force) {
  document.documentElement.lang = lang;
  document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";
  $(".skip").textContent = t("skip");
  for (const id of ["scan", "lang", "theme"]) $("#" + id).textContent = t(id);
  $("label[for=token]").textContent = t("token");
  $("#login button").textContent = t("signin");
  $("nav").replaceChildren(...VIEWS.map((v) => el("button", { type: "button", onclick: () => go(v),
    ...(v === view ? { "aria-current": "page" } : {}) }, t(v))));
  if (!token) return signedOut();
  const main = $("main");
  // A background refresh must never throw away a reply the owner is in the middle of editing.
  if (!force && [...main.querySelectorAll("textarea")].some((a) => a.value !== a.defaultValue && a.value !== a.dataset.original)) return;
  if (!force && document.activeElement && document.activeElement.tagName === "TEXTAREA") return;
  if (!force && main.querySelector("form[data-dirty]")) return;
  const wanted = view;
  try {
    const { data, nodes } = await content();
    const key = wanted + lang + JSON.stringify(data);
    if (wanted !== view || (!force && key === shown)) return;
    shown = key;
    main.replaceChildren(...nodes);
    for (const area of main.querySelectorAll("textarea")) area.dataset.original = area.value;
  } catch (e) { if (e.message !== "401") $("#notice").textContent = `${t("failed")}: ${e.message}`; }
}

function go(next) { if (next !== "voice") Voice.leave(); if (next !== "studio") Studio.leave(); view = next; history.replaceState(null, "", "#" + next); $("#notice").textContent = ""; render(true); }
function signedOut() { Voice.leave(); Studio.leave(); token = ""; sessionStorage.removeItem("token"); shown = ""; $("main").replaceChildren(); $("#login").hidden = false; }

$("#login").addEventListener("submit", (e) => { e.preventDefault(); token = $("#token").value.trim(); $("#token").value = "";
  sessionStorage.setItem("token", token); $("#login").hidden = true; render(true); });
$("#lang").addEventListener("click", () => { lang = lang === "ar" ? "en" : "ar"; localStorage.setItem("lang", lang); render(true); });
$("#theme").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === "dark"
    : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "light" : "dark"; localStorage.setItem("theme", document.documentElement.dataset.theme); });
$("#scan").addEventListener("click", async () => { try { await api("scan", {}); } catch (e) { $("#notice").textContent = e.message; } render(true); });
if (localStorage.getItem("theme")) document.documentElement.dataset.theme = localStorage.getItem("theme");
addEventListener("DOMContentLoaded", () => render(true));
setInterval(() => { if (token && !document.hidden) render(false); }, 5000);
