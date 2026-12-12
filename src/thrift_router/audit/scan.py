"""
scan.py - finds the places it recognises in the project that call a model or a paid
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
# private folders are never read, wherever they sit (names compared without case)
PRIVATE_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube", ".config", "appdata", "library", ".claude",
                ".docker", ".netrc", ".password-store", "keychains"}


def skipped(parts):
    return any(p in SKIP_DIRS or p.casefold() in PRIVATE_DIRS for p in parts)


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


def readable(project_root, path):
    """True when a file may be read: its real location (links followed) is inside the project and
    no folder on the way there is private or skipped. A link pointing outside the project, or into a
    private folder, is refused whatever it is called."""
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False  # a broken or looping link
    if real != project_root and project_root not in real.parents:
        return False
    return not skipped(real.relative_to(project_root).parts)


def _walk(project, pattern="*"):
    """Files under the project, without following linked folders, each checked with readable()."""
    project = Path(project)
    root = project.resolve()
    for path in project.rglob(pattern):
        if skipped(path.relative_to(project).parts):
            continue
        if path.is_file() and readable(root, path):
            yield path


def list_files(project, limit=6000):
    project = Path(project)
    files = []
    for path in _walk(project):
        if len(files) >= limit:
            break
        if (path.suffix.lower() in CODE_EXT or path.name in ("Makefile", "Dockerfile")) \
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


AST_PROVIDERS = {"Anthropic SDK", "OpenAI SDK", "Google Gemini", "OpenAI images/audio"}


def _fill(site):
    """Give every site the same keys, whichever scanner found it."""
    defaults = {"tier": model_tier(site.get("model")), "tool_count": 0, "thinking_budget": None,
                "high_effort": False, "gen_settings": [], "sends_documents": False, "wrapper": False,
                "per_item": site.get("in_loop", False), "identical_in_loop": False, "checkable_output": False,
                "changing_text_first": False, "evidence": [], "analysis": "pattern", "cache_level": "file-clue",
                "model_level": "direct" if site.get("model") else "unresolved"}
    for k, v in defaults.items():
        site.setdefault(k, v)
    if "system_tokens" in site:
        site.setdefault("biggest_prompt_tokens", site["system_tokens"])
        site.setdefault("sends_system", site["system_tokens"] > 0)
    site["tier"] = model_tier(site.get("model"))
    return site


def scan_calls(project, files):
    project = Path(project)
    sites = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        parsed = None
        if f.suffix == ".py":
            from .pyscan import analyse_file
            parsed = analyse_file(f, f.relative_to(project), text)
            if parsed is not None:
                sites += [_fill(x) for x in parsed]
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
                if parsed is not None and provider in AST_PROVIDERS:
                    continue  # already analysed call by call
                if provider == "Claude Agent SDK" and not agent_sdk:
                    continue
                if provider == "claude CLI" and f.suffix in (".py", ".js", ".ts", ".mjs", ".cjs", ".rb", ".php", ".go") \
                        and not re.search(r"subprocess|exec|spawn|os\.system|Popen|\brun\(", line):
                    continue  # just text that mentions the command, not a call
                match = re.search(pattern, line)
                if match:
                    span = _call_span(lines, n - 1, match.start())
                    before = lines[max(0, n - 13):n - 1]
                    sites.append(_fill(_describe(f, project, n, line, provider, span, before, file_facts)))
                    break
    def order(site):
        path, _, line = site["where"].rpartition(":")
        return (path, int(line) if line.isdigit() else 0)
    return sorted(sites, key=order)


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
    for path in list(_walk(project, "*.jsonl")) + list(_walk(project, "*.log")) + list(_walk(project, "*.ndjson")):
        if path.stat().st_size > budget:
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

def _confidence(site, level=None):
    level = level or site.get("model_level")
    if site.get("analysis") == "python-ast" and level in ("direct",) and not site.get("wrapper"):
        return "high"
    if level in ("direct", "resolved"):
        return "medium"
    return "low"


def _wrapper_note(s):
    if not s.get("wrapper"):
        return ""
    callers = s.get("wrapper_callers") or []
    return (f" Called through {s['function']}()" + (f" from {', '.join(callers[:3])}" if callers else
            " (callers not found in this file)") + ", so the real model and inputs depend on the callers.")


RUNTIME_MISSING = "how often this runs, real token counts and spend per run"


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
            answers[num] = ("not found", "No supported model or paid generation API calls were recognised. "
                                         "Calls hidden behind your own wrappers or dynamic code may be missed.")
        return F, answers

    # ---- opportunity A: long repeated prefix that may benefit from caching (check 3)
    uncached = [s for s in sdk if not s["cache"] and s.get("biggest_prompt_tokens", 0) >= 1024
                and s.get("sends_system", True)]
    for s in uncached:
        clue = " cache_control appears elsewhere in the file, but not on this call." if s.get("cache_level") == "file-clue" \
            and s.get("analysis") == "python-ast" else ""
        F.append(finding("Long fixed prompt without prompt caching", s["where"],
                         f"~{s['biggest_prompt_tokens']:,} tokens of fixed prompt text on this call, no cache_control.{clue}"
                         + (" The prompt starts with changing text, which would defeat caching." if s.get("changing_text_first") else ""),
                         "Put fixed instructions, examples and documents first and mark them with cache_control.",
                         "up to 90% of the input cost of that prefix, if the call repeats within the cache lifetime",
                         60, "none", "Cached reads cost 5-10% of the normal input price and don't change answers.",
                         check=3, confidence=_confidence(s, "direct" if s.get("analysis") == "python-ast" else "file-clue"),
                         next_test="Make the same call twice within 5 minutes with cache_control and compare "
                                   "usage.cache_read_input_tokens on the second call.",
                         missing="how often this call repeats within 5 minutes (cache lifetime)"))
    answer(3, uncached, f"{len(uncached)} call(s) send a long fixed prompt without caching.",
           "No long uncached prefixes found at recognised call sites.")

    # ---- opportunity B: repeated identical requests (check 6)
    identical = [s for s in llm if s.get("identical_in_loop") and not s.get("hash_cache")]
    rework = [s for s in gen + [s for s in llm if s.get("per_item")] if not s.get("hash_cache")
              and not s.get("endless_loop") and s not in identical]
    for s in identical:
        F.append(finding("The same request is sent on every loop iteration", s["where"],
                         f"call inside a loop in {s['function']}() whose arguments don't use the loop variable",
                         "Make the call once before the loop, or cache the answer by a hash of its inputs.",
                         "all but one call per loop run", 75, "none",
                         "Identical requests give the same kind of answer; paying for each repeat buys nothing.",
                         check=6, confidence=_confidence(s, "direct"),
                         next_test="Log a hash of (model, system, messages) for each call for a day and count duplicates.",
                         missing="how many iterations the loop really runs"))
    for s in rework[:6]:
        F.append(finding("No cache for repeated generation", s["where"],
                         "no content-hash cache seen around this call" + _wrapper_note(s),
                         "Save outputs under a hash of their inputs (prompt, model, settings) and skip the call when it exists.",
                         "every repeated run with unchanged inputs (unknown how often that happens)", 35, "none",
                         "Re-running a job regenerates outputs whose inputs didn't change unless results are cached.",
                         check=6, confidence="low", kind="investigate",
                         next_test="Log a hash of each request's inputs for a few runs; if hashes repeat, add the cache.",
                         missing="whether the same inputs are really processed more than once"))
    answer(6, identical + rework, f"{len(identical)} identical request(s) in loops; {len(rework)} generation call(s) "
           "without a visible content-hash cache.", "No repeated requests or uncached generation found.")

    # ---- opportunity C: expensive, high-volume, checkable work (check 2 and 5)
    expensive_checkable = [s for s in llm if s["tier"] == "top" and (s.get("per_item") or s.get("simple_task"))
                           and s.get("checkable_output")]
    for s in expensive_checkable:
        F.append(finding("Top model on repeated work with checkable output", s["where"],
                         f"model {s['model']} in {s['function']}()" + (", once per item in a loop" if s.get("per_item") else "")
                         + "; the output is parsed or validated, so a cheaper model can be tested objectively."
                         + _wrapper_note(s),
                         "Benchmark this step: current model vs Haiku, Sonnet and the Thrift route on real inputs "
                         "with known answers.",
                         "often 50-95% on this step if a cheaper route passes the same checks", 85, "needs a test",
                         "Checkable outputs make a cheaper model easy to test; the price gap between model sizes is large.",
                         check=2, confidence=_confidence(s), kind="investigate",
                         next_test="Write a bench.json for this step (template: thrift-router benchmark --example invoices --demo), then run it.",
                         missing=RUNTIME_MISSING))
    covered = {s["where"] for s in expensive_checkable}
    no_model = [s for s in llm if s.get("model_level") == "missing" or (not s["model"] and not s.get("model_from_variable"))]
    top_simple = [s for s in llm if s["tier"] == "top" and s.get("simple_task") and s["where"] not in covered]
    for s in no_model:
        F.append(finding("No model set", s["where"], f"{s['provider']}: `{s['line'][:80]}`",
                         "Set the model explicitly, choosing the cheapest one that passes a test on real inputs.",
                         "depends on the default model", 40, "needs a test",
                         "Without a model the default is used, which may change and may be expensive.",
                         check=2, confidence=_confidence(s, "direct"), next_test="Check which model the default resolves to "
                         "(the response's model field), then benchmark alternatives.", missing=RUNTIME_MISSING))
    for s in top_simple:
        F.append(finding("Most expensive model on a simple-looking step", s["where"],
                         f"model {s['model']} in {s['function'] if s.get('function') else 'code'} that looks like "
                         "classification, extraction or formatting" + _wrapper_note(s),
                         "Benchmark a smaller model on 5-10 real inputs before changing anything.",
                         "50-95% on this step, only if a cheaper model passes", 60, "needs a test",
                         "Simple steps often don't need the top model, but only a test on real inputs can tell.",
                         check=2, confidence=_confidence(s), kind="investigate",
                         next_test="thrift-router compare --inputs real_inputs.jsonl --models CURRENT,sonnet",
                         missing=RUNTIME_MISSING))
    variable = [s for s in llm if s.get("model_from_variable")]
    answer(2, no_model + top_simple + expensive_checkable,
           f"{len(no_model)} call(s) without a model, {len(top_simple) + len(expensive_checkable)} expensive "
           "simple/checkable step(s).",
           "Models are set explicitly." + (f" {len(variable)} come from variables or wrappers, so their size can't be checked."
                                           if variable else ""), cant=bool(variable) and not (no_model or top_simple))

    # ---- check 1: large fixed prompt or tool list
    heavy = [s for s in sdk if s.get("tool_count", 0) > 15]
    for s in heavy:
        F.append(finding("Long tool list sent on every call", s["where"], f"{s['tool_count']} tool definitions",
                         "Send only the tools this step uses.", "tool definitions are input tokens on every call",
                         30, "low", "Unused tool definitions are paid for on every call.", check=1,
                         confidence="low", next_test="Compare usage.input_tokens with and without unused tools.",
                         missing=RUNTIME_MISSING))
    answer(1, heavy + uncached, f"{len(heavy)} call(s) with many tools; {len(uncached)} with long uncached prompts.",
           "No large fixed prompts or long tool lists found at recognised SDK calls.")

    # ---- check 4: images and files
    images = [s for s in llm if s.get("sends_images") and not s.get("resizes_images")]
    for s in images:
        F.append(finding("Images sent without resizing", s["where"], "image content in this call; no resizing seen nearby",
                         "Resize to the size the task needs (often 768-1024 px on the long side) before sending.",
                         "image tokens grow with pixels (about width x height / 750)", 30, "low",
                         "A smaller copy often gives the same answer for far fewer tokens.", check=4,
                         confidence=_confidence(s, "direct"), next_test="Run 5 real images at full and reduced size "
                         "with thrift-router compare and check the answers still pass.",
                         missing="the real image sizes sent"))
    docs = [s for s in llm if s.get("sends_documents")]
    answer(4, images, f"{len(images)} call(s) send images without resizing.",
           "No unresized images found." + (f" {len(docs)} call(s) send whole files; check if an excerpt would do."
                                           if docs else ""), cant=bool(docs) and not images)

    # ---- check 5: one call per item
    loops = [s for s in sites if s.get("per_item") and not s.get("batch") and s["where"] not in covered]
    for s in loops:
        F.append(finding("One call per item in a loop", s["where"], f"{s['provider']} call once per item"
                         + _wrapper_note(s),
                         "If results can wait, use the Batch API (half price). Otherwise group small items into one call.",
                         "up to 50% with the Batch API", 45, "low",
                         "Each call repeats the instructions; batching shares them or halves the price.", check=5,
                         confidence=_confidence(s, "direct"),
                         next_test="Check whether results are needed immediately; if not, try a batch of 10 items.",
                         missing="item counts per run and how quickly results are needed"))
    answer(5, loops + [s for s in expensive_checkable if s.get("per_item")],
           f"{len(loops)} call(s) run once per item inside a loop.", "No per-item loops found.")

    # ---- check 7: output waste
    waste = [s for s in llm if (s.get("max_tokens") and s["max_tokens"] > 8000 and s.get("simple_task"))
             or (s.get("thinking_budget") and s["thinking_budget"] > 16000) or (s.get("high_effort") and s.get("simple_task"))]
    for s in waste:
        detail = [f"max_tokens={s['max_tokens']}"] if s.get("max_tokens") else []
        F.append(finding("Room for very long output on a simple step", s["where"], ", ".join(detail) or "high reasoning budget",
                         "Lower max_tokens / thinking budget / effort to what the step needs.",
                         "only generated tokens are billed; mainly limits runaway answers", 15, "low",
                         "A high ceiling allows long reasoning and long answers on tasks that need a few lines.",
                         check=7, confidence=_confidence(s, "direct"),
                         next_test="Look at usage.output_tokens on 10 real runs and set max_tokens just above the largest.",
                         missing="real output lengths"))
    answer(7, waste, f"{len(waste)} call(s) allow far more output than the task looks like it needs.",
           "Output limits look reasonable (or aren't set, so can't be judged).",
           cant=not any(s.get("max_tokens") for s in llm))

    # ---- check 8: paid generation settings
    gen_set = [s for s in gen if s.get("gen_settings")]
    for s in gen_set:
        F.append(finding("Paid generation settings to check", s["where"], ", ".join(s["gen_settings"]),
                         "Match resolution, duration, variants and quality to what the final output really uses.",
                         "often 30-75% on this step", 40, "needs a test",
                         "Paid image, video and voice APIs charge by size, length and number of variants.", check=8,
                         confidence="medium", next_test="Compare the final output at the current and the lower setting.",
                         missing="how the generated files are really used"))
    answer(8, gen_set, f"{len(gen_set)} paid generation call(s) set size, length, quality or variants.",
           "No paid generation settings found." if not gen else "Generation calls use default settings.",
           cant=bool(gen) and not gen_set)

    # ---- check 9: loops without a ceiling
    endless = [s for s in sites if (s.get("endless_loop") or s.get("retry")) and not s.get("capped")]
    for s in endless:
        F.append(finding("Loop or retry without a ceiling", s["where"],
                         "endless loop or retry around a model call, no maximum rounds or attempts found",
                         "Add a maximum number of rounds and a cost limit, then stop with a clear message.",
                         "prevents runaway bills (worst case unlimited)", 55, "none",
                         "Without a cap, a stuck loop can keep calling the model and spending.", check=9,
                         confidence=_confidence(s, "direct"), next_test="Add the cap and a test that forces the "
                         "loop's exit condition to fail; it must stop after N rounds.", missing="-"))
    answer(9, endless, f"{len(endless)} loop(s) or retries have no visible cap.", "Loops and retries near calls are capped.")

    # ---- check 10: missing logging
    unlogged = [s for s in sites if not s.get("usage_logged")]
    if unlogged:
        F.append(finding("Token use and cost not logged per step", ", ".join(s["where"] for s in unlogged[:6]),
                         f"{len(unlogged)} of {len(sites)} call site(s) don't read the response's usage",
                         "Log usage (input, cache and output tokens) with a step name for every call.",
                         "turns every hypothetical saving above into a measurable one", 50, "none",
                         "Without per-step usage, frequency and spend can only be guessed from the code.", check=10,
                         confidence="medium", next_test="Log usage for a week, then run `thrift-router audit` again: "
                         "it ranks steps by real spend from JSON-lines logs.", missing="all runtime data"))
    answer(10, unlogged, f"{len(unlogged)} of {len(sites)} call site(s) don't log tokens or cost.",
           "Every call site seems to log usage.")
    return F, answers
