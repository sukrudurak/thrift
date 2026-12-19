# Changelog

Newest first. Earlier versions are described in the [GitHub releases](https://github.com/sukrudurak/thrift/releases) and in STABILISATION_REPORT.md.

## 0.29.0b2 (pre-release, 19 December 2026)

Documentation only. The code is the same as 0.29.0b1.

### Changed
- README, ROADMAP, VERIFICATION_REPORT and STABILISATION_REPORT now record the first live Thrift Work run (18 December 2026, Windows, Claude Code on the Claude plan: `work start` and a two-task queue, all three tasks VERIFIED, nothing charged) and the one-week pilot review (no wrong pauses, no repeated calls, no bugs found).
- ROADMAP records the 0.29 video.
- Still not tried live: the Codex executor, Overnight and a Nexus second opinion.

## 0.29.0b1 (pre-release, 18 December 2026)

### Added
- **Thrift Work** (`thrift-router work …` and the dashboard's 🧰 Work tab): fourteen capabilities that share Thrift's budgets, ledger, Subscription Saver, Nexus, playbook and memory.
  - Instruction Optimiser, Task Brief, Specification Engine, Thrift Persistent (task queue), Thrift Overnight (metric loop), effort router, Thrift Verify, Thrift Retro, Thrift Wiki.
  - Architecture Guardian, Feature Parity Auditor, Regression Guardian, Dependency Auditor, Release Guardian.
  - `work start`: brief, work, verify, a Nexus second opinion only when justified, one fix round, then the wiki and lessons are updated.
  - Executors: Claude Code on your plan (read and edit only), Codex (opt-in), a program you allow, and a demo executor.
- `playbook.rank()`: the playbook's keyword ranking for any list.
- `tools/work_token_benchmark.py` and `docs/evidence/work-token-benchmark.json`: reproducible token measurements.
- `FEATURES.json` and a generated `FEATURE_MATRIX.md`.
- Documents: ARCHITECTURE.md, USER_GUIDE.md, MIGRATION_GUIDE.md, IMPLEMENTATION_PLAN.md, TOKEN_EFFICIENCY_REPORT.md, SECURITY_REVIEW.md, VERIFICATION_REPORT.md, RELEASE_READINESS.md.

### Changed
- `ask()` can skip the paid receptionist call when the effort router is confident. Off by default (`work settings --route-in-ask on`).
- Long-context mode's ranking now uses the shared playbook ranking (same results).

### Credits
- Ideas for capabilities 1 to 9 from [101 percent of Astra 6.3](https://github.com/51bodila/101-percent-of-astra-6.3) by 51bodila (MIT); see `src/thrift_router/work/NOTICE`.

## 0.28.0b6 (pre-release, 13 December 2026)
- Fixes from the first live OpenAI run: OpenAI's refusal reason shown without a traceback, Codex approval policy and Codex's own failure reason, unmeasured runs never shown as 0 tokens.
