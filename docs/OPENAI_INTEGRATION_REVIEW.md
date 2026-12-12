# Independent review: OpenAI and ChatGPT support (0.28.0b1)

- **Reviewed:** PR #39, merge commit `5c3f7fa`, against `5771c31` (0.27.1). 14 files, +888 / −42 lines.
- **Reviewer:** Claude (Opus 5.5), 12 December 2026.
- **Method:** I read CLAUDE.md, README.md, docs/openai.md and the full diff. Every suspected issue was then reproduced with simulated providers (urllib and subprocess replaced), and the claims about OpenAI and Codex behaviour were checked against current public documentation.
- **No paid calls were made. No application source code was changed.**
- **Regression tests:** `tests/test_openai_review.py`. Part 1 has 9 tests for the account combinations, which pass. Part 2 has 12 strict expected failures, one per confirmed issue; each fails today for the stated reason, checked with `--runxfail`, and becomes an error once fixed, so the marker must then be removed.

---

## 1. Executive assessment

The integration is careful in places. Codex wrote clear refusals, kept `store: false`, never falls back to another provider after an error, shares one spending cap in cross-provider benchmarks, keeps learning and chat sessions separate per backend, and strips API keys from Codex. **Claude users see no regressions:** all 462 existing tests pass, and I found no behaviour change for Claude-only or Claude Code users, apart from H1 below for people who also have an OpenAI key set.

It is **not ready for a stable release.** Seven high-severity issues remain:

- Two can spend money nobody chose to spend: an OpenAI key alone silently selects the paid API (H1), and long inputs are reserved at the short-context price (H7).
- One can leave money held indefinitely and lose completed, paid-for batch answers (H4).
- Two make the OpenAI route fail on ordinary reasoning-model behaviour: answers cut off at the token limit abort the request, and abort benchmarks (H2, H3).
- One runs Codex with the user's own configuration, MCP servers and saved sessions, which is not the clean sandbox the docs describe (H6).
- One concerns the base it was built on (H0): main is 0.27.1, so it doesn't include the 0.27.2 financial-integrity work (PR #37 and PR #38). Every issue that review found, including the process-wide ledger switch, is still on main and now also applies to OpenAI.

The architecture works but is **tightly coupled.** OpenAI and Codex are added as about 30 `if backend == ...` branches inside the Claude call path. The Codex route borrows the Nexus guest function, and GPT and Claude prices share one table. That will not scale to a third provider without rework (section 6).

**Verdict:** keep 0.28 as a beta. It's reasonable for Claude users, for OpenAI API experiments with small caps, and not yet for ChatGPT-plan (Codex) use. Section 9 lists the stable-release gate.

---

## 2. Test results (actual)

| Run | Result |
|---|---|
| Existing suite on `5c3f7fa` (Linux, Python 3.13) | **462 passed, 0 failed, 0 skipped.** The Playwright dashboard test ran. |
| GitHub CI for `5c3f7fa` | All green on Windows, macOS and Ubuntu, Python 3.10 and 3.13, plus documents, build and publish |
| With the review tests (`review/openai-integration`) | **471 passed, 12 xfailed, 0 failed, 0 skipped** |
| Review tests with `--runxfail` | All 12 fail at the intended assertion (evidence below) |
| PyPI | `0.28.0b1` is published as a pre-release; latest stable is `0.27.1`. `0.27.2` was never published. |

**Not performed:** live OpenAI API calls, live Codex runs, and anything on Windows itself. The H6 and M10 findings, and every OpenAI response shape, have only been checked against documentation and simulations.

---

## 3. Feature parity matrix

✅ supported · ⚠️ partial or with caveats · ❌ not supported · — not applicable

