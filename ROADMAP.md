# 🗺️ Thrift roadmap

Planned work, in order. Nothing here is released yet.

## 💬 For Claude subscription users (Pro, Max)

Where each planned feature works:

| Feature | Browser chat (claude.ai) | Desktop app, ordinary chat | Desktop app, Claude Code tab / terminal |
|---|---|---|---|
| 1. Thrift for Chat | ✅ | Handover can be pasted in by hand | ❌ |
| 2. Usage X-ray | ❌ | ❌ | ✅ |
| 3. Setup Slimmer | ❌ | ❌ | ✅ |
| 4–6. Agents, backend, later features | ❌ | ❌ | ✅ |

- [ ] **1. Thrift for Chat: browser pilot (planned).** A small Chrome extension for claude.ai with two features:
  - **Fresh Start:** you select the key messages or decisions in the current conversation. The extension builds an editable handover with sections for the goal, decisions, constraints, relevant files and next action, and copies it to the clipboard when you choose. It is a handover assembled from what you selected, with **zero model calls**. It is not an AI-generated summary.
  - **Visible chat size:** a simple indicator based on the text the extension can see, labelled as an estimate. It is never turned into a subscription percentage, a remaining message count or a guaranteed saving. If older messages or attachment contents can't be seen, the indicator says what the estimate covers.
  - **Privacy and permissions:** permissions are limited to these features. Conversation content is processed in the browser, never sent anywhere and not kept by default. If a page change stops reliable reading, the feature shows that it is unavailable.
  - **Scope:** browser chat only. In the desktop app's ordinary chat, you can paste the handover in by hand.
  - **Pilot success:** you can leave a long conversation, review the handover and continue the task in a fresh chat without re-explaining the important decisions, and without spending allowance to make the handover.
- [ ] **2. Claude Code Usage X-ray (planned).** Extends the existing audit to answer: *"What happened in this session and what could I change next time?"*
  - Reuses the session records the audit already reads. Today it reads only token counts, models and compactions, so findings about tool activity (for example which files were read) need the tool-call entries too. Each finding is offered only when that evidence is present in the records.
  - Example findings: an unchanged file read several times, repeated repair attempts with the same error, and optional benchmark activity overlapping with interactive work.
  - Each finding shows the observation, one practical action and any uncertainty. It says *"This file was read six times during this session"*, never *"This file used 42% of your allowance"*. Session length alone is not treated as usage.
  - Local by default, with no model calls. It reads and stores as little conversation content as possible.
- [ ] **3. Setup Slimmer (planned).** Builds on the existing setup audit.
  - Starts with an offline inventory of project instructions (CLAUDE.md), tools, MCP servers, skills and other configuration that may add context. It separates items that are **configured** from items **shown to have loaded or been used**.
  - Recommends one reversible change at a time. "No use observed in the sampled sessions" is reported as a finding with limited evidence. Nothing is disabled automatically, and no percentage saving is claimed from file sizes alone.
  - Offline inspection stays separate from the optional live measurement. A live comparison may use subscription allowance or API credit, and this is shown before it starts. The report states the configuration and workload tested, so readers know what the measured difference applies to.
- [ ] **4. Claude Code agents for subscription users (planned).** Use the audit to generate a ready set of Claude Code subagents (for example `quick-edit` on Haiku, `feature-work` on Sonnet, `deep-review` on Opus), so Pro and Max users can hand simple work to cheaper models without an API key. This is the "cheaper helpers" feature.
- [ ] **5. Claude Code backend for subscription users (planned).** Run Thrift's calls through `claude -p --model ...` on a Pro or Max subscription: benchmarks, routing and saved rules with no API key. Reports show tokens and usage share, with any API-equivalent cost labelled "not charged". The spending cap becomes a token cap. For your own development work, not for serving a public app.
- [ ] **6. Later subscription features (planned).**
  - **Long-session warning and handover for Claude Code:** uses the context signals that are available. Warnings can be dismissed, and the existing session is left intact.
  - **Allowance forecast:** where supported, uses timestamped five-hour and weekly usage readings and their reset times. Projections are labelled as estimates, allow for activity on other Claude surfaces and show "insufficient data" when readings are sparse or out of date.
  - **Reserve allowance:** you choose a threshold such as "pause optional Thrift jobs when less than 25% remains". It applies only to jobs Thrift controls, and progress is saved so a benchmark can resume after the reset.
  - **One-attempt mode:** run a known workload once, then choose whether a failed check is worth another model call. Where possible, offer to repair only the failed section.
  - **Cheaper helpers:** see item 4.

## 🔧 Build

- [ ] **7. ClassRoar quiz benchmark.** A real-world benchmark with two workloads:
  - **A:** convert approved computing questions into ClassRoar CSV (wording, options and answer keys must be preserved)
  - **B:** generate multiple-choice questions from source passages (HTML, Python, software testing), including harder cases
  - Baseline vs direct Haiku vs direct Sonnet vs the full Thrift route on identical inputs, with deterministic CSV and answer-key checks, a blind human review sheet, and **cost per question accepted without editing** as the main metric. The CSV format is described as unverified until checked against ClassRoar's importer. Live results are compared with a provider usage export.
- [ ] **8. Create a benchmark from an audit finding.** A "Create benchmark" button in the dashboard and a CLI command using a stable finding ID. It produces an editable benchmark draft offline, marking which fields were observed, inferred or still need your input.
- [ ] **9. Did a saved rule deliver its saving?** Keep each rule's benchmark evidence, and compare the prediction with later real usage. Observed spending is shown separately from estimated savings, and the comparison says "insufficient evidence" when there are too few results.
- [ ] **10. Critical checks that disqualify a route.** Mark checks as critical per workload (for example a wrong answer key or a wrong invoice total). A strategy whose final output fails a critical check can't be recommended. A fallback that fixes it is judged on its final output and the full cost of every attempt.
- [ ] **11. Model Day: release notes for your own prompts.** When a new Claude model appears, Thrift re-runs your saved workloads on it and gives a short verdict, for example: *"On the new model: 3 workloads got better, 1 got worse, cost went down 18%."*
  - Detection uses the Models API that Thrift already reads, run on a schedule (a GitHub Action or a scheduled job), so nobody has to start it by hand
  - Reuses the benchmark, the checks and the pricing code, with the same fair-comparison rules (shared inputs, minimum cases, "insufficient evidence")
  - Re-running costs money, so it never spends without a cap: you set a Model Day budget, and it stops when the budget is used
  - Pinned workload rules are never changed automatically. The report suggests an update and you decide
  - Works with the subscription backend (item 5) for Pro and Max users

## 🧪 Live test

- [ ] **12. Live test** with a real API key and a Claude subscription, with a spending cap. This checks batch timeouts, exact tariffs per model id, token counting and one Model Day run.

## 📣 Launch (after the live test, with real numbers only)

- [ ] **13. Launch video and posts**
  - One main YouTube video, plus short vertical cuts for Shorts, Reels and TikTok
  - **Captions:** word-timed, burned into the short videos, plus `.srt` files for YouTube
  - **Audio:** a narrated voiceover and background music, mixed so the voice is clear
  - **Subtitles in 9 languages:** English, Spanish, Portuguese, Hindi, French, German, Arabic, Turkish and Italian. Commands and model names stay in English.
  - Release posts for LinkedIn, X, Reddit, the YouTube description and more
  - Demo numbers are always clearly marked as simulated

Ideas and feedback are welcome in [Issues](https://github.com/sukrudurak/thrift/issues).
