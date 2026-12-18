# Release readiness: READY

Version 0.29.0b1 (pre-release: not production-ready by definition)
Production-ready: no

| Check | Result | Evidence |
|---|---|---|
| version | ✅ pass | 0.29.0b1 in src/thrift_router/__init__.py, CHANGELOG.md |
| tests | ✅ pass | `python -m pytest -q` exit 0: 755 passed in 71.68s (0:01:11) |
| build | ✅ pass | exit 0: * Building wheel... |
| coverage | ❔ unverified | no coverage report found (coverage.xml) |
| docs | ✅ pass | CHANGELOG entry for 0.29.0b1; README present |
| critical | ✅ pass | no critical notes in the code |
| migration | ✅ pass | no migration or schema files changed |

## Release notes (since v0.28.0b6)

### Added
- Tests for every Thrift Work capability (91 new tests)

### Fixed
- Work tab: read the run flag before the saved state (fixes a race the tests found); final measurements
- Fix two bugs found by dogfooding (git settings stripped from commands, clashing --cmd option); token benchmark, FEATURES.json and FEATURE_MATRIX.md; version 0.29.0b1

### Changed
- Documents: user guide, migration guide, implementation plan, token efficiency report, security review, changelog, roadmap
- Compact brief for simple tasks; decisions, architecture and measurements
- Thrift Verify: a test that lost assertions or gained skips stops VERIFIED (security review finding)
- Architecture Guardian: ignore conventional names; long-context mode reuses the shared ranking; tidy imports; steadier dashboard test
- Dashboard: one Work tab for tasks, checks, knowledge, lessons, capabilities and limits
- Thrift Work: Nexus pipeline (work start) and one command group
- Thrift Regression Guardian, Feature Parity Auditor and Release Guardian
- Dependency Auditor: count optional imports as used
- Thrift Architecture Guardian and Dependency Auditor
- Thrift Overnight: metric loop on its own branch with judge protection and safe resets
- Thrift Work: verify, wiki, retro, executors and the persistent queue
- Thrift Work foundation: settings, command safety, instruction optimiser, task brief, spec engine and effort router

Thrift does not publish. When you are ready, run: `git tag v0.29.0b1`; `git push --tags`; `then publish with your own release process`
