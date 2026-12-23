# 🗺️ Thrift roadmap

Planned work. Nothing here is released yet. Item numbers stay fixed. The actual build order is set in **First release** below.

**Principle:** Thrift never relies on other providers, services or third-party tools. Features are built our own way. Other projects may inspire ideas, but Thrift does not use them. The one planned exception is Thrift Nexus stage B (item 19): other AI providers may later join as optional participants, off by default and with a privacy warning. Claude always works on its own. Since 0.28 (beta) the OpenAI API and the Codex CLI can also be chosen as a backend, but only when you choose it; Claude stays the default.

> **0.28.0b5 (pre-release, 13 December 2026).** This update builds on the 0.28.0b4 dashboard. It covers historical Nexus billing, shared Codex allowance, batch accounting and restart recovery. See the stabilisation report for offline verification and release gates. The 0.28.0b2 OpenAI integration fixes are included. Production use with a paid OpenAI account still needs live validation.


## 🚀 First release (build order and acceptance checks)

> **Status, 12 December 2026:** all five steps are built and tested offline on the `first-release` branch (demo client, simulated readings and a mock chat page). None of it has been tested live yet: that is the live test (item 17) and the one-week pilot.

1. ✅ **Fresh Start (item 1) first.** *(12 December 2026: installed in a real Chrome and working on the real claude.ai: badge, message list and handover.)* One real user journey: select the important messages in a real browser conversation, edit the handover, copy it and continue in a new chat with **zero model calls**. The size meter comes second.
2. ✅ **Try once (6b).** API backend: a test proves one attempt makes at most one outbound model request, SDK retries included. Claude Code backend: until it is verified that Thrift can see and control the calls inside a `claude` run, it promises only **one Thrift-started attempt**. The API version can ship on its own.
3. ✅ **Keep some allowance for me (6a).** The pause logic is built and tested with **simulated readings**, so it doesn't wait for the subscription backend (item 5). Live use and the subscriber pilot depend on item 5. Each reading records when it was observed and when it becomes stale. If a required reading is unavailable, optional jobs pause and the reason is shown. If you already have a custom Claude Code status line, it is kept: Thrift wraps it and never replaces it.
4. ✅ **Safe resume.** Benchmark progress is saved after each model response. If Thrift stops after sending a request but before saving the result, that attempt is marked **outcome unknown** and Thrift asks before repeating it, so nothing is quietly paid for twice.
5. ✅ **Local Python route (item 7) with a real ClassRoar file.** Acceptance fixture: the 30-question Incident Management Bingo CSV. A local round trip must keep the template comments, question order, answer keys and explanations, including the quoted multi-answer value `"1,3"` and blank correct cells for ordering questions. The result is then imported into Bingo. This shows a useful job finished with zero model calls. *(Done on 12 December 2026: the round trip is byte for byte, and ClassRoar's real importer on classroar.com/quizzes/bingo previewed all 30 questions with the right types, including "1,3" as two ticked answers. The import was stopped at the preview, so no duplicate bank was added.)*

Then items 2 and 3, followed by the rest in number order.

## 💬 For Claude subscription users (Pro, Max)

Where each planned feature works:

| Feature | Browser chat (claude.ai) | Desktop app, ordinary chat | Desktop app, Claude Code tab / terminal |
|---|---|---|---|
| 1. Thrift for Chat | ✅ | Handover can be pasted in by hand | ❌ |
| 2. Usage X-ray | ❌ | ❌ | ✅ |
| 3. Setup Slimmer | ❌ | ❌ | ✅ |
| 4–6. Agents, backend, Subscription Saver | ❌ | Settings → Usage only | ✅ |

- [ ] **1. Thrift for Chat: browser pilot (planned).** A small Chrome extension for claude.ai with two features:
  - **Fresh Start:** you select the key messages or decisions in the current conversation. The extension builds an editable handover with sections for the goal, decisions, constraints, relevant files and next action, and copies it to the clipboard when you choose. It is a handover assembled from what you selected, with **zero model calls**. It is not an AI-generated summary.
  - **Visible chat size:** a simple indicator based on the text the extension can see, labelled as an estimate. It is never turned into a subscription percentage, a remaining message count or a guaranteed saving. If older messages or attachment contents can't be seen, the indicator says what the estimate covers.
  - **Privacy and permissions:** permissions are limited to these features. Conversation content is processed in the browser, never sent anywhere and not kept by default. If a page change stops reliable reading, the feature shows that it is unavailable.
  - **Scope:** browser chat only. In the desktop app's ordinary chat, you can paste the handover in by hand.
  - **Pilot success:** you can leave a long conversation, review the handover and continue the task in a fresh chat without re-explaining the important decisions, and without spending allowance to make the handover.
- [x] **2. Claude Code Usage X-ray (built 12 December 2026, `thrift-router xray`; tried live on real Windows sessions the same day).** Extends the existing audit to answer: *"What happened in this session and what could I change next time?"*
  - Reuses the session records the audit already reads. Today it reads only token counts, models and compactions, so findings about tool activity (for example which files were read) need the tool-call entries too. Each finding is offered only when that evidence is present in the records.
  - Example findings: an unchanged file read several times, repeated repair attempts with the same error, and optional benchmark activity overlapping with interactive work.
  - Each finding shows the observation, one practical action and any uncertainty. It says *"This file was read six times during this session"*, never *"This file used 42% of your allowance"*. Session length alone is not treated as usage.
  - Also reads Thrift's own ledger, for example: *"A background benchmark made 12 model calls while you were coding. Defer optional benchmarks during active work?"*
  - Keeps **account-level readings** (allowance used) separate from **task-level observations**. A file read, a long session or a drop in remaining allowance does not show what percentage one task used. For example: *"Your allowance fell while Thrift recorded only two calls. Activity outside Thrift may explain some of the change."*
  - Distinguishes a file being read locally from its contents actually being sent to a model.
  - Local by default, with no model calls. It reads and stores as little conversation content as possible.
- [x] **3. Setup Slimmer (built 12 December 2026, `thrift-router slim`; tried live on a real Windows setup the same day).** Builds on the existing setup audit.
  - Starts with an offline inventory of project instructions (CLAUDE.md), tools, MCP servers, skills and other configuration that may add context. It separates items that are **configured** from items **shown to have loaded or been used**.
  - Recommends one reversible change at a time. "No use observed in the sampled sessions" is reported as a finding with limited evidence. Nothing is disabled automatically, and no percentage saving is claimed from file sizes alone.
  - Offline inspection stays separate from the optional live measurement. A live comparison may use subscription allowance or API credit, and this is shown before it starts. The report states the configuration and workload tested, so readers know what the measured difference applies to.
- [x] **4. Claude Code agents for subscription users (built 12 December 2026, `thrift-router helpers`; preview tried live on Windows; writing the files not yet tried in a real project).** Use the audit to generate a ready set of Claude Code subagents (for example `quick-edit` on Haiku, `feature-work` on Sonnet, `deep-review` on Opus), so Pro and Max users can hand simple work to cheaper models without an API key. This is the "cheaper helpers" feature.
- [x] **5. Claude Code backend for subscription users (built 12 December 2026, `--backend claude-code`; tried live on an Ultra plan on Windows on 12 December 2026: Try once made 1 run, the ClassRoar benchmark gave Haiku 2/3 and Sonnet 2/3 after the 0.26.1 UTF-8 fix, nothing charged).** Run Thrift's calls through `claude -p --model ...` on a Pro or Max subscription: benchmarks, routing and saved rules with no API key. Reports show tokens and usage share, with any API-equivalent cost labelled "not charged". The spending cap becomes a token cap. For your own development work, not for serving a public app.
- [ ] **6. Subscription Saver (planned).** Helps answer one question: *"How can I finish today's work without running out of Claude halfway through?"* The build order and acceptance checks are set in **First release** above.
  - **6a. Keep some allowance for me.** You choose separately how much of the five-hour and weekly allowance to keep for your own work, for example 25% and 10%.
    - Reads Claude Code's documented status-line fields (`rate_limits.five_hour` and `rate_limits.seven_day`: percentage used and reset time). These appear only for subscribers and only after the first response in a session, so a small status-line script saves each reading locally with its time. Checking uses **zero model calls**.
    - If either threshold is reached, optional Thrift work pauses before the next call. If a reading is missing or too old, it shows "unknown" and optional work stays paused.
    - Example: *"Five-hour allowance: 22% remaining. Resets at 14:40. Weekly allowance: 61% remaining. You asked Thrift to keep 25% of your five-hour allowance. Your comparison is paused after 4 of 10 examples. Your results are saved."*
    - Choices: **Resume when allowance is available** or **Continue this job now** (the override applies to this job only). Both windows are checked again before resuming, because a five-hour reset may still leave the weekly allowance below its threshold. Completed results are saved, so resuming never repeats model calls.
    - This is a pause rule for work Thrift controls. Calls already in progress and activity in another terminal, Claude chat or the mobile app can still change the account balance.
    - The pause logic is built and tested first with simulated readings. Live use depends on the subscription backend (item 5) and on usage readings being available.
  - **6b. Try once and ask before using more.** With an API key, one attempt means **one model request**, counting hidden calls such as automatic retries, escalation, judging and conversation summarisation. On the Claude Code backend, it means **one Thrift-started attempt** until it is verified that Thrift can see and control the calls inside a `claude` run (see First release).
    - For a known workload, it uses the saved model, skips classification and runs the checks locally. With no saved model, you choose one, so no allowance is spent on a classifier.
    - If a check fails, it shows the failure and you choose the next step. ClassRoar example: *"The CSV has two duplicate answers in question 7. Repair question 7 only · Show me the row · Finish here"*
    - A repair sends only the affected row and the rules needed to fix it. The correction is merged locally, the whole CSV is validated again and the other 39 approved questions are kept. If the repair still fails, control returns to you.
    - In a non-interactive workflow, it returns the result and the failure details without waiting or making another call.
    - Works with the subscription backend (item 5) and with an API key.
  - **6c. Long-session warning and handover for Claude Code.** *(Built 12 December 2026: `thrift-router session` and `thrift-router handover`; not yet tried in a real session.)* Uses the context signals that are available. Warnings can be dismissed, and the existing session is left intact.
  - **6d. Allowance forecast.** *(Built 12 December 2026: `thrift-router allowance forecast`. Plans without a five-hour window, such as Ultra, are recognised and never pause on it.)* Uses the timestamped readings from 6a and their reset times. Projections are labelled as estimates, allow for activity on other Claude surfaces and show "insufficient data" when readings are sparse or out of date.
  - **Cheaper helpers:** see item 4.
  - **One-week pilot** with a subscription user, once the subscription backend (item 5) works. Record whether optional jobs paused correctly, whether resumed jobs repeated any calls and whether targeted repairs kept the rest of the work. Main question: *"Did you finish more of the work you cared about before reaching your limit?"*

> **Using Claude chat in the browser or desktop app?** Settings → Usage shows how much of the five-hour session limit you've used and when the weekly limit resets. Usage is shared across Claude chat, Claude Desktop and Claude Code. Allowance-based pausing (6a) requires subscription usage readings, so it applies only to work started through Thrift's Claude Code integration. Try once (6b) also works with an API key. Subscription usage is separate from API spending, which Thrift tracks in dollars.

## 🔧 Build

- [x] **7. ClassRoar quiz benchmark.** *(Built 12 December 2026, 0.15.0: `--example classroar-bingo` (A, CSV confirmed in ClassRoar's real importer) and `--example classroar-generate` (B) with a blind review sheet and cost per question accepted without editing. Still to do: a live run on real models, and comparing live results with a provider usage export once an export file is available.)* A real-world benchmark with two workloads:
  - **A:** convert approved computing questions into ClassRoar CSV (wording, options and answer keys must be preserved)
  - **B:** generate multiple-choice questions from source passages (HTML, Python, software testing), including harder cases
  - Baseline vs direct Haiku vs direct Sonnet vs the full Thrift route on identical inputs, with deterministic CSV and answer-key checks, a blind human review sheet, and **cost per question accepted without editing** as the main metric. The CSV format is described as unverified until checked against ClassRoar's importer. Live results are compared with a provider usage export.
  - **Local Python baseline for workload A:** when approved questions already have separate fields for the wording, options and answer key, plain Python writes the CSV directly and checks that the content is preserved (required columns, duplicate answers, valid JSON), reusing the project's tests where they fit. If it succeeds, it reports **zero model calls** and can be recommended like any other route. Generating new questions or plausible wrong answers stays a separate workload.
- [x] **8. Create a benchmark from an audit finding.** *(Built 12 December 2026, 0.13.0: `thrift-router benchmark draft ID` and the dashboard button.)* A "Create benchmark" button in the dashboard and a CLI command using a stable finding ID. It produces an editable benchmark draft offline, marking which fields were observed, inferred or still need your input.
- [x] **9. Did a saved rule deliver its saving?** *(Built 12 December 2026, 0.14.0: `thrift-router rules`.)* Keep each rule's benchmark evidence, and compare the prediction with later real usage. Observed spending is shown separately from estimated savings, and the comparison says "insufficient evidence" when there are too few results.
- [x] **10. Critical checks that disqualify a route.** *(Built 12 December 2026, 0.12.0: `"critical_checks"` in the benchmark file.)* Mark checks as critical per workload (for example a wrong answer key or a wrong invoice total). A strategy whose final output fails a critical check can't be recommended. A fallback that fixes it is judged on its final output and the full cost of every attempt.
- [x] **11. Model Day: release notes for your own prompts.** *(Built 12 December 2026, 0.20.0: `thrift-router model-day`. Not yet run live on a real new model.)* When a new Claude model appears, Thrift re-runs your saved workloads on it and gives a short verdict, for example: *"On the new model: 3 workloads got better, 1 got worse, cost went down 18%."*
  - Detection uses the Models API that Thrift already reads, run on a schedule (a GitHub Action or a scheduled job), so nobody has to start it by hand
  - Reuses the benchmark, the checks and the pricing code, with the same fair-comparison rules (shared inputs, minimum cases, "insufficient evidence")
  - Re-running costs money, so it never spends without a cap: you set a Model Day budget, and it stops when the budget is used
  - Pinned workload rules are never changed automatically. The report suggests an update and you decide
  - Works with the subscription backend (item 5) for Pro and Max users
- [x] **12. CLAUDE.md layers.** *(Built 12 December 2026, 0.16.0: A and B below. Thrift memory and the learning log moved to an index plus topic files in 0.23.0.)* Adopt Claude Code's layered instruction files (CLAUDE.md, rules, skills, hooks) in two ways. This is about Claude Code's files, not Thrift memory:
  - **A. For developing Thrift:** a root `CLAUDE.md` under 200 lines built only from the repo, a short `docs/now.md` import, path-scoped `.claude/rules/` (Python, tests, docs), project skills (`release`, `add-check`, `run-audit`), a PreToolUse hook and deny rules that really block committing `.env` files or API keys, reading `.env` files and PyPI uploads outside the release skill, plus `CLAUDE.local.md` (git-ignored) and `docs/decisions.md`.
  - **B. In Thrift's audit:** a "CLAUDE.md files" section that checks any project for a `CLAUDE.md` over 200 lines, large `@imports`, rules with no `paths` field, numbered procedures that should be skills, contradicting instructions, "never do X" sentences that should be hooks or deny rules, `CLAUDE.local.md` missing from `.gitignore`, an auto-memory `MEMORY.md` near its limits and on-demand files long enough to be cut. Each finding shows an estimated token cost per session, and fixes use the existing approval step. It extends the existing `CLAUDE.md` size check, so it adds to it without duplicating it.
  - Thrift memory (saved chats) and the learning log move to a small always-loaded index plus topic files, and existing log files keep working.
  - Tests for every new check and a short "CLAUDE.md audit" section in the README. Work happens on a branch called `claude-md-layers`, with nothing pushed or published.
- [x] **13. Thrift playbook.** *(Built 12 December 2026, 0.17.0: init, add, ingest, find and status; requests get only the index and matching notes. Document output followed in 0.22.0: `--output` saves an answer as .pdf, .docx, .pptx or .xlsx with Thrift's own writers.)* `thrift-router playbook init` and `playbook add` create a plain Markdown playbook folder (`notes/`, `people/`, `projects/` and an `index.md` map under 200 lines). Before each request, Thrift loads only the index and the few matching notes, never the whole playbook, and every answer lists the notes it used.
  - **Built our own way, with no outside services:** matching uses Thrift's own keyword search (no third-party embeddings service). `playbook ingest URL|FILE` uses Thrift's own page-to-Markdown and bookmarks-file reader, fetching pages directly and sending them to no other service.
  - Document output with `--output pdf|docx|pptx|xlsx` is written by Thrift's own exporters.
  - Separate from Thrift's existing chat **memory** (saved conversations), which keeps its name. The playbook holds notes and know-how; memory holds chat history.
- [x] **14. Long-context mode.** *(Built 12 December 2026, 0.18.0: `thrift-router read`.)* A "read everything" route that sends a large set of files in one call, plus an optional fan-out mode (a cheap lead model splits the question, workers read parts in parallel and a final model merges the answers).
  - Thrift chooses it only when it wins: before running, it estimates the cost and time of long-context (with prompt caching where supported) and of retrieval, picks the cheaper one unless you force `--mode long|retrieve`, and shows both estimates in the decision label.
  - Context limits are detected automatically. No model names or limits are hard-coded.
  - Claude only: no third-party model providers.
- [x] **15. Thrift playbook and long-context in reports.** *(Built 12 December 2026, 0.19.0.)* Both appear in the cost report and the audit, for example: *"This playbook would cost X tokens per question if loaded in full, Y with retrieval."* Tests use fake models only, and the README gets "Thrift playbook" and "Long-context mode" sections. Work happens on a branch called `playbook-and-long-context`, with nothing pushed or published.

## 🧪 Live test

- [x] **16. Thrift Agent: a cost coach.** *(Built 12 December 2026, 0.21.0: `thrift-router agent`. Not yet tried live.)* An optional agent mode on top of the tool. You give it a goal, for example `thrift-router agent "cut my costs"`, and it decides the steps: run the audit, choose the most promising finding, build a benchmark, test the cheaper option on your examples and report back, for example: *"Tested on 12 of your examples: 40% cheaper and just as good. Save this rule?"*
  - **Tool and agent share the same code.** The agent can only use Thrift's existing, tested features. The commands keep working on their own for people who prefer to do each step themselves.
  - **It mustn't waste what it saves.** Its own thinking uses cheap models, has its own small budget and step limit, and its cost appears in the report.
  - **It always asks before changing anything,** such as saving a rule or editing a file, using Thrift's existing approval step.
  - Follows all of Thrift's rules: Claude only, budget caps, "insufficient evidence" when results are too few, safe resume and Try once.
- [x] **17. Live test** ✅ *Done on 12 December 2026 with a real API key and a strict $1 cap: models found with exact tariffs, free token counting works, Try once made exactly 1 request, the ClassRoar Bingo benchmark recommended plain Python (3/3 at $0; Haiku 2/3, Sonnet 2/3), safe resume repeated 0 calls and a half-price batch was collected after 1.5 minutes. Total spend $0.076. Still to test live: the subscription side and a Model Day run.*

## 📣 Launch (after the live test, with real numbers only)

- [x] **18. Launch video and posts** ✅ *Made on 12 December 2026: a 1:42 main video (voices Isabella and Heart), a 56-second vertical short, subtitles in 9 languages and posts. Ready to publish.*
  - One main YouTube video, plus short vertical cuts for Shorts, Reels and TikTok
  - **Captions:** word-timed, burned into the short videos, plus `.srt` files for YouTube
  - **Audio:** a narrated voiceover and background music, mixed so the voice is clear
  - **Subtitles in 9 languages:** English, Spanish, Portuguese, Hindi, French, German, Arabic, Turkish and Italian. Commands and model names stay in English.
  - Release posts for LinkedIn, X, Reddit, the YouTube description and more
  - Demo numbers are always clearly marked as simulated
  - **0.29 video** ✅ *Made on 18 December 2026: "What is new in Thrift 0.29" (2:02, voice Isabella, Aslan the mascot) and a 33-second vertical short, with burned-in English subtitles and `.srt` files. Shows only measured results; screens are demo mode. On classroar.com/recordings. Still to do: subtitles in the other 8 languages and release posts.*

## 🤝 Later: Thrift Nexus

- [ ] **19. Thrift Nexus: AI systems working together.** *(Stage A built 12 December 2026, 0.24.0: `thrift-router nexus run|status|pause|resume|stop|report|benchmark` with all seven modes, limits, a saved workspace and safe resume. Stabilised in 0.25.0 after four independent reviews: no repeated paid calls, ledger-based resume, one process per run. Dashboard tab added in 0.26.0. Tried live on 0.26.1 with the subscription: auto (Haiku alone, verified) and review (Sonnet built, Opus reviewed, verified). Stage B built 12 December 2026, 0.27.0 (financial integrity reviewed and hardened in 0.27.2: per-job ledgers, idempotent settlement, `reconcile`, unknown usage never zero): ChatGPT as an optional outside reviewer or extra answer, through the Codex CLI or the OpenAI API, off by default with a privacy warning; tried live on 13 December 2026: Sonnet built, ChatGPT reviewed through the Codex CLI, verified, nothing charged. Dashboard tab rebuilt the same day (meters, task flow, providers, checks, ChatGPT option). First live `nexus benchmark` on the plan: one model and review both 8/8; review used about twice the tokens, so one model was enough for those questions. Gemini and others later.)* An optional, separate module that decides **when** collaboration beats a single model, and uses it only then. People who only use routing pay nothing extra for it.
  - **Decision order:** 1) can it be done locally without AI? 2) can one cheap model do it? 3) is a stronger single model needed? 4) only then use Nexus, 5) validate the result and record it.
  - **Modes:** Solo, Relay (one stage passes to the next), Review (an independent second check), Parallel (independent parts at once), Consensus (independent answers compared, and agreement is not treated as proof), Debate (strictly limited rounds) and Recovery (an unfinished task moves to another allowed model when one fails or reaches its limit).
  - **Shared workspace:** goals, requirements, tasks, decisions, relevant files, test results and structured handovers. Each model gets only what its task needs, never the whole conversation or codebase. Project knowledge comes from Thrift playbook, and chat history from Thrift memory. Unverified or conflicting information never becomes permanent knowledge automatically.
  - **Limits you set:** money, tokens, collaboration rounds, number of models, reserved allowance, time and allowed providers. It works with Subscription Saver and never bypasses provider limits or sign-in rules.
  - **Proof, not promises:** multi-model runs are compared with single-model runs in Thrift Benchmark (completion, quality, confirmed errors, tests, tokens, cost, time, unnecessary calls, repeated work). Nexus never claims a saving or quality gain without evidence.
  - **Safety:** task ownership, file locking, checkpoints and controlled merges so models never overwrite each other. Instructions from files, tools or other models are treated as untrusted data, and destructive or risky actions need your approval.
  - **Dashboard and commands:** a Nexus tab showing models, mode, tasks, progress, costs, limits and *why* each choice was made, with pause, resume, cancel and reassign. Commands such as `thrift-router nexus run`, `status`, `pause`, `resume`, `stop`, `report` and `benchmark`.
  - **Stage A (first): Claude only.** Claude models collaborate with each other (for example Opus plans, Sonnet builds, Haiku checks) using the modes above. It follows the principle at the top: no other providers.
  - **Stage B (later): other providers join.** ChatGPT and other providers can join through separate adapters, each optional and off by default, with a clear privacy warning that data leaves Anthropic's API. A Claude or ChatGPT subscription is never assumed to include API access. Stage B starts only after stage A is proven in benchmarks.
  - Reuses the router, audit, benchmark, Thrift memory, Thrift playbook, Subscription Saver, Fresh Start and Thrift Agent (item 16) instead of duplicating them.