| Feature | Claude API | Claude Code (plan) | OpenAI API | ChatGPT via Codex (plan) |
|---|---|---|---|---|
| Routing ladder, retries, moving up | ✅ | ✅ | ⚠️ moves up on failed checks, but an incomplete answer aborts (H2) | ⚠️ one model unless `codex_models` is set |
| Model discovery | ✅ automatic | ⚠️ family names only | ⚠️ manual list via `--discover-openai`; `gpt-` names only, so o-series and others are excluded (L4) | ⚠️ `codex-default` or manual |
| Tariffs | ✅ built in | — | ⚠️ typed in by the user, flat only (H7), no cache-write price (M4) | — |
| Reasoning or effort control | ✅ | ✅ | ❌ no `reasoning_effort` (M8) | ❌ |
| Exact input count before a reservation | ✅ count_tokens | — | ⚠️ byte upper bound | ⚠️ bytes + 128, ignoring Codex's own instructions (L7) |
| Prompt caching | ✅ explicit | ✅ | ✅ automatic, cached tokens priced | ⚠️ cached tokens subtracted on the main route, not on the Nexus guest route (L8) |
| Attachments | ✅ text, PDF, images, DOCX | ⚠️ text | ⚠️ text and DOCX only | ⚠️ text and DOCX only |
| Native batches | ✅ | ❌ | ⚠️ expired, cancelled or failed batches can't be collected (H4); files are never deleted (M6) | ❌ |
| Time limits | ✅ | ✅ | ❌ fixed 120 s (M1) | ✅ |
| Spending cap and reservations | ✅ | — (token cap) | ✅ shared cap; ⚠️ long context (H7) | ⚠️ token cap counts unknown usage as 0 (H5) |
| Benchmarks | ✅ | ✅ | ⚠️ aborted by an incomplete answer (H3) | ⚠️ |
| Cross-provider benchmark | ✅ `--providers both`, one cap | ❌ | ✅ | ❌ |
| Chat sessions and memory | ✅ | ✅ | ✅ separate names; ⚠️ shared index when sharing is on (L2) | ✅ same |
| Learning | ✅ | ✅ | ✅ separate topics | ✅ |
| Playbook notes | ✅ | ✅ | ⚠️ sent to OpenAI with no separate choice (M3) | ⚠️ same |
| Nexus | ✅ | ✅ | ❌ ("No allowed Claude model was found", L3) | ❌ (guest role only, stage B) |
| Audit, X-ray, Slimmer, helpers, handover | ✅ | ✅ | ❌ (by design) | ❌ |
| Cost coach (agent) | ✅ | ✅ | ⚠️ audits Claude code only | ⚠️ |
| Model Day | ✅ | ⚠️ | ⚠️ no creation dates, so no "new model" signal | ❌ |
| Dashboard | ✅ | ✅ | ✅ (Nexus and Audit tabs hidden) | ✅ |
| Demo mode | ✅ | ✅ | ⚠️ silently shows Claude fixtures (L1) | ⚠️ same |
| MCP server | ✅ | ✅ | ⚠️ follows the automatic choice (H1) | ⚠️ |
| Allowance readings and pause | — | ✅ | — | ❌ (token cap only) |

---

## 4. Prioritised findings

