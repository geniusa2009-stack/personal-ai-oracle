"""The older Streamlit screens' capabilities, as owner actions the Control Center can list and run.

Each action is a plain call into the same module the Streamlit screen used. The two that publish to an outside service
go through the gateway and wait for approval. Secrets in the vault are never returned.
"""
from __future__ import annotations

import json
from typing import Any, Callable

import ai_core
import database
import db
import oracle_contracts as contracts

ACTIONS: dict[str, dict[str, Any]] = {}
CONFIRM_WORDS = {"تأكيد", "CONFIRM"}


class WorkbenchError(ValueError):
    pass


def action(action_id: str, group: str, en: str, ar: str, *fields: str, confirm: bool = False):
    def add(work: Callable[[dict], Any]):
        ACTIONS[action_id] = {"id": action_id, "group": group, "en": en, "ar": ar, "fields": list(fields),
                              "confirm": confirm, "run": work}
        return work
    return add


def catalog() -> list[dict[str, Any]]:
    return [{k: v for k, v in a.items() if k != "run"} for a in ACTIONS.values()]


def run(action_id: str, values: dict[str, str]) -> Any:
    item = ACTIONS.get(action_id)
    if item is None:
        raise WorkbenchError("unknown action")
    values = {k: str(values.get(k, ""))[:20_000].strip() for k in (*item["fields"], "confirm")}
    if item["confirm"] and values["confirm"] not in CONFIRM_WORDS:
        raise WorkbenchError("type CONFIRM or تأكيد to do this")
    db.init_db()
    database.init_database()
    return item["run"](values)


def _number(value: str, default: float = 0) -> float:
    try:
        return float(value) if value else default
    except ValueError as exc:
        raise WorkbenchError(f"{value!r} is not a number") from exc


def _need(values: dict, *names: str) -> None:
    missing = [n for n in names if not values[n]]
    if missing:
        raise WorkbenchError("fill in: " + ", ".join(missing))


def _gated(tool_id: str, payload: dict, send: Callable[[dict], dict]) -> dict:
    import capability_gateway as gateway
    gateway.register_tool(gateway.ToolSpec(tool_id, "publish.external", frozenset({"unknown"}),
                                           lambda p, s: {"status": "success", "result": send(p)}, "workbench"),
                          scope=contracts.owner_scope())
    out = gateway.invoke(gateway.Request(tool_id, payload, contracts.owner_scope(), actor="owner"))
    if out.get("status") == "awaiting_approval":
        return {"state": "awaiting approval: approve it under Approvals, then run the same action again"}
    return {"state": out.get("status"), "result": out.get("result")}


# ---------------------------------------------------------------- journal and opportunities
@action("journal.save", "journal", "Save a daily entry", "سجل يوميتك", "text")
def _journal(v):
    _need(v, "text")
    db.save_entry(v["text"], [])
    return "saved"


@action("radar.scan", "opportunities", "Scan for opportunities now", "دور على فرص دلوقتي")
def _scan(v):
    import radar
    return radar.run_opportunity_scan(log=lambda *_: None)


@action("radar.list", "opportunities", "Saved opportunities", "الفرص المحفوظة", "category")
def _opps(v):
    return db.list_opportunities(category=v["category"] or "all", limit=80)


@action("radar.clear", "opportunities", "Delete all saved opportunities", "امسح كل الفرص", confirm=True)
def _opps_clear(v):
    db.clear_opportunities()
    return "deleted"


@action("radar.keywords", "opportunities", "Search keywords (empty shows them)", "كلمات البحث", "keywords")
def _keywords(v):
    if v["keywords"]:
        db.set_setting("keywords", v["keywords"])
    return db.get_setting("keywords", "")


# ---------------------------------------------------------------- scholarships
@action("scholar.ask", "scholarships", "Ask the scholarship expert", "اسأل خبير المنح", "text")
def _ask(v):
    import scholarship_expert
    _need(v, "text")
    return scholarship_expert.answer_scholarship_query(v["text"], use_web=True)


