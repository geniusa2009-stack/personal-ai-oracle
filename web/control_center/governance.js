"use strict";
// Teams, memory, privacy, this Mac and backups. Built on ownerView() and el() (text is never treated as markup).
Object.assign(T.en, { team:"Team", memory:"Memory", privacy:"Privacy", mac:"Mac", backup:"Backup",
  agent_name:"Name", objective:"Objective", budget:"Step budget", minutes:"Minutes of work (0 = no limit)",
  memory_mb:"Largest local model, MB (0 = no limit)", team_goal:"Give the team a goal", send_goal:"Send", working:"Working…", create_agent:"Add specialist", no_parent:"Reports to Oracle",
  may:"May use", pause:"Pause", resume_agent:"Resume", stop_agent:"Stop", block_mem:"Block a memory category", block:"Block",
  unblock:"Unblock", give_task:"Give a task", task_title:"Task title", tool_input:"Input (JSON)", after_task:"Start at once",
  worker_on:"Tasks are running", worker_off:"Tasks are paused", worker_stop:"Pause all tasks", worker_start:"Run tasks",
  mode_local_only:"Local only: nothing goes to outside AI or search", mode_redacted:"Redacted: identifiers hidden, private memory stays",
  mode_authorized:"Authorized: also send the categories you release", release:"Release a category to outside models",
  hours:"Hours (0 = until removed)", allow:"Release", rules:"Rules", add_rule:"Block", rule_subject:"Agent id, device or integration",
  rule_resource:"Capability or *", recent_out:"Recent outbound requests (no content is kept)",
  redaction_note:"Redaction finds e-mails, phone, card and account numbers, keys and contact names. It cannot spot private facts written as ordinary sentences.",
  shareable_:"May be shown outside", private_:"Private", make_shareable:"Allow outside", make_private:"Keep private", keep_this:"Keep this one",
  displays:"Displays", set_res:"Change resolution", services:"Background services", allow_control:"Allow control",
  forbid_control:"Stop allowing", start_s:"Start", restart_s:"Restart", stop_s:"Stop", post_note:"Post a notification",
  note_title:"Title", note_body:"Text", needs_approval:"Waiting for approval: approve it under Approvals, then press the same button again.",
  mac_limits:"macOS does not let any app read or clear other apps' notifications.",
  save_backup:"Back up now", backup_name:"Folder name (empty = date and time)", with_keys:"Include the keys (keep such a copy apart)",
  backup_note:"Deleting something in Oracle does not delete it from older backups." });
Object.assign(T.ar, { team:"الفريق", memory:"الذاكرة", privacy:"الخصوصية", mac:"الماك", backup:"النسخ الاحتياطي",
  agent_name:"الاسم", objective:"الهدف", budget:"حد الخطوات", minutes:"دقايق الشغل (0 = من غير حد)",
  memory_mb:"أكبر نموذج محلي بالميجا (0 = من غير حد)", team_goal:"اطلب من الفريق حاجة", send_goal:"ابعت", working:"شغال…", create_agent:"ضيف متخصص", no_parent:"تابع لـ Oracle مباشرة",
  may:"مسموح له", pause:"وقف مؤقت", resume_agent:"كمل", stop_agent:"إيقاف", block_mem:"امنع نوع ذاكرة", block:"امنع",
  unblock:"ارفع المنع", give_task:"كلفه بمهمة", task_title:"عنوان المهمة", tool_input:"المدخلات (JSON)", after_task:"تبدأ فورا",
  worker_on:"المهام شغالة", worker_off:"المهام متوقفة", worker_stop:"وقف كل المهام", worker_start:"شغل المهام",
  mode_local_only:"محلي فقط: مفيش حاجة بتروح لذكاء اصطناعي أو بحث خارجي", mode_redacted:"محجوب: البيانات المعرفة بتتخفي والذاكرة الخاصة مبتخرجش",
  mode_authorized:"بإذن: كمان ابعت الأنواع اللي تسمح بيها", release:"اسمح بنوع يوصل لنماذج خارجية",
  hours:"عدد الساعات (0 = لحد ما تلغيه)", allow:"اسمح", rules:"القواعد", add_rule:"امنع", rule_subject:"رقم الوكيل أو الجهاز أو التكامل",
  rule_resource:"القدرة أو *", recent_out:"آخر الطلبات الخارجة (المحتوى مش محفوظ)",
  redaction_note:"الحجب بيلاقي الإيميلات وأرقام التليفون والكروت والحسابات والمفاتيح وأسماء جهات الاتصال. مش بيعرف المعلومات الخاصة المكتوبة كجمل عادية.",
  shareable_:"ممكن تخرج", private_:"خاصة", make_shareable:"اسمح تخرج", make_private:"خليها خاصة", keep_this:"خلي دي",
  displays:"الشاشات", set_res:"غير الدقة", services:"خدمات الخلفية", allow_control:"اسمح بالتحكم",
  forbid_control:"الغي السماح", start_s:"شغل", restart_s:"أعد التشغيل", stop_s:"وقف", post_note:"ابعت إشعار",
  note_title:"العنوان", note_body:"النص", needs_approval:"في انتظار الموافقة: وافق من شاشة الموافقات وبعدين دوس نفس الزرار تاني.",
  mac_limits:"الماك مبيسمحش لأي تطبيق يقرا أو يمسح إشعارات التطبيقات التانية.",
  save_backup:"خد نسخة دلوقتي", backup_name:"اسم الفولدر (فاضي = التاريخ والوقت)", with_keys:"ضم المفاتيح (احفظ النسخة دي لوحدها)",
  backup_note:"مسح حاجة من Oracle مبيمسحهاش من النسخ القديمة." });

