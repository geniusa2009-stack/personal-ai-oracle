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
    chain_bad:"Audit chain FAILED verification", capabilities:"Capabilities", transports:"Transports", failed:"Not done" },
  ar: { overview:"اليوم", approvals:"الموافقات", commitments:"الالتزامات", tasks:"المهام", audit:"السجل", system:"النظام",
    scan:"افحص الآن", lang:"English", theme:"المظهر", skip:"انتقل للمحتوى", token:"رمز المالك", signin:"دخول",
    sends:"رسائل بانتظار موافقتك", items:"محتاج انتباهك", promises:"التزامات مؤكدة", empty:"لا يوجد شيء.",
    approve:"موافقة", deny:"رفض", confirm:"أكّد الالتزام", dismissed:"تجاهل", done:"تم", cancel:"إلغاء المهمة",
    mark_sent:"اتبعتت", mark_not_sent:"ما اتبعتتش", approve_send:"وافق وأرسل", confidence:"الثقة",
    commitment_candidate:"التزام محتمل (غير مؤكد)", unanswered:"رسالة بدون رد",
    overdue_promise:"التزام متأخر", unresolved_send:"إرسال نتيجته غير معروفة", chain_ok:"سلسلة السجل سليمة",
    chain_bad:"سلسلة السجل فشلت في التحقق", capabilities:"القدرات", transports:"قنوات الإرسال", failed:"لم يتم" },
};
const VIEWS = ["overview", "approvals", "commitments", "tasks", "audit", "system"];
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
    item.data.due_at ? "⏰ " + when(item.data.due_at) : item.data.due || ""].filter(Boolean).join(" · ");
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

async function content() {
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
  return { data, nodes: Object.entries(data).flatMap(([name, items]) => section(name, items)) };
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

function go(next) { view = next; history.replaceState(null, "", "#" + next); $("#notice").textContent = ""; render(true); }
function signedOut() { token = ""; sessionStorage.removeItem("token"); shown = ""; $("main").replaceChildren(); $("#login").hidden = false; }

$("#login").addEventListener("submit", (e) => { e.preventDefault(); token = $("#token").value.trim(); $("#token").value = "";
  sessionStorage.setItem("token", token); $("#login").hidden = true; render(true); });
$("#lang").addEventListener("click", () => { lang = lang === "ar" ? "en" : "ar"; localStorage.setItem("lang", lang); render(true); });
$("#theme").addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === "dark"
    : matchMedia("(prefers-color-scheme: dark)").matches;
  document.documentElement.dataset.theme = dark ? "light" : "dark"; localStorage.setItem("theme", document.documentElement.dataset.theme); });
$("#scan").addEventListener("click", async () => { try { await api("scan", {}); } catch (e) { $("#notice").textContent = e.message; } render(true); });
if (localStorage.getItem("theme")) document.documentElement.dataset.theme = localStorage.getItem("theme");
render(true);
setInterval(() => { if (token && !document.hidden) render(false); }, 5000);
