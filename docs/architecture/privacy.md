# Privacy and permissions

## Outside models
Every model request passes `llm_provider`, which calls `privacy.guard`. A model on this computer (loopback address) is
not limited. Modes, set in the Control Center under Privacy:

| Mode | Outside model or web search gets |
|---|---|
| `local_only` | Nothing |
| `redacted` (default) | The request, with identifiers replaced by placeholders and restored in the answer. Shareable memories and identity items. No private memory, writing samples or conversation notes |
| `authorized` | As redacted, plus each category the owner released, until it expires |

Released categories: the memory types, `graph`, `writing_style`, `conversations`, `journal`. A log records when, where
and how many items were hidden, never the content.

**Limits.** Redaction finds e-mail addresses, phone, card and account numbers, API keys and saved contact names. It
does not recognise private facts written as sentences, or names that are not contacts. The message being answered is
itself sent (redacted), so drafting a reply to a contact shows an outside model that message. What an agent reads from a
file while running a task you asked for goes to its model the same way. Use `local_only` when that is not acceptable.

## Rules
`permissions.py` holds one table. Rules for an agent, device (`cloud`) or integration (`mcp:<server>`, `whatsapp`,
`web_search`, `web_browser`, `mac_control`, `local_computer`) only take access away and are enforced by
`capability_gateway` (WhatsApp at dispatch, search in `search.py`). Agent rules `memory:<type>` hide that memory type
from the agent. Cloud-paired devices are one subject, `cloud`: there is no rule per phone or laptop yet.
