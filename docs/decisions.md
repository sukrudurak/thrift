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


## 18 December 2026 · Thrift Work (0.29.0b1)

- **One command group and one tab, not fourteen tools.** Sukru asked for every capability to stay under the Thrift name and work through Nexus, memory and Subscription Saver. They live in `src/thrift_router/work/`, share one settings block (`work`), one state folder per project, the ledger and the budgets, and each can be switched off.
- **Ideas, not code, from "101 percent of Astra 6.3" (MIT).** It is a set of instruction files for Codex. Thrift turns the ideas into its own deterministic code; the licence text is kept in `work/NOTICE`.
- **Local first.** Brief, spec, effort router, verify, wiki, retro and the five guardians make no model calls. Only `work start`, `work queue run` and `work overnight run` use an executor.
- **The work executor keeps your project's protections.** Unlike Thrift's text-only subscription calls (which run in an empty folder with no settings or hooks), the work executor must edit your project, so it runs there with your CLAUDE.md, hooks and deny rules switched on. It may read and edit files but never run a shell or browse; Thrift runs the checks itself afterwards.
- **VERIFIED needs evidence.** Passing commands, evidence for every requirement in the change, no placeholders and no weakened tests. Anything less is PARTIALLY IMPLEMENTED, FAILED, BLOCKED or UNVERIFIED.
- **Commands from documents or models never run.** Proof commands are your own and pass a check; test commands are built by Thrift from the project type, never copied from a file.
- **A second model only when justified.** `work start` asks Nexus for a second opinion for the hardest tier or complex work in risky files, never by default.
- **The effort router doesn't replace the receptionist by default.** It is a heuristic; replacing a paid call changes behaviour for existing users, so it is opt-in (`work settings --route-in-ask on`).
- **No Gemini.** Removed from Thrift Work's scope at Sukru's request (18 December 2026). Providers are Claude Code, Codex (opt-in) and a program you allow.

## A new model without a price (23 December 2026)

Opus 5.6 and Sonnet 5.6 came out on 21 December 2026 and every API-key request stopped, because Thrift chose the newest model and a strict budget refuses an unknown price. **Decision:** with a strict budget, use the newest model in the family that has an exact tariff or a ceiling, and show a notice about the newer one. **Why:** an unpriced model must never be paid for, but a launch must not stop people working. A model asked for by name is never swapped: it still stops with an explanation. We did not guess the new price from the family, because a new model may cost more.