const box = (label, checked) => { const i = el("input", { type: "checkbox", value: label }); i.checked = !!checked;
  return el("label", { class: "check" }, i, label); };

const Team = ownerView("team", (d, act) => {
  const name = field(t("agent_name")), goal = field(t("objective")), budget = field(t("budget"));
  const minutes = field(t("minutes")), memory = field(t("memory_mb")), ask = field(t("team_goal")), outcome = el("div", { class: "text", dir: "auto" });
  budget.value = "100"; minutes.value = "0"; memory.value = "0";
  const role = choose("role", d.roles.map((r) => [r, r]));
  const parent = choose("parent", [["", t("no_parent")], ...d.agents.filter((a) => a.state === "running").map((a) => [a.agent_id, a.name])]);
  const caps = d.capabilities.map((c) => box(c, false));
  const names = new Map(d.agents.map((a) => [a.agent_id, a.name]));
  return [
    el("div", { class: "card" }, el("div", { class: "row" }, ask, el("button", { type: "button", onclick: async (e) => {
      e.target.disabled = true; outcome.textContent = t("working");
      try { const r = await api("team/goal", { goal: ask.value });
        outcome.textContent = `${r.state}\n${r.answer}\n` + r.rounds.map((x) => `${x.tool} · ${x.chosen} · ${x.status}`).join("\n");
      } catch (err) { outcome.textContent = err.message; }
      e.target.disabled = false;
    } }, t("send_goal"))), outcome),
    el("div", { class: "card row" }, el("strong", {}, t(d.worker ? "worker_on" : "worker_off")),
      act(t(d.worker ? "worker_stop" : "worker_start"), "worker", { on: !d.worker })),
    el("div", { class: "card" }, el("div", { class: "row" }, name, role, parent), goal, el("p", {}, t("may")),
      el("div", { class: "row" }, ...caps), el("div", { class: "row" }, ...[["budget", budget], ["minutes", minutes], ["memory_mb", memory]]
        .map(([k, input]) => el("label", {}, t(k) + " ", input))),
      act(t("create_agent"), "agent", () => ({ name: name.value, role: role.value, objective: goal.value, parent: parent.value,
        capabilities: caps.filter((c) => c.firstChild.checked).map((c) => c.firstChild.value), budget: Number(budget.value),
        minutes: Number(minutes.value), memory_mb: Number(memory.value) }))),
    ...d.agents.map((a) => {
      const category = choose(t("block_mem"), d.categories.map((c) => [c, c]));
      const title = field(t("task_title")), tool = choose("tool", d.tools.map((x) => [x, x])), input = field(t("tool_input"));
      input.value = "{}";
      const after = choose("after", [["", t("after_task")], ...d.tasks.map((x) => [x.task_id, x.title])]);
      const alive = ["created", "running", "paused"].includes(a.state);
      return el("div", { class: "card" }, el("strong", { dir: "auto" }, `${a.name} · ${a.role} · ${a.state}`),
        el("div", { class: "meta", dir: "ltr" }, `${a.capabilities.join(", ")} · ${a.steps_used}/${a.step_budget}` +
          (a.parent_agent_id ? ` · ← ${names.get(a.parent_agent_id) || ""}` : "")),
        el("div", { class: "text", dir: "auto" }, a.objective),
        ...(alive ? [el("div", { class: "row" },
            a.state === "running" ? act(t("pause"), "state", { id: a.agent_id, state: "paused" }) : act(t("resume_agent"), "state", { id: a.agent_id, state: "running" }),
            act(t("stop_agent"), "state", { id: a.agent_id, state: "stopped" })),
          el("div", { class: "row" }, category, el("button", { type: "button", onclick: async () => {
            try { await api("privacy/rule", { kind: "agent", subject: a.agent_id, resource: "memory:" + category.value, allowed: false });
              $("#notice").textContent = `${t("done")} ✓`; } catch (e) { $("#notice").textContent = e.message; }
          } }, t("block")), a.blocked.length ? el("span", { class: "meta", dir: "ltr" }, a.blocked.join(", ")) : null),
          el("div", { class: "row" }, title, tool, input, after,
            act(t("give_task"), "task", () => ({ agent: a.agent_id, title: title.value, tool: tool.value, input: input.value, after: after.value })))] : []));
    }),
    ...d.tasks.map((x) => el("div", { class: "meta", dir: "auto" },
      `${x.title} · ${x.status}${x.last_error ? " · " + x.last_error : ""}${x.agent_id ? " · " + (names.get(x.agent_id) || "") : ""}`)),
  ];
});

