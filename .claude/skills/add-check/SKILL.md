---
name: add-check
description: Add a new deterministic check to Thrift (checks.py). Use when asked to add or change an answer check.
---
# Add a check

1. Write `check_NAME(text, ctx, rule)` in `src/thrift_router/checks.py`; return `(PASSED|FAILED|SKIPPED, reason)`.
2. Register it in `BUILT_IN`. If it can be fixed by a retry at the same step, add it to `FIXABLE_AT_SAME_STEP`.
3. Never call a model inside a check. Keep the reason short and specific (which field, which value).
4. Add tests for a pass, a fail and a skip in `tests/`.
5. Document it in docs/guide.md under "Checks you can trust".
