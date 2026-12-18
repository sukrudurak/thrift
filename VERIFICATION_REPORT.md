# Verification report: Thrift Work (0.29.0b1)

Branch `thrift-work-integration`, 18 December 2026, Linux (Python 3.13). Thrift Work was used to check itself wherever it could. Statuses use Thrift Verify's own words.

## Overall: VERIFIED for Claude Code; Codex not tried live

Everything that can be checked offline was checked and passed, and a first live run with Claude Code on your plan verified three real tasks (below). The Codex executor and Thrift Overnight have not been run live yet.

## Evidence

| Check | Command | Result |
|---|---|---|
| Whole test suite | `python -m pytest -q` | **756 passed**, 0 failed, 0 skipped (662 before this work; 94 new test cases in six files) |
| Flaky-test check | the suite three times in a row | 3 × 756 passed, after fixing one race in the Work endpoint that the tests found |
| Regression Guardian on Thrift | `work regress --baseline`, then `work regress` after all changes | no regressions; exit 0 → 0; 75.1 s → 69.6 s |
| Thrift Verify on the whole change | brief for the integration, `--base origin/main`, proof `python -m pytest -q` | **VERIFIED**: proof passed (756 passed), 50 files changed, no placeholder code, no weakened tests. Its requirement evidence is keyword-level: it shows the change is about the request, not that each capability is complete |
| Feature Parity Auditor | `work parity --run-commands` on `FEATURES.json` | **100%** (88 of 88 criteria). All 14 capabilities, the Nexus pipeline and the Work tab are complete (Gemini was removed from scope) |
| Architecture Guardian | this branch against a snapshot of `main` | no public name removed or changed, no new top-level folder, no rewrite; 1 low note (`rank` exists in both the playbook and long-context mode: long-context mode now calls the playbook's, so it is a thin wrapper) |
| Release Guardian | `work release --build` | **READY** as a pre-release: version consistent, tests pass, wheel and sdist build, CHANGELOG entry, no critical notes, no migration files. Not production-ready: it is a beta and coverage is not measured |
| Dependency Auditor | `work deps` | no new dependency; nothing unused or undeclared; licences fit MIT |
| CI (pull request #46) | GitHub Actions: Ubuntu, Windows and macOS on Python 3.10 and 3.13, plus the documents and push runs | **14 of 14 passed** |
| Lint | `pyflakes` on all new and changed files | clean (one older unused import in `web.py` left as it was) |
| Dashboard | Playwright on Chrome at 1280 px, 390 px and in dark mode | no page errors; no sideways scroll; the queue ran from the page; see `docs/evidence/work-tab.png` |
| Token measurements | `python tools/work_token_benchmark.py` | reproducible; see TOKEN_EFFICIENCY_REPORT.md |

## The fourteen capabilities

| # | Capability | Status | How it was verified |
|---|---|---|---|
| 1 | Instruction Optimiser | VERIFIED offline | cuts, protection, contradictions, apply, backup, restore, changed-file skip (6 tests); run on Thrift and the external repo |
| 2 | Task Brief | VERIFIED offline | goal, constraints, non-goals, proof, assumptions, no repeated rules, compact form (3 tests) |
| 3 | Specification Engine | VERIFIED offline | architecture reading, importers, versions and diffs (1 test); run on a copy of Thrift |
| 4 | Thrift Persistent | VERIFIED offline, simulated executor | authorisation, retries, loop blocking, limits, pause, cancel, dependencies, crash recovery, one process, Subscription Saver (9 tests) |
| 5 | Thrift Overnight | VERIFIED offline, simulated executor | kept and reverted tries, judge protection, scope, untracked files untouched, refusals, stop (4 tests) |
| 6 | Effort router | VERIFIED offline | tiers, estimates, receptionist replaced only when on and sure (5 tests) |
| 7 | Thrift Verify | VERIFIED offline | all five statuses, placeholders, false positives, weakened tests, scope (8 tests) |
| 8 | Thrift Retro | VERIFIED offline | fingerprints, lessons, edit, delete, secrets, proposal through the optimiser, wiki (2 tests) |
| 9 | Thrift Wiki | VERIFIED offline | budgeted retrieval, injection and secrets refused, lint, tasks, handover, deduplication (5 tests) |
| 10 | Architecture Guardian | VERIFIED offline | API breaks, duplicates, folders, rewrites, rules (2 tests); run on Thrift against main |
| 11 | Feature Parity Auditor | VERIFIED offline | the documented rule, unrun commands, wrappers, history, test results (2 tests); run on Thrift |
| 12 | Regression Guardian | VERIFIED offline | new failures, fixes, missing tests, safe recovery (2 tests); run on Thrift |
| 13 | Dependency Auditor | VERIFIED offline | unused, undeclared, optional, duplicates, licences, alternatives (1 test); run on Thrift |
| 14 | Release Guardian | VERIFIED offline | every check and the beta rule (2 tests); run on Thrift |
| — | Nexus pipeline (`work start`) | VERIFIED offline, simulated models | brief to wiki, second opinion only when justified, fix round, Codex builds and Claude reviews (5 tests) |
| — | Dashboard Work tab | VERIFIED offline | endpoints, plan consent, controls, wiki search, lessons (3 tests) and screenshots |

## Bugs found by using Thrift Work on Thrift

1. The clean environment removed git's own settings, so 55 tests failed when run through the Regression Guardian. Fixed and tested.
2. The `--cmd` option of `work regress` overwrote the command name, so `work regress --baseline` did nothing. Fixed and tested.
3. The Release Guardian flagged test fixtures as critical notes and its own documents as migrations. Fixed.
4. Thrift Verify flagged code that only talks about placeholders (33 false alarms on this branch). Made precise, with a test and an explicit ignore marker.
5. The Work endpoint could report a finished run as still running. Fixed by reading the run flag first.

## First live run (18 December 2026, Windows, Claude Code 2.1.346, your Claude plan)

A tiny sample project, Thrift 0.29.0b1 from PyPI, nothing charged (`cost_usd` 0 on every call).

| Step | Result | Time | Tokens (Claude Code's own usage) |
|---|---|---|---|
| `work start`: add multiply with a test | **VERIFIED** (proof `python -m pytest -q` passed) | 15 s | 8 in, 986 out, 19,723 cache write, 101,540 cache read |
| Queue task 1: subtract with a test | **VERIFIED**, first try | 9 s | 8 in, 1,022 out, 14,330 cache write, 96,322 cache read |
| Queue task 2: divide with ValueError on zero, with tests | **VERIFIED**, first try | 9 s | 6 in, 1,194 out, 14,623 cache write, 68,460 cache read |
| Tests afterwards | 5 passed | | |

The queue ran both tasks without being told to continue, stopped by itself ("no authorised task left") and recorded every call in the ledger. Thrift's own brief added about 287 tokens; nearly all of each run's tokens were Claude Code reading its own system prompt and tools from cache.

## Not verified

- A live Codex executor run, a live Thrift Overnight run and a live second opinion through Nexus.
- Answer quality and real token use with Thrift Work against without it (see TOKEN_EFFICIENCY_REPORT.md).
