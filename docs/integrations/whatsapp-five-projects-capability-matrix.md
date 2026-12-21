# WhatsApp five-project capability matrix

Inspected 2026-12-21 by reading shallow clones of each repository's default branch. "Source" statements come from
the code/READMEs read; nothing was executed against WhatsApp, Meta or any upstream service.

## Identification (the names are ambiguous; this is what was chosen and why)

| Requested | Selected | License | Evidence / reason |
|---|---|---|---|
| W Agent | **NOT IDENTIFIED** | – | `gh search` for "W Agent"/"w-agent"/"wagent whatsapp" returned no WhatsApp project with that name. Nothing invented. BLOCKED. |
| GirlfriendGPT | `EniasCailliau/GirlfriendGPT` (original, ~2.7k stars). A second repo, `danielmadii/GirlfriendGPT` (Chrome extension on WhatsApp Web), also exists; it was not cloned. | **none declared** | No LICENSE file, GitHub reports no license: code and persona files may not be copied. Ideas only. |
| WhatsApp for Agents | Three unrelated repos share the name. Primary: `ZacxDev/whatsapp-for-agents`. Also read: `yotam56/whatsapp-for-agents`, `shubhanshu-jaiswar/whatsapp-for-agents`. | MIT (all three) | Could not determine which is "the" original. Zacx was chosen as primary because it is the most relevant to Oracle's open gap (payload-bound send approval + idempotent archive). If you meant a different one, say so. |
| Proselign | `bceverly/proselign` | BSD-3-Clause | Only match; written for prose voice alignment. |
| WPP_Whatsapp | `3mora2/WPP_Whatsapp` | MIT | Exact name match; wraps WPPConnect/WA-JS through Playwright. |
| Ghost Bridge (named as a transport) | **NOT FOUND** | – | Two searches returned nothing. Historical details in the mission (Go, whatsmeow, QR, SQLite) match no repository I could verify. BLOCKED; see architecture doc. |

## Per-project findings (found in source)

### ZacxDev/whatsapp-for-agents (Python, MIT)
Archive of WhatsApp history (wuzapi/whatsmeow → Postgres + S3) with a gated send path.
| Capability | Source | Oracle today | Decision | Target | Test |
|---|---|---|---|---|---|
| Approval digest over exact recipient+body(+attachments); send refused if row changed | `_wa_outbound.py` `payload_digest`, `_mint_send_authorization` | `approve_and_send` trusted caller values | **ADAPT** (digest over transport/account/recipient/body; attachments N/A, no outbound media) | `channel_layer.approve_and_send` | substitution, tamper tests |
| State machine incl. inert `sending` after possible send | `_wa_outbound.py` states | none | **ADAPT** → `sending` / `send_unknown`, never auto-resent | `channel_layer` | unknown-outcome test |
| Ingest dedupe on delivery + unique message keys | `_wa_db.py` UNIQUE constraints | Meta id claim only | **ADAPT** | `oracle_channel_events.idempotency_key` | duplicate tests |
| Two-image split (parser holds no send credential) | Dockerfiles + `tests/test_image_split.py` | single process | **REJECT** for now (deployment architecture; Oracle is one local app) – mitigated by agents having no send tool | – | agent-no-send test |
| Postgres/S3/wuzapi stack | `deploy/` | SQLite | **REJECT** (second DB, external services) | – | – |
| Media archiving | `_minio.py` | none | **ADAPT** minimal local store only | `wa_media` | media tests |

### yotam56/whatsapp-for-agents (Node, MIT)
CDP bridge to a logged-in WhatsApp Web tab. Read: reconciliation + `coverage_gap` faults, `send_unknown` fault that needs human `resolve`, webhook wake-up, zero dependencies.
| Capability | Decision | Note |
|---|---|---|
| Unknown send outcome needs human resolution | **ADAPT** | `resolve_unknown(owner_authorized=True)` |
| Coverage-gap detection / reconciliation | **BLOCKED/NOT DONE** | only meaningful with a pull-based linked-device transport; Meta pushes webhooks |
| Browser-session transport | **REJECT** | drives personal WhatsApp Web; platform-terms risk |

### shubhanshu-jaiswar/whatsapp-for-agents (Node/Baileys, MIT)
Single `index.js`. Read: localhost REST API, append-only message log, allowlisted media with 7-day retention, pairing-code arming + reconnect circuit breaker, rate-limited sends.
| Capability | Decision |
|---|---|
| Media retention window, allowlist | **ADAPT** (`wa_media`, 7 days default) |
| Send rate limiting | **ADAPT** (`_RateLimiter`) |
| Reconnect circuit breaker / pairing arming | **REQUIRES EXTERNAL SERVICE** (applies to a linked-device transport Oracle does not run) |

### 3mora2/WPP_Whatsapp (Python, MIT)
Playwright + WA-JS automation of WhatsApp Web; layers for sending, listening, groups, contacts, newsletters, business; an MCP server with per-account access policy and tracked sends.
| Capability | Decision | Reason |
|---|---|---|
| WhatsApp Web automation, QR pairing, session persistence | **REJECT** | unofficial browser automation of a personal account; Playwright + `playwright-stealth` option; not used |
| Group/contact retrieval | **BLOCKED** | only via that web session; Oracle models groups/contacts but fills them from transports that supply them |
| MCP account-isolation policy (account × scope grants) | **ADAPT (idea)** | per-conversation `agent_access` (default closed for groups) |
| Media send/download | **REQUIRES EXTERNAL SERVICE** | not implemented (Oracle has no outbound media) |

### bceverly/proselign (Python, BSD-3)
Voice profiles from a corpus: stylometry (`ingest/stylometry.py`), versioned `Voice` manifest with `license_and_consent`, defensive archive import, distance scoring (`rewrite/scoring.py`), protected-span rewrite checks.
| Capability | Decision | Target |
|---|---|---|
| Stylometric measurement | **ADAPT** (own small implementation for short Arabic/English text; no code copied) | `voice_engine.measure` |
| Versioned voice profile | **ADAPT** | `oracle_voice_profiles` |
| Consent/provenance on samples | **ADAPT** | `oracle_voice_samples.source` allowlist |
| Distance scoring | **ADAPT** | `voice_engine.evaluate` |
| Fine-tuning, DOCX rewrite engine, protected-span reviewer, LLM-based analysis | **REJECT/NOT DONE** | out of scope for chat-length text |

### EniasCailliau/GirlfriendGPT (Python, no license)
Steamship-hosted agent (`steamship.agents`), Telegram transport, selfie/video/voice tools, personality JSON (`identity`, `behavior`).
| Capability | Decision | Reason |
|---|---|---|
| Persona JSON structure | **ADAPT (idea only)** | no license → nothing copied; Oracle already has relationship styles |
| Personas telling the model it is "NOT an AI … a person" | **REJECT** | deceptive; conflicts with Oracle's draft-first, owner-voice model |
| Steamship runtime, Telegram, selfie/video/voice | **REJECT / REQUIRES EXTERNAL SERVICE** | second AI core and paid external platform; no WhatsApp in this repo |

## Oracle state verified before changes
`whatsapp_agent.approve_and_send(message_id, wa_id, body)` sent caller-supplied values (confirmed in code on the
base branch); `handle_incoming` auto-sent whenever `WA_AUTO_REPLY=send`; incoming text was interpolated directly
into prompts; Content Factory built its own style prompt from `entries`. PR #28 contains a separate fix for the
approval gap; this branch does **not** build on it (see "Relationship to PR #28" in the architecture doc).
