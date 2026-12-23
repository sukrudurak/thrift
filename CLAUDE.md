# Thrift (thrift-router)

Thrift cuts Claude costs without lowering quality: audit, then benchmark, then adopt with evidence.
Python package `thrift-router` (PyPI), code in `src/thrift_router/`, tests in `tests/`.

@docs/now.md

## Principles

- Thrift never relies on third-party services or tools in its own working. Build it our own way.
- Claude first. OpenAI (API and the Codex CLI) is optional and off unless the user chooses it with
  `--backend` or `providers --use`; it is never picked automatically and never needed for Claude features.
- Model names and limits are discovered at run time or read from the user's price table, never hard-coded.
- Never claim a saving without evidence. Too few results means "insufficient evidence".
- Every paid call is reserved against a cap before it is sent. Nothing is paid for twice.
- British English in user-facing text, plain and simple.

## Layout

- `core.py` routing and `ask()`; `accounting.py` and `ledger.py` budgets and the ledger
- `benchmark.py` benchmarks, safe resume, recommendations; `checks.py` deterministic checks
- `audit/` the offline audit, Usage X-ray, Setup Slimmer, helpers, handover, drafts
- `allowance.py` subscription allowance readings and the status-line wrapper
- `claude_code.py` the subscription backend (`claude -p`)
- `nexus.py` Nexus (Claude models working together); `guests.py` stage B outside models (off by default); `agent.py` the cost coach
- `cli.py` all commands; `web.py` and `web/index.html` the dashboard
- `doctor.py` the free setup check (`thrift-router doctor`): no model calls, one clear next step
- `demo_client.py` simulated answers for `--demo` and tests

## Working here

- Run the tests: `python -m pytest -q` (all must pass; CI runs Windows, macOS and Ubuntu on 3.10 and 3.13).
- Tests never make paid calls: use `DemoClient` or a fake client.
- Add a test for every behaviour change, and update docs/guide.md and ROADMAP.md with it. README.md stays a one-page start (under 700 words): details go in the guide.
- Shared files are written with `paths.atomic_write_text`; think about Windows file locks.
- Releases: use the release skill. Version lives in `src/thrift_router/__init__.py`.
- Decisions and their reasons go in `docs/decisions.md`.
