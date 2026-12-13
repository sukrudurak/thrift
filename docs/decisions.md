# Decisions

Short records of choices that shape Thrift, newest first.

- **No traceback for a missing key (0.25.1).** Found in the first real trial on Windows: a request with no API key crashed inside the Anthropic client. Thrift now stops before sending and names the three ways forward (API key, --backend claude-code, --demo).

- **Stabilisation before features (0.25.0).** After ChatGPT's independent review, feature work paused until every high and medium finding was verified and fixed with tests (see STABILISATION_REPORT.md). Unknown outcomes are never retried automatically; memory sharing is opt-in; nothing is cut from documents; unknown costs are never counted as zero.

- **Nexus starts cheap and trusts only checks.** Auto mode tries one cheap model, then one stronger model, and only then a second model as reviewer. A model's review is an opinion and agreement between models is not proof: only deterministic checks mark an answer verified. Other models' text is passed as data.

- **Own document writers.** Word, PowerPoint, Excel, PDF and HTML output are written by `exporters.py` with the standard library. The `files` extra (python-docx, markdown) is no longer needed and is kept empty so old install commands still work.

- **No outside services.** Thrift never relies on other providers, services or third-party tools; inspiration is fine. The only planned exception is Nexus stage B, which is optional, off by default and shows a privacy warning.
- **Evidence before savings.** A benchmark needs at least 3 shared inputs (configurable) before it recommends anything, and a critical check failure disqualifies a strategy.
- **Safe resume.** Every attempt is written down before it is sent; an attempt whose outcome is unknown is never repeated without `--retry-unknown`.
- **Subscription runs are isolated.** `claude -p` runs without API-key or cloud billing variables, settings files or hooks, so they can only use the subscription.
- **Releases go through GitHub.** PyPI publishing uses Trusted Publishing from the `publish.yml` workflow, never a local upload.

- **Subscription benchmarks rank by API-equivalent cost (12 December 2026).** Raw tokens made Opus look cheapest in live trial 2. Claude Code reports the API-equivalent cost per run, which weighs models the way allowance does more closely than tokens. It is labelled an estimate; tokens remain the fallback.

- **Nexus stage B starts with ChatGPT as a reviewer, not a builder (12 December 2026).** Asked for by the user after stage A ran live (no Nexus benchmark yet). Outside models only review or add an independent answer, so Claude stays responsible for the work and your checks still decide. Two ways in: the Codex CLI (the user's ChatGPT sign-in, API key variables removed, an empty read-only folder) and the OpenAI API (the user's key, prices given by the user because they can't be read at run time, every call reserved first). Standard library only (urllib, subprocess): no OpenAI SDK. The `--via` option name avoids the global `--backend` flag.

- **The ledger choice is per thread, not a swapped global (0.27.2).** The dashboard runs demo and live jobs in one process; swapping a module global moved live entries. `ledger.using()` pins a thread's ledger; the process default is only set by a `--demo` process. Paid page actions share one lock, which Nexus workers own for the length of a run; other requests wait two seconds then get a 409 rather than hanging.
- **Uncertain outcomes are unknown, never free, on every provider (0.27.2).** Missing or malformed usage (Claude API, Claude Code, OpenAI, Codex) is recorded as unknown and its reservation or token hold stays counted. "Nothing was sent" needs positive evidence: an HTTP refusal code, a process that couldn't start, or Codex exiting with an error before starting a turn.

- **Each Thrift object, Nexus run and job owns its ledger (0.27.2, review 6).** `ledger.Books(name)` is given to each budget, and every Thrift and Nexus method, outside-model call, agent run, Model Day run, benchmark and audit runs pinned to its own ledger (`pin_methods`, `pinned_to`). A thread-local choice made per call means no job can move another's entries, in any thread. The module default only matters for code outside any job (a `--demo` report). Live paid page actions still take turns; demo ones don't need to.
- **Settlement is final once (0.27.2).** A repeated identical settlement is a no-op; a different one raises `SettlementConflict` and the first stands. "unknown" becomes final only through `reconcile()` (a figure and its source) or with recorded evidence (batch items now carry their own costs; the user confirmed a batch wasn't accepted). Untrustworthy amounts (NaN, infinite, negative, text, bool) are never recorded as costs or reservations.

## 12 December 2026 · OpenAI review fixes (0.28.0b2)

- **No automatic paid provider.** An OpenAI key alone no longer selects GPT. The user chooses with `--backend` or saves a default with `providers --use`. Reason: a key in the environment is not consent to spend.
- **Incomplete answers are kept, not thrown away.** A cut-off answer was paid for; it is recorded and fails a required "complete" check, so it can't count as equivalent.
- **Refuse rather than under-count.** Without a long-context tariff, calls that could pass the flat-price limit are refused. Missing usage is unknown, never zero.
- **Notes and memory stay with Claude by default.** Sending them to another provider is an explicit setting.
- **Cross-provider savings need 10 shared inputs** and record the price table used.

## 13 December 2026 · Nexus benchmark on a plan compares tokens

- On a subscription every run costs $0, so a dollar comparison always called the two strategies equal in cost. Plan tokens are compared instead, and unknown tokens mean no comparison, never zero.
- The first live result (8 of 8 for both, review using about twice the tokens) is reported as it is: Nexus didn't help on those questions. A harder set is needed before any claim that it helps.

