# Roadmap

Baseline: stacked on `hardening/whatsapp-account-isolation` (PR #30, unmerged), which depends on #29 and the chain below it.

| Next | Work | Done when |
|---|---|---|
| 1 | Try receipt reconciliation against a real Meta test number | a timed-out send settles from the webhook |
| 2 | Control center page: drafts (edit/approve), unresolved sends, proactive items | every action calls the owner APIs above |
| 3 | Notification delivery through the existing macOS runtime | quiet hours and cap observed end to end |
| 4 | Voice: STT/TTS adapter; transcripts enter the same gateway | a spoken command produces an audited gateway call |
| 5 | MCP client: discover servers, map tools to `declare_mcp_tool` | unknown effects require approval |
| 6 | Commitment detection with a model, behind the same candidate/confirm flow | precision measured on owner data |

Owner decisions needed: a license for Oracle; merge order for the stacked PRs.
