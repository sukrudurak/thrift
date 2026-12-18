# Token efficiency report: Thrift Work (0.29.0b1)

Thrift exists to cut AI costs, so every new capability has to earn its own tokens. This report separates what was **measured** from what is **estimated**, and says plainly what was **not measured**.

Reproduce every number in this report with:

```bash
python tools/work_token_benchmark.py --out docs/evidence/work-token-benchmark.json
```

No model calls, no network and no API key are needed. The corpus is this repository's own documents (README.md, ROADMAP.md, STABILISATION_REPORT.md, docs/decisions.md) and its own CLAUDE.md files, so the results only change when those files change (they grow as the documents grow; the figures below are from the commit named in the JSON file). The raw results are in `docs/evidence/work-token-benchmark.json`.

## How tokens are counted

Text sizes are measured exactly in characters and shown as tokens with Thrift's usual estimate of four characters per token. The estimate is the same for every set-up, so the comparisons are fair, but the absolute token numbers are approximate. A real tokenizer would give somewhat different figures.

## 1. What each capability adds (prompt side)

| Capability | Model calls | Extra tokens it puts in front of a model | Basis |
|---|---|---|---|
| Instruction Optimiser | 0 | none: it removes tokens | measured |
| Task Brief | 0 | about 235–245 tokens on a medium or larger task; about 20–30 on a simple one (compact brief) | measured on 6 requests |
| Specification Engine | 0 | the spec itself is about 300 tokens; only its stage list (about 30 tokens) goes into the executor's prompt | measured on 1 request |
| Effort router | 0 | none; in ask() it can remove a paid receptionist call | measured (calls), simulated (tokens) |
| Thrift Wiki | 0 | at most the retrieval budget (1,500 by default); about 1,350 on average | measured on 6 questions |
| Thrift Verify | 0 | none: runs locally | by design |
| Thrift Retro | 0 | one line per confirmed lesson, only if you apply it | by design |
| Thrift Persistent | the executor's runs | one brief per attempt, plus at most 800 characters (about 200 tokens) of the last verification report on a retry | bound from the code |
| Thrift Overnight | the executor's runs | one short brief per try with the last 8 result rows (under 400 tokens) | bound from the code |
| Second opinion (Nexus) | 1 Nexus run, only when justified | the brief (≤ 4,000 characters) and the diff (≤ 6,000 characters per file, 12 files) | bound from the code |
| Five guardians | 0 | none: all local | by design |

## 2. Measured results

**Instruction files (loaded with every request).** A typical over-written CLAUDE.md (the sample in the tests) went from about 100 to 48 tokens: about 52 tokens saved on every request. Thrift's own instruction files (about 1,400 tokens with the `@docs/now.md` import) had nothing to cut. That is a correct result, not a failure: the optimiser does not invent savings.

**Project knowledge.** Pasting this repository's four main documents whole costs about 41,000 tokens. The same knowledge as a wiki is about 27,900 tokens, and Thrift Wiki retrieved on average about 1,350 tokens (2–4 sections) for six real questions, within its 1,500-token budget. That is about 3.3% of pasting the documents. Whether the retrieved sections were enough to answer each question well was **not** measured.

**The paid receptionist call.** In a simulated run of six requests, ask() made six receptionist calls normally and three with the effort router switched on (it was confident about three requests and decided locally). That is a measured halving of receptionist calls on this set. The token figures for those calls (1,316 against 663) come from the demo client and are simulated.

**Brief overhead.** For six requests the full brief added on average about 164 tokens over the bare request (after the compact form for simple tasks). It does not repeat the project's CLAUDE.md (about 518 tokens here), which the AI already loads.

## 3. Comparison on one task

Task: "Add a --json option to the rules report so scripts can read it. Do not change the text output." Prompt side only.

| Set-up | Tokens (estimate) | What goes in |
|---|---|---|
| Standard AI development without Thrift | about 43,100 | instruction files + the project documents pasted whole + the request + the rules repeated in the prompt |
| Existing Thrift | about 1,400 | instruction files + the request |
| Thrift with Thrift Work | about 2,980 | optimised instruction files + the matching wiki sections + the brief |

How to read this honestly:

- Against pasting everything, Thrift Work sends about 93% fewer prompt tokens.
- Against existing Thrift it sends **more** (about 1,590 tokens), because existing Thrift sends no project knowledge at all. Whether that knowledge saves more tokens later (fewer wrong turns, fewer files read by the agent, fewer retries) is the real question, and it is **not measured yet**.
- These are prompt-side figures for one request. Agents also read files, call tools and write; none of that is in this table.

## 4. Not measured

- Tokens models spend reasoning and writing, with and without Thrift Work.
- Answer quality with and without the extra context.
- Claude Code's own system prompt and tool definitions (outside Thrift's control).
- Real executor runs: every executor test used a simulated or fake executor.

The next step is a live Nexus-style benchmark: the same set of coding tasks with checks, run three ways (plain, existing Thrift, Thrift Work), recording plan tokens, retries and verified results. Until then, no saving beyond the prompt-side figures above is claimed.
