# Thrift architecture

Thrift is one Python package, `thrift_router`, with no required dependency except the Anthropic SDK. This page shows how the parts fit together, with Thrift Work (0.29.0b1) in its place.

## The layers

```
             thrift-router (cli.py)                 dashboard (web.py + web/index.html)
                     │                                          │
     ┌───────────────┼───────────────────────┬──────────────────┼───────────────┐
     │               │                       │                  │               │
  ask() routing   audit/                 benchmark.py        nexus.py        work/  ← Thrift Work
  core.py         (audit, X-ray,         (benchmarks,        (models working  (14 capabilities)
                  Setup Slimmer,          safe resume)        together)
                  handover, helpers)
     │               │                       │                  │               │
     └───────────────┴──────────┬────────────┴──────────────────┴───────────────┘
                                │
      accounting.py · ledger.py (reserve before sending, record after, unknown never 0)
      allowance.py (Subscription Saver) · memory.py · playbook.py · learning.py · checks.py
      claude_code.py · openai_api.py · guests.py (providers)
```

Every paid or plan-using call goes through the same ledger and limits, whichever part starts it.

## Thrift Work (`src/thrift_router/work/`)

| Module | Capability | Builds on |
|---|---|---|
| `common.py` | settings (each capability on or off), per-project state, audit history, command checks, untrusted text, secrets | `paths`, `audit/scan` |
| `instructions.py` | 1 Instruction Optimiser | `audit/claudemd` (contradictions, layers) |
| `brief.py` | 2 Task Brief | `route`, `instructions.find` |
| `spec.py` | 3 Specification Engine | `brief`, project files and git |
| `queue.py` | 4 Thrift Persistent | `brief`, `executors`, `verify`, `wiki`, `retro`, `nexus` (process lock) |
| `overnight.py` | 5 Thrift Overnight | `executors`, git, `retro` |
| `route.py` | 6 Effort router | `accounting` (estimates); called from `core.ask()` when `work.route_in_ask` is on |
| `verify.py` | 7 Thrift Verify | git diff, `ast`, project test command |
| `retro.py` | 8 Thrift Retro | `instructions` (proposal, backup, restore), `wiki` |
| `wiki.py` | 9 Thrift Wiki | `playbook.rank` (the shared BM25 ranking), `spec.architecture` |
| `guard.py` | 10 Architecture Guardian | `ast`, git, `deps.declared` |
| `parity.py` | 11 Feature Parity Auditor | `regress` (per-test results) |
| `regress.py` | 12 Regression Guardian | JUnit XML from pytest, git |
| `deps.py` | 13 Dependency Auditor | `importlib.metadata`, optional pip-audit or npm audit |
| `release.py` | 14 Release Guardian | `verify`, git tags, CHANGELOG |
| `executors.py` | who does the work: claude-code, codex, command, demo | `claude_code` (billing isolation), `guests` (Codex), `allowance`, `ledger` |
| `pipeline.py` | `work start` and the dashboard's status | everything above, `nexus.run` for second opinions |
| `cli.py` | `thrift-router work …` | |

## How `work start` flows

```
request ─► route.analyse ─► wiki.retrieve (≤ 1,500 tokens) ─► brief.build ─► spec.build (complex only)
                                                                               │
          ┌────────────────────────────────────────────────────────────────────┘
          ▼
  executor.run  (Subscription Saver + token cap checked, tokens reserved, usage recorded)
          ▼
  verify.run  (proof command, tests, placeholders, weakened tests, requirement evidence)
          ▼
  second opinion through nexus.run(mode="solo")  ── only when justified
          ▼
  one fix round if needed ─► wiki.record (feature) or retro.observe (failure) ─► report
```

## Where things are kept

| What | Where | Why there |
|---|---|---|
| Wiki pages, specs | in the project: `docs/wiki/`, `docs/specs/` | shared by every person and AI, committed with the code |
| Architecture rules, feature list | in the project: `docs/architecture-rules.json`, `FEATURES.json` | the project's own decisions |
| Queue, briefs, verification reports, lessons, baselines, backups, audit history | Thrift's data folder: `work/<project-key>/` | working state, never committed |
| Calls and their usage | the ledger | one record for all spending |

Shared files are written with `paths.atomic_write_text`; the queue's read-change-write uses a named lock, and only one process can run a project's queue (the same lock Nexus runs use).

## Principles kept

- Claude first; OpenAI and Codex only when you choose them.
- Nothing is paid for twice: reserve before sending, unknown usage is never 0, unknown outcomes are not repeated automatically.
- No saving or completion claimed without evidence.
- Standard library only for Thrift Work: no new dependency.
