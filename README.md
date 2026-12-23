# 🪙 Thrift

**Find where your AI spending goes, test cheaper models on your own work, and switch only when the results hold up.**

Thrift is a free, open-source tool for people who use Claude in their code or in Claude Code. It runs on your computer.

![Thrift dashboard: benchmark tab](https://raw.githubusercontent.com/sukrudurak/thrift/main/docs/dashboard-benchmark.png)

*The dashboard's Benchmark tab in demo mode (simulated responses).*

## 🚀 Start here (free, nothing is sent to a model)

You need Python 3.10 or newer.

```bash
pip install --pre thrift-router
thrift-router doctor                                # 1. is my setup ready?
cd your-project
thrift-router audit --no-measure                    # 2. where could I save?
thrift-router benchmark --example invoices --demo   # 3. how does a test look? (simulated)
```

`doctor` checks your setup and names the first thing to fix. `--pre` installs the newest version. Without it you get the stable one, which has the audit, benchmarks and budgets, but not `doctor`, Thrift Work or GPT.

## 🔑 Choose how Thrift reaches Claude

| You have | Do this | What it costs |
|---|---|---|
| A Claude plan (Pro, Max or Ultra) | Install Claude Code, sign in, then `thrift-router providers --use claude-code` | Your plan's allowance, no money |
| A Claude API key | Set `ANTHROPIC_API_KEY` | Paid per call, inside your limit |
| Neither yet | Add `--demo` to any command | Free, simulated answers |

GPT is optional and never chosen for you: [using Claude, GPT or both](https://github.com/sukrudurak/thrift/blob/main/docs/openai.md).

## 🧭 What it does

1. **Find.** The [audit](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md#1-audit-find-likely-savings) reads your project and points to the calls that look too expensive. It changes nothing.
2. **Test.** A [benchmark](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md#2-benchmark-test-before-you-switch) runs your real inputs through your current model and cheaper ones, and shows the cost per correct result. Your current setup can win.
3. **Switch.** [Save the winner as a rule](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md#3-adopt-saved-routing-rules), then check later that it really saved money.

Also included:

- 🧰 [**Thrift Work**](https://github.com/sukrudurak/thrift/blob/main/USER_GUIDE.md): give it a coding task. It is "done" only when the tests prove it.
- 🤝 [**Nexus**](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md#thrift-nexus-claude-models-working-together-only-when-it-helps): one model builds, another reviews, only when that helps.
- 📒 [**Playbook**](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md#thrift-playbook-your-own-notes-only-when-they-help): your own notes, added only when they match the question.
- 💬 [**Thrift for Chat**](https://github.com/sukrudurak/thrift/blob/main/extension/thrift-for-chat/README.md): a Chrome extension that helps you leave a long chat without starting from zero.
- 🖥️ [**Dashboard**](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md#the-dashboard): `thrift-router --web`, or add `--demo` to look around free.

## 🛡️ What you can rely on

- **Limits come first.** Every paid call is checked against your budget *before* it is sent. The default limit is $5 a day.
- **No saving without evidence.** Too few results means "insufficient evidence", not a recommendation.
- **Unknown is never $0.** If a cost can't be measured, Thrift says so.
- **Nothing leaves without you.** Thrift has no server. Your requests go only to the provider you chose.

## 📖 Read more

[Full guide](https://github.com/sukrudurak/thrift/blob/main/docs/guide.md) · [Thrift Work guide](https://github.com/sukrudurak/thrift/blob/main/USER_GUIDE.md) · [Changelog](https://github.com/sukrudurak/thrift/blob/main/CHANGELOG.md) · [Roadmap](https://github.com/sukrudurak/thrift/blob/main/ROADMAP.md) · [Videos](https://classroar.com/recordings#thrift-029-what-is-new) · [Ask a question or report a problem](https://github.com/sukrudurak/thrift/issues)

Made by **Sukru Durak**. MIT licence: free to use, change and share.
