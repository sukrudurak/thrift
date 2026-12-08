"""
scan.py - finds every place in the project that calls a model or a paid
generation API, and checks each one for common kinds of waste.

This is pattern matching, not running the code, so some answers are
"can't tell". The report says which.
"""

import json
import re
from pathlib import Path

from . import est_tokens, finding

SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "env", "__pycache__", "dist", "build", ".next",
             "vendor", "target", ".cache", "site-packages", ".tox", ".mypy_cache", "coverage", ".idea"}
CODE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".php", ".rb", ".go", ".rs", ".java",
            ".cs", ".sh", ".bash", ".zsh", ".yml", ".yaml", ".kt", ".swift"}

CALLS = [
    ("Anthropic SDK", r"\.messages\.(create|stream)\s*\(|messages\.batches\.create\s*\("),
    ("OpenAI SDK", r"\.chat\.completions\.create\s*\(|\.responses\.create\s*\(|\bcompletions\.create\s*\("),
    ("OpenAI images/audio", r"\.images\.(generate|edit)\s*\(|\.audio\.(speech|transcriptions)\.create\s*\("),
    ("Google Gemini", r"generate_content\s*\(|generateContent\s*\("),
    ("claude CLI", r"\bclaude\s+(-p|--print)\b"),
    ("Claude Agent SDK", r"\bquery\s*\(\s*(prompt|\{|options)"),
    ("Raw HTTP to a model API", r"api\.anthropic\.com|api\.openai\.com|generativelanguage\.googleapis\.com|"
                                r"api\.mistral\.ai|api\.groq\.com|openrouter\.ai/api"),
    ("fal", r"fal_client\.(run|subscribe|submit)|fal\.(subscribe|run)\s*\("),
    ("Replicate", r"replicate\.(run|predictions\.create)\s*\(|api\.replicate\.com"),
    ("ElevenLabs", r"text_to_speech\.convert|textToSpeech\.convert|api\.elevenlabs\.io|elevenlabs.*\.generate\s*\("),
    ("Other paid generation API", r"api\.stability\.ai|api\.runwayml\.com|api\.lumalabs\.ai|api\.ideogram\.ai|"
                                  r"api\.suno|api\.heygen\.com|api\.openai\.com/v1/images"),
    ("AWS Bedrock / Vertex", r"invoke_model\s*\(|\.converse\s*\(|aiplatform\.\w+\("),
]
GENERATION = {"fal", "Replicate", "ElevenLabs", "Other paid generation API", "OpenAI images/audio"}
SIMPLE_WORDS = r"classif|translat|summar|format|extract|valid|check|tag|label|title|caption|moderat|detect|" \
               r"score|categor|sentiment|keyword|rename|spell|grammar|route|sort"


def list_files(project, limit=6000):
    project = Path(project)
    files = []
    for path in project.rglob("*"):
        if len(files) >= limit:
            break
        if any(part in SKIP_DIRS for part in path.relative_to(project).parts):
            continue
        if path.is_file() and (path.suffix.lower() in CODE_EXT or path.name in ("Makefile", "Dockerfile")) \
                and path.stat().st_size < 1_000_000:
            files.append(path)
    return files


def model_tier(name):
    n = (name or "").lower()
    if any(w in n for w in ("haiku", "mini", "nano", "flash", "lite", "small")):
        return "small"
    if any(w in n for w in ("opus", "fable", "mythos", "o1", "o3", "gpt-5", "gpt-4.5", "ultra", "pro")):
        return "top"
    if any(w in n for w in ("sonnet", "gpt-4", "medium", "large")):
        return "mid"
    return "unknown"


def _biggest_string(text):
    """Size of the biggest string literal in a file: long prompts usually look like this."""
    candidates = re.findall(r'"""(.*?)"""|\'\'\'(.*?)\'\'\'|`([^`]{200,}?)`', text, re.DOTALL)
    sizes = [max(len(a), len(b), len(c)) for a, b, c in candidates]
    return est_tokens("x" * max(sizes, default=0))