const Privacy = ownerView("privacy", (d, act) => {
  const category = choose("category", d.categories.map((c) => [c, c])), hours = field(t("hours"));
  hours.value = "24";
  const kind = choose("kind", d.kinds.map((k) => [k, k])), subject = field(t("rule_subject")), resource = field(t("rule_resource"));
  const provider = choose("provider", ["ollama", "openrouter", "openai", "gemini"].map((x) => [x, x]));
  const model = choose("model", [["", "default"], ...d.model.local.map((m) => [m.name, `${m.name} (${m.mb} MB)`])]);
  provider.value = d.model.provider; model.value = d.model.name || "";
  return [
    el("div", { class: "card row" }, el("strong", {}, t("answered_by")), provider, model,
      el("button", { type: "button", onclick: async () => {
        try { await api("models", { provider: provider.value, model: model.value }); $("#notice").textContent = `${t("done")} ✓`; }
        catch (e) { $("#notice").textContent = e.message; } } }, t("save")),
      el("span", { class: "meta", dir: "ltr" }, d.model.loaded.join(", "))),
    ...d.modes.map((m) => el("div", { class: "card row" }, el("span", {}, (m === d.mode ? "● " : "○ ") + t("mode_" + m)),
      m === d.mode ? null : act(t("save"), "mode", { mode: m }))),
    el("p", { class: "meta" }, t("redaction_note")),
    el("div", { class: "card row" }, el("strong", {}, t("release")), category, hours,
      act(t("allow"), "rule", () => ({ kind: "external", subject: "models", resource: category.value, allowed: true, hours: Number(hours.value) }))),
    el("div", { class: "card row" }, kind, subject, resource,
      act(t("add_rule"), "rule", () => ({ kind: kind.value, subject: subject.value, resource: resource.value, allowed: false }))),
    el("h2", {}, t("rules")),
    ...d.rules.map((r) => el("div", { class: "card row" }, el("span", { dir: "ltr" },
      `${r.kind} · ${r.subject} · ${r.resource} · ${r.allowed ? "allow" : "block"}${r.expires_at ? " → " + when(r.expires_at) : ""}`),
      act(t("remove"), "rule", { kind: r.kind, subject: r.subject, resource: r.resource, remove: true }))),
    el("h2", {}, t("recent_out")),
    table(d.sent.map((s) => ({ ...s, at: when(s.at) })), ["at", "destination", "mode", "hidden", "outcome"]),
  ];
});

const Memory = ownerView("memory", (d, act) => [
  ...d.conflicts.map((c) => el("div", { class: "card bad" }, el("span", { dir: "auto" }, c.content), act(t("keep_this"), "change", { id: c.id, action: "keep" }))),
  ...(d.memories.length ? [] : [el("p", {}, t("empty"))]),
  ...d.memories.map((m) => el("div", { class: "card" }, el("div", { class: "text", dir: "auto" }, m.content),
    el("div", { class: "meta", dir: "auto" }, `${m.type} · ${m.source} · ${t(m.shareable ? "shareable_" : "private_")}`),
    el("div", { class: "row" }, act(t(m.shareable ? "make_private" : "make_shareable"), "change", { id: m.id, action: m.shareable ? "private" : "shareable" }),
      act(t("remove"), "change", { id: m.id, action: "delete" })))),
]);

