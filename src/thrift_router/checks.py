"""
checks.py - honest checks on every answer.

Each check ends in one of four outcomes, always with a reason:
  passed        the check ran and the answer met it
  failed        the check ran and the answer did not meet it
  skipped       the check could not run (turned off, nothing to check, unsupported)
  inconclusive  the check ran but could not decide (for example a timeout)

A check can be required or optional. Only required checks decide whether an
answer is verified. A skipped or inconclusive required check never counts as
a pass. Model confidence is supplementary information, not proof.

Built-in checks:  confidence, has_code, code_syntax, code_runs, json, json_schema,
                  expected, british_spelling, no_comma_before_and_but
Rule types:       max_words, min_words, must_include, must_not_include,
                  regex_must_match, regex_must_not_match (and every built-in)
"""

import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PASSED, FAILED, SKIPPED, INCONCLUSIVE = "passed", "failed", "skipped", "inconclusive"

CODE_BLOCK = re.compile(r"```([\w+#.-]*)[^\n]*\n(.*?)```", re.DOTALL)
CONFIDENCE_LINE = re.compile(r"\n?\s*CONFIDENCE:\s*(\d+)\s*/\s*10\s*$", re.IGNORECASE)
PYTHON = {"python", "py", "python3"}
JAVASCRIPT = {"javascript", "js", "node", "mjs"}

AMERICAN_TO_BRITISH = {
    "color": "colour", "colors": "colours", "favorite": "favourite",
    "organize": "organise", "organized": "organised", "organization": "organisation",
    "center": "centre", "behavior": "behaviour", "analyze": "analyse",
    "realize": "realise", "recognize": "recognise", "summarize": "summarise",
    "gray": "grey", "practicing": "practising", "traveling": "travelling",
    "labeled": "labelled", "modeling": "modelling", "catalog": "catalogue",
}

# The same model can usually fix these itself (one cheap retry, no move up).
FIXABLE_AT_SAME_STEP = {"no_comma_before_and_but", "british_spelling", "has_code", "json", "json_schema"}


def split_confidence(text):
    """Remove the 'CONFIDENCE: 8/10' line from the answer and return (answer, score)."""
    match = CONFIDENCE_LINE.search(text)
    if not match:
        return text.strip(), None
    return text[:match.start()].strip(), int(match.group(1))


def code_blocks(text):
    return [(lang.lower(), code) for lang, code in CODE_BLOCK.findall(text)]


def prose_only(text):
    return CODE_BLOCK.sub(" ", text)


def extract_json(text):
    """Parse JSON from the whole answer or its first ```json block. Returns (value, error)."""
    candidates = [code for lang, code in code_blocks(text) if lang in ("json", "")] + [text.strip()]
    match = re.search(r"\{.*\}|\[.*\]", text, re.DOTALL)
    if match:
        candidates.append(match.group(0))
    error = "no JSON found"
    for c in candidates:
        try:
            return json.loads(c), None
        except (json.JSONDecodeError, TypeError) as err:
            error = f"invalid JSON: {err}"
    return None, error


# ------------------------------------------------------------------ built-in checks
# Each returns (status, reason).

def check_confidence(text, ctx, rule):
    score = ctx.get("confidence")
    if score is None:
        return SKIPPED, "the model gave no confidence score"
    if score < ctx.get("threshold", 7):
        return FAILED, f"model confidence only {score}/10 (self-reported)"
    return PASSED, f"model confidence {score}/10 (self-reported, not proof)"


def check_has_code(text, ctx, rule):
    return (PASSED, "contains a code block") if code_blocks(text) else (FAILED, "no code block in the answer")


