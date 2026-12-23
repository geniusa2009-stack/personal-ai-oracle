"""What Oracle does with words the owner spoke (or typed in the voice box).

There is no second assistant here: every command goes to the module that already owns it, and tools only run through
capability_gateway. A voice is not proof of identity (anyone in the room, a video, or a mis-hearing can produce one), so
nothing is approved, sent or executed by voice alone: actions become a proposal the owner confirms on screen.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from typing import Any
from urllib.parse import urlsplit

import ai_core
import capability_gateway as gateway
import llm_provider
import mcp_tools
import oracle_contracts as contracts
import oracle_memory  # noqa: F401  (registers the memory tools)
import speech_engine

CONFIRM_SECONDS = 120
CONVERSATION_IDLE_SECONDS = 900
MAX_TURNS = 8

_T = {
    "en": {"stopped": "Okay.", "screen": "For safety I can't approve or send by voice. Use the buttons on screen.",
           "status": "{sends} messages to approve, {approvals} actions waiting, {items} things needing attention, "
                     "{promises} open commitments and {tasks} active tasks.",
           "saved": "Saved: {x}", "nothing": "I have nothing saved about that.", "failed": "I couldn't do that: {x}",
           "confirm_run": "Should the agents work on this? Confirm on screen: {x}",
           "confirm_open": "Open {x}? Confirm on screen.", "waiting": "Approve it on screen, then press confirm again.",
           "done": "Done.", "external": "That needs an AI model. No local model is set up, and you have not allowed "
                                        "sending your words to an outside service.",
           "confirm_tool": "Use {x}? Confirm on screen.", "confirm_resume": "Approve it on screen, then confirm to continue.",
           "expired": "That request expired. Say it again.", "empty": "I didn't hear anything."},
    "ar": {"stopped": "حاضر.", "screen": "للأمان مش هقدر أوافق أو أبعت بالصوت. استخدم الزراير على الشاشة.",
           "status": "عندك {sends} رسايل مستنية موافقة، و{approvals} إجراءات مستنية، و{items} حاجات محتاجة انتباهك، "
                     "و{promises} التزامات مفتوحة، و{tasks} مهام شغالة.",
           "saved": "حفظت: {x}", "nothing": "مفيش حاجة محفوظة عن ده.", "failed": "معرفتش أعمل ده: {x}",
           "confirm_run": "أخلي الوكلاء يشتغلوا على ده؟ أكد على الشاشة: {x}",
           "confirm_open": "أفتح {x}؟ أكد على الشاشة.", "waiting": "وافق عليه على الشاشة وبعدين اضغط تأكيد تاني.",
           "done": "تم.", "external": "ده محتاج نموذج ذكاء اصطناعي. مفيش نموذج محلي، ومسمحتش إن كلامك يتبعت لخدمة "
                                      "خارجية.",
           "confirm_tool": "أستخدم {x}؟ أكد على الشاشة.", "confirm_resume": "وافق على الشاشة وبعدين أكد علشان أكمل.",
           "expired": "الطلب ده انتهى. قوله تاني.", "empty": "مسمعتش حاجة."},
}


def normalize(text: str) -> str:
    text = re.sub(r"[\u064B-\u0652\u0640]", "", text.lower())
    text = text.translate(str.maketrans("أإآىة", "ااايه"))
    return " ".join(re.sub(r"[^\w\s\u0600-\u06FF]|[،؟؛]", " ", text).split())


def strip_wake(text: str, phrase: str) -> str | None:
    """The command after the wake phrase, or None when the utterance was not addressed to Oracle."""
    wanted = {normalize(phrase)}
    if wanted == {"oracle"}:
        wanted |= {"اوراكل", "يا اوراكل", "hey oracle"}
    words = text.split()
    for n in (1, 2, 3):
        if normalize(" ".join(words[:n])) in wanted:
            return " ".join(words[n:]).strip(" ،,.:!?؟")
    return None


def _after(text: str, pattern: str) -> str:
    """Match on the normalized words, return the same words from the original (so names keep their spelling)."""
    words, plain = text.split(), [normalize(w) for w in text.split()]
    m = re.match(pattern, " ".join(w for w in plain if w))
    if not m:
        return ""
    skipped = len(m[0].split())
    kept = [w for w, p in zip(words, plain) if p]
    return " ".join(kept[skipped:]).strip(" ،,.:!?؟")


def local_model() -> bool:
    """True only when the default model provider is Ollama on this machine."""
    if ai_core.default_provider_name() != "ollama" or not os.environ.get("OLLAMA_MODEL", "").strip():
        return False
    host = urlsplit(os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")).hostname or ""
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Conversation:
    """One owner's spoken conversation. Kept in memory only; it is gone when the process stops."""

    def __init__(self) -> None:
        self.turns: deque[dict[str, str]] = deque(maxlen=MAX_TURNS * 2)
        self.pending: dict[str, dict[str, Any]] = {}
        self.seen = 0.0
        self.lock = threading.Lock()

    def reset(self) -> None:
        with self.lock:
            self.turns.clear()
            self.pending.clear()

    # ------------------------------------------------------------------------------------------ routing
    def handle(self, text: str) -> dict[str, Any]:
        text = " ".join(str(text).split())[:2000]
        lang = speech_engine.language_of(text)
        plain = normalize(text)
        if not plain:
            return self._reply(lang, "empty", _T[lang]["empty"])
        with self.lock:
            if time.monotonic() - self.seen > CONVERSATION_IDLE_SECONDS:
                self.turns.clear()
            self.seen = time.monotonic()
        if re.fullmatch(r"(stop|cancel|quiet|be quiet|shut up|never ?mind|اسكت|كفايه|خلاص|بس كده|الغي)( oracle)?", plain):
            self.pending.clear()
            return self._reply(lang, "interrupt", _T[lang]["stopped"])
        if re.match(r"(approve|send it|confirm|yes send|deny|وافق|ابعت|ابعتها|اكد)\b", plain):
            return self._reply(lang, "screen_only", _T[lang]["screen"])
        if re.search(r"(what s|what is|anything) (pending|waiting)|\bbrief(ing)? me\b|^(oracle )?((give me|what s|what is) )?((my|the) )?(status|briefing)$|"
                     r"(ايه اللي|في ايه) مستني|^(\S+ )?\S*مستنيني( \S+){0,2}$|\b(ايه|اي)\b.*مستني|مستني\w* (ايه|اي)\b|عندي ايه|ملخص (اليوم|النهارده)", plain):
            counts = contracts.overview()["counts"]
            return self._reply(lang, "status", _T[lang]["status"].format(**counts))
        if content := _after(text, r"(remember that|remember|افتكر ان|افتكر|خلي بالك ان)\b"):
            return self._remember(lang, content)
        if query := _after(text, r"(what do you (remember|know) about|فاكر ايه عن|تعرف ايه عن)\b"):
            return self._recall(lang, query)
        if match := mcp_tools.match_spoken(text):
            tool_id, arguments, label = match
            return self._propose(lang, "tool", label, _T[lang]["confirm_tool"].format(x=label),
                                 tool=tool_id, arguments=arguments)
        if app := _after(text, r"(open|launch|افتح)\b"):
            app = re.sub(r"^(the app|app|تطبيق|برنامج)\s+", "", app, flags=re.I)
            return self._propose(lang, "open", app, _T[lang]["confirm_open"].format(x=app))
        if task := _after(text, r"(start a task to|start a task|run a task to|run a task|task|اعمل تاسك|اعمل مهمه|نفذ)\b"):
            return self._propose(lang, "run", task, _T[lang]["confirm_run"].format(x=task))
        return self._chat(lang, text)

    def _reply(self, lang: str, intent: str, text: str, **extra: Any) -> dict[str, Any]:
        return {"intent": intent, "lang": lang, "text": text, **extra}

    def _invoke(self, tool: str, payload: dict[str, Any]) -> dict[str, Any]:
        return gateway.invoke(gateway.Request(tool, payload, contracts.owner_scope()))

    def _remember(self, lang: str, content: str) -> dict[str, Any]:
        # unverified: the words came from speech recognition, which the owner has not proof-read
        out = self._invoke("memory.remember", {"content": content, "certainty": "unverified"})
        if out["status"] != "success":
            return self._reply(lang, "remember", _T[lang]["failed"].format(x=out["result"]))
        return self._reply(lang, "remember", _T[lang]["saved"].format(x=content))

    def _recall(self, lang: str, query: str) -> dict[str, Any]:
        out = self._invoke("memory.recall", {"query": query, "limit": 3})
        items = json.loads(out["result"]) if out["status"] == "success" else []
        said = " — ".join(i["content"] for i in items)
        return self._reply(lang, "recall", said or _T[lang]["nothing"])

    # ------------------------------------------------------------------------------------------ confirmed actions
    def _propose(self, lang: str, kind: str, value: str, say: str, **extra: Any) -> dict[str, Any]:
        token = secrets.token_urlsafe(12)
        now = time.monotonic()
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v["until"] > now}
            self.pending[token] = {"kind": kind, "value": value, "lang": lang, "until": now + CONFIRM_SECONDS, **extra}
        return self._reply(lang, "proposal", say, confirm={"id": token, "kind": kind, "value": value})

    def confirm(self, token: str) -> dict[str, Any]:
        """Run a proposal the owner accepted on screen. Each proposal runs at most once."""
        with self.lock:
            item = self.pending.pop(token, None)
        if item is None or item["until"] <= time.monotonic():
            return self._reply("en", "expired", _T["en"]["expired"])
        lang, value = item["lang"], item["value"]
        if item["kind"] == "open":
            out = self._invoke("local.open_app", {"application": value})
            if out["status"] == "awaiting_approval":
                return self._propose(lang, "open", value, _T[lang]["waiting"])
            ok = out["status"] == "success" and out.get("exit_code", 0) == 0
            return self._reply(lang, "open", _T[lang]["done"] if ok else _T[lang]["failed"].format(x=out["result"][:200]))
        if item["kind"] == "tool":
            out = self._invoke(item["tool"], item["arguments"])
            if out["status"] == "awaiting_approval":
                return self._propose(lang, "tool", value, _T[lang]["waiting"], tool=item["tool"],
                                     arguments=item["arguments"])
            said = str(out.get("result", ""))[:1500]
            return self._reply(lang, "tool", said or _T[lang]["done"] if out["status"] == "success"
                               else _T[lang]["failed"].format(x=said[:300]))
        return self._run_agents(lang, value, item.get("checkpoint", ""))

    def _run_agents(self, lang: str, task: str, checkpoint: str = "") -> dict[str, Any]:
        cfg = speech_engine.settings()
        # the orchestrator may fall back between providers, so only the owner's consent covers running it
        only_local = local_model() and llm_provider.configured_provider_names() == ["ollama"]
        if not cfg["allow_external_ai"] and not only_local:
            return self._reply(lang, "external", _T[lang]["external"])
        import agent_orchestrator
        scope = contracts.owner_scope()
        try:
            if checkpoint:       # continue exactly the paused action, once the owner has approved it
                out = agent_orchestrator.resume(checkpoint, scope=scope)
            else:
                out = agent_orchestrator.run(task, workflow_scope=scope, memory_scope=scope if only_local else None)
        except agent_orchestrator.AgentError as exc:
            return self._reply(lang, "task", _T[lang]["failed"].format(x=str(exc)[:300]))
        if out.get("approval_pending"):
            if not out.get("checkpoint_id"):
                return self._reply(lang, "task", _T[lang]["screen"])
            return self._propose(lang, "run", task, _T[lang]["confirm_resume"], checkpoint=out["checkpoint_id"])
        said = str(out.get("answer") or _T[lang]["done"])
        return self._reply(lang, "task", said[:1500])

    # ------------------------------------------------------------------------------------------ conversation
    def _chat(self, lang: str, text: str) -> dict[str, Any]:
        local = local_model()
        if not local and not speech_engine.settings()["allow_external_ai"]:
            return self._reply(lang, "external", _T[lang]["external"])
        system = ai_core.system_prompt("friendly", "Your reply will be spoken aloud: answer briefly, without lists or "
                                                   "markdown, in the same language mix the user used.")
        with self.lock:
            messages = [{"role": "system", "content": system}, *self.turns, {"role": "user", "content": text}]
        try:
            if local:       # call Ollama directly: no fallback to a hosted or paid provider, and memory stays here
                provider = llm_provider.build_provider("ollama")
                said = provider.chat(ai_core._messages_with_memory(messages, contracts.owner_scope(), local=True))
            else:           # an outside service gets the spoken words only, never stored memories
                said = ai_core.chat(messages)
        except llm_provider.OracleProviderError as exc:
            return self._reply(lang, "chat", _T[lang]["failed"].format(x=str(exc)[:200]))
        with self.lock:
            self.turns.extend(({"role": "user", "content": text}, {"role": "assistant", "content": said}))
        return self._reply(speech_engine.language_of(said), "chat", said)