const Mac = ownerView("mac", (d) => {
  const run = (label, tool, input) => el("button", { type: "button", onclick: async () => {
    try {
      const out = await api("mac/do", { tool, input: JSON.stringify(typeof input === "function" ? input() : input) });
      $("#notice").textContent = out.state === "done" ? `${t("done")} ✓` : t("needs_approval");
    } catch (e) { $("#notice").textContent = `${t("failed")}: ${e.message}`; }
  } }, label);
  const allow = (label, name, allowed) => el("button", { type: "button", onclick: async () => {
    try { await api("mac/service", { label: name, allowed }); $("#notice").textContent = `${t("done")} ✓`; }
    catch (e) { $("#notice").textContent = `${t("failed")}: ${e.message}`; }
  } }, label);
  const title = field(t("note_title")), body = field(t("note_body"));
  return [
    el("h2", {}, t("displays")), d.display_error ? el("p", { class: "bad" }, d.display_error) : null,
    ...d.displays.map((s) => {
      const mode = choose("mode", s.modes.map((m) => [`${m.width},${m.height},${m.hz}`, `${m.width}×${m.height} @${m.hz}`]));
      mode.value = `${s.width},${s.height},${s.hz}`;
      return el("div", { class: "card row" }, el("span", { dir: "ltr" }, `${s.builtin ? "Built-in" : "External"} ${s.width}×${s.height}`), mode,
        run(t("set_res"), "mac.set_display_mode", () => { const [width, height, hz] = mode.value.split(",").map(Number); return { display: s.id, width, height, hz }; }));
    }),
    el("h2", {}, t("post_note")), el("div", { class: "card row" }, title, body, run(t("post_note"), "mac.notify", () => ({ title: title.value, body: body.value }))),
    el("p", { class: "meta" }, t("mac_limits")),
    el("h2", {}, t("services")), d.service_error ? el("p", { class: "bad" }, d.service_error) : null,
    ...d.services.map((s) => el("div", { class: "card row" }, el("span", { dir: "ltr" }, `${s.running ? "●" : "○"} ${s.label}`),
      ...(s.allowed ? [run(t("start_s"), "mac.service_control", { label: s.label, action: "start" }),
        run(t("restart_s"), "mac.service_control", { label: s.label, action: "restart" }),
        run(t("stop_s"), "mac.service_control", { label: s.label, action: "stop" }),
        allow(t("forbid_control"), s.label, false)] : [allow(t("allow_control"), s.label, true)]))),
  ];
});

const Backup = ownerView("backup", (d, act) => {
  const name = field(t("backup_name")), keys = box(t("with_keys"), false);
  return [
    el("div", { class: "card" }, el("div", { class: "meta", dir: "ltr" }, d.folder), name, keys,
      act(t("save_backup"), "save", () => ({ name: name.value, with_keys: keys.firstChild.checked })),
      el("p", { class: "meta" }, t("backup_note"))),
    ...d.backups.map((b) => el("div", { class: "meta", dir: "ltr" }, b)),
  ];
});

Object.assign(T.en, { workbench:"Workbench", run:"Run", confirm_word:"Type CONFIRM" });
Object.assign(T.ar, { workbench:"الأدوات", run:"شغل", confirm_word:"اكتب «تأكيد»" });

const Workbench = ownerView("workbench", (d) => {
  const groups = [...new Set(d.actions.map((a) => a.group))];
  return groups.map((g) => el("details", { class: "card" }, el("summary", {}, g),
    ...d.actions.filter((a) => a.group === g).map((a) => {
      const inputs = a.fields.map((f) => field(f));
      const sure = a.confirm ? field(t("confirm_word")) : null;
      const out = el("pre", { class: "text", dir: "auto" });
      return el("div", { class: "card" }, el("strong", {}, a[lang] || a.en),
        el("div", { class: "row" }, ...inputs, sure, el("button", { type: "button", onclick: async (e) => {
          e.target.disabled = true; out.textContent = t("working");
          const values = Object.fromEntries(a.fields.map((f, i) => [f, inputs[i].value]));
          if (sure) values.confirm = sure.value;
          try { out.textContent = (await api("workbench/run", { id: a.id, values })).text; }
          catch (err) { out.textContent = err.message; }
          e.target.disabled = false;
        } }, t("run"))), out);
    })));
});
Object.assign(T.en, { answered_by:"Answered by" });
Object.assign(T.ar, { answered_by:"مين بيرد" });
