# WhatsApp security review

| Area | Finding | Status |
|---|---|---|
| Draft approval | Base branch sent caller-supplied recipient/body | **Fixed** (stored row is the only source; mismatch rejected; digest; expiry; atomic single claim) |
| Replay / duplicate dispatch | Retried approval or webhook could repeat work | **Fixed** (`sending` claim; `idempotency_key`) – tested, 6-thread race sends once |
| Unknown send outcome | Network errors marked `failed` invited resend | **Fixed** (`send_unknown`, owner resolves) |
| Auto-send | `WA_AUTO_REPLY=send` sent to anyone | **Fixed** (allowlist required) |
| Prompt injection | Incoming text sat inside the prompt unmarked | **Mitigated** (fenced as data, fence token neutralized, system rule). Mitigation, not proof: models can still be influenced; the real control is that no reply can send without owner approval and agents have no send tool |
| Cross-contact leakage | Not previously modelled for memory | **Fixed + tested** (own-scope only, groups separate, closed by default) |
| Style samples | Contacts' messages must not train the owner's voice | **Enforced** (source allowlist; inbound never added) |
| Media | None existed | MIME allowlist + magic bytes, size caps, dangerous-extension block, sanitized generated names, 0600 files, SSRF host allowlist, deletion needs owner approval. **No malware scanning, no OCR** |
| Webhook auth | Meta HMAC existed; bridge HMAC added | Tested (invalid/missing → 403) |
| Secrets | Token read from env only; audit rows exclude bodies and tokens | Tested |
| SQL injection | All new queries parameterized | Reviewed |
| Rate limits | Local limiter per transport | Implemented; Meta's own limits are not modelled beyond 429 |

| Cross-account authorization | Recipient check was global (any account, legacy history) | **Fixed + tested** (exact transport+account+recipient; mutation-checked) |
| Composite idempotency | `wa_processed_messages` keyed on message id only | **Fixed** (composite key; legacy table read-only) |
| Panic wipe | New WhatsApp tables were not in the wipe list | **Fixed** |

Remaining risks: SQLite DB, WAL and media are not encrypted at rest (rely on disk encryption); `wa_messages` still stores plain text;
no retention/expiry job for events or memory; the bridge contract is unverified; legacy drafts (no binding row) are bound to the stored
row at approval time, so tampering before first approval cannot be detected for them; the Meta platform terms, consent and
privacy-law review was **not** performed by a lawyer.