@action("scholar.search", "scholarships", "Search the built-in scholarships", "دور في المنح", "text", "level")
def _search(v):
    import scholarship_expert
    return [scholarship_expert.format_scholarship(s)
            for s in scholarship_expert.search_scholarships(v["text"], level=v["level"] or None)]


@action("scholar.discovered", "scholarships", "Discovered scholarships", "المنح المكتشفة")
def _found(v):
    return database.list_discovered_scholarships(limit=200)


@action("scholar.clear", "scholarships", "Delete discovered scholarships", "امسح المنح المكتشفة", confirm=True)
def _found_clear(v):
    database.clear_discovered()
    return "deleted"


@action("scholar.statement", "scholarships", "Improve a personal statement", "حسن خطاب النوايا", "text", "program", "tier")
def _statement(v):
    import advanced_scholarship
    _need(v, "text")
    return advanced_scholarship.optimize_personal_statement(v["text"], v["program"], v["tier"] or "top_global")


@action("scholar.cv", "scholarships", "Improve a CV", "حسن السيرة الذاتية", "text", "role")
def _cv(v):
    import advanced_scholarship
    _need(v, "text")
    return advanced_scholarship.optimize_cv(v["text"], v["role"])


@action("scholar.interview", "scholarships", "Interview practice (empty answer starts)", "تدريب المقابلة",
        "scholarship", "history", "answer")
def _interview(v):
    import advanced_scholarship
    name = v["scholarship"] or "Chevening"
    if not v["answer"]:
        return advanced_scholarship.start_apex_interview(name)
    return advanced_scholarship.apex_interview_turn(name, v["history"], v["answer"])


# ---------------------------------------------------------------- WhatsApp
@action("whatsapp.drafts", "whatsapp", "Drafts, chats and contacts", "المسودات والمحادثات")
def _drafts(v):
    return {"drafts": db.list_wa_messages(status="draft", limit=50), "chats": database.list_chats(limit=30),
            "contacts": db.list_contacts()}


@action("whatsapp.preview", "whatsapp", "Preview a reply (nothing is sent)", "جرب رد من غير إرسال",
        "text", "relationship")
def _preview(v):
    import whatsapp_agent
    _need(v, "text")
    return whatsapp_agent.generate_reply(v["text"], {"relationship": v["relationship"], "name": ""})


@action("whatsapp.approve", "whatsapp", "Approve and SEND a draft", "وافق وابعت المسودة",
        "message_id", "contact_id", "shown_text", "send_text", confirm=True)
def _approve(v):
    import whatsapp_agent
    _need(v, "message_id", "contact_id", "shown_text", "send_text")
    return whatsapp_agent.approve_edited_draft(int(_number(v["message_id"])), v["contact_id"], v["shown_text"],
                                               v["send_text"])


@action("whatsapp.contact", "whatsapp", "Set a contact's relationship and notes", "علاقة وملاحظات جهة اتصال",
        "contact_id", "relationship", "notes")
def _contact(v):
    _need(v, "contact_id")
    db.update_contact(v["contact_id"], relationship=v["relationship"], notes=v["notes"])
    return "saved"


# ---------------------------------------------------------------- schedule and content
@action("schedule.build", "day", "Build today's schedule (one goal per line)", "ابني جدول اليوم",
        "goals", "wake", "sleep")
def _schedule(v):
    import hyper_scheduler
    conn = db.get_conn()
    try:
        entries = [r["text"] for r in conn.execute("SELECT text FROM entries ORDER BY id DESC LIMIT 8").fetchall()]
    finally:
        conn.close()
    return hyper_scheduler.generate_and_save([g.strip() for g in v["goals"].splitlines() if g.strip()],
                                             v["wake"] or "08:00", v["sleep"] or "00:00", entries)


@action("content.make", "content", "Write content in your style", "اكتب محتوى بأسلوبك", "type", "topic")
def _content(v):
    import content_factory
    _need(v, "topic")
    kind = v["type"] or next(iter(content_factory.CONTENT_TYPES))
    text = "".join(content_factory.stream_content(kind, v["topic"]))
    database.save_content(kind, v["topic"], text)
    return text


