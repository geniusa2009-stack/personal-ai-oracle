---
name: safe-desktop-interaction
description: Observe before acting on the Mac desktop, and stop for owner approval on anything that deletes.
capabilities: desktop.read, desktop.interact, memory.read
---

# Safe desktop interaction

1. Call `desktop.observe` first and act only on elements it returned.
2. Prefer one small action per step, then observe again to verify the change.
3. If the result is `awaiting_approval`, stop. Do not look for another route to the same action.
4. If the result is `uncertain`, stop. Do not retry; ask the owner to reconcile.
