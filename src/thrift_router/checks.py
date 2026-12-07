"""
checks.py - free automatic checks on every answer.

These checks run in Python, so they cost no tokens. The router only moves
to a more expensive model when a check really fails.
"""

import ast
import re

CODE_BLOCK = re.compile(r"```(\w*)\n(.*?)```", re.DOTALL)
CONFIDENCE_LINE = re.compile(r"\n?\s*CONFIDENCE:\s*(\d+)\s*/\s*10\s*$", re.IGNORECASE)

# American spelling -> British spelling (a short list of common words)
AMERICAN_TO_BRITISH = {
    "color": "colour", "colors": "colours", "favorite": "favourite",
    "organize": "organise", "organized": "organised", "organization": "organisation",
    "center": "centre", "behavior": "behaviour", "analyze": "analyse",
    "realize": "realise", "recognize": "recognise", "summarize": "summarise",
    "math": "maths", "gray": "grey", "mom": "mum", "practicing": "practising",
    "traveling": "travelling", "labeled": "labelled", "modeling": "modelling",
}


def split_confidence(text):
    """Remove the 'CONFIDENCE: 8/10' line from the answer and return (answer, score)."""
    match = CONFIDENCE_LINE.search(text)
    if not match:
        return text.strip(), None
    return text[:match.start()].strip(), int(match.group(1))


def _prose_only(text):
    """Remove code blocks, so 'color' in CSS code is not marked as wrong."""
    return CODE_BLOCK.sub(" ", text)


def check_no_comma_before_and_but(text, **_):
    found = re.findall(r"[^,\n]{0,25},\s+(?:and|but)\b", _prose_only(text), re.IGNORECASE)
    if found:
        examples = "; ".join(f'"...{f.strip()}..."' for f in found[:3])
        return False, f"{len(found)} comma(s) before 'and'/'but', e.g. {examples}"
    return True, "no comma before 'and'/'but'"


def check_british_spelling(text, **_):
    words = re.findall(r"[A-Za-z]+", _prose_only(text))
    wrong = sorted({w.lower() for w in words if w.lower() in AMERICAN_TO_BRITISH})
    if wrong:
        fixes = ", ".join(f"{w} -> {AMERICAN_TO_BRITISH[w]}" for w in wrong)
        return False, f"American spelling: {fixes}"
    return True, "British spelling"


def check_has_code(text, **_):
    if CODE_BLOCK.search(text):
        return True, "contains a code block"
    return False, "no code block in the answer"


def check_python_syntax(text, **_):
    blocks = [code for lang, code in CODE_BLOCK.findall(text) if lang.lower() in ("python", "py")]
    for code in blocks:
        try:
            ast.parse(code)
        except SyntaxError as err:
            return False, f"Python syntax error on line {err.lineno}: {err.msg}"
    return True, f"{len(blocks)} Python block(s) are valid" if blocks else "no Python to check"


def check_confidence(text, confidence=None, threshold=7, **_):
    if confidence is None:
        return True, "no confidence score given"
    if confidence < threshold:
        return False, f"model confidence only {confidence}/10"
    return True, f"confidence {confidence}/10"


ALL_CHECKS = {
    "no_comma_before_and_but": check_no_comma_before_and_but,
    "british_spelling": check_british_spelling,
    "has_code": check_has_code,
    "python_syntax": check_python_syntax,
    "confidence": check_confidence,
}

# A failed style check can be fixed by the same model (cheap retry).
# A failed confidence or code check means a stronger model is needed.
FIXABLE_AT_SAME_STEP = {"no_comma_before_and_but", "british_spelling", "has_code"}


def run_checks(text, names, confidence=None, threshold=7):
    """Run the named checks. Returns a list of (name, passed, message)."""
    results = []
    for name in names:
        func = ALL_CHECKS.get(name)
        if func:
            passed, message = func(text, confidence=confidence, threshold=threshold)
            results.append((name, passed, message))
    return results
