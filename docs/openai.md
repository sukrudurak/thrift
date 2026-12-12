# Thrift 0.28 beta · provider setup

One account is enough. Run `thrift-router providers` to see which API credentials are present locally. It prints no keys, makes no calls and cannot confirm that a key is valid.

| Available account | How to run |
| --- | --- |
| Claude API only | Keep using Thrift as usual with ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN. |
| OpenAI API only | Set OPENAI_API_KEY and configure tariffs below. Thrift selects GPT automatically. |
| Both APIs | Claude is the default. Select GPT with `--backend openai`. Select both for a direct model comparison with `benchmark --providers both`. |
| Claude subscription | Sign in to Claude Code and select `--backend claude-code`. |
| ChatGPT subscription with Codex access | Sign in using ChatGPT in Codex CLI and select `--backend codex`. |
| Neither | Run `thrift-router benchmark --example invoices --demo` for an offline simulation. |

An explicit backend or THRIFT_BACKEND takes precedence over automatic selection. The Claude API backend is named `api`. Thrift never retries a failed request on the other provider. Demo mode uses simulated Claude fixtures. API billing and subscriptions are separate.

## Set up the OpenAI API

1. Use `thrift-router providers --discover-openai` to list GPT IDs returned by OpenAI's Models endpoint. This sends your API credential to OpenAI without a completion request. Choose one to three text models that support Chat Completions, developer messages and max_completion_tokens. Prefer dated model IDs.
2. Create prices.json using the structure below. Replace the example IDs, version and all nulls. Enter [current OpenAI rates](https://openai.com/api/pricing/) in US dollars per million tokens. Divide cached input price by ordinary input price for cache_read_multiplier. List models in escalation order. The first also classifies requests and summarises chats.
3. Run `thrift-router providers --import-prices prices.json`. Repeat after a price change and restart running dashboards. This validates the data and updates GPT settings in ~/.thrift-router/config.json. The Models API does not supply tariffs. Strict budgets depend on the prices you enter. Only flat tariffs are supported.

```json
{
  "version": "date you checked prices",
  "models": {
    "gpt-small": {
      "input": null, "output": null, "cache_read_multiplier": null,
      "batch": {"input": null, "output": null, "cache_read_multiplier": null}
    },
    "gpt-large": {"input": null, "output": null, "cache_read_multiplier": null}
  }
}
```

Omit the batch object for models you will not use for batches. Batch prices are the actual batch rates, with no further discount applied. The optional openai_max_tokens setting in config.json defaults to 4000 for ordinary routed calls.

## Run one provider

The following API examples cost money. Replace gpt-small with a configured ID.

```sh
thrift-router --backend openai --try-once --model gpt-small "Explain compound interest"
thrift-router --backend openai --file notes.txt "Summarise these notes"
thrift-router --backend openai benchmark --example invoices --max-usd 1 --out gpt-run
thrift-router --backend openai --batch prompts.txt --step 1 --no-wait
thrift-router --backend openai --batch-results BATCH_ID
```

Python callers can use `Thrift(backend="openai")`, then `ask()`, `batch_submit()` or `batch_collect()`. GPT attachments support UTF-8 text, source code and DOCX. Images and PDFs are rejected before classification. OpenAI batches upload JSONL and use a 24-hour completion window. Input and result files are subject to provider retention. If submission is uncertain, check the OpenAI dashboard before resolving the local reference. Missing result rows keep the reservation held.

For a ChatGPT plan, use `thrift-router --backend codex --try-once --model codex-default "Explain compound interest"`. This consumes plan allowance. The CLI must report a ChatGPT login. Thrift removes API key variables, runs Codex in an empty folder with a read-only sandbox and records reported usage. Use a standard Codex profile without custom providers or tools. Optional config settings are codex_models (one to three supported GPT IDs) and codex_max_tokens_per_day (default 1000000). The cap is best effort because a running Codex turn can exceed it. Codex cannot submit API batches.

## Compare providers

```sh
thrift-router benchmark --providers both --example invoices --max-usd 1 --out comparison
thrift-router --web
```

Both APIs receive every selected input, attachment and instruction. Direct comparisons use a common token limit, deterministic checks and one dollar cap. They replace the spec's strategies and disable model judging. A matching baseline is retained, otherwise the last model on the first ladder is used. Use the standard benchmark command without --providers for custom routes and judges. A saved GPT rule needs the OpenAI backend and its configured model IDs.

The dashboard lists available API choices on the Benchmark tab. Turning off simulation and switching providers requires a fresh paid-call confirmation. Spending shows totals and measured reductions per accepted result on shared samples. These are benchmark differences, not realised invoice savings. Plan allowance and API spending are separate.

Named CLI and dashboard chats and learned starting steps are separated by backend. Rules, playbook notes and spending limits share the same Thrift home. Use unique rule names and avoid sharing sensitive notes or explicit Python session objects between providers. Use separate THRIFT_HOME folders for fully separate settings and ledgers.

The project audit, Claude-specific helpers, Nexus builder and claude.ai extension remain Claude features. GPT model access, actual charges and plan usage need live account validation before relying on the beta for production spending.
