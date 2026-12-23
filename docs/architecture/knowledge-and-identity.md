# Phases 7 and 8: Knowledge Graph and Identity Engine

Status: **first working slices, tested with synthetic data.**

## Knowledge graph (`knowledge_graph.py`, extended)

- Relations carry status (confirmed, hypothesis, rejected), confidence, source, evidence and validity dates.
- "Suggest links" proposes a relation when one memory names two known entities. It is only ever a hypothesis; a
  rejected one is not proposed again. Model context marks hypotheses and leaves out rejected and ended relations.
- Two current values for a single-valued relation (such as `works_at`) are listed as a conflict.
- View, correct, end, delete, export and tidy up in the Control Center, with a simple picture of the graph.

Not done: semantic (embedding) retrieval, extracting entities from conversations, filling the graph from tasks and
commitments, and more than 100 entities in the view.

## Identity engine (`identity.py`)

- The owner states attributes, or accepts a suggestion measured from their own writing. Suggestions start off.
- Each has a source, confidence, last-updated time and visibility. Only enabled `shareable` items are added to prompts
  that can reach an outside model. Secrets are refused. Nothing infers personality.

Not done: the voice path and agents do not yet read the identity, and only writing measurements produce suggestions.

## Open privacy finding (older behaviour, not changed)

`ai_core.py` adds the owner's matching **private memories and graph links** to prompts it sends to the configured
model, which can be an outside service. The newer voice path withholds them unless authorized. Making `ai_core`
consistent would change how the assistant answers, so it is the owner's decision.
