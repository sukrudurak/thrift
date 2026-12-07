"""
ledger.py - the learning log, the budget and the money report.

Every API call is saved as one line in logs/ledger.jsonl. The router reads
this file to learn which step each task type really needs, to check the
daily budget and to build the report.
"""

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .paths import DATA_DIR

LEDGER_FILE = DATA_DIR / "ledger.jsonl"


# ---------- writing ----------

def _now():
    return datetime.now(timezone.utc)


def write(entry):
    LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    entry = {"time": _now().isoformat(timespec="seconds"), **entry}
    with LEDGER_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_all(days=None):
    if not LEDGER_FILE.exists():
        return []
    entries = [json.loads(line) for line in LEDGER_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    if days is not None:
        since = _now() - timedelta(days=days)
        entries = [e for e in entries if datetime.fromisoformat(e["time"]) >= since]
    return entries


# ---------- cost ----------

def cost_usd(usage, line, prices):
    """Work out the price of one call from its token counts."""
    p = prices.get(line) or prices["sonnet"]
    per_token = p["input"] / 1_000_000
    return round(
        usage.get("input_tokens", 0) * per_token
        + usage.get("cache_creation_input_tokens", 0) * per_token * prices.get("cache_write_multiplier", 1.25)
        + usage.get("cache_read_input_tokens", 0) * per_token * p.get("cache_read_multiplier", 0.1)
        + usage.get("output_tokens", 0) * p["output"] / 1_000_000,
        6,
    )


# ---------- budget ----------

def today_spend():
    today = _now().date().isoformat()
    calls = [e for e in read_all() if e["kind"] == "call" and e["time"].startswith(today)]
    total = sum(e["cost_usd"] for e in calls)
    fable_calls = sum(1 for e in calls if e["line"] == "fable")
    return total, fable_calls


# ---------- learning ----------

def learned_start_step(task_type, suggested_step, settings):
    """
    Look at past requests of the same task type.
    - If they usually had to move up, start higher next time (saves the
      wasted cheap attempt).
    - Every few requests, try one step lower to see if a cheaper model can
      now do it. This is how the router gets cheaper over time.
    Returns (step, note).
    """
    history = [e for e in read_all() if e["kind"] == "request" and e["task_type"] == task_type]
    history = history[-settings["look_back"]:]
    if len(history) < settings["min_history"]:
        return suggested_step, ""

    moved_up = [e for e in history if e["final_step"] > e["start_step"]]
    rate = len(moved_up) / len(history)
    if rate >= settings["escalation_rate_to_start_higher"]:
        final_steps = [e["final_step"] for e in moved_up]
        learned = max(set(final_steps), key=final_steps.count)
        if learned > suggested_step:
            if len(history) % settings["try_lower_step_every"] == 0:
                return suggested_step, "testing a cheaper step"
            return learned, f"learned: {task_type} usually needs step {learned}"
    return suggested_step, ""


# ---------- report ----------

def _bar(share, width=20):
    filled = round(share * width)
    return "█" * filled + "░" * (width - filled)


def build_report(prices, budget, days=7):
    entries = read_all(days)
    calls = [e for e in entries if e["kind"] == "call"]
    requests = [e for e in entries if e["kind"] == "request"]
    if not calls:
        return f"No calls in the last {days} days yet."

    total = sum(e["cost_usd"] for e in calls)
    tokens = sum(e["input_tokens"] + e["output_tokens"] for e in calls)
    lines = [
        f"📊 THRIFT REPORT - last {days} days",
        "=" * 52,
        f"Requests: {len(requests)}   API calls: {len(calls)}",
        f"Tokens:   {tokens:,}   Cost: ${total:.4f}",
        "",
        "💰 WHO USED THE MOST MONEY (by model)",
    ]

    by_model = defaultdict(lambda: {"cost": 0.0, "calls": 0, "tokens": 0})
    for e in calls:
        m = by_model[e["model_name"]]
        m["cost"] += e["cost_usd"]
        m["calls"] += 1
        m["tokens"] += e["input_tokens"] + e["output_tokens"]
    for name, m in sorted(by_model.items(), key=lambda kv: -kv[1]["cost"]):
        share = m["cost"] / total if total else 0
        lines.append(f"  {name:<18} {_bar(share)} {share:5.1%}  ${m['cost']:.4f}  "
                     f"{m['calls']} call{'s' if m['calls'] != 1 else ''}  {m['tokens']:,} tokens")

    lines += ["", "🧾 WHERE THE MONEY WENT (by job)"]
    by_role = defaultdict(float)
    for e in calls:
        by_role[e["role"]] += e["cost_usd"]
    labels = {"receptionist": "Haiku sorting requests", "answer": "Accepted answers",
              "retry": "Retries at same step", "failed": "Attempts that moved up"}
    for role, cost in sorted(by_role.items(), key=lambda kv: -kv[1]):
        share = cost / total if total else 0
        lines.append(f"  {labels.get(role, role):<26} {_bar(share, 14)} {share:5.1%}  ${cost:.4f}")

    lines += ["", "📚 BY TASK TYPE"]
    by_type = defaultdict(list)
    for e in requests:
        by_type[e["task_type"]].append(e)
    for task, reqs in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
        moved = sum(1 for r in reqs if r["final_step"] > r["start_step"])
        avg = sum(r["cost_usd"] for r in reqs) / len(reqs)
        lines.append(f"  {task:<14} {len(reqs):>3} requests  avg ${avg:.4f}  moved up {moved}/{len(reqs)}")

    # Estimate: what if every answer had come from the step-2 model (Opus) only?
    opus = prices["opus"]
    opus_only = sum(e["input_tokens"] * opus["input"] / 1e6 + e["output_tokens"] * opus["output"] / 1e6
                    for e in calls if e["role"] == "answer")
    saved = opus_only - total
    lines += ["", "💡 SAVINGS (estimate)",
              f"  Same answers with Opus for everything: ${opus_only:.4f}",
              f"  Thrift actually spent:          ${total:.4f}",
              f"  {'Saved' if saved >= 0 else 'Extra cost'}: ${abs(saved):.4f}"]

    spent, fable_calls = today_spend()
    lines += ["", "🎯 TODAY'S ALLOWANCE",
              f"  Money: ${spent:.4f} of ${budget['daily_usd']:.2f}  {_bar(min(spent / budget['daily_usd'], 1), 14)}",
              f"  Fable: {fable_calls} of {budget['fable_calls_per_day']} calls"]
    return "\n".join(lines)
