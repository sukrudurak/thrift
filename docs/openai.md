# Thrift 0.28 beta · provider setup

Claude comes first. OpenAI is optional, and Thrift never chooses it for you.

One account is enough. Run `thrift-router providers` to see which API credentials are present locally. It prints no keys, makes no calls and cannot confirm that a key is valid.

| Available account | How to run |
| --- | --- |
| Claude API only | Keep using Thrift as usual with ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN. |
| OpenAI API only | Set OPENAI_API_KEY, configure tariffs below, then choose it once with `thrift-router providers --use openai` (or pass `--backend openai`). Thrift never switches to a paid provider by itself. |
| Both APIs | Claude is the default. Select GPT with `--backend openai`. Select both for a direct model comparison with `benchmark --providers both`. |
| Claude subscription | Sign in to Claude Code and select `--backend claude-code`. |
| ChatGPT subscription with Codex access | Sign in using ChatGPT in Codex CLI and select `--backend codex`. |
| Neither | Run `thrift-router benchmark --example invoices --demo` for an offline simulation. |

The order is: `--backend` or THRIFT_BACKEND, then the default you saved with `providers --use NAME` (`--use none` removes it), then the Claude API. The Claude API backend is named `api`. Thrift never retries a failed request on the other provider. Demo mode uses simulated Claude fixtures. API billing and subscriptions are separate.

## Set up the OpenAI API