def scan_calls(project, files):
    project = Path(project)
    sites = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lines = text.splitlines()
        agent_sdk = "claude_agent_sdk" in text or "claude-agent-sdk" in text
        file_facts = {
            "cache": bool(re.search(r"cache_control|prompt_cache|cachePoint", text)),
            "batch": bool(re.search(r"batches\.create|/v1/messages/batches|batch\.create|/v1/batches", text)),
            "usage_logged": bool(re.search(r"\.usage\b|\[.usage.\]|usage_metadata|input_tokens|prompt_tokens", text))
                            and bool(re.search(r"log|write|insert|append|save|record|print|console\.", text, re.I)),
            "hash_cache": bool(re.search(r"hashlib|sha256|sha1|md5|createHash|crypto\.subtle", text))
                          and bool(re.search(r"cache|exists|isfile|existsSync", text, re.I)),
            "resizes_images": bool(re.search(r"thumbnail|\.resize\(|sharp\(|max_size|downscale|Image\.LANCZOS", text)),
            "biggest_prompt_tokens": _biggest_string(text),
            "tool_count": len(re.findall(r"input_schema|\"parameters\"\s*:\s*\{|inputSchema", text)),
        }
        for n, line in enumerate(lines, 1):
            for provider, pattern in CALLS:
                if provider == "Claude Agent SDK" and not agent_sdk:
                    continue
                if provider == "claude CLI" and f.suffix in (".py", ".js", ".ts", ".mjs", ".cjs", ".rb", ".php", ".go") \
                        and not re.search(r"subprocess|exec|spawn|os\.system|Popen|\brun\(", line):
                    continue  # just text that mentions the command, not a call
                match = re.search(pattern, line)
                if match:
                    span = _call_span(lines, n - 1, match.start())
                    before = lines[max(0, n - 13):n - 1]
                    sites.append(_describe(f, project, n, line, provider, span, before, file_facts))
                    break
    return sites


def _call_span(lines, index, col):
    """The text of one call: from the call line until its brackets close (max 40 lines)."""
    depth, started, out = 0, False, []
    for i in range(index, min(index + 40, len(lines))):
        text = lines[i] if i > index else lines[i]
        out.append(text)
        for ch in (text[col:] if i == index else text):
            if ch in "([{":
                depth += 1
                started = True
            elif ch in ")]}":
                depth -= 1
        if started and depth <= 0:
            break
        if not started and i > index:
            break
    return "\n".join(out)


def _describe(f, project, n, line, provider, window, before, facts):
    model = re.search(r"model[\"']?\s*[=:]\s*[\"']([\w.:/@-]+)[\"']", window) or \
        re.search(r"--model[=\s]+[\"']?([\w.:/@-]+)", window)
    if not model and provider in GENERATION:
        model = re.search(r"\(\s*[\"']([\w./@:-]+)[\"']", window)
    model_var = re.search(r"model[\"']?\s*[=:]\s*([A-Za-z_][\w.\[\]'\"]*)|\*\*\w+|\.\.\.\w+", window)
    if not model and not model_var and provider in ("Anthropic SDK", "OpenAI SDK", "Google Gemini",
                                                    "AWS Bedrock / Vertex"):
        model_var = True  # these SDKs always need a model, so it comes from a variable or a list
    max_tok = re.search(r"max_(?:output_|completion_)?tokens[\"']?\s*[=:]\s*(\d+)|maxTokens\s*:\s*(\d+)", window)
    indent = len(line) - len(line.lstrip())
    in_loop = any(re.match(r"\s*(for|foreach)\b|.*\.(map|forEach|flatMap)\(|.*\bPromise\.all\(", b)
                  and (len(b) - len(b.lstrip())) < indent for b in before)
    endless = any(re.search(r"while\s*\(?\s*(True|true|1)\s*\)?\s*:?\s*\{?\s*$", b) for b in before)
    capped = bool(re.search(r"max_(rounds|iterations|attempts|retries|turns|steps)|stop_after_attempt|range\(\d+\)|"
                            r"attempt\s*[<>]=?|retries\s*[<>]=?|maxTurns|--max-turns|max_budget|--max-budget",
                            window, re.I))
    return {
        "where": f"{f.relative_to(project)}:{n}", "provider": provider, "line": line.strip()[:140],
        "model": model.group(1) if model else None,
        "model_from_variable": bool(model_var and not model),
        "tier": model_tier(model.group(1)) if model else "unknown",
        "max_tokens": int(next(g for g in max_tok.groups() if g)) if max_tok else None,
        "sends_system": bool(re.search(r"system|instructions|--system-prompt|developer", window, re.I)),
        "simple_task": bool(re.search(SIMPLE_WORDS, window + "\n" + _enclosing(before), re.I)),
        "in_loop": in_loop, "endless_loop": endless, "capped": capped,
        "retry": bool(re.search(r"retry|tenacity|backoff|attempt", window, re.I)),
        "sends_images": bool(re.search(r"[\"']type[\"']\s*:\s*[\"']image|image_url|inlineData|"
                                       r"image/(png|jpe?g|webp)", window)),
        "sends_documents": bool(re.search(r"[\"']type[\"']\s*:\s*[\"']document|application/pdf|\.read\(\)", window)),
        "thinking_budget": int(m.group(1)) if (m := re.search(r"budget_tokens[\"']?\s*[=:]\s*(\d+)", window)) else None,
        "high_effort": bool(re.search(r"[\"']effort[\"']\s*:\s*[\"'](max|xhigh)[\"']|effort\s*=\s*[\"'](max|xhigh)", window)),
        "gen_settings": re.findall(r"(num_(?:images|outputs|inference_steps)\s*[=:]\s*\d+|\bn\s*=\s*[2-9]\d*|"
                                   r"quality\s*[=:]\s*[\"'](?:hd|high|ultra)[\"']|duration\s*[=:]\s*\d+|"
                                   r"\b\d{4}x\d{4}\b|resolution\s*[=:]\s*[\"']?\w+)", window)[:4],
        **facts,
    }


