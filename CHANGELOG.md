# Changelog

Newest first. Earlier versions are described in the [GitHub releases](https://github.com/sukrudurak/thrift/releases) and in STABILISATION_REPORT.md.

## 0.29.0b4 (pre-release, 23 December 2026)

### Added
- **`thrift-router doctor`**: a free check of your setup (settings, data folder, provider and sign-in, model prices, budget, allowance readings). It names the first thing to fix, makes no model calls and never prints a key. `--offline` and `--json` are available.

### Changed
- **The README is one page now** (about 480 words instead of 8,400). Every detail moved to the new [full guide](docs/guide.md), and a test checks that the links work.
- The message for a missing key points to `doctor`.
- `python -m thrift_router` returns the same exit codes as `thrift-router`.

### Fixed
- The guide no longer says that tested features are untested, that the price list is from 7 December or that the dashboard has four tabs.

## 0.29.0b3 (pre-release, 23 December 2026)

### Fixed
- **Thrift stopped answering with a Claude API key when Claude Opus 5.6 and Sonnet 5.6 came out on 21 December 2026.** Thrift picks the newest model in each family, had no price for the new ones, and a strict budget refuses an unknown price. Nothing was overspent. Version 0.27.1 and the pre-releases up to 0.29.0b2 are affected; the Claude subscription route is not.
  - Prices for both models are included (from Anthropic's pricing page, 23 December 2026).
  - From now on a launch can't stop Thrift: until a new model has a price, Thrift uses the newest model that does and says so. An unpriced model is still never paid for.
- **A mistyped command was sent to a paid model as a question** (for example `thrift-router benchmrk`). Thrift now suggests the right command and sends nothing. To ask a single word as a question: `thrift-router -- report`.
- Model Day reports a new model even when it has no price yet.
- README: removed an old version number and corrected the ChatGPT reviewer's status.

## 0.27.3 (stable, 23 December 2026)

A hotfix for the stable version, built from 0.27.1 on the branch `hotfix/0.27.3`. It has only the two code fixes from 0.29.0b3 (new models without a price, mistyped commands) and none of the 0.28 or 0.29 features. 0.27.2 was never published.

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