**Severity:** Critical (data loss, money lost without trace, or a security breach, with no workaround) · High (can spend money or allowance the user didn't choose, lose paid results, expose data, or break a main path) · Medium (wrong figures, privacy gaps behind an opt-in, missing safety controls) · Low (clarity, parity, maintainability).

**No critical findings.** Every money path I tested reserved before sending and never recorded an uncertain outcome as $0 on the OpenAI route.

### H0 · High · 0.28 is built on 0.27.1, without the 0.27.2 financial-integrity fixes
- **Where:** `main` = `5c3f7fa`, parent `5771c31` (0.27.1). Open, unmerged: PR #37 (0.27.2 stabilisation) and PR #38 (review 6).
- **Evidence:** `src/thrift_router/ledger.py` on main still selects the ledger through the process-wide `LEDGER_NAME`. `web.py` still swaps it during demo benchmarks (the H01 reproduction in PR #38 failed 19/25 integrity tests on this code). The Claude API path still reads usage with `getattr(..., 0) or 0` (`core.py`, response handling after line 380), so missing Claude usage settles at $0. Settlement isn't idempotent, and there is no `reconcile`.
- **Impact:** every review-6 issue applies to OpenAI too. A live OpenAI run on the dashboard can be written into the demo ledger in exactly the way already reproduced for Claude.
- **Fix:** rebase PR #38 onto main and resolve the conflicts. The overlapping files are `core.py`, `guests.py`, `ledger.py`, `web.py` and `benchmark.py`. Then apply its `Books` ledger pinning and `trusted_usage` to `openai_api.py` and `providers.codex_call`.

### H1 · High · An OpenAI key alone silently selects the paid OpenAI API
- **Where:** `src/thrift_router/providers.py:16-20` (`choose`), called from `core.py:159-160`. It also affects `mcp_server.py:82` and `cli.py:336`, which build `Thrift()` without a backend.
- **Evidence:** `test_h1_no_paid_provider_is_chosen_without_an_explicit_choice` gives "DID NOT RAISE": the backend is `openai`.
- **Reproduce:** unset `ANTHROPIC_API_KEY`, keep any `OPENAI_API_KEY` (many developers have one for other tools), import GPT tariffs, then run `thrift-router "question"` without `--backend`.
- **Impact:** a Claude Code subscription user who forgets `--backend claude-code` used to get a clear "no key" error and nothing was sent. Now the question goes to the paid OpenAI API. The MCP server inside Claude Code behaves the same. This breaks "no accidental API billing when using subscriptions" and "users control which provider is used".
- **Fix:** never pick a paid provider implicitly. Use OpenAI only when the user said so: `--backend openai`, `THRIFT_BACKEND`, or a saved `default_backend` written by `thrift-router providers --use openai`. With only an OpenAI key and no choice, fail like `NoApiKey`, naming both options.

### H2 · High · An incomplete OpenAI answer aborts the whole request
- **Where:** `src/thrift_router/openai_api.py:97` (`complete` needs `finish_reason == "stop"`) and `src/thrift_router/core.py:406-407` (raises `ValueError` after recording the cost). There is no handling in `ask()` (`core.py:695-700`).
- **Evidence:** `test_h2_incomplete_answer_moves_up_the_route` fails with "OpenAI returned incomplete text. Usage recorded." No `request` row is written for the operation.
- **Why it matters:**
  - On reasoning models, `max_completion_tokens` covers reasoning *and* visible output, so a model can use the whole budget reasoning and return an empty answer with `finish_reason: "length"`.
  - The default limit here is 4000 (`openai_api.py:14`), and OpenAI's community forum reports exactly this with GPT-5.4.
  - The user pays for the call, gets an exception instead of an escalation, and any earlier answers on the route are lost.
- **Fix:** make an incomplete answer a failed check (`incomplete: finish_reason=length`). It can then move up the route or retry with a larger limit like any other failure. Keep `content_filter` as a separate refusal reason. Raise the default limit for reasoning models, or make it per model.

### H3 · High · An incomplete answer crashes a benchmark and is later reported as "unknown"
- **Where:** the same raise at `core.py:407`, propagating through `benchmark.py:576-581`. The attempt stays "sent", so resume treats it as an unknown outcome.
- **Evidence:** `test_h3_incomplete_answer_is_a_failed_row_in_a_benchmark` fails at the same `ValueError`. The probe showed that after `--resume` the input appears in `unknown_outcomes`, although its cost and outcome were known.
- **Impact:** one cut-off answer stops a paid benchmark. The resumed report then excludes that input as uncertain, which distorts the comparison towards models that never hit the limit.
- **Fix:** the same as H2. Return a failed row with its recorded cost, and keep "unknown" for outcomes that really are unknown.

### H4 · High · Expired, cancelled or failed OpenAI batches can never be collected
- **Where:** `src/thrift_router/core.py:1008-1011` requires every custom id. `src/thrift_router/openai_api.py:141` treats `failed`, `expired` and `cancelled` as "ended".
- **Evidence:** `test_h4_...[expired|cancelled|failed]` all fail with "Incomplete batch results. Reservation remains held." The probe showed the reservation still held afterwards.
- **What OpenAI documents:** expired and cancelled batches return the completed work, the rest is cancelled, and you are charged for completed work only. A `failed` batch (validation) does no work. Files are limited to 50,000 requests and 200 MB.
- **Impact:** paid answers from a partly finished batch can't be retrieved through Thrift. Their real cost is never recorded, and the whole upper bound stays held against the budget with no command to release it (`batch-resolve` only handles uncertain submissions).
- **Fix:**
  - Collect the rows that are present and settle them.
  - Release the reservation share for ids missing from an `expired`, `cancelled` or `failed` batch, using that status as the evidence. Keep it held only while the status is non-final.
  - Use `request_counts` to cross-check.
  - Check the 50,000-request and 200 MB limits before uploading.

### H5 · High · A Codex run without usage counts as zero against the daily cap
- **Where:** `src/thrift_router/guests.py:183-191` records no token fields when `turn.completed` is missing. `src/thrift_router/core.py:418-420` then treats the call as done and releases its hold.
- **Evidence:** `test_h5_codex_run_without_usage_is_not_counted_as_zero` gives `assert 0 > 0`. The probe made three runs and counted 0 tokens.
- **Impact:** `codex_max_tokens_per_day` is the only guard on ChatGPT-plan use, and it stops counting exactly when usage isn't reported. The same issue was review-6 M03; it is more important now because Codex is a main backend, not just a reviewer.
- **Fix:** mark the call `usage_unknown` and keep the hold counted (as in PR #38). Never release a token hold on a call without measured usage.

### H6 · High · Codex runs with the user's configuration, MCP servers and saved sessions
- **Where:** `src/thrift_router/guests.py:129-133` (`codex_command`).
- **Evidence:** `test_h6_codex_runs_hermetically` fails, because `--ephemeral`, `--ignore-user-config` and `--ignore-rules` are all absent.
- **What Codex does:** `codex exec` reads `$CODEX_HOME/config.toml` unless `--ignore-user-config` is given (added in v0.122.0), and saves session rollouts to disk unless `--ephemeral` is given.
- **Impact:**
  - The docs promise an "empty folder with a read-only sandbox", but the user's MCP servers (which may have write tools), custom model providers (which may bill an API account), profiles and exec rules all still apply.
  - Every prompt, including attachments, is saved under `~/.codex/sessions`.
  - The read-only sandbox still lets the agent *read* the whole disk, so instructions in an attachment could pull local files into the answer sent to OpenAI.
  - The Claude Code backend, by contrast, runs with `--tools ""`, an empty MCP config, no setting sources and no session persistence (`claude_code.py:127-129`).
- **Fix:**
  - Add `--ephemeral --ignore-user-config --ignore-rules`.
  - Pass the model and sandbox only through `-c` overrides.
  - Require a minimum Codex version in `check_codex`, and confirm live that a ChatGPT sign-in still works with `--ignore-user-config`.
  - Until then, say plainly in docs/openai.md that Codex can read local files.

### H7 · High · Long inputs are reserved and priced at the short-context rate
- **Where:** `src/thrift_router/openai_api.py:37-38` rejects `long_context` tariffs but doesn't stop long inputs. The reservation goes through `accounting.cost_upper_bound` and the pricing through `price_usage`.
- **Evidence:** `test_h7_long_context_input_cannot_be_reserved_at_the_flat_rate` gives "DID NOT RAISE": a 1.2 MB prompt was reserved and sent at flat rates.
- **What OpenAI charges:** current GPT-5.5 and 5.6 models charge long-context rates above about 272K input tokens. For gpt-5.5 that's $10 input and $45 output per million, instead of $5 and $30.
- **Impact:** a long document can cost up to about 2× the reservation, so real spend can go past the user's cap. The benchmark and savings figures are also understated.
- **Fix:** support `long_context` in the GPT tariff table, as Claude already does through `exact_rate` and `ceiling_rate` with input size. Until then, refuse any request whose byte bound exceeds a configured `flat_up_to_tokens`.

### M1 · Medium · The caller's time limit is ignored on OpenAI
- **Where:** `src/thrift_router/openai_api.py:81` (fixed `timeout=120`). `core.py:346-349` only applies a timeout through `with_options`, which the OpenAI client doesn't have.
- **Evidence:** `test_m1_openai_honours_the_time_limit` gives `assert 120 == 5`.
- **Impact:**
  - Benchmarks and other callers can't bound a slow call.
  - Reasoning calls longer than 120 s become "lost": paid but unknown, with the reservation held and the answer discarded.
- **Fix:** pass `timeout` through `create`, with a longer default for reasoning models.

### M2 · Medium · Lost ChatGPT-plan runs are reported as unknown *dollar* costs
- **Where:** `src/thrift_router/ledger.py:282` (`unknown` excludes only `claude-code`) and `ledger.py:345-355` (`by_provider` counts Codex runs under OpenAI dollars).
- **Evidence:** `test_m2_plan_runs_are_not_unknown_dollar_costs` gives `assert 1 == 0`.
- **Impact:** a plan run looks like an OpenAI API charge of unknown size, which mixes plan allowance with API spending (the docs promise "plan allowance and API spending are separate").
- **Fix:** report plan runs (`claude-code`, `codex`) in a subscription section with "usage unknown", never in dollar totals.

### M3 · Medium · Playbook notes go to OpenAI with no separate choice
- **Where:** `src/thrift_router/core.py:680-683`. The same notes are used for every provider.
- **Evidence:** `test_m3_playbook_notes_need_their_own_consent_for_openai`: the note text "My salary review is confidential." appears in the OpenAI request body.
- **Impact:** the playbook is off by default, but someone who turned it on for Claude has its `people/` and `projects/` notes sent to OpenAI as soon as they switch backend. docs/openai.md only asks users to "avoid sharing sensitive notes".
- **Fix:** add a per-provider setting (`playbook.providers: ["anthropic"]`) that defaults to the provider it was set up with, and ask before including notes for a new provider.

### M4 · Medium · Cache-write pricing for newer GPT models is unverified
- **Where:** `src/thrift_router/openai_api.py:89-101` reads only `prompt_tokens`, `cached_tokens` and `completion_tokens`.
- **Evidence:** OpenAI's pricing page lists a separate "cache writes" price (1.25× input) for the gpt-5.6 family. Codex's own usage events include `cache_write_input_tokens`. I couldn't confirm whether Chat Completions reports cache writes in `usage`.
- **Impact:** if it does, those tokens are priced at the input rate, which understates cost by 25% on them.
- **Fix:** verify with one small live call, with your permission. If reported, read the field and add a `cache_write_multiplier` per GPT model.

### M5 · Medium · No reasoning-effort control for GPT
- **Where:** `src/thrift_router/openai_api.py:25-26` sets `effort_supported=False`.
- **Impact:** Thrift's main saving lever on Claude (effort) is missing on the provider where reasoning tokens dominate cost. The default `medium` effort is always used, which also makes H2 more likely.
- **Fix:** support `reasoning_effort` per rung for models that accept it. Note OpenAI's reported issue that `reasoning_effort: "none"` can be ignored when `max_completion_tokens` is set, and test it live before relying on it.

### M6 · Medium · OpenAI batch files are never deleted
- **Where:** `src/thrift_router/openai_api.py:125-137` uploads, and the results code reads the output and error files, but no `DELETE /files/{id}` follows.
- **Impact:** prompts, attachments and answers stay in the user's OpenAI account indefinitely. `store: false` only covers Chat Completions storage, not uploaded files.
- **Fix:** after a successful collection, delete the input, output and error files, or offer it with `--keep-files` as the opt-out. Record the deletion in the ledger.

### M7 · Medium · Some HTTP errors are classified too strictly
- **Where:** `src/thrift_router/openai_api.py:84`. Only 400, 401, 403, 404, 422 and 429 count as refusals.
- **Impact:** 409, 413 (payload too large) and 415 are definite refusals but are recorded as "lost", which holds money until it is reconciled (and there is no reconcile on main). 5xx being "unknown" is the safe choice and should stay.
- **Fix:** add 409, 413 and 415 to the refusals, and keep 408 and 5xx unknown.

### M8 · Medium · Codex runs are cut off from proxy and Windows variables (needs a live Windows check)
- **Where:** `src/thrift_router/guests.py:163-166`. The allow-list drops `COMSPEC`, `PATHEXT`, `SystemDrive`, `HOMEDRIVE` and `HOMEPATH`, as well as proxy and certificate variables (`HTTPS_PROXY`, `SSL_CERT_FILE`, `NODE_EXTRA_CA_CERTS`).
- **Impact:** this may break the npm `codex.cmd` shim or Node start-up on some Windows set-ups, and will break users behind a corporate proxy. I couldn't test it here.
- **Fix:** keep proxy and certificate variables and the standard Windows system variables. Strip only credentials.

### M9 · Medium · Savings claims rest on tariffs the user typed in
- **Where:** `src/thrift_router/providers.py:110-127`, `ledger.py:428-433` and the dashboard's "Benchmark savings per accepted result".
- **Impact:** cross-provider "X cost $Y less per accepted result" lines are only as good as the GPT prices entered by hand, and they appear with 3 shared inputs (the default minimum). A typo in `prices.json` becomes a savings claim.
- **Fix:** show the price version and the "entered by you" origin on every savings line, and require a larger minimum (for example 10) before recording cross-provider savings.

### Low
- **L1 · demo mode silently uses Claude fixtures:** with `--backend openai --demo` (`core.py:162-163`), an OpenAI-only user sees Claude models. Add GPT demo fixtures or say "demo shows Claude models".
- **L2 · memory sharing isn't provider-aware:** `memory.py:112-124`. With `share_across_sessions` on, summaries of Claude chats can be added to GPT prompts. Filter by backend, or ask.
- **L3 · Nexus on GPT fails with a Claude-specific message:** "No allowed Claude model was found for this account." Say "Nexus needs a Claude backend; GPT can join as a reviewer with --with chatgpt".
- **L4 · only `gpt-` model ids are accepted:** `openai_api.py:23`, `:73`. o-series and other current text models are excluded, which conflicts with "model names are discovered at run time".
- **L5 · no organisation or project header:** `openai_api.py:78-79`. Users with several OpenAI projects can't choose which one is billed. Support `OPENAI_ORG_ID` and `OPENAI_PROJECT_ID`.
- **L6 · Chat Completions instead of Responses:** OpenAI recommends the Responses API for new work. Chat Completions is still supported, but plan the move inside the provider adapter.
- **L7 · the Codex token reservation underestimates:** `providers.py:40-45` reserves `bytes + 128`, while Codex adds its own instructions and tool definitions (often thousands of tokens) and may take several turns. The cap check also uses `bound` while the hold uses `bound + limit`.
- **L8 · cached tokens are counted twice on the Nexus guest route:** `guests.py:186` subtracts cached tokens only when `token_res_id` is set (the main route), not on the guest route.
- **L9 · project instructions are out of date:** `CLAUDE.md:10-11` still says "Claude models only" and "never relies on other providers", and `__init__.py`'s docstring says "measure Claude spending". Update them so future work follows the new design.
- **L10 · stale models are never removed from the price table:** `providers.py:63-75` merges imported tariffs into the same table as Claude's, so old GPT ids stay. Keep GPT prices in their own section.
- **L11 · model remapping is copied into commands:** `cli.py:801-805` (and similar code in `read_main`) maps "sonnet" and "haiku" to GPT ids, so the logic is spread across commands.

---

## 5. Independent provider operation (requirement check)

| Requirement | Result |
|---|---|
| Claude-only users never need an OpenAI account | ✅ Passes (`test_claude_only_needs_no_openai_account`) |
| OpenAI-only users never need a Claude account | ✅ Passes with `--backend openai` (`test_openai_only_needs_no_claude_account`) |
| Users with both accounts control the provider | ⚠️ Claude is the default and OpenAI is explicit (passes), but see H1 for a single OpenAI key |
| Never switch provider automatically after a failure | ✅ Passes (`test_a_failed_openai_request_is_never_retried_on_claude`); there are no cross-provider retries in `core.py` |
| No accidental API billing on subscriptions | ❌ H1 (an OpenAI key without `--backend`); ⚠️ H6 (a custom provider in the Codex config) |
| Codex refuses an API-key sign-in | ✅ Passes (`test_codex_refuses_an_api_key_sign_in`) |
| One shared budget in cross-provider benchmarks | ✅ Passes (`test_cross_provider_benchmark_shares_one_cap`) |

---

## 6. Architecture

**Today:**
- **Branching:** OpenAI and Codex live inside `Thrift._call` and `ask` as about 30 `backend == ...` branches (20 in `core.py` alone, plus about 21 existing `claude-code` ones).
- **Client imitation:** `openai_api.Client` imitates the Anthropic SDK shape (`messages.create`, `batches.results`, `SimpleNamespace` responses), so Claude-specific code (cache_control blocks, `count_tokens` probing, `with_options`, effort `extra_body`) runs against it and only works because those parts quietly no-op.
- **Codex:** it reuses the Nexus guest function with a `token_res_id` flag that changes its behaviour (`guests.py:163`, `:186`).
- **Prices:** GPT prices share Claude's price table and `_version`.

**Recommended provider abstraction:**

```text
Provider (one class per provider: anthropic_api, claude_code, openai_api, codex)
  name, billing = "metered" | "plan"
  capabilities  = {attachments, effort, batch, count_tokens, timeouts, long_context}
  discover_models() -> [ModelInfo]              # ids, limits, dates (when the provider gives them)
  tariff(model) -> Tariff | None                 # its own table and version; long-context tiers
  bound(request) -> Bound                        # money or tokens, with how it was worked out
  send(request, timeout) -> Outcome
       Outcome = ok(text, usage, finish, provider_request_id)
               | refused(reason)                  # nothing charged (evidence: HTTP code, never started)
               | incomplete(text, usage, reason)  # charged, answer cut off
               | unknown(partial_usage, reason)   # may have been charged
  batch: submit / status / collect(final_status) # optional capability
```

- `Thrift._call` then becomes one provider-neutral sequence: reserve (money or tokens) → send → settle, using the shared accounting from PR #38 (`trusted_usage`, idempotent `settle`, `reconcile`, ledger `Books`).
- Routing, checks, learning, sessions, playbook (with per-provider consent) and reports need only `Outcome` and `ModelInfo`.
- A third provider means a new adapter file, not more branches.

**Duplicated logic to fold in:**
- usage validation (`openai_api.parse`, `guests.parse_codex`, the core Claude path);
- error classification (core `_status_code` and the OpenAI code list);
- per-backend name prefixes (`core.py`, `cli.py:151`, `web.py:87-89`);
- model-name remapping (`cli.py:801-805`).

---

## 7. Product and user experience

- **Onboarding works but takes many steps for OpenAI:** discover ids, hand-write prices.json with nulls, import, restart dashboards. A `thrift-router providers setup openai` wizard (list models → pick → paste prices with validation) would remove most errors. The pricing link should point to the developer pricing page, which has the long-context and cache-write columns.
- **Claude-specific wording remains** in places OpenAI users see:
  - the `NoApiKey` message starts "No Claude API key was found";
  - the Nexus error (L3);
  - "Fable today" in the CLI report (hidden only on the dashboard);
  - demo models (L1);
  - "Claude Code run(s)" was fixed in the CLI, but the help text still says "measure Claude spending".
- **The dashboard is clear:** the provider picker, a fresh paid-call confirmation when the provider changes, and Nexus and Audit tabs hidden for GPT. Plan runs shown in OpenAI dollar totals are confusing (M2).
- **Documentation is honest about limits** (flat tariffs only, Codex cap is best effort), but it promises a hermetic Codex environment that the code doesn't provide (H6).

---

## 8. Implementation roadmap

1. **Phase 0, first:** rebase PR #38 (0.27.2 financial integrity) onto main and merge it after your approval. That fixes H0 and gives the shared accounting everything below relies on.
2. **Phase 1, stable-release blockers:**
   - **Explicit provider choice:** H1.
   - **Incomplete answers as failed checks:** H2 and H3.
   - **Final batch states and the file limits:** H4.
   - **Codex usage and hermetic flags:** H5 and H6.
   - **Long-context tariffs, or refusing long inputs:** H7.
   - **Time limits:** M1.
   - **Plan runs out of dollar totals:** M2.
   - **Playbook consent:** M3.
   - **HTTP codes:** M7.
   - **Windows and proxy variables:** M8.
   - **Then:** remove each `xfail` marker as its fix lands.
3. **Phase 2:** the provider abstraction (section 6), then M4 (after one live check), M5, M6, M9, L2, L4, L5, L9 and L10.
4. **Phase 3, parity:**
   - the Responses API;
   - PDF and image input for GPT;
   - GPT as the Nexus builder;
   - Model Day for OpenAI;
   - GPT demo fixtures;
   - Codex allowance readings, if Codex exposes them.
5. **Live verification (needs your permission and sign-ins):** one tiny OpenAI call per configured model (usage fields, cache writes, finish reasons), one expired-batch test, and one Codex run on Windows with the hermetic flags.

---

## 9. Stable release readiness

**Not ready.** Keep `0.28.0b1` as a beta.

**Gate for 0.28.0 stable:**
- H0 to H7 fixed, with their review tests passing (markers removed);
- M1 to M3, M7 and M8 fixed;
- the live checks in Phase 1 done once;
- CLAUDE.md and docs/openai.md updated to match.

**Already safe:** Claude API and Claude Code users who don't set `OPENAI_API_KEY` can use 0.28.0b1 without regressions I could find.

**Usable with care:** OpenAI API users who pass `--backend openai`, set small caps and avoid long documents and batches.

**Wait:** ChatGPT-plan users through Codex should wait for H5 and H6.

---

## 10. Fix status (0.28.0b2, branch fix/openai-review, 12 December 2026)

Every finding below was fixed and tested offline (no paid calls). The 12 strict expected failures in
tests/test_openai_review.py now pass as ordinary tests, and tests/test_openai_fixes.py adds 27 more.

| Finding | Status | Commit |
| --- | --- | --- |
| H0 · built without 0.27.2 | Fixed: review-6 work merged in | 0481441 |
| H1 · OpenAI chosen silently | Fixed: never automatic; `providers --use` saves a choice | ebfebf2 |
| H2 · incomplete answer aborts | Fixed: kept, marked, fails the required "complete" check | ebfebf2 |
| H3 · incomplete answer crashes a benchmark | Fixed: a failed row, never "equivalent" | ebfebf2 |
| H4 · ended batches never collected | Fixed: finished rows kept, missing rows released | 72b198e |
| H5 · Codex without usage counted as zero | Fixed: unknown, held | 0481441 |
| H6 · Codex used the user's settings | Fixed: `--ephemeral --ignore-user-config --ignore-rules`, version 0.122.0+ | c378913 |
| H7 · long inputs at the flat rate | Fixed: `long_context` tariff, or refused above the threshold | da79de5 |
| M1 · time limit ignored | Fixed: caller's limit, default 600 s | 72b198e |
| M2 · plan runs as unknown dollars | Fixed | 0481441 |
| M3 · playbook notes sent to OpenAI | Fixed: `playbook.providers`, default Claude only | bdefabc |
| M4 · cache-write field unverified | Documented in code and guide; never under-counts. Needs a live check | this branch |
| M5 · no reasoning effort | Fixed: `openai_reasoning_effort` per model | e92639e |
| M6 · batch files never deleted | Fixed: deleted after collection unless `openai_keep_batch_files` | 72b198e |
| M7 · HTTP refusals too strict | Fixed: 409, 413, 415 refusals; 408 and 5xx unknown | 72b198e |
| M8 · proxy and Windows variables removed | Fixed: credential denylist keeps them. Needs a live Windows check | c378913 |
| M9 · savings on typed-in tariffs | Fixed: 10 shared inputs across providers, price origin recorded | e92639e |
| L1 · demo shows Claude | Fixed: notice that demo answers are Claude fixtures | ebfebf2 |
| L2 · memory shared across providers | Fixed: `memory.share_across_providers`, default off | bdefabc |
| L3 · Claude message for Nexus on GPT | Fixed | e92639e |
| L4 · only `gpt-` ids | Fixed: any OpenAI text model id; discovery skips non-chat models | e92639e |
| L5 · org and project headers | Fixed: OPENAI_ORG_ID, OPENAI_PROJECT_ID | 72b198e |
| L6 · Chat Completions, not Responses | Not changed: still supported by OpenAI; planned inside the adapter for a later release | — |
| L7 · Codex hold too small | Fixed: `codex_overhead_tokens` (default 20,000); check and hold agree | c378913 |
| L8 · cached Codex tokens counted twice | Fixed: stored apart (one older test had encoded the double count and was corrected) | this branch |
| L9 · project instructions out of date | Fixed: CLAUDE.md and package docstring | this branch |
| L10 · stale GPT tariffs | Fixed: a new import removes old GPT tariffs | e92639e |
| L11 · remapping copied into commands | Fixed: one `providers.default_model` helper | e92639e |

Still needed before a stable 0.28: a live trial with a real OpenAI key (incomplete answers, cache fields,
reasoning effort, a small batch) and with a real ChatGPT sign-in in Codex 0.122.0+ on Windows.

## Sources

- **OpenAI developer docs (accessed 12 December 2026):**
  - [Chat Completions reference](https://developers.openai.com/api/reference/cli/resources/chat/index.md) (`max_completion_tokens` includes reasoning tokens; Responses recommended for new projects)
  - [Batch guide](https://developers.openai.com/api/docs/guides/batch.md) and [Batch API reference](https://developers.openai.com/api/reference/cli/resources/batches/index.md) (statuses; 50,000 requests and 200 MB per file)
  - [Batch API FAQ](https://help.openai.com/en/articles/9197833-batch-api-faq) (expired or cancelled batches return completed work, which is charged)
  - [API pricing](https://developers.openai.com/api/docs/pricing.md) (long-context rates above 272K; cache-write prices for gpt-5.6)
- **Codex:**
  - [Non-interactive mode](https://developers.openai.com/codex/noninteractive.md) (`--ephemeral`, `--ignore-user-config`, `--ignore-rules`)
  - [Codex PR #4525](https://github.com/openai/codex/pull/4525) (`--json` event shapes, `turn.completed` usage)
- **Community reports (not official):**
  - [OpenAI community: empty answers with `finish_reason: "length"`](https://community.openai.com/t/gpt-5-4-ignores-reasoning-effort-none-when-max-completion-tokens-is-used/1378362)
  - [simplified.guide](https://www.simplified.guide/codex/login-status-check) (`codex login status` prints "Logged in using ChatGPT")