@action("content.list", "content", "Content archive", "أرشيف المحتوى")
def _content_list(v):
    return database.list_content(limit=20)


@action("hub.list", "features", "List every feature", "كل الميزات")
def _features(v):
    import features
    return [{"id": f["id"], "name": f["name"], "kind": f["kind"]} for f in features.FEATURES]


@action("hub.run", "features", "Run a feature by number", "شغل ميزة برقمها", "feature_id", "text")
def _feature(v):
    import features
    _need(v, "feature_id")
    return features.run_feature(int(_number(v["feature_id"])), v["text"])


@action("chat.ask", "chat", "Chat (tone: friendly, professional, coach, strict)", "شات", "text", "tone")
def _chat(v):
    _need(v, "text")
    return ai_core.chat([{"role": "system", "content": ai_core.system_prompt(v["tone"] or "friendly")},
                         {"role": "user", "content": v["text"]}], memory_scope=contracts.owner_scope())


@action("research.run", "research", "Evidence-first research", "بحث بمصادر", "text")
def _research(v):
    import deep_research
    _need(v, "text")
    return deep_research.run_research(v["text"], memory_scope=contracts.owner_scope())


# ---------------------------------------------------------------- life and money trackers
@action("life.wellbeing", "life", "Log mood, energy, stress (1-10)", "سجل المود والطاقة",
        "mood", "energy", "stress", "note")
def _wellbeing(v):
    if v["mood"]:
        database.add_wellbeing(int(_number(v["mood"])), int(_number(v["energy"])), int(_number(v["stress"])), v["note"])
    return database.list_wellbeing(30)


@action("life.finance", "life", "Money in and out (empty amount shows)", "الحركات المالية",
        "type", "category", "amount", "note")
def _finance(v):
    if v["amount"]:
        database.add_finance("", v["type"] or "expense", v["category"], _number(v["amount"]), "EGP", v["note"])
    return {"summary": database.finance_summary(), "rows": database.list_finance(50)}


@action("life.revenue", "life", "Income streams", "قنوات الدخل", "stream", "amount", "currency", "note")
def _revenue(v):
    if v["amount"]:
        database.add_revenue_stream(v["stream"], _number(v["amount"]), v["currency"] or "USD", v["note"])
    return database.roi_dashboard()


@action("life.promises", "life", "Promises and bills", "الوعود والفواتير", "person", "promise", "due")
def _promises(v):
    if v["promise"]:
        database.add_promise(v["person"], v["promise"], v["due"])
    return {"promises": database.list_promises(50), "bills": database.list_bills(50)}


@action("life.bill", "life", "Add a bill", "ضيف فاتورة", "name", "amount", "cycle", "next_due", "note")
def _bill(v):
    _need(v, "name", "amount")
    database.add_bill(v["name"], _number(v["amount"]), v["cycle"] or "monthly", v["next_due"], v["note"])
    return database.list_bills(50)


# ---------------------------------------------------------------- income
@action("income.proposal", "income", "Write a proposal", "اكتب عرض", "text", "skills", "rate", "currency")
def _proposal(v):
    import income_hunter
    _need(v, "text")
    return income_hunter.tailor_proposal(v["text"], v["skills"], _number(v["rate"]), v["currency"] or "USD")


@action("income.proposals", "income", "Saved proposals", "العروض المحفوظة")
def _proposals(v):
    return database.list_proposals(20)


@action("income.ebook", "income", "Compile an e-book", "جمع كتاب إلكتروني", "title", "source", "price")
def _ebook(v):
    import income_hunter
    _need(v, "title")
    return income_hunter.compile_ebook(v["title"], v["source"] or "scholarships", _number(v["price"], 9.99))


@action("income.paylink", "income", "Create a payment link (needs approval)", "لينك دفع", "product", "price")
def _paylink(v):
    import income_hunter
    _need(v, "product", "price")
    payload = {"product": v["product"], "price": _number(v["price"])}
    return _gated("publish.payment_link", payload, lambda p: income_hunter.create_payment_link(p["product"], p["price"]))


