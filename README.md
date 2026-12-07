# 🪙 Thrift

**Spend tokens wisely.** Thrift is a Claude agent that picks the cheapest Claude model that can do each job well.
It finds the newest models by itself, so you never need to update model names.

## 🪜 The ladder

| Step | Model (newest found) | Effort | Used for |
|---|---|---|---|
| 🛎️ Sorting | Haiku | low | Reads every request and chooses a step |
| 1 | Sonnet | high | Clear everyday tasks |
| 2 | Opus | medium | Big connected tasks |
| 3 | Fable | low | Hard but short expert questions |

## ✨ Features

1. **Haiku receptionist**: Haiku is very cheap, so sorting a request costs almost nothing.
2. **Automatic checks**: free Python checks test each answer (British spelling, no comma before "and"/"but", valid Python code, model confidence). A style problem gets one cheap retry with the same model. Low confidence or broken code moves the task up one step.
3. **Learning log**: every call is saved in `~/.thrift-router/ledger.jsonl`. If a task type usually needs a higher step, the router starts there next time. Every 10th request it tests a cheaper step again.
4. **Money report**: shows which model used the most money and tokens, where the money went, cost per task type, savings and today's allowance.
5. **Decision label**: every answer starts with a line like `🔹 Sonnet 5.5 · high · worksheet task · step 1`.
6. **Modes**: `/worksheet`, `/marking`, `/debug` and `/review` skip the receptionist and start at a fixed step.

## 🚀 Start

```bash
pip install thrift-router
thrift-router --demo                 # practise with no API key and no cost
```

With a real API key (from platform.claude.com):

```bash
export ANTHROPIC_API_KEY="your-key"      # Windows: set ANTHROPIC_API_KEY=your-key
thrift-router                            # chat
thrift-router "/worksheet Loops in Python for Level 2"
thrift-router --report                   # money report (add --days 30)
thrift-router --refresh-models           # look for new models now
thrift-router --init-config              # make your own settings file
```

You can also run it as `python -m thrift_router`.

Your learning log, model list and settings are kept in `~/.thrift-router`,
so they stay safe when you update Thrift (`pip install -U thrift-router`).

## 📁 Files

| File | Job |
|---|---|
| `src/thrift_router/router.py` | The main agent: sorting, ladder, retries, labels, commands |
| `.../discovery.py` | Finds the newest model in each family from the Models list |
| `.../checks.py` | The free automatic checks |
| `.../ledger.py` | Learning log, budget and report |
| `.../demo_client.py` | A pretend API for lessons and testing |
| `.../config.json` | All settings: ladder, modes, budget, prices |

## ⚙️ Things you can change in your settings

Run `thrift-router --init-config` once. Then edit `~/.thrift-router/config.json`:

- `ladder`: models and effort levels for each step
- `confidence_threshold`: below this score the task moves up (default 7)
- `budget`: daily money limit and Fable calls per day
- `modes`: add your own mode, for example `/lessonplan`
- `prices_usd_per_million_tokens`: the API does not give prices, so check the
  pricing page now and then. A new model uses its family's price until you change it.

## ⚠️ Good to know

- Each request is answered on its own (no chat history). This keeps tokens low.
- "Allowance" here means your API budget in `config.json`. The API cannot see a
  Claude app subscription allowance.
- In demo mode the answers are fake. Only the routing is real.

## 👤 Author

Made by **Sukru Durak**, programming teacher at Gateshead College, as a real example for teaching Claude agents.

## 📄 Licence

MIT. You are free to use, change and share it.