def _enclosing(before):
    """The name of the function around the call (for guessing what the step does)."""
    for b in reversed(before):
        m = re.match(r"\s*(?:async\s+)?(?:def|function)\s+(\w+)|\s*(?:const|let)\s+(\w+)\s*=\s*(?:async\s*)?\(", b)
        if m:
            return m.group(1) or m.group(2)
    return ""


# ------------------------------------------------------------------ real spend from logs

def spend_from_logs(project, limit_mb=20):
    """Look for log files with token counts (JSON lines) and add them up per step and model."""
    project = Path(project)
    totals, files_used, budget = {}, [], limit_mb * 1024 * 1024
    for path in list(project.rglob("*.jsonl")) + list(project.rglob("*.log")) + list(project.rglob("*.ndjson")):
        if any(p in SKIP_DIRS for p in path.relative_to(project).parts) or path.stat().st_size > budget:
            continue
        budget -= path.stat().st_size
        used = False
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "tokens" not in raw:
                continue
            try:
                row = json.loads(raw[raw.index("{"):])
            except (ValueError, json.JSONDecodeError):
                continue
            usage = row.get("usage") if isinstance(row.get("usage"), dict) else row
            tokens = sum(int(usage.get(k) or 0) for k in ("input_tokens", "output_tokens", "prompt_tokens",
                                                            "completion_tokens", "cache_read_input_tokens",
                                                            "cache_creation_input_tokens"))
            if not tokens:
                continue
            step = str(row.get("step") or row.get("task") or row.get("role") or row.get("name") or "unnamed")
            model = str(row.get("model") or row.get("model_name") or "?")
            key = f"{step} · {model}"
            t = totals.setdefault(key, {"calls": 0, "tokens": 0, "cost_usd": 0.0})
            t["calls"] += 1
            t["tokens"] += tokens
            t["cost_usd"] += float(row.get("cost_usd") or row.get("cost") or 0)
            used = True
        if used:
            files_used.append(str(path.relative_to(project)))
    ranked = sorted(({"step": k, **v} for k, v in totals.items()), key=lambda r: (-r["cost_usd"], -r["tokens"]))
    return {"files": files_used, "ranked": ranked}


# ------------------------------------------------------------------ checks 1-10 on the code