@action("income.affiliate", "income", "Find affiliate products", "منتجات عمولة", "niche")
def _affiliate(v):
    import income_hunter
    return income_hunter.find_affiliate_products(v["niche"] or "courses")


@action("income.review", "income", "Write a product review", "اكتب مراجعة", "product", "link")
def _review(v):
    import income_hunter
    _need(v, "product")
    return income_hunter.write_review(v["product"], v["link"])


@action("income.article", "income", "Write an SEO article", "مقال SEO", "keyword", "niche")
def _article(v):
    import income_hunter
    _need(v, "keyword")
    return income_hunter.generate_seo_article(v["keyword"], v["niche"] or "المنح والبيزنس")


@action("income.wordpress", "income", "Publish to WordPress as a draft (needs approval)", "انشر مسودة على ووردبريس",
        "title", "content")
def _wordpress(v):
    import income_hunter
    _need(v, "title", "content")
    return _gated("publish.wordpress", {"title": v["title"], "content": v["content"]},
                  lambda p: income_hunter.publish_to_wordpress(p["title"], p["content"], "draft"))


@action("income.sales", "income", "Record a sale; totals and forecast", "سجل بيع وشوف التوقع",
        "product", "amount", "currency")
def _sale(v):
    import income_hunter
    if v["amount"]:
        database.record_sale(v["product"] or "product", _number(v["amount"]), v["currency"] or "USD")
    return {"summary": database.revenue_summary(), "forecast": income_hunter.predict_revenue()}


# ---------------------------------------------------------------- discipline
def _discipline(action_id: str, en: str, ar: str, function: str, *fields: str):
    def work(v):
        import discipline_oracle
        return getattr(discipline_oracle, function)(*[v[f] for f in fields])
    action(action_id, "discipline", en, ar, *fields)(work)


_discipline("focus.council", "Council of masters", "مجلس الحكماء", "compile_masters_council", "situation")
_discipline("focus.roadmap", "Roadmap to a goal", "خريطة لهدف", "generate_hyper_realistic_roadmap", "goal", "skills")
_discipline("focus.courses", "Today's course order (one per line)", "أمر الكورسات النهارده", "daily_course_enforcer",
            "courses")
_discipline("focus.filter", "Filter titles and links", "فلتر العناوين", "inbound_value_filtration_loop", "items")
_discipline("focus.script", "YouTube script", "سيناريو يوتيوب", "youtube_trend_scout", "niche")
_discipline("focus.comments", "Draft comment replies", "ردود الكومنتات", "youtube_comment_drafts", "comments")
_discipline("focus.direct", "Point me to focus", "وجهني", "sovereign_focus_prompt", "context")


@action("focus.blocklist", "discipline", "Distraction block list", "قائمة الحجب", "hours")
def _blocklist(v):
    import discipline_oracle
    return discipline_oracle.activate_distraction_blocker(int(_number(v["hours"], 3)))


@action("focus.history", "discipline", "Milestones and past orders", "المعالم والأوامر")
def _history(v):
    return {"milestones": database.list_milestones(limit=200), "orders": database.list_discipline(20)}


# ---------------------------------------------------------------- records
@action("records.workflows", "records", "Recent workflow runs", "آخر عمليات التنفيذ")
def _runs(v):
    import workflow_ledger
    return workflow_ledger.list_runs(contracts.owner_scope(), limit=30)


@action("records.models", "records", "Model health (no prompts kept)", "صحة النماذج")
def _models(v):
    import model_observability
    return model_observability.summary(contracts.owner_scope(), limit=1000)


@action("records.vault", "records", "Vault entries (secrets are not shown)", "محتويات الخزنة")
def _vault(v):
    return [{"label": item["label"], "username": item["username"], "created_at": item["created_at"]}
            for item in database.list_vault(reveal=False)]


@action("records.wipe", "records", "Wipe sensitive records (cannot be undone)", "امسح السجلات الحساسة نهائيا",
        confirm=True)
def _wipe(v):
    return database.panic_wipe()


def as_text(result: Any) -> str:
    return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=2, default=str)
