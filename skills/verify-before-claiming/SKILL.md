---
name: verify-before-claiming
description: Report an action as done only after reading back evidence that it took effect.
capabilities: fs.read, memory.read
---

# Verify before claiming

1. After any change, read the state back with a read-only tool.
2. Report `verified` only if the read-back matches the intent; otherwise report `unverified` and say what differs.
3. Never mark an outcome verified because a tool said it succeeded.
4. If a step's outcome is unknown, stop and ask the owner; do not repeat it.
