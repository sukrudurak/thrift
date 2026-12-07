"""
ledger.py - the learning log, the budget, the alerts and the money report.

Every API call is saved as one line in ~/.thrift-router/ledger.jsonl.
Thrift reads this file to learn which step each task type really needs,
to check the daily and monthly budget and to build the report.
"""

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from . import paths

LEDGER_NAME = "ledger.jsonl"


def ledger_file():
    return paths.data_dir() / LEDGER_NAME


def _now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- read and write

def write(entry):
    entry = {"time": _now().isoformat(timespec="seconds"), **entry}
    with ledger_file().open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def read_all(days=None):
    if not ledger_file().exists():
        return []
    entries = [json.loads(line) for line in ledger_file().read_text(encoding="utf-8").splitlines() if line.strip()]
    if days is not None:
        since = _now() - timedelta(days=days)
        entries = [e for e in entries if datetime.fromisoformat(e["time"]) >= since]
    return entries


def relabel_last_call(role):
    """Change the role of the last logged call (for example answer -> failed)."""
    lines = ledger_file().read_text(encoding="utf-8").splitlines()
    for i in range(len(lines) - 1, -1, -1):
        entry = json.loads(lines[i])
        if entry.get("kind") == "call":
            entry["role"] = role
            lines[i] = json.dumps(entry)
            break
    ledger_file().write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- cost

def cost_usd(usage, line, prices, batch=False):
    """Work out the price of one call from its token counts."""
    p = prices.get(line) or prices["sonnet"]
    per_token = p["input"] / 1_000_000
    cost = (usage.get("input_tokens", 0) * per_token
            + usage.get("cache_creation_input_tokens", 0) * per_token * prices.get("cache_write_multiplier", 1.25)
            + usage.get("cache_read_input_tokens", 0) * per_token * p.get("cache_read_multiplier", 0.1)
            + usage.get("output_tokens", 0) * p["output"] / 1_000_000)
    if batch:
        cost *= prices.get("batch_multiplier", 0.5)
    return round(cost, 6)


# ---------------------------------------------------------------- budget and alerts

def spend_summary():
    """Money spent today and this month, and Fable calls today."""
    now = _now()
    today, month = now.date().isoformat(), now.strftime("%Y-%m")
    calls = [e for e in read_all(days=32) if e["kind"] == "call"]
    return {
        "today": round(sum(e["cost_usd"] for e in calls if e["time"].startswith(today)), 6),
        "month": round(sum(e["cost_usd"] for e in calls if e["time"].startswith(month)), 6),
        "fable_today": sum(1 for e in calls if e["time"].startswith(today) and e["line"] == "fable"),
    }


def new_alerts(budget):
    """Return alerts for budget levels crossed for the first time today or this month."""
    spend = spend_summary()
    now = _now()
    keys = {"day": now.date().isoformat(), "month": now.strftime("%Y-%m")}
    limits = {"day": budget["daily_usd"], "month": budget["monthly_usd"]}
    used = {"day": spend["today"], "month": spend["month"]}
    sent = {(e["period"], e["key"], e["percent"]) for e in read_all(days=32) if e["kind"] == "alert"}
    alerts = []
    for period in ("day", "month"):
        if not limits[period]:
            continue
        share = used[period] / limits[period] * 100
        reached = [p for p in budget.get("alert_at_percent", []) if share >= p]
        if reached:
            top = max(reached)
            if (period, keys[period], top) not in sent:
                write({"kind": "alert", "period": period, "key": keys[period], "percent": top})
                label = "Today's" if period == "day" else "This month's"
                alerts.append(f"{label} budget is {top}% used (${used[period]:.2f} of ${limits[period]:.2f}).")
    return alerts


def over_budget(budget):
    """Return a message if the daily or monthly budget is used up, otherwise None."""
    spend = spend_summary()
    if budget.get("daily_usd") and spend["today"] >= budget["daily_usd"]:
        return f"Today's budget (${budget['daily_usd']:.2f}) is used up: ${spend['today']:.2f} spent."
    if budget.get("monthly_usd") and spend["month"] >= budget["monthly_usd"]:
        return f"This month's budget (${budget['monthly_usd']:.2f}) is used up: ${spend['month']:.2f} spent."
    return None


# ---------------------------------------------------------------- learning

def learned_start_step(task_type, suggested_step, settings):
    """
    Look at past requests of the same task type.
    - If they usually had to move up, start higher next time.
    - Every few requests, try the cheaper step again, so Thrift gets
      cheaper over time when the cheaper model improves.
    Returns (step, note).
    """
    history = [e for e in read_all() if e["kind"] == "request" and e["task_type"] == task_type]
    history = history[-settings["look_back"]:]
    if len(history) < settings["min_history"]:
        return suggested_step, ""
    moved_up = [e for e in history if e["final_step"] > e["start_step"]]
    if len(moved_up) / len(history) >= settings["escalation_rate_to_start_higher"]:
        final_steps = [e["final_step"] for e in moved_up]
        learned = max(set(final_steps), key=final_steps.count)
        if learned > suggested_step:
            if len(history) % settings["try_lower_step_every"] == 0:
                return suggested_step, "testing a cheaper step"
            return learned, f"learned: {task_type} usually needs step {learned}"
    return suggested_step, ""