def check_sites(sites):
    """Return (findings, check_answers) for checks 1-10 from the scanned call sites."""
    F, answers = [], {}
    llm = [s for s in sites if s["provider"] not in GENERATION]
    gen = [s for s in sites if s["provider"] in GENERATION]
    sdk = [s for s in llm if s["provider"] not in ("claude CLI", "Claude Agent SDK")]

    def answer(num, found_sites, evidence_found, none_text, cant=False):
        if found_sites:
            answers[num] = ("found", evidence_found)
        elif cant:
            answers[num] = ("can't tell", none_text)
        else:
            answers[num] = ("not found", none_text)

    if not sites:
        for num in range(1, 11):
            answers[num] = ("not found", "No model or paid generation API calls found in the code.")
        return F, answers

    # 1 hidden per-call overhead (SDK side)
    heavy = [s for s in sdk if (s["biggest_prompt_tokens"] > 1500 and s["sends_system"]) or s["tool_count"] > 15]
    for s in heavy:
        F.append(finding("Large fixed prompt or tool list sent on every call", s["where"],
                         f"biggest prompt text in this file ~{s['biggest_prompt_tokens']:,} tokens; "
                         f"{s['tool_count']} tool definitions",
                         "Trim the prompt to what the step needs, send only the tools this step uses, and cache the rest.",
                         "10-60% of input tokens on this step", 35, "low",
                         "The same long text is paid for on every call, even when the task is small.", check=1))
    answer(1, heavy, f"{len(heavy)} call site(s) send a large fixed prompt or many tools.",
           "No large fixed prompts or long tool lists found next to SDK calls.")

    # 2 model choice
    no_model = [s for s in llm if not s["model"] and not s["model_from_variable"]]
    top_simple = [s for s in llm if s["tier"] == "top" and s["simple_task"]]
    for s in no_model:
        F.append(finding("No model set", s["where"], f"{s['provider']}: `{s['line'][:80]}`",
                         "Set the model explicitly, choosing the cheapest one that passes a test on real inputs.",
                         "depends on the default; often 50%+", 40, "needs a test",
                         "Without a model the default is used, which may be a large, expensive model.", check=2))
    for s in top_simple:
        F.append(finding("Most expensive model on a simple step", s["where"],
                         f"model {s['model']} on code that looks like classification, formatting or checks",
                         "Try a smaller model (Sonnet or Haiku) on 5-10 real inputs with `thrift-router compare`.",
                         "50-95% on this step", 70, "needs a test",
                         "Simple steps rarely need the top model, and price differences are large "
                         "(Opus costs 2x Sonnet and 40x Haiku per input token).", check=2))
    variable = [s for s in llm if s["model_from_variable"]]
    answer(2, no_model + top_simple,
           f"{len(no_model)} call(s) without a model, {len(top_simple)} simple step(s) on a top model.",
           "Models are set explicitly." + (f" {len(variable)} come from variables, so their size can't be checked."
                                           if variable else ""), cant=bool(variable) and not (no_model or top_simple))

    # 3 prompt caching
    uncached = [s for s in sdk if not s["cache"] and s["sends_system"] and s["biggest_prompt_tokens"] >= 1024]
    for s in uncached:
        F.append(finding("Long fixed prompt without prompt caching", s["where"],
                         f"~{s['biggest_prompt_tokens']:,}-token prompt text in this file, no cache_control",
                         "Put fixed instructions, examples and documents first and mark them with cache_control.",
                         "up to 90% of the fixed prefix's input cost", 60, "none",
                         "Cached reads cost 5-10% of the normal input price, and caching doesn't change answers.", check=3))
    answer(3, uncached, f"{len(uncached)} call site(s) send a long fixed prompt without caching.",
           "No long uncached prefixes found (or prompts are short).")

    # 4 images and files
    images = [s for s in llm if s["sends_images"] and not s["resizes_images"]]
    docs = [s for s in llm if s["sends_documents"]]
    for s in images:
        F.append(finding("Images sent without resizing", s["where"], "image content sent; no resize code in this file",
                         "Resize to the size the task needs (often 768-1024 px on the long side) before sending.",
                         "image tokens grow with pixels (about width x height / 750)", 30, "low",
                         "A full-resolution photo can cost several thousand tokens; a smaller copy often gives the same answer.",
                         check=4))
    answer(4, images, f"{len(images)} call(s) send images without resizing; {len(docs)} send whole files.",
           "No unresized images found." + (f" {len(docs)} call(s) send whole files; check if an excerpt would do."
                                           if docs else ""), cant=bool(docs) and not images)

    # 5 one call per item
    loops = [s for s in sites if s["in_loop"] and not s["batch"]]
    for s in loops:
        F.append(finding("One call per item in a loop", s["where"], f"{s['provider']} call inside a loop, no batching",
                         "If results can wait, use the Batch API (half price). Otherwise put several small items in one call.",
                         "up to 50% with the Batch API", 50, "low",
                         "Each call repeats the instructions; batching shares them or halves the price.", check=5))
    answer(5, loops, f"{len(loops)} call(s) run once per item inside a loop.", "No per-item loops found.")

    # 6 rework
    rework = [s for s in gen + [s for s in llm if s["in_loop"]] if not s["hash_cache"] and not s["endless_loop"]]
    for s in rework[:5]:
        F.append(finding("No cache for repeated generation", s["where"], "no content-hash cache found in this file",
                         "Save outputs under a hash of their inputs (prompt, model, settings) and skip the call when it exists.",
                         "100% of repeated runs with unchanged inputs", 45, "none",
                         "Re-running a job regenerates outputs whose inputs didn't change unless results are cached.",
                         check=6))
    answer(6, rework, f"{len(rework)} generation call(s) have no content-hash cache.",
           "Generation calls have a content-hash cache (or none were found).")

    # 7 output waste
    waste = [s for s in llm if (s["max_tokens"] and s["max_tokens"] > 8000 and s["simple_task"])
             or (s["thinking_budget"] and s["thinking_budget"] > 16000) or (s["high_effort"] and s["simple_task"])]
    for s in waste:
        detail = []
        if s["max_tokens"]:
            detail.append(f"max_tokens={s['max_tokens']}")
        if s["thinking_budget"]:
            detail.append(f"budget_tokens={s['thinking_budget']}")
        if s["high_effort"]:
            detail.append("effort max/xhigh")
        F.append(finding("Room for very long output on a simple step", s["where"], ", ".join(detail),
                         "Lower max_tokens / thinking budget / effort to what the step needs; ask for compact output.",
                         "only what is actually generated is billed; mainly limits runaway answers", 15, "low",
                         "A high ceiling invites long reasoning and long answers on tasks that need a few lines.", check=7))
    answer(7, waste, f"{len(waste)} call(s) allow far more output or reasoning than the task looks like it needs.",
           "Output limits look reasonable (or aren't set, so can't be judged).", cant=not any(s["max_tokens"] for s in llm))

    # 8 paid generation settings
    gen_set = [s for s in gen if s["gen_settings"]]
    for s in gen_set:
        F.append(finding("Paid generation settings to check", s["where"], ", ".join(s["gen_settings"]),
                         "Match resolution, duration, variants and quality to what the final output really uses.",
                         "often 30-75% on this step", 40, "needs a test",
                         "Paid image, video and voice APIs charge by size, length and number of variants.", check=8))
    answer(8, gen_set, f"{len(gen_set)} paid generation call(s) set size, length, quality or variants.",
           "No paid generation settings found." if not gen else "Generation calls use default settings.",
           cant=bool(gen) and not gen_set)

    # 9 loops without a ceiling
    endless = [s for s in sites if (s["endless_loop"] or s["retry"]) and not s["capped"]]
    for s in endless:
        F.append(finding("Loop or retry without a ceiling", s["where"],
                         "endless loop or retry near a model call, no max rounds/attempts/cost found",
                         "Add a maximum number of rounds and a cost limit, then stop with a clear message.",
                         "prevents runaway bills (worst case unlimited)", 55, "none",
                         "Without a cap, a stuck review-and-fix loop can keep calling the model and spending.", check=9))
    answer(9, endless, f"{len(endless)} loop(s) or retries have no visible cap.", "Loops and retries near calls are capped.")

    # 10 missing logging
    unlogged = [s for s in sites if not s["usage_logged"]]
    if unlogged:
        F.append(finding("Token use and cost not logged per step", ", ".join(s["where"] for s in unlogged[:6]),
                         f"{len(unlogged)} of {len(sites)} call site(s) don't record usage",
                         "Log the response's usage (input, cache and output tokens) with a step name for every call.",
                         "makes all other waste visible", 25, "none",
                         "You can't cut what you can't see: per-step logs show which step really costs the most.",
                         check=10))
    answer(10, unlogged, f"{len(unlogged)} of {len(sites)} call site(s) don't log tokens or cost.",
           "Every call site seems to log usage.")
    return F, answers