def check_code_syntax(text, ctx, rule):
    checked, unsupported = 0, set()
    for lang, code in code_blocks(text):
        if lang in PYTHON:
            try:
                ast.parse(code)
            except SyntaxError as err:
                return FAILED, f"Python syntax error on line {err.lineno}: {err.msg}"
            checked += 1
        elif lang in JAVASCRIPT:
            if not shutil.which("node"):
                unsupported.add("javascript (node not installed)")
                continue
            ok, msg = _run(["node", "--check"], code, ".js", 10)
            if ok is False:
                return FAILED, f"JavaScript syntax error: {msg}"
            checked += 1
        else:
            unsupported.add(lang or "unlabelled")
    if checked:
        return PASSED, f"{checked} code block(s) have valid syntax"
    if unsupported:
        return SKIPPED, f"syntax checks not supported for: {', '.join(sorted(unsupported))}"
    return SKIPPED, "no code to check"


def check_code_runs(text, ctx, rule):
    settings = ctx.get("run_code", {})
    if not settings.get("enabled"):
        return SKIPPED, "running generated code is turned off (the default)"
    timeout = settings.get("timeout_seconds", 10)
    ran, inconclusive = 0, []
    for lang, code in code_blocks(text):
        if lang in PYTHON:
            ok, msg = _run([sys.executable, "-I"], code, ".py", timeout)
        elif lang in JAVASCRIPT and shutil.which("node"):
            ok, msg = _run(["node"], code, ".js", timeout)
        else:
            continue
        if ok is False:
            return FAILED, f"the {lang} code crashed: {msg}"
        if ok is None:
            inconclusive.append(msg)
        else:
            ran += 1
    if inconclusive:
        return INCONCLUSIVE, "; ".join(inconclusive)
    if ran:
        return PASSED, f"{ran} block(s) ran without an error (their output was not checked)"
    return SKIPPED, "no Python or JavaScript code to run"


