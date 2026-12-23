"""
integrations.py — one honest registry of the capabilities studied from six external assistants.

No external project is installed, imported or run. Every implemented entry is Oracle code; ``source`` records where the
idea was studied and that project's license (see docs/architecture/license-and-dependency-audit.md). ``status``:
implemented | unverified_externally | partial | not_implemented. ``python integrations.py`` prints the table with live
health checks.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Capability:
    name: str
    source: str            # project (license)
    status: str
    entry: str = ""        # "module:function" that owns the capability
    gateway_tool: str = "" # set when agents can reach it, always through capability_gateway
    note: str = ""


_MEMO, _YEOMAN, _MIRA = "Memo (AGPL-3.0)", "Yeoman (MIT)", "MIRA (AGPL-3.0)"
_SENT, _AETHON, _GOTO = "Sentient (AGPL-3.0)", "AETHON (PolyForm NC)", "goto-assistant (MIT)"

CAPABILITIES: tuple[Capability, ...] = (
    Capability("outbound_state_machine", _YEOMAN, "implemented", "channel_layer:approve_and_send"),
    Capability("receipt_reconciliation", _YEOMAN, "unverified_externally", "channel_layer:claim_event", note="never tried against Meta"),
    Capability("learn_from_owner_edits", _MEMO, "implemented", "channel_layer:revise_draft"),
    Capability("follow_up_radar", _MEMO, "implemented", "proactive:scan"),
    Capability("daily_briefing", f"{_MEMO}; {_SENT}", "implemented", "proactive:daily_briefing"),
    Capability("quiet_hours_and_caps", _MIRA, "implemented", "notifications:tick", note="Mac notifications; no mobile push"),
    Capability("conversation_recall", _GOTO, "implemented", "channel_layer:search_history", "channel.search"),
    Capability("contact_scoped_memory", _SENT, "implemented", "channel_layer:contact_context", "channel.recall"),
    Capability("channel_adapters", f"{_MIRA}; {_GOTO}", "partial", "channel_layer:get_transport",
               note="Meta Cloud and a loopback bridge only"),
    Capability("mcp_broker", _GOTO, "partial", "capability_gateway:declare_mcp_tool",
               note="owner registers servers in a file, activates reviewed tools; stdio only; tested with a stand-in"),
    Capability("specialist_agents", _AETHON, "partial", "agent_system:delegate", note="pre-existing; nothing added"),
    Capability("voice", "Oracle (independent); whisper.cpp (MIT) as optional runtime", "partial",
               "speech_api:register", note="local whisper.cpp measured on synthetic speech; real speech untested"),
    Capability("personal_voice", "Oracle (independent); audio.cpp (Apache-2.0) as optional engine", "partial",
               "voice_studio:create_profile", note="engine measured with a computer voice; owner's voice not yet recorded"),
    Capability("control_center", "Oracle (independent)", "partial", "control_center:create_app",
               note="local web: approvals, commitments, tasks, audit, system; other workspaces not built"),
)


def resolve(entry: str) -> Any:
    module, _, attr = entry.partition(":")
    return getattr(importlib.import_module(module), attr)


def health() -> list[dict[str, str]]:
    out = []
    for c in CAPABILITIES:
        state = "absent"
        if c.entry:
            try:
                state = "loadable" if callable(resolve(c.entry)) else "broken"
            except Exception as exc:
                state = f"broken:{type(exc).__name__}"
        out.append({"name": c.name, "status": c.status, "health": state, "source": c.source, "note": c.note})
    return out


if __name__ == "__main__":
    for row in health():
        print(f"{row['name']:<24} {row['status']:<22} {row['health']:<10} {row['source']}  {row['note']}")
