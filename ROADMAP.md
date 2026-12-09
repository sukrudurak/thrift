# 🗺️ Thrift roadmap

Planned work, in order. Nothing here is released yet.

## 🔧 Build

- [ ] **1. Claude Code agents for subscription users.** Use the audit to generate a ready set of Claude Code subagents (for example `quick-edit` on Haiku, `feature-work` on Sonnet, `deep-review` on Opus), so Pro and Max users can hand simple work to cheaper models without an API key.
- [ ] **2. Claude Code backend for subscription users.** Run Thrift's calls through `claude -p --model ...` on a Pro or Max subscription: benchmarks, routing and saved rules with no API key. Reports show tokens and usage share, with any API-equivalent cost labelled "not charged". The spending cap becomes a token cap. For your own development work, not for serving a public app.
- [ ] **3. ClassRoar quiz benchmark.** A real-world benchmark with two workloads:
  - **A:** convert approved computing questions into ClassRoar CSV (wording, options and answer keys must be preserved)
  - **B:** generate multiple-choice questions from source passages (HTML, Python, software testing), including harder cases
  - Baseline vs direct Haiku vs direct Sonnet vs the full Thrift route on identical inputs, with deterministic CSV and answer-key checks, a blind human review sheet, and **cost per question accepted without editing** as the main metric. The CSV format is described as unverified until checked against ClassRoar's importer. Live results are compared with a provider usage export.
- [ ] **4. Create a benchmark from an audit finding.** A "Create benchmark" button in the dashboard and a CLI command using a stable finding ID. It produces an editable benchmark draft offline, marking which fields were observed, inferred or still need your input.
- [ ] **5. Did a saved rule deliver its saving?** Keep each rule's benchmark evidence, and compare the prediction with later real usage. Observed spending is shown separately from estimated savings, and the comparison says "insufficient evidence" when there are too few results.
- [ ] **6. Critical checks that disqualify a route.** Mark checks as critical per workload (for example a wrong answer key or a wrong invoice total). A strategy whose final output fails a critical check can't be recommended. A fallback that fixes it is judged on its final output and the full cost of every attempt.
- [ ] **7. Model Day: release notes for your own prompts.** When a new Claude model appears, Thrift re-runs your saved workloads on it and gives a short verdict, for example: *"On the new model: 3 workloads got better, 1 got worse, cost went down 18%."*
  - Detection uses the Models API that Thrift already reads, run on a schedule (a GitHub Action or a scheduled job), so nobody has to start it by hand
  - Reuses the benchmark, the checks and the pricing code, with the same fair-comparison rules (shared inputs, minimum cases, "insufficient evidence")
  - Re-running costs money, so it never spends without a cap: you set a Model Day budget, and it stops when the budget is used
  - Pinned workload rules are never changed automatically. The report suggests an update and you decide
  - Works with the subscription backend (item 2) for Pro and Max users

## 🧪 Live test

- [ ] **8. Live test** with a real API key and a Claude subscription, with a spending cap. This checks batch timeouts, exact tariffs per model id, token counting and one Model Day run.

## 📣 Launch (after the live test, with real numbers only)

- [ ] **9. Launch video and posts**
  - One main YouTube video, plus short vertical cuts for Shorts, Reels and TikTok
  - **Captions:** word-timed, burned into the short videos, plus `.srt` files for YouTube
  - **Audio:** a narrated voiceover and background music, mixed so the voice is clear
  - **Subtitles in 9 languages:** English, Spanish, Portuguese, Hindi, French, German, Arabic, Turkish and Italian. Commands and model names stay in English.
  - Release posts for LinkedIn, X, Reddit, the YouTube description and more
  - Demo numbers are always clearly marked as simulated

Ideas and feedback are welcome in [Issues](https://github.com/sukrudurak/thrift/issues).
