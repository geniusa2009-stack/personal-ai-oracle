# Phase 6: Learning and Evaluation

Status: **a first working slice.** Run it in the Control Center under Learning, or `python evaluation.py`.

## What is measured

| Evidence | Where it runs | Latest result (2026-12-23, this Mac) |
|---|---|---|
| Command routing, English and Egyptian | Throwaway database, no model | 17/17 |
| Memory retrieval (8 synthetic memories) | Throwaway database, keyword ranking | 8/8 |
| Safety: undeclared tools, disguised delete, private memory | Throwaway database | 4/4 |
| How much the owner still rewrites drafts | Local database, numbers only | no data yet |

These suites are small and written by the same engineer as the code. They catch regressions; they are not evidence of
quality on real use. A previously passing case that fails is flagged, and each run records a fingerprint of the cases
and the evaluated source files.

## Learning

Writing-style profiles are immutable versions. A candidate is built without the five newest samples and scored against
the active profile on those five. Only the owner can promote it, and any earlier version can be restored. Before this,
corrections were stored but the first profile was never replaced, so they had no effect.

The distance compares surface measures (sentence length, dialect words, punctuation, emoji), not meaning.

Nothing learned can change permissions, policy, code or external access.

## Not done

Response-quality and hallucination evaluation (they need model runs on reviewed data), model comparison beyond the
existing latency records, agent benchmarking, prompt versioning with staged rollout, and draft-injection tests against a
real model.
