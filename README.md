# 🪙 Thrift

**Spend tokens wisely.** Thrift finds where your tokens are wasted, and sends every Claude request to the **cheapest model that can do it well**. It moves up to a stronger model only when a check fails.

It finds the newest Claude models by itself, so you never need to update model names.

```bash
pip install thrift-router
thrift-router --demo        # try it with no API key and no cost
```

![Thrift web page](https://raw.githubusercontent.com/sukrudurak/thrift/main/docs/web-page.png)

## 🪜 How it works

| Step | Model (newest found) | Effort | Used for |
|---|---|---|---|
| 🛎️ Sorting | Haiku | low | Reads each request and chooses the step |
| 1 | Sonnet | high | Clear everyday tasks |
| 2 | Opus | medium | Big connected tasks |
| 3 | Fable | low | Hard but short expert questions |

1. **Haiku sorts** the request. A mode such as `code` or `review` skips this.
2. The **learning log** can start higher if this kind of task usually needs it.
3. The model answers and **free checks** test the answer on your computer (confidence, code syntax, running the code, your own rules).
4. A small problem gets **one cheap retry**. A real problem **moves up one step**.
5. Every call is logged for the **money report**, the **budget** and the learning log.

Each answer starts with a label that shows the decision:

```
🔹 Sonnet 5.5 · high · coding task · step 1   (single script)
```

## 🔎 Audit: find wasted tokens in any project

```bash
cd your-project
thrift-router audit
```

The audit works on its own and asks no questions. It **only reads and measures**: nothing in your project or settings is changed.

**A) Your Claude Code setup (the fixed cost every session pays)**
- Ranks what loads before you type: CLAUDE.md files and their imports, memory, skills, agents, commands, plugins and MCP servers.
- Flags CLAUDE.md sections that are long, repeated or stale, and skills or MCP servers that look unrelated to the project.
- Measures the real fixed cost with 4 tiny `claude -p` calls: twice in your setup and twice in an empty folder with nothing loaded. Each test runs twice because the first call writes the cache and the second reads it. Every call has a spending cap (`--cap`, default $0.10). It checks `claude --help` first, so it only uses flags your version has. Skip it with `--no-measure`.
- Decides by itself whether you use an API key or a subscription, and says why.

**B) Model calls in the code**
- Finds every call to Anthropic, OpenAI, Gemini, Bedrock/Vertex, the `claude` CLI, the Agent SDK, raw HTTP model APIs, and paid generation (fal, Replicate, ElevenLabs and others).
- For each one: model, max_tokens, caching, loops, retries, images, logging.
- Ranks steps by real spend if your project logs usage (JSON lines with token counts). Otherwise it labels savings as estimates.

**The 11 checks** (found / not found / can't tell): hidden per-call overhead, model choice, prompt caching, images and files, one call per item, rework, output waste, paid generation settings, loops without a ceiling, missing logging and session habits (read as numbers only from Claude Code's session logs).

**The report** is one table: issue, where, evidence, fix, expected saving and risk to quality. No-risk fixes come first, then the biggest savings. A section called *"Why the audit did it this way"* explains every decision it made on its own. Reports are saved in `~/.thrift-router/audits/`. The next audit of the same project shows **before → after** numbers.

**Phase 2** only happens when you start it:
- `phase2-prompt.md`: tick the fixes you approve and give the file to Claude Code. It includes the rules (one fix at a time, test before switching models, never remove skills or MCP servers itself).
- `thrift-router compare`: before moving a step to a cheaper model, run both on 5-10 real inputs. The current model judges each cheaper answer. The command stops on its own before going over `--max-usd` (default $1).

```bash
thrift-router compare --inputs real_inputs.jsonl --models opus,sonnet --system prompt.txt
```

## ✨ Features

| Feature | How to use it |
|---|---|
| 🖥️ Web page with chat, modes, file upload and a live cost chart | `thrift-router --web` |
| 🔌 MCP server for Claude Desktop, Claude Code and other agents | `thrift-router --mcp` |
| 🐍 Python library | `from thrift_router import Thrift` |
| 📎 File input: PDF, Word, images, code and text | `-f report.pdf` |
| 💾 File output: Markdown, text, HTML and Word | `--save answer.docx` |
| 📦 Batch mode at **half price** | `--batch prompts.txt` |
| 🧠 Conversation memory, with older messages summarised by Haiku | `--session work` |
| ▶️ Run code answers to test them | `--run-code` |
| ✅ Your own checks without coding | `custom_checks` in settings |
| 🎯 Daily and monthly budget with alerts | `budget` in settings |
| 📊 Money report: which model used the most money and tokens | `--report` |
| 🔎 Token waste audit for any project and Claude Code setup | `thrift-router audit` |
| ⚖️ Test a cheaper model on real inputs | `thrift-router compare` |
| 🧪 Demo mode with no API key | `--demo` |

## 🚀 Install

```bash
pip install thrift-router                 # core
pip install "thrift-router[files]"        # + saving as Word and HTML
pip install "thrift-router[mcp]"          # + MCP server
pip install "thrift-router[all]"          # everything
```

