---
name: run-audit
description: Run Thrift's audit on a project and explain the findings. Use when asked to audit a project's Claude costs.
---
# Run an audit

1. Run `thrift-router audit PROJECT --no-measure` first: it is free and offline.
2. Only with the user's agreement, run it again without `--no-measure` (4 tiny capped `claude -p` calls).
3. Explain the top findings in plain words: what was seen, the fix, the risk and the next test.
4. For a model-choice finding, offer `thrift-router benchmark draft ID` to build an editable benchmark.
5. Never change the project's files during an audit.