## 🧰 Thrift Work

- [x] **20. Thrift Work: plan, run, check and remember.** *(Built 18 December 2026, 0.29.0b1 pre-release on PyPI. Tried live on Windows the same day with Claude Code on the Claude plan: `work start` and a two-task queue, all three tasks VERIFIED, nothing charged. Not yet tried live: the Codex executor, Overnight, a Nexus second opinion.)* Fourteen capabilities in one command group and one dashboard tab, all sharing Thrift's limits, ledger, Subscription Saver, Nexus and memory: Instruction Optimiser, Task Brief, Specification Engine, Thrift Persistent, Thrift Overnight, effort router, Thrift Verify, Thrift Retro, Thrift Wiki, Architecture Guardian, Feature Parity Auditor, Regression Guardian, Dependency Auditor and Release Guardian. Ideas from "101 percent of Astra 6.3" (MIT).
  - Still to do: a live run of `work start` and the queue with Claude Code on a real project; a three-way benchmark (plain, existing Thrift, Thrift Work) with checks and plan tokens.

## 🩺 An easier start

- [x] **21. Doctor and a one-page README.** *(Built 23 December 2026, 0.29.0b4 pre-release.)* `thrift-router doctor` checks a setup for free and names the first thing to fix. The README is a short start, and the detail is in docs/guide.md.

Ideas and feedback are welcome in [Issues](https://github.com/sukrudurak/thrift/issues).