# ---------------------------------------------------------------- report

def report_data(prices, budget, days=7):
    """All report numbers as a dictionary (used by the web page and the text report)."""
    entries = read_all(days)
    calls = [e for e in entries if e["kind"] == "call"]
    requests = [e for e in entries if e["kind"] == "request"]
    total = sum(e["cost_usd"] for e in calls)

    by_model = defaultdict(lambda: {"cost": 0.0, "calls": 0, "tokens": 0})
    by_role = defaultdict(float)
    by_day = defaultdict(float)
    for e in calls:
        m = by_model[e["model_name"]]
        m["cost"] += e["cost_usd"]
        m["calls"] += 1
        m["tokens"] += e["input_tokens"] + e["output_tokens"]
        by_role[e["role"]] += e["cost_usd"]
        by_day[e["time"][:10]] += e["cost_usd"]

    by_type = {}
    for task in sorted({r["task_type"] for r in requests}):
        reqs = [r for r in requests if r["task_type"] == task]
        by_type[task] = {"requests": len(reqs),
                         "avg_cost": sum(r["cost_usd"] for r in reqs) / len(reqs),
                         "moved_up": sum(1 for r in reqs if r["final_step"] > r["start_step"])}

    opus = prices["opus"]
    opus_only = sum(e["input_tokens"] * opus["input"] / 1e6 + e["output_tokens"] * opus["output"] / 1e6
                    for e in calls if e["role"] in ("answer", "batch"))
    today = _now().date()
    daily = [{"day": (today - timedelta(days=i)).isoformat(),
              "cost": round(by_day.get((today - timedelta(days=i)).isoformat(), 0), 6)}
             for i in range(min(days, 31) - 1, -1, -1)]
    return {
        "days": days, "requests": len(requests), "calls": len(calls), "total_cost": round(total, 6),
        "tokens": sum(e["input_tokens"] + e["output_tokens"] for e in calls),
        "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1]["cost"])),
        "by_role": dict(sorted(by_role.items(), key=lambda kv: -kv[1])),
        "by_type": by_type, "daily": daily,
        "opus_only_estimate": round(opus_only, 6),
        "spend": spend_summary(), "budget": budget,
    }


ROLE_LABELS = {"receptionist": "Haiku sorting requests", "answer": "Accepted answers",
               "retry": "Retries at same step", "failed": "Attempts that moved up",
               "memory": "Summarising chat memory", "batch": "Batch answers (half price)"}


def _bar(share, width=20):
    filled = round(max(0.0, min(share, 1.0)) * width)
    return "█" * filled + "░" * (width - filled)


def build_report(prices, budget, days=7):
    d = report_data(prices, budget, days)
    if not d["calls"]:
        return f"No calls in the last {days} days yet."
    total = d["total_cost"]
    lines = [f"📊 THRIFT REPORT - last {days} days", "=" * 52,
             f"Requests: {d['requests']}   API calls: {d['calls']}",
             f"Tokens:   {d['tokens']:,}   Cost: ${total:.4f}", "",
             "💰 WHO USED THE MOST MONEY (by model)"]
    for name, m in d["by_model"].items():
        share = m["cost"] / total if total else 0
        lines.append(f"  {name:<18} {_bar(share)} {share:5.1%}  ${m['cost']:.4f}  "
                     f"{m['calls']} call{'s' if m['calls'] != 1 else ''}  {m['tokens']:,} tokens")
    lines += ["", "🧾 WHERE THE MONEY WENT (by job)"]
    for role, cost in d["by_role"].items():
        share = cost / total if total else 0
        lines.append(f"  {ROLE_LABELS.get(role, role):<28} {_bar(share, 14)} {share:5.1%}  ${cost:.4f}")
    lines += ["", "📚 BY TASK TYPE"]
    for task, t in d["by_type"].items():
        lines.append(f"  {task:<14} {t['requests']:>3} requests  avg ${t['avg_cost']:.4f}  "
                     f"moved up {t['moved_up']}/{t['requests']}")
    saved = d["opus_only_estimate"] - total
    lines += ["", "💡 SAVINGS (estimate)",
              f"  Same answers with Opus for everything: ${d['opus_only_estimate']:.4f}",
              f"  Thrift actually spent:                ${total:.4f}",
              f"  {'Saved' if saved >= 0 else 'Extra cost'}: ${abs(saved):.4f}"]
    s = d["spend"]
    lines += ["", "🎯 BUDGET",
              f"  Today:      ${s['today']:.4f} of ${budget['daily_usd']:.2f}  {_bar(s['today'] / budget['daily_usd'], 14)}",
              f"  This month: ${s['month']:.4f} of ${budget['monthly_usd']:.2f}  {_bar(s['month'] / budget['monthly_usd'], 14)}",
              f"  Fable today: {s['fable_today']} of {budget['fable_calls_per_day']} calls"]
    return "\n".join(lines)