Set your API key from [platform.claude.com](https://platform.claude.com):

```bash
export ANTHROPIC_API_KEY="your-key"       # Windows: set ANTHROPIC_API_KEY=your-key
```

## 💻 Command line

```bash
thrift-router                                         # chat with memory
thrift-router "Explain DNS in simple words"           # one request
thrift-router -m code "A CSV to JSON converter"       # use a mode
thrift-router "/review Is this plan sound?"           # same, shorter
thrift-router -f contract.pdf "List the risks"        # attach files
thrift-router -s notes.docx "Meeting notes template"  # save the answer
thrift-router --session project "..."                 # remember the conversation
thrift-router --report --days 30                      # money report
```

**Modes:** `write`, `code`, `debug`, `review`, `summarise` and `plan`. Add your own in the settings.

**In the chat:** `/code ...`, `/file path`, `/save path`, `/clear`, `/report`, `/models`, `/help`, `/quit`.

## 📦 Batch mode (half price)

The Batch API costs half as much and usually returns results within an hour.

```bash
thrift-router --batch prompts.txt                                  # one prompt per line
thrift-router --batch requests.jsonl                               # {"prompt": "...", "files": [...], "name": "..."}
thrift-router --batch ./documents --prompt "Summarise this file"   # every file in a folder
thrift-router --batch prompts.txt --no-wait                        # send now, collect later
thrift-router --batch-results msgbatch_...                         # collect
```

Each answer is saved as a Markdown file, with a `_summary.md` showing which items passed the checks. A batch can't move up during the run, so choose the step with `--mode` or `--step`.

## 🐍 Python library

```python
from thrift_router import Thrift, BudgetExceeded

thrift = Thrift()                                  # reads ANTHROPIC_API_KEY

result = thrift.ask("Write a regex for UK postcodes", mode="code")
print(result.label)        # 🔹 Sonnet 5.5 · high · coding task · step 1
print(result.answer)
print(result.cost_usd)

# files, memory and saving
thrift.ask("Summarise this", files=["report.pdf"], session="research", save_as="summary.docx")

# half price batches
batch_id, rows = thrift.batch_run(["Explain DNS", "Explain TCP"], mode="write")

# report and settings
print(thrift.report(days=30))
thrift = Thrift(config={"budget": {"daily_usd": 2}}, demo=True)
```

`ask()` returns a `Result` with `answer`, `label`, `model`, `effort`, `step`, `task_type`, `cost_usd`, `events`, `checks`, `alerts` and `saved_to`. It raises `BudgetExceeded` when the budget is used up, unless you pass `allow_over_budget=True`.

## 🔌 MCP server

```bash
pip install "thrift-router[mcp]"
claude mcp add thrift -- thrift-router --mcp           # Claude Code
```

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "thrift": {
      "command": "thrift-router",
      "args": ["--mcp"],
      "env": { "ANTHROPIC_API_KEY": "your-key" }
    }
  }
}
```

Tools: `thrift_ask` (prompt, mode, files, session, save_as), `thrift_report` and `thrift_modes`.

## ⚙️ Settings

Run `thrift-router --init-config` once, then edit `~/.thrift-router/config.json`. You only need to keep the values you change. Everything else uses the defaults.

```json
{
  "style": { "language": "British English", "rules": ["Use short sentences."] },
  "budget": { "daily_usd": 5, "monthly_usd": 50, "fable_calls_per_day": 10, "alert_at_percent": [50, 80, 100] },
  "run_code": { "enabled": true, "timeout_seconds": 10 },
  "custom_checks": [
    { "name": "short", "type": "max_words", "value": 400, "applies_to": ["writing", "summary"] },
    { "name": "has example", "type": "must_include", "value": ["Example"], "applies_to": "all" },
    { "type": "british_spelling" }
  ],
  "modes": {
    "email": { "start_step": 1, "task_type": "writing", "checks": ["confidence"],
               "instructions": "Write a short, friendly email." }
  }
}
```

**Custom check types:** `max_words`, `min_words`, `must_include`, `must_not_include`, `regex_must_match`, `regex_must_not_match`, `british_spelling` and `no_comma_before_and_but`. Add `"fix_at_same_step": false` to move up a step instead of retrying.

**Prices** are kept in the settings, because the API does not provide them. A new model uses its family's price until you update it.

## ⚠️ Good to know

- **Running code is off by default.** With `--run-code`, Thrift runs Python and JavaScript answers on your computer in an empty temporary folder with a time limit. Only turn it on if you trust the kind of requests you send.
- The web page only listens on your own computer (`127.0.0.1`).
- Your log, settings and chats are stored in `~/.thrift-router`. Set `THRIFT_HOME` to use another folder.
- In demo mode the answers are fake. Only the routing is real.

## 📁 Project files

| File | Job |
|---|---|
| `core.py` | The `Thrift` class: sorting, ladder, retries, memory, batches |
| `cli.py` | The `thrift-router` command |
| `web.py` + `web/index.html` | The local web page |
| `mcp_server.py` | The MCP server |
| `discovery.py` | Finds the newest model in each family |
| `checks.py` | Built-in and custom checks, running code |
| `files.py` | Reading and saving files |
| `memory.py` | Conversation memory |
| `ledger.py` | Learning log, budget, alerts and report |
| `demo_client.py` | A pretend API for demos and tests |
| `audit/` | The audit: setup, measurement, code scan, sessions, report, compare |
| `config.json` | Default settings |

## 👤 Author

Made by **Sukru Durak**.

## 📄 Licence

MIT. You are free to use, change and share it.
