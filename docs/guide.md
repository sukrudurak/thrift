# Thrift: the full guide

Everything Thrift does, in detail. New here? Start with the [README](../README.md).

- [Doctor: is Thrift ready?](#doctor-is-thrift-ready)
- [What costs money](#what-costs-money)
- [1. Audit: find likely savings](#1-audit-find-likely-savings)
- [2. Benchmark: test before you switch](#2-benchmark-test-before-you-switch)
- [3. Adopt: saved routing rules](#3-adopt-saved-routing-rules)
- [How the automatic route works (and what it doesn't do)](#how-the-automatic-route-works-and-what-it-doesnt-do)
- [Checks you can trust](#checks-you-can-trust)
- [Budgets and accounting](#budgets-and-accounting)
- [For Claude subscribers and careful spenders](#for-claude-subscribers-and-careful-spenders)
- [Thrift playbook: your own notes, only when they help](#thrift-playbook-your-own-notes-only-when-they-help)
- [Long-context mode: a question about many files](#long-context-mode-a-question-about-many-files)
- [The dashboard](#the-dashboard)
- [Answers as documents](#answers-as-documents)
- [Other ways to use it](#other-ways-to-use-it)
- [How Thrift relates to other tools](#how-thrift-relates-to-other-tools)
- [Settings](#settings)
- [Development](#development)

## Doctor: is Thrift ready?

```bash
thrift-router doctor             # checks your setup and names the first thing to fix
thrift-router doctor --offline   # the same, without asking Anthropic for the models list
```

It checks your settings file, data folder, provider, model prices, budget and allowance readings. It makes **no model calls** and changes nothing. With a Claude API key it asks Anthropic's free models list, so it can tell you when a new model has no price here yet. With a Claude subscription it asks Claude Code whether you are signed in. Keys are never printed. `--json` gives the same answer for scripts, and the exit code is 1 when something must be fixed.

## What costs money

| Free | Paid (uses your Anthropic API key, budget-limited) |
|---|---|
| `thrift-router audit --no-measure` | Requests, chat, `--web`, `--mcp` and `--batch` |
| `thrift-router --report` | `thrift-router compare` and `benchmark` without `--demo` |
| Anything with `--demo` | `thrift-router audit` without `--no-measure` (4 tiny capped Claude Code calls) |

Set your key with `export ANTHROPIC_API_KEY="your-key"` (Windows: `set ANTHROPIC_API_KEY=your-key`). API usage is billed to that key. It is separate from any Claude Pro or Max subscription.

## 1. Audit: find likely savings

```bash
thrift-router audit                  # adds 4 tiny Claude Code test calls, each capped
thrift-router audit --no-measure     # free
```

The audit **reads and parses** your files. It does not run your code and changes nothing.

- **Your Claude Code setup:** CLAUDE.md files and their imports, memory, skills, agents, commands, plugins and MCP servers, with estimated sizes. Skills and servers that look unrelated to the project are suggested for review. The audit never turns anything off.
- **Your model calls:** Python files are analysed call by call (model, max_tokens, prompt caching, loops, retries, images, logging). Other languages use pattern matching. The audit recognises the supported SDKs, raw HTTP calls, the `claude` CLI and paid generation APIs. It **can miss** calls behind your own wrappers, dynamic code or files outside its limits, and says so.
- **Evidence levels:** *high* means it was seen in the call itself, *medium* means it was followed to a constant or a clear pattern, and *low* means a file-level clue, a wrapper or a variable the audit can't follow. A caching marker elsewhere in a file never clears a different call.
- **Three opportunities first:** repeated identical requests, expensive high-volume steps with checkable output, and long repeated prompt prefixes without caching.
- **Honest about what's missing:** source code alone rarely shows how often a call runs or what it costs per month. Each finding names the runtime data that is missing and the next test to run. Unproven savings are marked 🔬 *investigate*.
- **The Claude Code measurement** compares a tiny `claude -p` call in your setup with a stripped-down one. The difference shows what your setup adds to a small call in that configuration. It does **not** prove that all of it can be removed. The test calls are skipped if your Claude Code version can't cap them.

The report is sorted with no-risk fixes first, then by potential impact. It also gives a `phase2-prompt.md` for applying approved fixes with Claude Code. A later audit of the same project shows before → after numbers.

## 2. Benchmark: test before you switch

```bash
thrift-router benchmark --example invoices --demo     # free simulation
thrift-router benchmark --spec my-bench.json --max-usd 2               # paid, hard limit $2
```

A benchmark runs the same inputs through several **strategies**:

| Strategy | What runs |
|---|---|
| `baseline` | Your current setup: a model with your settings, or your own Python function |
| `haiku`, `sonnet`, `opus`, `fable` or a model id | One direct call to that model |
| `rule:haiku>sonnet` | A rule route: Haiku first, Sonnet if a required check fails, with no sorting call |
| `thrift` | The full Thrift route: the real paid sorting call, retries, escalation and checks |

For each strategy it reports the inputs attempted, accepted, failed and inconclusive, the cost and its source, and the **cost per accepted result** (money spent on failed attempts is included). It also shows response time including sorting and retries, failures by input, model ids, settings, the pricing version and, if you give a monthly volume, a projection with its assumptions.

- **Deterministic checks come first:** valid JSON, a JSON schema and known expected values. A valid JSON answer with the wrong total **fails**.
- **An optional model judge** grades each unverifiable answer on its own, with the source input, in random order and never against the incumbent's answer. Its cost is shown separately from the workload cost, and its verdict is labelled as weaker evidence.
- **The recommendation** picks the lowest cost per accepted result among the most reliable strategies. **Your current setup can win**, and the result describes only the sample you ran.
- **Fair after a partial run:** if the spending limit stops a run part-way, strategies may have finished different inputs. The recommendation then uses **only the inputs every strategy completed** (a failed answer stays in; an input a strategy never reached is not counted as a failure). Everything that ran, including money spent on excluded inputs, stays in the report with the reason each input was excluded.
- **Minimum evidence:** with fewer than 3 shared inputs (change it with `"min_shared_cases"` in the spec) the result is **insufficient evidence**: nothing is recommended and `--save-rule` refuses to save a winner.
- **Baselines that are approximations** are listed with exactly what differs from your real application.

The bundled `invoices` example (in `src/thrift_router/examples/invoices/`, a good template for your own `bench.json`) has 5 ordinary and 3 hard invoices: a subtotal before the total, a date in words and a currency symbol only. `--example invoices-hard` is a case where direct Sonnet is the better decision.

`thrift-router compare --inputs inputs.jsonl --models opus,sonnet` is a shortcut that treats the first model as your current setup.

**From an audit finding to a benchmark.** Every audit finding has a stable id (for example `F-3a91c2d0`). For a model-choice finding, one command writes an editable draft, offline:

```bash
thrift-router benchmark draft F-3a91c2d0
```

The draft's `bench.json` marks each field as **observed** (read from your code, such as the model), **inferred** (a sensible default you can change) or **needs your input** (your real inputs with their known answers, your prompt, how often the step runs). Its `inputs.jsonl` holds three placeholders. A draft with placeholders runs only with `--demo`; a paid run refuses until you replace them. In the dashboard, the same thing is the **📝 Create benchmark** button on a finding.

## 3. Adopt: saved routing rules

```bash
thrift-router benchmark --spec bench.json --save-rule extract_invoice_fields
```

This saves the recommended route in `~/.thrift-router/config.json` with **pinned model ids**. Then:

```python
thrift.ask(invoice_text, workload="extract_invoice_fields")
```

- **No paid sorting call:** the rule's route and required checks are used directly.
- **Pinned models stay pinned:** when a newer model appears, Thrift tells you and suggests re-running the benchmark. It never replaces a validated model silently.
- **Open-ended requests** still use automatic sorting.


**Did it deliver?** `thrift-router rules` compares each saved rule's benchmark prediction with what it has actually done since you saved it, from Thrift's own ledger:

> ✅ invoices: on track
>    Observed since 2026-12-10 09:00: 42 request(s), 41 passed their checks, 1 failed, $0.0870 spent
>    Predicted: 100% pass, $0.0020 per passed result · Observed: 98%, $0.0021
>    Estimated saving so far: $0.7339 against the baseline's benchmark cost (a calculation, not a measurement)

Money actually spent is shown apart from the estimated saving. With fewer than 10 requests (`--min` to change it), or with unknown costs, the answer is **insufficient evidence** rather than a verdict.
### Model Day: release notes for your own prompts

```bash
thrift-router model-day                    # free: are there newer models than your saved rules pin?
thrift-router model-day --run --budget 2   # paid, capped: re-run each rule's benchmark on the newer model
thrift-router model-day --workflow         # a GitHub Actions workflow that checks every Monday
```

> 🗓️ Model Day
>    On the new model: 2 workload(s) got better, 1 got worse, 0 stayed the same, cost per accepted result went down 18%.

Each saved rule's own benchmark is re-run: its pinned route against the newer model, with the usual fair-comparison rules (shared inputs, minimum cases, critical checks, "insufficient evidence"). It never spends past the Model Day budget, and **saved rules are never changed**: the report suggests the command to switch and you decide. Rules saved from now on remember their benchmark file; older rules are listed as skipped. It works with the subscription backend too, with two differences: Claude Code lists model families (haiku, sonnet, opus) rather than versions, so finding *new* models needs the free Models API (an API key), and you test a model against your rules with `--model sonnet --run`; and since subscription runs cost $0, the verdict compares allowance use (estimated from the API-equivalent cost) instead of dollars.

### Thrift Agent: a cost coach

```bash
thrift-router agent "cut my costs"            # in your project folder
```

The agent works through Thrift's own steps for you: the free audit, then the most promising model-choice finding (a cheap model helps pick it), then an editable benchmark draft. When your real examples are in the draft it tests the cheaper option within `--budget` and reports, for example: *"Tested on 12 of your examples: haiku passed 12, 40% cheaper per accepted result than your current setup. Save this rule?"*

- **It asks before changing anything.** Without someone at the keyboard it only prints the command to save the rule.
- **It doesn't waste what it saves.** Its own thinking uses the cheapest model, with its own small budget (`--think-budget`, default $0.05) and a step limit, and its cost is shown apart from the benchmark's.
- **No examples, no spending:** with placeholder inputs it stops and tells you what to fill in.
- Every step is an ordinary command you can still run yourself.

### Thrift Nexus: Claude models working together, only when it helps

```bash
thrift-router nexus run "Write a CSV importer for quiz questions" --check code_syntax --max-usd 0.50
thrift-router nexus run "Plan a unit on loops" --mode relay       # Opus plans, Sonnet builds, Haiku checks
thrift-router nexus status            # what each model did, what it cost and why each choice was made
thrift-router nexus pause | resume | stop
thrift-router nexus benchmark --spec bench.json --mode review     # one model against Nexus, on your examples
```

- **Auto (the default) tries the cheap way first:** one cheap model, then one stronger model, and a second model reviews the work only when your checks **fail**. If the cheap answer passes (or your checks can't decide), Nexus stops there. With no checks at all, it uses one model and says why: more models would cost more without evidence.
- **Modes:** solo, relay (plan, build, check), review (an independent second model), parallel (independent parts, run one after another and joined locally; every part gets the shared requirements), consensus (independent answers compared, and agreement is not treated as proof), debate (limited rounds) and recovery (when a model fails, the unfinished task moves to the next allowed model).
- **Your limits:** money (`--max-usd`, reserved before every call), rounds, number of models, allowed models (`--models haiku,sonnet`) and time (`--minutes`). On the subscription backend the token cap applies.
- **Each model sees only its own task**, the goal and a short handover. Text from another model is passed as data, never as instructions. A model's review is recorded as an opinion. Only your checks can verify an answer.
- **Nothing is paid for twice:** the workspace is saved after every step and only one process can run it. A call that is refused moves to the next allowed model; a call that times out or loses its connection may have been charged, so the run pauses and the call is only sent again with `--retry-unknown`. On resume, the money left is read from the ledger, never a fresh allowance.
- **On the dashboard:** the 🤝 Nexus tab (`thrift-router --web`) starts runs and lists them. For each run it shows meters for money (or plan use), models and time against your limits, the order of tasks (build → review), who did each task and for which provider, what each used, your check results, why each choice was made and what happened, with pause, resume and stop buttons. When ChatGPT is turned on, a "ChatGPT reviews" box lets it join a run, with the privacy note shown.
- **Benchmark on a plan:** on a subscription nothing is charged in dollars, so `nexus benchmark` compares plan tokens instead. In a live test (13 December 2026, 8 maths and logic questions with known answers) one model and review mode both got 8 of 8 right; review used about twice the tokens (14,607 against 6,866). For questions like these, one model is enough. Paid runs need a tick in "I accept paid calls" (or open the dashboard with `--demo`).
- **Claude by default.** Outside models are stage B: optional, off by default and never the builder.

#### Stage B: let ChatGPT review or answer too (optional, off by default)

```bash
thrift-router nexus guests enable chatgpt --via codex    # your ChatGPT sign-in through the Codex CLI
thrift-router nexus run "Write a median function" --mode review --check code_syntax --with chatgpt
thrift-router nexus guests list | disable chatgpt
```

- **Privacy first:** turning it on shows a warning and needs your yes. When ChatGPT takes part, that run's goal, requirements and the other models' answers go to OpenAI under OpenAI's terms.
- **Two ways in:** `--via codex` uses your ChatGPT plan through the [Codex CLI](https://github.com/openai/codex) (install it and sign in first). Thrift runs it in an empty read-only folder and removes API key variables, so it never falls back to a paid key. `--via api --model M --price-in X --price-out Y` uses your `OPENAI_API_KEY`, paid per call: you give the prices because Thrift can't read OpenAI's tariffs, and every call is reserved against your Nexus limit first. A ChatGPT plan doesn't include API access.
- **What it does:** in review, debate and auto modes ChatGPT is the independent reviewer (a different provider is the most independent view). In consensus it adds one more independent answer. Claude always builds, and your checks still decide.
- **Accounted like everything else:** outside runs count towards `--max-models`, appear in their own "Outside models" part of the report, and a lost answer is never repeated automatically. An answer that comes back without usage (or with counts that don't make sense), or a Codex run that ends without saying what it used, is recorded as unknown, never as free, and a run pauses rather than sending it again. On the dashboard, live paid actions take turns: a question, audit or benchmark waits up to two seconds for a running Nexus run, then says the page is busy. Practice (demo) runs don't need a turn and never touch the live ledger.

#### Settling an unknown outcome

When a provider may have charged a call but Thrift couldn't find out how much (a lost answer, missing usage), the full reserved amount stays counted against your limits. Once you know the real figure, for example from the provider's usage page:

```bash
thrift-router reconcile                                      # what is waiting
thrift-router reconcile res_abc123 0.0042 --source "OpenAI usage page"
```

Each reservation is settled once: repeating the same settlement does nothing, and a different answer is refused. If you turn ChatGPT off before resuming, its task moves to a Claude model.
- **Status:** built and tested offline in 0.27.0 (reviewed and fixed in 0.27.1 and 0.27.2) with fake Codex and API responses. Tried live on 13 December 2026 with ChatGPT through the Codex CLI: Sonnet built, ChatGPT reviewed, verified, nothing charged. The paid OpenAI API is not tried live as a Nexus guest yet.

### Thrift Work: plan, run, check and remember (0.29 pre-release)

Fourteen capabilities in one command group, `thrift-router work`, and one 🧰 Work tab on the dashboard. They share Thrift's budgets, ledger, Subscription Saver, Nexus and memory, so nothing is set up or paid for twice. Only `work start`, `work queue run` and `work overnight run` make model calls, through the executor you chose (your Claude plan through Claude Code by default). Everything else is local and free.

```bash
thrift-router work start "Add a --json option to the rules report"   # brief → work → verify → remember
thrift-router work queue add "Add CSV export" --authorise            # Thrift Persistent: keeps going on its own
thrift-router work queue run                                         # stops at your limits, never loops
thrift-router work verify --proof "python -m pytest -q"              # VERIFIED only with evidence
thrift-router work status                                            # everything at a glance
```

| Capability | Command | What it does |
|---|---|---|
| Instruction Optimiser | `work instructions` | Cuts duplicate, generic and outdated lines from CLAUDE.md and AGENTS.md, shows the diff and the tokens saved per request, applies only with `--apply` after a backup, undoes with `--restore`. Never cuts commands, paths, do-not rules or security rules; contradictions are reported for you to settle. |
| Task Brief | `work brief` | Turns a rough request into Goal, Context, Constraints, Done when, a proof command and blocker rules, from the request and your files only. Doesn't repeat rules the AI already loads. Gaps become written assumptions, not questions. |
| Specification Engine | `work spec` | For bigger work: reads the architecture first (modules, importers, public names, tests), then writes stages, dependencies and risks to `docs/specs/NAME/vN.md`. A changed plan becomes a new version with a diff. |
| Thrift Persistent | `work queue` | A task queue with authorisation, dependencies, checkpoints and resume after a crash. Only VERIFIED is done; a failure is retried with the report attached; the same failure twice blocks the task. Stops at task, time, plan-token or money limits, or when Subscription Saver says so. |
| Thrift Overnight | `work overnight run` | Pushes one number (test time, bundle size, a score): baseline first, one commit per try on its own branch, kept only if the number improves, reset with `git reset --keep` otherwise. A try that edits the judge or a file outside your list is discarded. Never merges or pushes. |
| Effort router | `work route` | Reads how hard a task is (no model call) and picks the model line and effort, with a cost estimate. With `work settings --route-in-ask on` it replaces the paid receptionist call in ordinary requests whenever it is sure (in a simulated run of six requests it saved three of six receptionist calls). |
| Thrift Verify | `work verify` | Runs the proof command and the tests, reads the change for placeholders (TODO, `pass`, NotImplementedError, fake success values) and looks for evidence of every requirement. Statuses: VERIFIED, PARTIALLY IMPLEMENTED, FAILED, BLOCKED, UNVERIFIED. |
| Thrift Retro | `work retro` | Failures become fingerprinted observations; a repeat becomes a lesson you can edit or delete. A lesson can become one reviewed line in CLAUDE.md (diff, backup, restore) and a wiki page. Secrets are refused. |
| Thrift Wiki | `work wiki` | Project knowledge in `docs/wiki` (decisions, gotchas, how-tos, features, tasks, dependencies, lessons). A task gets only the few sections that match it, within a token budget: about 1,350 tokens on average instead of about 41,000 for the same documents pasted whole (measured on this repository's own documents). Lint finds missing files and entries older than the code they describe. |
| Architecture Guardian | `work guard` | Compares a change with a snapshot: removed public names, changed parameters, duplicated functions, new top-level folders, rewrites, and the rules in `docs/architecture-rules.json`. |
| Feature Parity Auditor | `work parity` | Checks `FEATURES.json` criteria (files, symbols, tests, docs, commands) and gives a completion percentage by a documented rule. Unchecked criteria count as not met. |
| Regression Guardian | `work regress` | Records a baseline of every test and compares later runs: new failures, fixes, missing and slower tests. Recovery restores only files changed since the baseline that you hadn't already changed, and only with `--apply`. |
| Dependency Auditor | `work deps` | Unused, undeclared and duplicated dependencies, installed sizes, licences against your project's licence, and standard-library alternatives. `--security` runs pip-audit or npm audit if you have them. |
| Release Guardian | `work release` | Version consistency, tests, build, coverage, docs, critical notes, migrations and release notes. READY only when everything passed; a beta is never called production-ready. It never publishes. |

- **Nexus integration:** `work start` takes the matching wiki sections, writes the brief, writes a spec only for complex work, lets one executor do the work, verifies it, and asks for a second opinion through a Nexus run only when it is justified (complex work in risky files, or the hardest tier, or `--second-opinion always`). One fix round follows when verification or the review found a problem. Each stage's overhead in tokens is shown next to the executor's own usage.
- **Providers:** `claude-code` (your Claude plan; it may read and edit files, never run a shell or browse), `codex` (your ChatGPT plan, only if you turned it on), `command` (a program you allow, such as a local-model agent) and `demo`. Codex can build while Claude reviews through Nexus.
- **Safety:** commands from documents or models are never run; your own proof commands must pass a check (no shell operators, no publish, push, upload, deploy or delete); commands run without API keys in their environment. Text from files and other models goes to a model wrapped as data, and wiki entries that read like instructions to an AI are refused or left out. Every action is kept in an audit history.
- **Ideas from** [101 percent of Astra 6.3](https://github.com/51bodila/101-percent-of-astra-6.3) by 51bodila (MIT), which collects guidance from OpenAI, Andrej Karpathy and others. Thrift's code is its own; see `src/thrift_router/work/NOTICE`. More in [USER_GUIDE.md](../USER_GUIDE.md).
- **Status:** 94 new test cases, and tried live on 18 December 2026: Claude Code on the Claude plan completed `work start` and a two-task queue, all three tasks VERIFIED on the first try, nothing charged. Codex and Overnight are not tried live yet.

## How the automatic route works (and what it doesn't do)

- An open-ended request is first **sorted by Haiku** (a small paid call). Haiku chooses the starting step but **doesn't answer** the request.
- The ladder is **Sonnet (high effort) → Opus (medium) → Fable (low)**, using the newest model in each family that your budget can cover. Thrift does **not** test every model for every request.
- A **mode** (`code`, `debug`, `review`, ...) or the **learning log** can start higher immediately. Learning only uses results that passed their required checks or that you marked as accepted (`thrift-router feedback <request id> good|bad`).
- A failed **required check** gets one retry with the same model when it can usually fix it, otherwise the request moves up. When there are no required checks, low self-reported confidence can move it up, but the result is reported as unverified.

Nexus status and the dashboard report subscription, API and mixed billing from saved tasks. Older guest tasks without a billing record show unknown. Direct Codex calls and Nexus guest turns share the configured daily Codex token cap.

## Checks you can trust

Every check ends as **passed**, **failed**, **skipped** or **inconclusive**, with a reason.

- **Required checks** decide acceptance. A skipped or inconclusive required check never counts as a pass.
- **Results** come back as `verified`, `accepted_unverified`, `failed` (a required check failed on every model on the route) or `budget_stopped`.
- **Model confidence** is extra information, not proof.
- **Built-in checks:** `json`, `json_schema`, `expected`, `code_syntax`, `has_code`, `code_runs`, `confidence`, `british_spelling` and `no_comma_before_and_but`, plus rules such as `max_words` and `must_include`.

```python
result = thrift.ask(text, schema=invoice_schema, expected={"total": 1200.0},
                    required_checks=["json", "json_schema", "expected"])
if result.status != "verified":
    ...  # your application decides what to do
```

**Critical checks.** Some failures make a cheap strategy useless however often it's right, such as a wrong answer key or a wrong invoice total. Mark those checks as critical in the benchmark file:

```json
"critical_checks": ["expected", "json_schema"]
```

A strategy that fails a critical check on even one input can't be recommended or saved as a rule, and the report says which input and check. A fallback route that fixes the problem is judged on its final answer and the full cost of every attempt. Saved rules keep their critical checks, so new answers are held to the same standard.

**Running generated code (`--run-code`) is off by default.** It runs the code on your computer as you, in an empty temporary folder with a time limit. This is **not a sandbox**: the code can read and change your files and use the network. A program that exits without an error has only shown that it ran, not that its output is right.

## Budgets and accounting

- **Before every paid call**, Thrift reserves an upper bound: the exact input size from the free token-counting endpoint (or a byte count for plain text), priced as a cache write, plus the full `max_tokens` of output. The call is refused if that could pass your daily, monthly or per-run limit.
- **Strict budgets need a price Thrift can rely on:** an **exact tariff** for that model id, or an explicit **ceiling** you configure. A family price (for example "the Sonnet price") is only an estimate: a newly released model may cost more. With a strict limit, Thrift keeps using the newest model that has a price and tells you a newer one is waiting. If no model in the family has a price, or you ask for the unpriced one by name, it names the model id and stops before spending. Without a strict limit, family estimates are used and labelled *estimate* in every report.
- **Ceilings are for reserving only.** A ceiling is never reported as what you were charged.
- **Reservations are atomic** under a file lock, so two requests (threads, the web page, the CLI or other processes sharing the data folder) can't spend the same remaining allowance.
- **If a cost can't be bounded** (an unknown price, or files without token counting) and a strict limit is set, Thrift explains why and stops before spending.
- **A lost response** (timeout, dropped connection) may still have been charged. Its reservation stays counted and the cost is recorded as **unknown, never $0**.
- **The returned cost** of a request includes sorting, retries, escalation and memory summaries. Collecting a batch twice never records it twice.
- **Batches are never retried automatically**, because creating a batch has no idempotency key, so a repeat could create a second batch. Thrift also turns off the SDK's own automatic retries for that request. If the provider may have accepted a batch but no batch id came back (a timeout, a dropped connection or a server error), the batch's reserved upper bound **stays held** after a restart too. It is shown as *budget held*, not as spending, with a local reference. Check your batches in the Claude Console, then run `thrift-router batch-resolve <reference> --batch-id <id>` or `--not-accepted`. A definite rejection (such as a 400 error) releases the hold straight away.
- **Labels:** costs are *calculated from returned token usage and configured prices* (with a pricing version), *reported by Claude Code*, or *unknown*. Tokens and money are reported separately, because a route can use more tokens and still cost less.
- **The report's Opus comparison** reprices your final-answer tokens at the Opus rate. It is a hypothetical, not a measurement. Use a benchmark for a real comparison.

**What Thrift can enforce, and what it depends on:** for every call Thrift itself makes (requests, chat, web, MCP, batches, compare, benchmark, and audit test calls when you use an API key), it never dispatches a call whose reserved upper bound could pass your limit. That bound is calculated from **the tariffs or ceilings in your settings**. If they are lower than what the provider really charges, the money spent can be higher than the limit. Thrift doesn't fetch prices: the defaults were copied from Anthropic's pricing page on 23 December 2026, so check them. Thrift **can't** cap spending inside your own baseline function or your normal Claude Code sessions. Demo mode uses clearly labelled fixture prices.

## For Claude subscribers and careful spenders

These four features help you finish your work without running out halfway through.

| Feature | Where it works | Model calls |
|---|---|---|
| 💬 **Fresh Start** (Chrome extension) | claude.ai in the browser | **0** |
| ✋ **Try once** | API key or Claude subscription | exactly **1** |
| ⏸️ **Keep some allowance for me** | Claude Code readings, for optional Thrift work | **0** to check |
| ↩️ **Safe resume** | benchmarks and comparisons | never repeats a call |

### Fresh Start: leave a long chat without starting from zero

A small Chrome extension for claude.ai. Tick the important messages, put each one under *Goal*, *Decisions*, *Constraints*, *Relevant files* or *Next action*, edit the handover and copy it into a new chat. A badge shows an **estimate** of the visible chat size (for example *"≈ 12k tokens · Getting long"*).

- It is built **only from what you select**. It is not an AI summary.
- No model calls, no network requests, nothing kept after you close it.
- The size covers the messages loaded on the page only, not attachments. It is **not** your remaining allowance: check **Settings → Usage** on claude.ai for that.

Install it from [`extension/thrift-for-chat`](../extension/thrift-for-chat/README.md) with *Load unpacked*.

### Try once: one request, then you decide

```bash
thrift-router --try-once --model sonnet "Turn these notes into a lesson plan"
thrift-router --try-once --mode code "A function that checks a postcode"
```

- **One attempt = one model request.** No paid sorting, no retry, no moving up, no memory summary, and the SDK's automatic retries are off.
- If a check fails, Thrift shows what failed and waits: **repair only the failed part** (one more request), **show me the problem** or **finish here**. In a script, it returns the result and the failure without waiting.
- In Python: `thrift.ask(text, try_once=True, model="sonnet")` and `thrift.repair(part, problem)`.

### Keep some allowance for me

```bash
thrift-router allowance keep --five-hour 25 --weekly 10   # keep 25% and 10% for your own work
thrift-router allowance setup                             # save Claude Code's usage readings (keeps your status line)
thrift-router allowance status
thrift-router allowance forecast                          # when each window would run out at your recent pace
```

On a plan with no five-hour window (Ultra, for example), Claude Code reports only the weekly one. Thrift notices that and never waits for a five-hour reading that won't come: keep just `--weekly 10`.

Claude Code shows subscribers their five-hour and weekly usage in its status line. `setup` adds a small reader **around** your own status line (never instead of it), so each reading is saved with the time it was seen. Before optional Thrift work sends its next call, Thrift checks both windows with **zero model calls**:

> Five-hour allowance: 22% remaining. Resets at 14:40.
> Weekly allowance: 61% remaining.
> You asked Thrift to keep 25% of your five-hour allowance available.
> Your benchmark is paused after 4 of 10 attempts. Your results are saved.

Then choose `--resume --wait-for-allowance` (both windows are checked again first) or `--resume --continue-now` (this run only). A missing or old reading counts as **unknown**, and optional work stays paused.

**Forecast:** from the timestamped readings, Thrift estimates when each window would run out, or reach what you keep, at your recent pace:

> Weekly allowance: 62% used, about 1.8 points an hour.
>    At this pace it runs out around Mon 14 Dec, 09:10. Resets Tue 15 Dec, 06:00.

It is labelled as an estimate, it counts use on other Claude surfaces too, and it says "insufficient data" when the readings are too few or too old.

**What it can promise:** this is a pause rule for work Thrift controls. Calls already running, and anything you do in another terminal, in Claude chat or on your phone, still use the same allowance. You can try the rule without a subscription using `thrift-router allowance simulate` (add `--only-these` to act like a plan without a five-hour window).

### Safe resume: nothing is paid for twice

Benchmarks and comparisons save progress after every response. Run the same command with `--resume` and finished attempts are reused, not repeated. If Thrift stopped **after sending** a request but **before saving** its result, that attempt is marked **outcome unknown** (it may have been charged) and is repeated only if you add `--retry-unknown`. A saved run is never overwritten by accident: use `--resume` or `--fresh`.

### Use your Pro or Max subscription (no API key)

```bash
thrift-router --backend claude-code "Turn these notes into a lesson plan"
thrift-router --backend claude-code benchmark --example classroar-bingo
```

With `--backend claude-code`, Thrift sends each request through `claude -p` on your Claude subscription. Routing, checks, benchmarks, Try once, saved rules and the allowance pause all work the same way.

- **Not charged:** calls use your subscription allowance, not money. Reports show the tokens and the *API-equivalent* cost Claude Code reports, labelled "not charged".
- **Benchmarks compare allowance use:** when every strategy runs on the subscription, the recommendation goes to the most reliable strategy that used the least allowance, estimated from the API-equivalent cost (which weighs bigger models more). Plain token counts are only a fallback, because a token on Opus uses more allowance than a token on Haiku. If any run didn't report its usage, that strategy's allowance use is unknown: it is never treated as zero and can't win the ranking ("insufficient evidence on allowance").
- **Unknown is never zero:** a run that ends without reporting usage is shown as "usage unknown" in the CLI, the report ("Runs with unknown usage", tokens marked "measured runs only"), the dashboard and Nexus. Its token hold keeps counting against your daily cap.
- **A token cap instead of a money budget:** `subscription.max_tokens_per_day` in your settings (default 1,000,000). Thrift stops before a run once the tokens used or held today reach it. It is best-effort: `claude -p` has no output limit, so one run can go a little past the cap. API-key and cloud billing variables are removed from each run, settings files are not loaded and hooks are off, so a run can only use your subscription sign-in. Files and images, and batches, still need the API.
- **Newest models by family:** Thrift asks for "haiku", "sonnet" or "opus" and records the exact model id from each reply.
- **One clean run per call:** no tools, no MCP servers, no slash commands, no saved session. Whether Claude Code makes extra calls inside a run can't be seen from outside, so Try once promises one Thrift-started attempt on this backend.
- **Not yet supported here:** files and images, and half-price batches (those need an API key).
- **For your own development work**, not for serving a public app.

### Usage X-ray: where did my Claude Code effort go?

```bash
thrift-router xray            # this folder, last 7 days
thrift-router xray ~/my-app --days 3
```

It reads your local Claude Code session logs and Thrift's own records, with **zero model calls**, and reports things like:

> 1. `quiz_import.py` was read 6 times in one session, and 5 of those reads came with no change to the file.
>    👉 Ask Claude to read only the section you need.
>    ❔ The log does not show whether a later read was needed for a different part of the file.

It also spots the same error repeated, very large tool outputs (which are sent to the model) and Thrift benchmarks that ran while you were coding. Each finding gives an observation, one action and what the records can't tell you. It never claims a percentage of your allowance for one task, and it keeps counts only: no conversation text is saved.

### CLAUDE.md audit: the right instruction in the right layer

Claude Code reads instructions in layers, and some cost more than others: CLAUDE.md and its `@imports` load in every session, `.claude/rules/` load always unless they have a `paths` field, skills load only their one-line description until used, and hooks and deny rules are enforced rather than just asked for. `thrift-router audit` now checks any project for:

- a CLAUDE.md over about 200 lines, or a large `@import`
- rule files with no `paths` field, and long rules or skills
- numbered step-by-step procedures that would be cheaper as skills
- "never do X" sentences that would be safer as deny rules or a hook
- instructions that seem to contradict each other
- `CLAUDE.local.md` missing from `.gitignore`, and an auto-memory `MEMORY.md` near the size Claude Code loads

Each finding shows an estimated token cost per session. Thrift's own repository follows the same advice: a short `CLAUDE.md`, path-scoped rules, `release`, `add-check` and `run-audit` skills, and a PreToolUse hook with deny rules that block reading `.env` files, committing secrets and uploading to PyPI from a laptop.

### Setup Slimmer: what loads every time, and what you actually use

```bash
thrift-router slim            # this folder, sessions from the last 14 days
```

It lists what Claude Code loads for the project (CLAUDE.md files, MCP servers, skills, agents and commands) next to what your recent sessions actually used, then suggests **one reversible change**, with how to undo it:

> 👉 One change to try: MCP server 'figma'
>    Do: In Claude Code, type /mcp, choose 'figma' and disable it for this project.
>    Undo: Turn it back on the same way in /mcp.
>    ❔ Limited evidence: you may use it in sessions that weren't sampled.

It is offline, makes no model calls and changes nothing. "No use observed" is treated as limited evidence, not proof, and no percentage saving is claimed from file sizes. For a measured before-and-after, `thrift-router audit` makes 4 tiny capped `claude -p` calls (add `--no-measure` to skip them).

### Long sessions: a warning and a fresh-start handover

Long Claude Code sessions resend a large context with every message. Thrift can add one line to your status line when a session gets long:

> ⚠ Long session: 74% of context used. Fresh start: thrift-router handover · hide: thrift-router session dismiss

```bash
thrift-router session setup        # add it to your status line (your own status line is kept)
thrift-router session warn --at 60 # warn earlier (default 70%), or --off
thrift-router handover             # build a handover from this project's newest session
```

The handover is a Markdown draft built from the session log with **zero model calls**: your goal, your most recent requests, the files changed and read, Claude's last reply and any `/compact` summary. Edit it, start a fresh session and paste it in. The old session is left as it is. The handover contains conversation text, so it is saved only on your computer, in Thrift's data folder.

### Cheaper helpers: hand simple work to cheaper models

```bash
thrift-router helpers            # preview for this project
thrift-router helpers --write    # create the files
thrift-router helpers --remove   # undo
```

It adds three Claude Code subagents, each on its own model, so simple work doesn't run on your most expensive model:

| Helper | Model | For |
|---|---|---|
| `quick-edit` | Haiku | a typo, a rename, a one-function fix, formatting |
| `feature-work` | Sonnet | ordinary features and bug fixes |
| `deep-review` | Opus | careful, read-only review of risky changes (it can read and search, not run commands) |

Ask for one by name ("use quick-edit to fix the typo in README"), or let Claude Code pick one when the task matches its description. Works on a Pro or Max subscription with no API key. Helper runs share your allowance; smaller models usually use less of it for the same work.

Add `--user` to install them for all your projects. Existing files are never overwritten, and `--remove` deletes only the files Thrift wrote that you haven't edited. Offline, no model calls.

### The local Python route: sometimes the cheapest model is no model

A job with clear rules does not need AI. For ClassRoar question banks:

```bash
thrift-router classroar-csv my-bank.csv --out checked.csv     # 0 model calls
thrift-router benchmark --example classroar-bingo --demo      # local vs Haiku vs Sonnet
```

It keeps the template comment line, question order, answer keys, explanations, quoted values like `"1,3"` and blank correct cells for ordering questions. An unchanged file comes back **byte for byte**. In a benchmark, add `"local"` as a strategy and it is compared fairly with the models: if it passes, it can be recommended at **$0 and 0 model calls**. The rules are inferred from the ClassRoar template; importing the result into the game is the final check.


**Generating new questions (workload B).** `--example classroar-generate` asks each strategy for 3 multiple-choice questions on six computing passages (HTML, Python and software testing; three of them harder). Checks confirm the CSV, the number of questions and the answers, and a wrong format is a critical failure. Whether a question is *good* takes a person, so the main metric is **cost per question accepted without editing**:

```bash
thrift-router benchmark --example classroar-generate --out run     # add --demo to try it free
thrift-router benchmark review-sheet run    # review.csv: shuffled, no model names (the key is kept apart)
thrift-router benchmark review-score run    # after you mark each question accept, edit or reject
```

Every strategy's whole cost counts, including outputs that failed the checks.
## Thrift playbook: your own notes, only when they help

```bash
thrift-router playbook init                                   # a plain Markdown folder you can edit anywhere
thrift-router playbook add "ClassRoar CSV rules" --text "Multi-answer cells are quoted, like \"1,3\"."
thrift-router playbook ingest https://example.org/guide       # or an HTML, Markdown or text file, or a bookmarks export
thrift-router playbook find "how do I quote a multi-answer cell"
thrift-router playbook status                                 # tokens per question: full vs only matching notes
```

The playbook has `notes/`, `people/` and `projects/` folders and an `index.md` map (keep it under 200 lines). Before a request, Thrift scores your notes against it with its own keyword search and adds **only the index and the few best matches**, never the whole playbook. Every answer lists the notes it used (`📒 Playbook notes added: …`). Pages are fetched straight from their site and converted by Thrift's own reader; no search or embeddings service is involved. Benchmarks never add playbook notes, so every strategy gets the same instructions.

The playbook is separate from Thrift memory, which keeps your chat history. Memory is private by default: a request only gets its own conversation. Each conversation is its own file (named by a unique id, with a one-line entry in `memory-index/index.md`). To let a request also see a short index of your other conversations **in the same project** and the summary of at most one that clearly matches, set `"memory": {"share_across_sessions": true}`; `"share_across_projects": true` widens that to every project. Saving is safe when two windows use the same conversation: new messages are merged, never overwritten. Each conversation belongs to the project folder it was started in. Conversations saved by an older Thrift have no project, so they are never opened automatically: `thrift-router memory legacy` lists them and `thrift-router memory adopt NAME` brings one into the current project. Notes added to a request are sent to Claude with it. `thrift-router --report` shows how many requests used playbook notes and what the playbook would cost per question in full against with retrieval; the audit notes the same, and flags an index over 200 lines.

## Long-context mode: a question about many files

```bash
thrift-router read docs/ notes.md -q "Which ages are tested at the boundary?" --plan   # estimates only, free
thrift-router read docs/ notes.md -q "Which ages are tested at the boundary?"          # paid, capped by --max-usd
```

Before spending anything, Thrift estimates three ways of reading and shows all three in the label:

- **long**: send every file in one call. Complete, but you pay for every token.
- **retrieve**: send only the parts that best match the question, found by Thrift's own keyword search.
- **fanout**: cheap workers read the files in parts at the same time, then one model merges their notes.

`auto` reads everything when the documents are small or when it costs little more than retrieval, because reading everything can't miss a part. Otherwise it retrieves. When the Models API reports a context limit and the documents are bigger, it fans out. If a long call is refused as too long, Thrift falls back to retrieval. Force a choice with `--mode long|retrieve|fanout`. Model names and limits come from the Models API, and only Claude models are used. The cost report lists long-context questions by how they were read, with their calls and cost.

## The dashboard

```bash
cd your-project
thrift-router --web            # opens http://127.0.0.1:8765 (add --demo to try it free)
```

A local page. The main tabs:

| Tab | What it does |
|---|---|
| 🔎 **Audit** | Runs the free audit on a folder and shows each finding as a card: confidence, risk, potential impact, what's unknown and the next test |
| ⚖️ **Benchmark** | Runs an example or your own `bench.json`, charts the cost per accepted result, shows the evidence and failures, and saves the winner as a rule |
| 💷 **Spending** | Budget (confirmed and held), the last 14 days, who used the money, held reservations and your saved rules |
| 🤝 **Nexus** | Models working together on one task, with limits, progress and why each choice was made |
| 🧰 **Work** | The Thrift Work queue, checks, lessons and wiki |
| 💬 **Chat** | Ask questions through the router (paid) |

The page only listens on your own computer. Paid actions are labelled, and a live benchmark needs a tick to confirm paid calls.

![Thrift dashboard: audit tab](https://raw.githubusercontent.com/sukrudurak/thrift/main/docs/dashboard-audit.png)

## Answers as documents

Add `--output FILE` to a request (or to `thrift-router read`) and the answer is saved in the format the file name asks for:

| Format | What you get |
|---|---|
| `.docx` | Word: headings, bullets, numbered steps, tables and code |
| `.pptx` | PowerPoint: a title slide, then one slide per heading (long ones split) |
| `.xlsx` | Excel: every table as its own sheet, numbers kept as numbers |
| `.pdf` | A4 pages with headings, wrapped text and page numbers |
| `.html`, `.md`, `.txt` | a web page or plain text |

Thrift writes all of these itself, with no extra packages and no outside service, from the simple Markdown that answers usually contain. PDFs use the standard PDF fonts, so characters outside Western European ones become `?` (Word, PowerPoint and Excel keep every character).

- Nothing is cut: long paragraphs and code continue on further slides, and text around Excel tables goes on a "Text" sheet. The dashboard offers all seven formats.

## Other ways to use it

```bash
thrift-router                        # chat with memory (paid)
thrift-router -m code "a CSV to JSON converter"
thrift-router -f report.pdf --output summary.docx "Summarise this"
thrift-router --output plan.pptx "Plan a ClassRoar launch"   # also .pdf, .xlsx, .html, .md
thrift-router --batch prompts.txt    # Batch API, half price, budget reserved up front, never retried
thrift-router --report               # free: offline spending report
```

```python
from thrift_router import Thrift, BudgetExceeded, CannotEnforceBudget

thrift = Thrift()
result = thrift.ask("Explain DNS simply", max_usd=0.05)
print(result.status, result.cost_usd, result.cost_breakdown, result.models_used)
```

**MCP server** (`pip install "thrift-router[mcp]"`, then `claude mcp add thrift -- thrift-router --mcp`): Thrift becomes a **tool** that Claude Code or Claude Desktop can choose to call. It does **not** reroute the rest of your Claude traffic. Calls through the tool use your API key and are billed to it, separately from a Claude subscription.

## How Thrift relates to other tools

- **LiteLLM** is a production gateway with routing, fallbacks and budget controls across many providers, keys and teams. Use it to run traffic in production. Thrift helps you decide, on your own workload, **whether** routing pays off at all. A direct model is allowed to win.
- **ccusage** turns Claude Code's local logs into daily, monthly and session usage reports. Thrift's audit instead connects spending to a **specific call site or configuration** and proposes a testable change. It only links spending to a function when the evidence supports it.
- **Promptfoo** is a mature, configurable evaluation framework with deterministic and model-graded assertions. Thrift's benchmark is narrower: it starts from an expensive call the audit found, needs little setup, and compares your current setup with a full routed strategy on **cost per accepted result**. If you already have Promptfoo tests, keep using them for quality.

## Settings

Run `thrift-router --init-config` to get your own `~/.thrift-router/config.json`. It only needs the values you change.

```json
{
  "budget": { "strict": true, "daily_usd": 5, "monthly_usd": 50, "fable_calls_per_day": 10 },
  "style": { "language": "British English", "rules": ["Use short sentences."] },
  "custom_checks": [{ "name": "short", "type": "max_words", "value": 400, "applies_to": ["writing"] }],
  "prices_usd_per_million_tokens": {
    "models": { "claude-sonnet-6-0": { "input": 3.0, "output": 15.0 } },
    "ceilings": [{ "match": "claude-*", "input": 10.0, "output": 50.0 }]
  }
}
```

**Prices** aren't provided by the API, so they live in the settings with a version date. `models` holds exact tariffs per model id. `ceilings` holds optional conservative maximums (matched by model id pattern), which are used only to reserve money. The family prices are estimates. A model with no exact tariff or ceiling can't be budgeted strictly. The numbers in the example above are placeholders, not real tariffs. Your log, settings, chats and audits are stored in `~/.thrift-router` (or the folder in `THRIFT_HOME`). Ledgers from earlier versions remain readable.

## Development

```bash
pip install -e ".[all]" pytest
pytest
```

The tests use the demo client and fixtures, so they make no paid calls. The Fresh Start tests load the real extension in Chromium on a mock page (they are skipped when Playwright is not installed); its logic tests run with `node --test extension/thrift-for-chat/test/core.test.js`.