def _run(command, code, suffix, timeout):
    """
    Run code in an empty temporary folder with a time limit. This is NOT a
    sandbox: the code runs as you, with access to your files and network.
    Returns (True | False | None for undecided, message).
    """
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / f"answer{suffix}"
        file.write_text(code, encoding="utf-8")
        try:
            done = subprocess.run(command + [str(file)], cwd=folder, capture_output=True,
                                  text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return None, f"still running after {timeout}s, so it is unknown whether it works"
        if done.returncode == 0:
            return True, "ran without an error"
        lines = done.stderr.strip().splitlines() or ["unknown error"]
        errors = [line for line in reversed(lines) if "Error" in line and not line.startswith("Node.js")]
        error = (errors or lines)[0].strip()
        if "EOFError" in error:
            return None, "the program waits for keyboard input, so it could not be tested"
        return False, error[:200]


def check_json(text, ctx, rule):
    value, error = extract_json(text)
    return (PASSED, "valid JSON") if error is None else (FAILED, error)


def check_json_schema(text, ctx, rule):
    schema = rule.get("value") or rule.get("schema") or ctx.get("schema")
    if not schema:
        return SKIPPED, "no schema given"
    value, error = extract_json(text)
    if error:
        return FAILED, error
    problems = validate_schema(value, schema)
    return (FAILED, "; ".join(problems[:4])) if problems else (PASSED, "matches the JSON schema")


def check_expected(text, ctx, rule):
    expected = rule.get("value") or ctx.get("expected")
    if not expected:
        return SKIPPED, "no expected values given for this input"
    if isinstance(expected, str):
        return (PASSED, "expected text found") if _norm(expected) in _norm(text) else \
            (FAILED, f"expected text not found: {expected!r}")
    value, error = extract_json(text)
    if error:
        return FAILED, f"can't compare expected values: {error}"
    problems = []
    for field, want in expected.items():
        got = _get(value, field)
        if got is _MISSING:
            problems.append(f"missing field '{field}'")
        elif not _same(got, want, rule.get("tolerance", 0.005)):
            problems.append(f"wrong {field}: got {got!r}, expected {want!r}")
    return (FAILED, "; ".join(problems)) if problems else (PASSED, f"all {len(expected)} expected value(s) match")


def check_british_spelling(text, ctx, rule):
    words = re.findall(r"[A-Za-z]+", prose_only(text))
    wrong = sorted({w.lower() for w in words if w.lower() in AMERICAN_TO_BRITISH})
    if wrong:
        return FAILED, "American spelling: " + ", ".join(f"{w} -> {AMERICAN_TO_BRITISH[w]}" for w in wrong)
    return PASSED, "British spelling"


def check_no_comma_before_and_but(text, ctx, rule):
    found = re.findall(r"[^,\n]{0,25},\s+(?:and|but)\b", prose_only(text), re.IGNORECASE)
    if found:
        examples = "; ".join(f'"...{f.strip()}..."' for f in found[:3])
        return FAILED, f"{len(found)} comma(s) before 'and'/'but', e.g. {examples}"
    return PASSED, "no comma before 'and'/'but'"


# ------------------------------------------------------------------ helpers for expected values and schemas

_MISSING = object()


def _get(value, path):
    for part in str(path).split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return value


def _norm(v):
    return re.sub(r"\s+", " ", str(v)).strip().lower()


def _number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        cleaned = re.sub(r"[£$€,\s]", "", v)
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _same(got, want, tolerance):
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        g = _number(got)
        return g is not None and abs(g - float(want)) <= tolerance
    return _norm(got) == _norm(want)


def validate_schema(value, schema, path="$"):
    """A small JSON Schema validator (type, required, properties, items, enum, minimum, maximum, pattern)."""
    try:
        import jsonschema  # use the full validator when it is installed
        validator = jsonschema.Draft202012Validator(schema)
        return [f"{'/'.join(map(str, e.path)) or '$'}: {e.message}" for e in validator.iter_errors(value)]
    except ImportError:
        pass
    problems = []
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
    t = schema.get("type")
    if t:
        allowed = t if isinstance(t, list) else [t]
        ok = False
        for name in allowed:
            if name == "number":
                ok |= isinstance(value, (int, float)) and not isinstance(value, bool)
            elif name == "integer":
                ok |= isinstance(value, int) and not isinstance(value, bool)
            elif name in types:
                ok |= isinstance(value, types[name])
        if not ok:
            return [f"{path}: expected {t}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            problems.append(f"{path}: {value} is below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            problems.append(f"{path}: {value} is above {schema['maximum']}")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        problems.append(f"{path}: {value!r} does not match {schema['pattern']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}: missing required field '{key}'")
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                problems += validate_schema(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            problems += validate_schema(item, schema["items"], f"{path}[{i}]")
    return problems


# ------------------------------------------------------------------ rule types

def _rule_check(rule, text):
    kind, value = rule.get("type"), rule.get("value")
    name = rule.get("name", kind)
    if kind in ("max_words", "min_words"):
        count = len(prose_only(text).split())
        ok = count <= value if kind == "max_words" else count >= value
        return (PASSED if ok else FAILED), f"{name}: {count} words (limit {value})"
    if kind in ("must_include", "must_not_include"):
        items = value if isinstance(value, list) else [value]
        found = [item for item in items if str(item).lower() in text.lower()]
        missing = [item for item in items if item not in found]
        if kind == "must_include":
            return (FAILED, f"{name}: missing {missing}") if missing else (PASSED, f"{name}: all present")
        return (FAILED, f"{name}: should not contain {found}") if found else (PASSED, f"{name}: none present")
    if kind in ("regex_must_match", "regex_must_not_match"):
        hit = re.search(value, text, re.MULTILINE) is not None
        ok = hit if kind == "regex_must_match" else not hit
        return (PASSED if ok else FAILED), f"{name}: {'ok' if ok else 'rule broken'}"
    return SKIPPED, f"{name}: unknown check type '{kind}'"


def check_classroar_csv(text, ctx, rule):
    from .localtools.classroar_csv import check_answer
    ok, why = check_answer(text, ctx.get("reference"))
    return (PASSED if ok else FAILED), why


def check_classroar_mcq(text, ctx, rule):
    from .localtools.classroar_csv import check_generated
    count = rule.get("count") or (ctx.get("input") or {}).get("count")
    ok, why = check_generated(text, count, int(rule.get("options", 4)))
    return (PASSED if ok else FAILED), why


BUILT_IN = {
    "classroar_csv": check_classroar_csv,
    "classroar_mcq": check_classroar_mcq,
    "confidence": check_confidence,
    "has_code": check_has_code,
    "code_syntax": check_code_syntax,
    "python_syntax": check_code_syntax,  # old name from v0.1
    "code_runs": check_code_runs,
    "json": check_json,
    "json_schema": check_json_schema,
    "expected": check_expected,
    "british_spelling": check_british_spelling,
    "no_comma_before_and_but": check_no_comma_before_and_but,
}


def normalise_specs(names, required=(), custom_rules=(), task_type=None, critical=()):
    """Turn names and rule dictionaries into a list of rule dictionaries with 'required' and 'critical' flags.
    A critical check is always required: failing it disqualifies the answer, whatever else passed."""
    critical = list(critical or [])
    required = list(required or []) + [c for c in critical if c not in (required or [])]
    specs = []
    for item in names or []:
        rule = {"type": item} if isinstance(item, str) else dict(item)
        rule.setdefault("name", rule.get("type"))
        rule["required"] = bool(rule.get("required", rule["name"] in required))
        specs.append(rule)
    for rule in custom_rules or []:
        if str(rule.get("_disabled", False)).lower() == "true":
            continue
        applies = rule.get("applies_to", "all")
        if applies != "all" and task_type not in (applies if isinstance(applies, list) else [applies]):
            continue
        r = dict(rule)
        r.setdefault("name", r.get("type"))
        r["required"] = bool(r.get("required", r["name"] in required))
        specs.append(r)
    for name in required or []:  # a required check that wasn't listed still runs
        if not any(s["name"] == name for s in specs):
            specs.append({"type": name, "name": name, "required": True})
    for s in specs:
        s["critical"] = bool(s.get("critical")) or s["name"] in critical
        if s["critical"]:
            s["required"] = True
    return specs


def incomplete_result(entry):
    """A required, failed check when the provider cut the answer off (OpenAI finish_reason other than "stop").
    Moving up or a larger limit can help; trying the same request again with the same model usually won't."""
    reason = (entry or {}).get("incomplete")
    if not reason:
        return []
    why = ("the model used its whole token limit (reasoning tokens count towards it)" if reason == "length"
           else f"the answer ended early ({reason})")
    return [{"name": "complete", "status": FAILED, "reason": why, "required": True, "fixable": False}]


def run_checks(text, specs, ctx):
    """Run every rule. Returns a list of {name, status, reason, required, fixable}."""
    results = []
    for rule in specs:
        kind = rule.get("type")
        func = BUILT_IN.get(kind)
        status, reason = func(text, ctx, rule) if func else _rule_check(rule, text)
        results.append({"name": rule.get("name", kind), "status": status, "reason": reason,
                        "required": rule.get("required", False), "critical": rule.get("critical", False),
                        "fixable": rule.get("fix_at_same_step", kind in FIXABLE_AT_SAME_STEP)})
    return results


def verdict(results):
    """
    Summarise check results:
      verified             every required check passed (and at least one is required)
      accepted_unverified  no required checks, or a required check was skipped / inconclusive
      failed               a required check failed
    """
    required = [r for r in results if r["required"]]
    if any(r["status"] == FAILED for r in required):
        return "failed"
    if required and all(r["status"] == PASSED for r in required):
        return "verified"
    return "accepted_unverified"


def critical_failures(results):
    """Names of critical checks that failed."""
    return [r["name"] for r in results if r.get("critical") and r["status"] == FAILED]
