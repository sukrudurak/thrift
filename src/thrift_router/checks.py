"""
checks.py - free automatic checks on every answer.

The checks run on your computer, so they cost no tokens. Thrift only moves a
task to a more expensive model when a check really fails.

Built-in checks:   confidence, has_code, code_syntax, code_runs,
                   british_spelling, no_comma_before_and_but
Custom checks:     add your own rules in config.json under "custom_checks"
                   (max_words, min_words, must_include, must_not_include,
                   regex_must_match, regex_must_not_match)
"""

import ast
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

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

# Problems the same model can usually fix itself (cheap retry, no move up)
FIXABLE_AT_SAME_STEP = {"no_comma_before_and_but", "british_spelling", "has_code"}


def split_confidence(text):
    """Remove the 'CONFIDENCE: 8/10' line from the answer and return (answer, score)."""
    match = CONFIDENCE_LINE.search(text)
    if not match:
        return text.strip(), None
    return text[:match.start()].strip(), int(match.group(1))


def code_blocks(text):
    return [(lang.lower(), code) for lang, code in CODE_BLOCK.findall(text)]


def prose_only(text):
    """Text without code blocks, so words inside code are not checked as prose."""
    return CODE_BLOCK.sub(" ", text)


# ------------------------------------------------------------------ built-in

def check_confidence(text, ctx):
    score = ctx.get("confidence")
    if score is None:
        return True, "no confidence score given"
    if score < ctx.get("threshold", 7):
        return False, f"model confidence only {score}/10"
    return True, f"confidence {score}/10"


def check_has_code(text, ctx):
    return (True, "contains a code block") if code_blocks(text) else (False, "no code block in the answer")


def check_code_syntax(text, ctx):
    checked = 0
    for lang, code in code_blocks(text):
        if lang in PYTHON:
            try:
                ast.parse(code)
            except SyntaxError as err:
                return False, f"Python syntax error on line {err.lineno}: {err.msg}"
            checked += 1
        elif lang in JAVASCRIPT and shutil.which("node"):
            ok, msg = _run(["node", "--check"], code, ".js", 10)
            if not ok:
                return False, f"JavaScript syntax error: {msg}"
            checked += 1
    return True, f"{checked} code block(s) have valid syntax" if checked else "no Python or JavaScript to check"


def check_code_runs(text, ctx):
    settings = ctx.get("run_code", {})
    if not settings.get("enabled"):
        return True, "running code is turned off"
    timeout = settings.get("timeout_seconds", 10)
    ran = 0
    for lang, code in code_blocks(text):
        if lang in PYTHON:
            ok, msg = _run([sys.executable, "-I"], code, ".py", timeout)
        elif lang in JAVASCRIPT and shutil.which("node"):
            ok, msg = _run(["node"], code, ".js", timeout)
        else:
            continue
        ran += 1
        if not ok:
            return False, f"the {lang} code crashed: {msg}"
    return True, f"{ran} code block(s) ran without errors" if ran else "no runnable code"


def _run(command, code, suffix, timeout):
    """Run code in an empty temporary folder. Returns (ok, message)."""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / f"answer{suffix}"
        file.write_text(code, encoding="utf-8")
        try:
            done = subprocess.run(command + [str(file)], cwd=folder, capture_output=True,
                                  text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return True, f"still running after {timeout}s (no crash)"
        if done.returncode == 0:
            return True, "ran fine"
        lines = done.stderr.strip().splitlines() or ["unknown error"]
        errors = [line for line in reversed(lines) if "Error" in line and not line.startswith("Node.js")]
        error = (errors or lines)[0].strip()
        if "EOFError" in error:  # the program waits for keyboard input
            return True, "needs keyboard input, so it was not run fully"
        return False, error[:200]


def check_british_spelling(text, ctx):
    words = re.findall(r"[A-Za-z]+", prose_only(text))
    wrong = sorted({w.lower() for w in words if w.lower() in AMERICAN_TO_BRITISH})
    if wrong:
        return False, "American spelling: " + ", ".join(f"{w} -> {AMERICAN_TO_BRITISH[w]}" for w in wrong)
    return True, "British spelling"


def check_no_comma_before_and_but(text, ctx):
    found = re.findall(r"[^,\n]{0,25},\s+(?:and|but)\b", prose_only(text), re.IGNORECASE)
    if found:
        examples = "; ".join(f'"...{f.strip()}..."' for f in found[:3])
        return False, f"{len(found)} comma(s) before 'and'/'but', e.g. {examples}"
    return True, "no comma before 'and'/'but'"


BUILT_IN = {
    "confidence": check_confidence,
    "has_code": check_has_code,
    "code_syntax": check_code_syntax,
    "python_syntax": check_code_syntax,  # old name from v0.1
    "code_runs": check_code_runs,
    "british_spelling": check_british_spelling,
    "no_comma_before_and_but": check_no_comma_before_and_but,
}


# ------------------------------------------------------------------ custom

def run_custom_check(rule, text):
    """One rule from config.json "custom_checks". Returns (ok, message)."""
    kind, value = rule.get("type"), rule.get("value")
    name = rule.get("name", kind)
    if kind in BUILT_IN:
        return BUILT_IN[kind](text, {})
    if kind in ("max_words", "min_words"):
        count = len(prose_only(text).split())
        ok = count <= value if kind == "max_words" else count >= value
        return ok, f"{name}: {count} words (limit {value})"
    if kind in ("must_include", "must_not_include"):
        items = value if isinstance(value, list) else [value]
        found = [item for item in items if item.lower() in text.lower()]
        missing = [item for item in items if item not in found]
        if kind == "must_include":
            return (not missing), f"{name}: missing {missing}" if missing else f"{name}: ok"
        return (not found), f"{name}: should not contain {found}" if found else f"{name}: ok"
    if kind in ("regex_must_match", "regex_must_not_match"):
        hit = re.search(value, text, re.MULTILINE) is not None
        ok = hit if kind == "regex_must_match" else not hit
        return ok, f"{name}: {'ok' if ok else 'rule broken'}"
    return True, f"{name}: unknown check type '{kind}', skipped"


def run_checks(text, names, task_type, ctx, custom_rules=()):
    """
    Run the named built-in checks, then every custom rule for this task type.
    Returns a list of dictionaries: name, passed, message, fixable.
    """
    results = []
    for name in names:
        func = BUILT_IN.get(name)
        if func:
            ok, msg = func(text, ctx)
            results.append({"name": name, "passed": ok, "message": msg,
                            "fixable": name in FIXABLE_AT_SAME_STEP})
    for rule in custom_rules:
        if str(rule.get("_disabled", False)).lower() == "true":
            continue
        applies = rule.get("applies_to", "all")
        if applies != "all" and task_type not in (applies if isinstance(applies, list) else [applies]):
            continue
        ok, msg = run_custom_check(rule, text)
        results.append({"name": rule.get("name", rule.get("type")), "passed": ok, "message": msg,
                        "fixable": rule.get("fix_at_same_step", True)})
    return results
