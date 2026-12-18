"""route.py - Thrift's effort router (capability 6).

Decides, before anything is spent, how hard a task is, which model line and effort it needs and what it
will probably cost. It is a local reading of the request (zero model calls), so:

  - in Thrift Work it picks the executor's model and effort for each task
  - in ask() it can replace the paid receptionist call when it is confident (setting
    work.route_in_ask, off by default); when it is not confident, the receptionist decides as before

Simple work goes to the cheapest line, complex work to a stronger one, and effort starts at medium or
below: a higher effort is never chosen to make up for a vague request (fix the brief instead). Estimates
are labelled as estimates; real usage comes from the ledger after the run. Idea from astra-pick-effort
(MIT, see NOTICE).
"""

import re

from .. import accounting
from . import common

SIMPLE = r"\b(typo|spelling|rename|reword|format|formatting|comment|docstring|translate|one[- ]line|small|tiny|" \
         r"quick|simple|minor|bump|version number|update the readme|fix (a|the) link|list|convert|tidy)\b"
MEDIUM = r"\b(implement|add|build|write|create|feature|function|endpoint|bug|fix|test|tests|update|change|" \
         r"improve|validate|handle|support|page|component|form|query)\b"
COMPLEX = r"\b(architecture|architect|design|redesign|migrat\w*|refactor\w*|concurren\w*|race condition|deadlock|" \
          r"security|vulnerab\w*|performance|optimi[sz]\w*|distributed|several services|across (the )?(code|" \
          r"services|modules|repo)|root cause|intermittent|flaky|memory leak|scal\w*|algorithm|proof|prove|" \
          r"orchestrat\w*|integrat\w*|production[- ]ready|end[- ]to[- ]end|multi[- ]provider|schema change)\b"
TYPES = [("debugging", r"\b(bug|error|exception|traceback|crash|fails?|failing|broken|debug|root cause)\b"),
         ("review", r"\b(review|audit|check (my|this|the) (code|pr|change))\b"),
         ("planning", r"\b(plan|spec|design|architecture|roadmap|break (it )?down)\b"),
         ("coding", r"\b(code|function|class|implement|endpoint|script|refactor|test|api|module|bug|fix)\b"),
         ("summary", r"\b(summar\w*|tl;?dr|shorten)\b"),
         ("writing", r"\b(write|draft|email|letter|post|essay|article)\b"),
         ("analysis", r"\b(analys\w*|compare|evaluate|why)\b"),
         ("question", r"\?\s*$")]

# what each tier gets: the ladder step used by ask(), and the model line and effort used by Thrift Work
TIERS = {"simple": {"step": 1, "line": "haiku", "effort": "low"},
         "medium": {"step": 1, "line": "sonnet", "effort": "medium"},
         "complex": {"step": 2, "line": "opus", "effort": "medium"},
         "hardest": {"step": 3, "line": "opus", "effort": "high"}}
OUTPUT_GUESS = {"simple": 600, "medium": 2500, "complex": 6000, "hardest": 9000}