1. Use `thrift-router providers --discover-openai` to list GPT IDs returned by OpenAI's Models endpoint. This sends your API credential to OpenAI without a completion request. Choose one to three text models that support Chat Completions, developer messages and max_completion_tokens. Prefer dated model IDs.
2. Create prices.json using the structure below. Replace the example IDs, version and all nulls. Enter [current OpenAI rates](https://openai.com/api/pricing/) in US dollars per million tokens. Divide cached input price by ordinary input price for cache_read_multiplier. List models in escalation order. The first also classifies requests and summarises chats.
3. Run `thrift-router providers --import-prices prices.json`. Repeat after a price change and restart running dashboards. This validates the data and updates GPT settings in ~/.thrift-router/config.json. The Models API does not supply tariffs. Strict budgets depend on the prices you enter. Above about 272,000 input tokens some GPT models charge a higher long-context rate. Without a `long_context` entry Thrift refuses any call that could pass `openai_flat_up_to_tokens` (default 272000), so a budget can never be under-counted.

```json
{
  "version": "date you checked prices",
  "models": {
    "gpt-small": {
      "input": null, "output": null, "cache_read_multiplier": null,
      "batch": {"input": null, "output": null, "cache_read_multiplier": null}
    },
    "gpt-large": {
      "input": null, "output": null, "cache_read_multiplier": null,
      "long_context": {"above_input_tokens": 272000, "input": null, "output": null, "cache_read_multiplier": null}
    }
  }
}
```

Omit the batch object for models you will not use for batches. Batch prices are the actual batch rates, with no further discount applied. The optional openai_max_tokens setting in config.json defaults to 4000 for ordinary routed calls. It includes reasoning tokens.

Model IDs are not limited to `gpt-` names: any OpenAI text model ID is accepted (not Claude names). Importing a new table removes the tariffs of GPT models that are no longer in it.

### Optional settings (config.json)

| Setting | What it does |
| --- | --- |
| `openai_reasoning_effort` | Per model, for example `{"gpt-large": "low"}`. One of none, minimal, low, medium, high, xhigh. Not every model accepts every level. |
| `openai_flat_up_to_tokens` | Largest input priced at the flat rate when a model has no `long_context` entry (default 272000). |
| `openai_keep_batch_files` | `true` keeps batch input and result files at OpenAI. By default Thrift deletes them after collecting. |
| `playbook.providers` | Which providers receive your playbook notes. Default `["anthropic"]`: notes are not sent to OpenAI unless you add `"openai"`. |
| `memory.share_across_providers` | `false` by default: chat memory learned with one provider is not sent to the other. |
| `codex_overhead_tokens` | Extra tokens held for each Codex run on top of the prompt and limit (default 20000), because Codex adds its own instructions. |

OPENAI_ORG_ID and OPENAI_PROJECT_ID, when set, are sent as the organisation and project headers. Requests wait up to 600 seconds.

## Run one provider

The following API examples cost money. Replace gpt-small with a configured ID.

```sh
thrift-router --backend openai --try-once --model gpt-small "Explain compound interest"
thrift-router --backend openai --file notes.txt "Summarise these notes"
thrift-router --backend openai benchmark --example invoices --max-usd 1 --out gpt-run
thrift-router --backend openai --batch prompts.txt --step 1 --no-wait
thrift-router --backend openai --batch-results BATCH_ID
```

Python callers can use `Thrift(backend="openai")`, then `ask()`, `batch_submit()` or `batch_collect()`. GPT attachments support UTF-8 text, source code and DOCX. Images and PDFs are rejected before classification. OpenAI batches upload JSONL and use a 24-hour completion window. Input and result files are subject to provider retention. If submission is uncertain, check the OpenAI dashboard before resolving the local reference. Batches are limited to 50,000 requests and 200 MB, checked before upload. When a batch completes with rows missing, the reservation stays held. When a batch expires, is cancelled or fails, finished rows are kept and charged, and missing rows are marked "not run" and released, because OpenAI does not charge for them. A row that has an answer but no usage is refused rather than counted as free. A request OpenAI lists with no response at all and the code `batch_expired` (or `batch_cancelled`), on a batch that ended that way, is recorded as not run. Any other row without a clear answer or refusal keeps the whole reservation held, and `thrift-router reconcile` settles it once you have checked your OpenAI usage page.

An answer cut short by the token limit (finish reason `length`) is kept, marked incomplete and fails the required "complete" check, so it can never be adopted as an equivalent result.

For a ChatGPT plan, use `thrift-router --backend codex --try-once --model codex-default "Explain compound interest"`. This consumes plan allowance. The CLI must report a ChatGPT login. Codex 0.122.0 or newer is needed. Thrift removes every API key, token, secret and password variable (proxy and system variables stay), runs `codex exec --ephemeral --ignore-user-config --ignore-rules` in an empty folder with a read-only sandbox and records reported usage. A read-only sandbox can still read files your account can read, so do not run it with secrets in reach you would not show ChatGPT. Optional config settings are codex_models (one to three supported GPT IDs), codex_max_tokens_per_day (default 1000000) and codex_overhead_tokens. The cap is best effort because a running Codex turn can exceed it. A run that reports no usage is counted as unknown, never as zero. When Codex stops with an error, such as a ChatGPT usage limit, Thrift shows the reason Codex gave; the run still counts as unknown use until you settle it with `thrift-router reconcile`. Codex cannot submit API batches.

## Compare providers

```sh
thrift-router benchmark --providers both --example invoices --max-usd 1 --out comparison
thrift-router --web
```

Both APIs receive every selected input, attachment and instruction. Direct comparisons use a common token limit, deterministic checks and one dollar cap. They replace the spec's strategies and disable model judging. A matching baseline is retained, otherwise the last model on the first ladder is used. Use the standard benchmark command without --providers for custom routes and judges. A saved GPT rule needs the OpenAI backend and its configured model IDs.

The dashboard lists available API choices on the Benchmark tab. Turning off simulation and switching providers requires a fresh paid-call confirmation. Spending shows totals and measured reductions per accepted result on shared samples. These are benchmark differences, not realised invoice savings. A saving between Claude and GPT is only recorded after at least 10 shared inputs, and it shows which price table it used. Plan allowance and API spending are separate.

Named CLI and dashboard chats and learned starting steps are separated by backend. Rules and spending limits share the same Thrift home; playbook notes and chat memory stay with Claude unless you allow otherwise (see the settings above). Use unique rule names and avoid sharing sensitive notes or explicit Python session objects between providers. Use separate THRIFT_HOME folders for fully separate settings and ledgers.

The project audit, Claude-specific helpers, Nexus builder and claude.ai extension remain Claude features. Nexus on a GPT backend stops with a clear message; ChatGPT can join a Claude Nexus run as a reviewer with `--with chatgpt`. GPT model access, actual charges and plan usage need live account validation before relying on the beta for production spending.