def analyse(request, files=(), project=None):
    """How hard the task looks, and why. Returns tier, score (0-1), confidence (0-1), task type and reasons."""
    text = request or ""
    low = text.lower()
    s, m, c = (len(re.findall(p, low)) for p in (SIMPLE, MEDIUM, COMPLEX))
    words = len(text.split())
    code = text.count("```") // 2
    mentioned = set(re.findall(r"[\w./-]+\.(?:py|js|ts|tsx|jsx|php|cs|java|go|rs|rb|html|css|sql|md)\b", text))
    n_files = len(mentioned) + len(files or ())
    score = 0.15 + 0.08 * min(m, 4) + 0.17 * min(c, 4) - 0.1 * min(s, 3)
    score += 0.1 if words > 120 else 0.0
    score += 0.1 if words > 400 else 0.0
    score += 0.05 * min(code, 2) + 0.06 * min(max(n_files - 1, 0), 4)
    score = round(min(max(score, 0.0), 1.0), 2)
    tier = "simple" if score < 0.3 else "medium" if score < 0.55 else "complex" if score < 0.85 else "hardest"
    edges = (0.3, 0.55, 0.85)
    margin = min(abs(score - e) for e in edges)
    signals = s + m + c
    confidence = round(min(1.0, 0.45 + margin * 2.2 + 0.05 * min(signals, 4)) if signals else 0.3, 2)
    task_type = next((name for name, pat in TYPES if re.search(pat, low)), "other")
    reasons = []
    if c:
        reasons.append(f"{c} sign(s) of complex work")
    if s:
        reasons.append(f"{s} sign(s) of a small change")
    if m and not c:
        reasons.append(f"{m} sign(s) of ordinary feature or bug work")
    if n_files > 1:
        reasons.append(f"{n_files} files involved")
    if words > 120:
        reasons.append(f"a long request ({words} words)")
    if not reasons:
        reasons.append("few signals, so the cheapest suitable start")
    return {"tier": tier, "score": score, "confidence": confidence, "task_type": task_type, "reasons": reasons,
            **TIERS[tier], "input_tokens": common.tokens(text)}


def needs_spec(analysis):
    """Bigger work gets a spec first; small work goes straight to a brief."""
    return analysis["tier"] in ("complex", "hardest")


def needs_second_opinion(analysis, risky_files=()):
    """A second, independent review only when it is justified: complex work or risky files."""
    return analysis["tier"] == "hardest" or (analysis["tier"] == "complex" and bool(risky_files))


def estimate(t, analysis, extra_input_tokens=0):
    """The probable cost on the API backend, or plan tokens on a subscription. Always an estimate."""
    out_tokens = OUTPUT_GUESS[analysis["tier"]]
    in_tokens = analysis["input_tokens"] + extra_input_tokens
    if t is None or getattr(t, "backend", "api") != "api":
        return {"kind": "plan tokens", "input_tokens": in_tokens, "output_tokens": out_tokens,
                "usd": 0.0, "note": "subscription: no API money; it uses your plan allowance (estimate)"}
    model = t.models.get(analysis["line"]) or next(iter(t.models.values()), None)
    if not model:
        return {"kind": "unknown", "usd": None, "note": "no model found"}
    priced = accounting.price_usage({"input_tokens": in_tokens, "output_tokens": out_tokens},
                                    {**model, "line": analysis["line"]}, t.prices)
    usd = priced["cost"] if priced["cost"] is not None else priced["ceiling"]
    return {"kind": "usd", "input_tokens": in_tokens, "output_tokens": out_tokens, "usd": usd,
            "note": f"estimate from {priced['source']}"}


def ask_route(prompt, file_names, config):
    """For ask(): (step, task_type, reason) when the router is on and confident, else None (use the receptionist)."""
    s = common.settings(config)
    if not s.get("route_in_ask") or not s["enabled"].get("route"):
        return None
    a = analyse(prompt, file_names)
    if a["confidence"] < float(s.get("route_min_confidence", 0.75)):
        return None
    return a["step"], a["task_type"], f"Thrift's effort router ({a['tier']}, {a['confidence']:.0%} sure): " \
                                      + "; ".join(a["reasons"])


def to_text(a, cost=None):
    lines = [f"🧭 {a['tier']} task ({a['task_type']}) · score {a['score']} · {a['confidence']:.0%} sure",
             f"   start: {a['line']} at {a['effort']} effort (ask() step {a['step']})",
             "   why: " + "; ".join(a["reasons"])]
    if cost:
        if cost.get("kind") == "usd" and cost.get("usd") is not None:
            lines.append(f"   estimate: about ${cost['usd']:.4f} ({cost['note']})")
        else:
            lines.append(f"   estimate: about {cost.get('input_tokens', 0):,} in and {cost.get('output_tokens', 0):,} "
                         f"out ({cost['note']})")
    return "\n".join(lines)
