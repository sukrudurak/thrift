"""
ledger.py - the append-only record of everything Thrift spends.

Every paid call, reservation and request is one JSON line in
~/.thrift-router/ledger.jsonl. Lines are only ever added (never rewritten),
under a file lock, so the CLI, the web server and other Python processes can
share one data folder safely. Ledgers from older versions stay readable.

Entry kinds:
  op        an operation started (ask, batch, compare, benchmark, audit)
  reserve   money reserved before a paid call
  settle    a reservation replaced by the real cost, released or marked unknown
  call      one paid call with its tokens and calculated cost
  role      a later label for a call (for example "failed" after it moved up)
  request   the outcome of one ask() (used for learning and reports)
  feedback  a user's verdict on a request
  alert     a budget alert that was shown
"""

import json
import os
import threading
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from . import paths
from .accounting import locked

LEDGER_NAME = "ledger.jsonl"   # the process default: the live ledger, or the demo ledger in a --demo process
LIVE_LEDGER = "ledger.jsonl"
DEMO_LEDGER = "demo_ledger.jsonl"
_local = threading.local()     # a per-thread choice that overrides the default (the dashboard's mixed jobs)


def current_name():
    return getattr(_local, "name", None) or LEDGER_NAME


def overridden():
    return getattr(_local, "name", None) is not None


@contextmanager
def using(name):
    """Every ledger read and write in this thread goes to `name` until the block ends, whatever other threads
    do. The dashboard runs a demo benchmark this way next to a live Nexus run, so neither can move the other's
    entries; nothing changes the process-wide default any more."""
    previous = getattr(_local, "name", None)
    _local.name = name
    try:
        yield
    finally:
        _local.name = previous


def ledger_file():
    return paths.data_dir() / current_name()


class Books:
    """One ledger, named explicitly. Every call goes to that ledger whatever any other thread or operation has
    chosen: `Books("ledger.jsonl").write(entry)` can never land in the demo ledger. Budgets are given one."""

    def __init__(self, name):
        self.name = name

    def __getattr__(self, attr):
        import sys
        target = getattr(sys.modules[__name__], attr)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            with using(self.name):
                return target(*args, **kwargs)
        return call


def pin_methods(cls, name_of):
    """Every method of `cls` runs with its object's own ledger (`name_of(self)`), so all the reservations,
    settlements and records an operation makes go to one ledger for its whole life, in any thread it runs in."""
    import functools
    import inspect
    for attr, fn in list(vars(cls).items()):
        if attr.startswith("__") or not inspect.isfunction(fn) or inspect.isgeneratorfunction(fn):
            continue

        def wrap(fn=fn):
            @functools.wraps(fn)
            def pinned(self, *args, **kwargs):
                name = name_of(self)
                if not name:
                    return fn(self, *args, **kwargs)
                with using(name):
                    return fn(self, *args, **kwargs)
            return pinned
        setattr(cls, attr, wrap())
    return cls


def pinned_to(name_of):
    """The same for a function: `name_of(*args, **kwargs)` gives the ledger name (None leaves it as it is)."""
    import functools

    def deco(fn):
        @functools.wraps(fn)
        def pinned(*args, **kwargs):
            name = name_of(*args, **kwargs)
            if not name:
                return fn(*args, **kwargs)
            with using(name):
                return fn(*args, **kwargs)
        return pinned
    return deco


def _now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- read and write

def write(entry):
    """Append one entry under the lock."""
    global RESERVATIONS_WRITTEN, CALL_COST_WRITTEN
    entry = {"time": _now().isoformat(timespec="seconds"), **entry}
    with locked():
        with ledger_file().open("a+b") as f:
            f.seek(0, os.SEEK_END)
            if f.tell():  # a half-written line from a crash must not swallow this entry
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write((json.dumps(entry, default=str) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
    if entry.get("kind") in ("reserve", "token_reserve"):
        RESERVATIONS_WRITTEN += 1  # in this process: a request was about to be sent
    if entry.get("kind") == "call" and entry.get("cost_usd"):
        CALL_COST_WRITTEN += entry["cost_usd"]  # in this process: recorded spending
    return entry


RESERVATIONS_WRITTEN = 0
CALL_COST_WRITTEN = 0.0


def _raw(days=None):
    if not ledger_file().exists():
        return []
    entries = []
    for line in ledger_file().read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue  # a half-written line from a crash is skipped, not fatal
    if days is not None:
        since = _now() - timedelta(days=days)
        entries = [e for e in entries if datetime.fromisoformat(e["time"]) >= since]
    return entries


def read_all(days=None):
    """All entries, with later 'role' labels applied to their calls."""
    entries = _raw(days)
    roles = {e["call_id"]: e["role"] for e in entries if e.get("kind") == "role"}
    for e in entries:
        if e.get("kind") == "call" and e.get("call_id") in roles:
            e["role"] = roles[e["call_id"]]
    return entries


def set_role(call_id, role):
    """Label one specific call (append-only and safe under concurrency)."""
    write({"kind": "role", "call_id": call_id, "role": role})


def relabel_last_call(role):
    """Kept for compatibility with v0.2/v0.3 code. New code uses set_role(call_id, role)."""
    calls = [e for e in _raw() if e.get("kind") == "call" and e.get("call_id")]
    if calls:
        set_role(calls[-1]["call_id"], role)


# ---------------------------------------------------------------- spending

def _committed(entries, period=""):
    """
    Money committed: known call costs, plus reservations that are still open
    (in flight) or whose outcome is unknown (a lost response may have been charged).
    """
    recorded = {e["res_id"]: e["cost_usd"] for e in entries if e.get("kind") == "call"
                and e.get("res_id") and e.get("cost_usd") is not None}
    settled = {}
    for e in entries:
        if e.get("kind") == "settle":
            settled[e["res_id"]] = e
    total = 0.0
    for e in entries:
        kind = e.get("kind")
        if kind == "call" and e.get("cost_usd") is not None and e["time"].startswith(period):
            total += e["cost_usd"]
        elif kind == "reserve":
            s = settled.get(e["res_id"])
            if s is None or s.get("status") == "unknown":
                total += e["amount_usd"]          # in flight, or a lost response: keep the full upper bound
            elif s.get("status") in ("settled", "bounded", "reconciled") and s["time"].startswith(period):
                # The process may have stopped between writing the settlement and the call.
                total += max(0, (s.get("actual_usd") or 0) - recorded.get(e["res_id"], 0))
    return total


def spend_summary():
    """Money spent or reserved today and this month, and Fable calls today."""
    now = _now()
    today, month = now.date().isoformat(), now.strftime("%Y-%m")
    entries = _raw()  # a hold is outstanding until settlement, even after a calendar boundary
    return {
        "today": round(_committed(entries, today), 6),
        "month": round(_committed(entries, month), 6),
        "fable_today": sum(1 for e in entries if e.get("kind") == "call" and e["time"].startswith(today)
                           and e.get("line") == "fable"),
        "unknown_calls_month": sum(1 for e in entries if e.get("kind") == "call" and e["time"].startswith(month)
                                   and e.get("cost_usd") is None),
        "held_month": round(sum(h["amount_usd"] for h in held_reservations()), 6),
    }


def op_rows(op_ids, entries=None):
    """An operation's ledger entries, including the settle entries of its reservations (a settle entry
    carries only the reservation id, so filtering by op_id alone would leave every reservation looking
    open and count it on top of the real cost)."""
    ops = set(op_ids)
    entries = _raw() if entries is None else entries
    res = {e.get("res_id") for e in entries if e.get("kind") == "reserve" and e.get("op_id") in ops}
    return [e for e in entries if e.get("op_id") in ops or (e.get("kind") == "settle" and e.get("res_id") in res)]


def op_committed(op_id):
    return _committed(op_rows([op_id]))


def latest_settle(res_id):
    found = None
    for e in _raw():
        if e.get("kind") == "settle" and e.get("res_id") == res_id:
            found = e
    return found


def held_reservations(days=None):
    """
    Money held but not confirmed as spent: calls in flight, lost responses and
    batches whose submission outcome is unknown. Each is an upper bound.
    """
    entries = _raw(days)
    latest = {}
    for e in entries:
        if e.get("kind") == "settle":
            latest[e["res_id"]] = e
    batches = {e["res_id"]: e for e in entries if e.get("kind") == "batch_submission"}
    lost = {e["res_id"]: e for e in entries if e.get("kind") == "call" and e.get("outcome") == "lost"
            and e.get("res_id")}  # subscription runs have no money reservation
    held = []
    for e in entries:
        if e.get("kind") != "reserve":
            continue
        s = latest.get(e["res_id"])
        if s is not None and s.get("status") != "unknown":
            continue
        b = batches.get(e["res_id"])
        if s is None:
            status, detail = "in flight", "a call is running (or was interrupted)"
        elif b is not None:
            status = "batch submission outcome unknown"
            detail = f"local reference {b['local_ref']}: {b.get('reason', '')}"
        elif e["res_id"] in lost:
            status, detail = "response lost", lost[e["res_id"]].get("model_id", "")
        else:
            status, detail = "outcome unknown", ""
        held.append({"res_id": e["res_id"], "op_id": e.get("op_id"), "op_kind": e.get("op_kind"),
                     "run_id": e.get("run_id"),
                     "amount_usd": e["amount_usd"], "status": status, "detail": detail, "time": e["time"]})
    return held


def recorded_batch_items(batch_id):
    return {e.get("custom_id") for e in _raw() if e.get("kind") == "call" and e.get("batch_id") == batch_id}


def new_alerts(budget):
    """Alerts for budget levels crossed for the first time today or this month."""
    spend = spend_summary()
    now = _now()
    keys = {"day": now.date().isoformat(), "month": now.strftime("%Y-%m")}
    limits = {"day": budget.get("daily_usd"), "month": budget.get("monthly_usd")}
    used = {"day": spend["today"], "month": spend["month"]}
    alerts = []
    with locked():
        sent = {(e["period"], e["key"], e["percent"]) for e in _raw(days=32) if e.get("kind") == "alert"}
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
    """A message if the daily or monthly budget is already used up, otherwise None."""
    spend = spend_summary()
    if budget.get("daily_usd") and spend["today"] >= budget["daily_usd"]:
        return f"Today's budget (${budget['daily_usd']:.2f}) is used up: ${spend['today']:.4f} spent or reserved."
    if budget.get("monthly_usd") and spend["month"] >= budget["monthly_usd"]:
        return f"This month's budget (${budget['monthly_usd']:.2f}) is used up: ${spend['month']:.4f} spent or reserved."
    return None


# ---------------------------------------------------------------- learning

def learned_start_step(task_type, suggested_step, settings):
    """
    Learn a better starting step from evidence, not just from what Thrift did.

    Only requests with independent evidence count: the required checks passed
    ("verified") or the user marked the answer as accepted. Escalations that
    ended unverified are not treated as proof that the higher step was needed.
    Every few requests the cheaper step is tried again.
    Returns (step, note).
    """
    from .learning import evidence  # index + one topic file per task type, not the whole ledger
    history = evidence(task_type)[-settings["look_back"]:]
    if len(history) < settings["min_history"]:
        return suggested_step, ""
    moved_up = [e for e in history if e["final_step"] > e["start_step"]]
    if len(moved_up) / len(history) >= settings["escalation_rate_to_start_higher"]:
        final_steps = [e["final_step"] for e in moved_up]
        learned = max(set(final_steps), key=final_steps.count)
        if learned > suggested_step:
            if len(history) % settings["try_lower_step_every"] == 0:
                return suggested_step, "testing a cheaper step"
            return learned, f"learned from verified results: {task_type} usually needs step {learned}"
    return suggested_step, ""


# ---------------------------------------------------------------- report

ROLE_LABELS = {"receptionist": "Haiku sorting requests", "answer": "Accepted answers",
               "retry": "Retries at same step", "failed": "Attempts that moved up",
               "memory": "Summarising chat memory", "batch": "Batch answers (half price)",
               "compare": "Comparison runs", "judge": "Judging comparisons", "benchmark": "Benchmark runs"}


def report_data(prices, budget, days=7):
    """All report numbers as a dictionary (used by the web page and the text report)."""
    entries = read_all(days)
    calls = [e for e in entries if e.get("kind") == "call"]
    requests = [e for e in entries if e.get("kind") == "request"]
    known = [e for e in calls if e.get("cost_usd") is not None]
    unknown = [e for e in calls if e.get("cost_usd") is None and e.get("backend") != "claude-code"]
    total = sum(e["cost_usd"] for e in known)
    sub = [e for e in calls if e.get("backend") == "claude-code"]
    codex = [e for e in calls if e.get("backend") == "codex" and e.get("token_res_id")]
    subscription = {"runs": len(sub), "unknown_runs": sum(1 for e in sub if e.get("outcome") in ("lost", "no_usage")
                                                          or e.get("usage_unknown")),
                    "tokens": sum(sum(e.get(k, 0) or 0 for k in ("input_tokens", "output_tokens",
                                                                   "cache_creation_input_tokens",
                                                                   "cache_read_input_tokens")) for e in sub),
                    "api_equivalent_usd": round(sum(e.get("api_equivalent_usd") or 0 for e in sub), 6)}

    by_model = defaultdict(lambda: {"cost": 0.0, "calls": 0, "tokens": 0, "unknown": 0, "unmeasured": 0,
                                    "model_ids": set()})
    by_role = defaultdict(float)
    by_day = defaultdict(float)
    for e in calls:
        m = by_model[_model_key(e)]
        m["calls"] += 1
        m["tokens"] += (e.get("input_tokens", 0) + e.get("output_tokens", 0)
                        + e.get("cache_creation_input_tokens", 0) + e.get("cache_read_input_tokens", 0))
        m["model_ids"].add(e.get("model_id", "?"))
        if e.get("usage_unknown") or e.get("outcome") in ("lost", "no_usage"):
            m["unmeasured"] += 1  # its tokens are not known: never shown as a plain 0
        if e.get("cost_usd") is None:
            m["unknown"] += 1
            continue
        m["cost"] += e["cost_usd"]
        by_role[e.get("role", "?")] += e["cost_usd"]
        by_day[e["time"][:10]] += e["cost_usd"]
    for m in by_model.values():
        m["model_ids"] = sorted(m["model_ids"])

    by_type = {}
    for task in sorted({r.get("task_type", "?") for r in requests}):
        reqs = [r for r in requests if r.get("task_type", "?") == task]
        costs = [r["cost_usd"] for r in reqs if r.get("cost_usd") is not None]
        by_type[task] = {"requests": len(reqs),
                         "avg_cost": (sum(costs) / len(costs)) if costs else None,
                         "moved_up": sum(1 for r in reqs if r.get("final_step", 0) > r.get("start_step", 0)),
                         "verified": sum(1 for r in reqs if r.get("status") == "verified")}

    # Hypothetical: the same final-answer tokens repriced at the Opus rate. Not a measurement.
    opus = prices.get("opus")
    hypothetical = None
    if opus:
        hypothetical = sum(e.get("input_tokens", 0) * opus["input"] / 1e6 + e.get("output_tokens", 0) * opus["output"] / 1e6
                           for e in known if e.get("role") in ("answer", "batch"))
    today = _now().date()
    daily = [{"day": (today - timedelta(days=i)).isoformat(),
              "cost": round(by_day.get((today - timedelta(days=i)).isoformat(), 0), 6)}
             for i in range(min(days, 31) - 1, -1, -1)]
    reported = sum(e["cost_usd"] for e in known if str(e.get("cost_source", "")).startswith("provider-reported"))
    estimated = sum(e["cost_usd"] for e in known if e.get("cost_kind") == "estimate")
    # long-context questions (thrift-router read): by how they were read
    read_ops = {e["op_id"]: e.get("mode", "?") for e in entries if e.get("kind") == "op" and e.get("op_kind") == "read"}
    reads = {}
    for e in calls:
        mode = read_ops.get(e.get("op_id"))
        if mode:
            r = reads.setdefault(mode, {"questions": set(), "calls": 0, "cost": 0.0, "unknown": 0})
            r["questions"].add(e["op_id"])
            r["calls"] += 1
            if e.get("cost_usd") is None:
                r["unknown"] += 1
            else:
                r["cost"] += e["cost_usd"]
    reads = {m: {**r, "questions": len(r["questions"]), "cost": round(r["cost"], 6)} for m, r in reads.items()}
    by_provider = {}
    for call in calls:
        gpt = (call.get("provider") == "openai" or call.get("backend") in ("openai", "codex")
               or str(call.get("model_id")).startswith("gpt-"))
        label = "OpenAI" if gpt else "Anthropic"
        stats = by_provider.setdefault(label, {"cost": 0, "calls": 0, "unknown": 0})
        stats["calls"] += 1
        stats["cost"] = round(stats["cost"] + (call.get("cost_usd") or 0), 6)
        stats["unknown"] += int(call.get("cost_usd") is None)
    history = {e["run_id"]: e for e in entries if e.get("kind") == "benchmark_savings"}
    with_notes = sum(1 for r in requests if r.get("playbook_notes"))
    return {
        "providers": by_provider, "savings_history": list(history.values()),
        "reads": reads, "requests_with_playbook_notes": with_notes,
        "days": days, "requests": len(requests), "calls": len(calls) - len(sub) - len(codex), "codex_runs": len(codex), "total_cost": round(total, 6),
        "subscription": subscription,
        "outside": _outside(calls),
        "provider_reported_cost": round(reported, 6), "estimated_cost": round(estimated, 6),
        "calculated_cost": round(total - reported - estimated, 6), "held": held_reservations(),
        "unknown_cost_calls": len(unknown), "cost_source": "calculated from returned token usage and configured prices",
        "pricing_version": prices.get("_version", "unversioned"),
        "tokens": sum(e.get("input_tokens", 0) + e.get("output_tokens", 0) + e.get("cache_creation_input_tokens", 0)
                      + e.get("cache_read_input_tokens", 0) for e in calls),
        "by_model": dict(sorted(by_model.items(), key=lambda kv: -kv[1]["cost"])),
        "by_role": dict(sorted(by_role.items(), key=lambda kv: -kv[1])),
        "by_type": by_type, "daily": daily,
        "opus_repriced_hypothetical": round(hypothetical, 6) if hypothetical is not None else None,
        "spend": spend_summary(), "budget": budget,
    }


def _bar(share, width=20):
    filled = round(max(0.0, min(share, 1.0)) * width)
    return "█" * filled + "░" * (width - filled)


def _outside(calls):
    """Calls to outside models (Nexus stage B), shown on their own so they are never mixed up with Claude."""
    rows = [e for e in calls if e.get("provider") == "openai"]
    by = {}
    for e in rows:
        r = by.setdefault(e.get("backend") or "?", {"runs": 0, "tokens": 0, "cost": 0.0, "unknown": 0})
        r["runs"] += 1
        r["tokens"] += sum(e.get(k, 0) or 0 for k in ("input_tokens", "output_tokens", "cache_read_input_tokens"))
        if e.get("cost_usd") is None or e.get("usage_unknown"):
            r["unknown"] += 1
        if e.get("cost_usd") is not None:
            r["cost"] = round(r["cost"] + e["cost_usd"], 6)
    return by


def _model_key(e):
    """One row per model in the report. Claude Code runs are grouped by family, so a model named by its id
    ("claude-opus-5-5") and the same family chosen by name ("opus") share a row."""
    if e.get("backend") == "claude-code":
        mid = str(e.get("model_id") or "")
        line = e.get("line") if e.get("line") in ("haiku", "sonnet", "opus", "fable") else \
            next((ln for ln in ("haiku", "sonnet", "opus", "fable") if ln in mid), None)
        if line:
            return f"{line.title()} (via Claude Code)"
    return e.get("model_name", "?")


def build_report(prices, budget, days=7):
    d = report_data(prices, budget, days)
    if not d["calls"] and not d["codex_runs"] and not d["held"] and not d["subscription"]["runs"]:
        return f"No calls in the last {days} days yet."
    total = d["total_cost"]
    unknown_note = (f" + {d['unknown_cost_calls']} call(s) with unknown cost" if d["unknown_cost_calls"] else "")
    lines = [f"📊 THRIFT REPORT - last {days} days", "=" * 52,
             f"Requests: {d['requests']}   API calls: {d['calls']}"
             + (f"   Subscription runs: {d['subscription']['runs']}" if d["subscription"]["runs"] else "")
             + f"   Tokens: {d['tokens']:,}",
             f"API cost: ${total:.4f}{unknown_note}",
             f"  ${d['calculated_cost']:.4f} calculated by Thrift from token usage and exact tariffs (prices {d['pricing_version']})"
             + (f"\n  ${d['estimated_cost']:.4f} ESTIMATED from family prices (no exact tariff configured)"
                if d["estimated_cost"] else "")
             + (f"\n  ${d['provider_reported_cost']:.4f} reported by Claude Code (audit test calls)"
                if d["provider_reported_cost"] else ""),
             "  These are calculated amounts, not an invoice.", "",
             "💰 WHO USED THE MOST MONEY (by model)" if total else "💰 WHO USED THE MOST (by model, in tokens: nothing was charged)"]
    if d["codex_runs"]:
        lines.insert(3, f"ChatGPT plan runs through Codex: {d['codex_runs']}")
    if "OpenAI" in d["providers"]:
        lines.insert(3, "Provider totals: " + ", ".join(
            f"{name} ${stats['cost']:.6f}" for name, stats in d["providers"].items()))
    for row in d["savings_history"][-5:]:
        lines.insert(3, f"Benchmark: {row['winner']} cost ${row['unit_usd']:.6f} less per accepted result "
                        f"on {row['shared']} shared inputs (prices: {row.get('price_origin', 'as configured')}, "
                        f"{row.get('prices') or 'version unknown'}; a sample difference, not an invoice saving).")
    all_tokens = sum(m["tokens"] for m in d["by_model"].values())
    for name, m in d["by_model"].items():
        # with no money spent (subscription runs), shares follow tokens instead of showing 0% for everyone
        share = m["cost"] / total if total else (m["tokens"] / all_tokens if all_tokens else 0)
        extra = f"  ({m['unknown']} unknown)" if m["unknown"] else ""
        if m.get("unmeasured"):
            extra += f"  + {m['unmeasured']} run{'s' if m['unmeasured'] != 1 else ''} with usage unknown"
        lines.append(f"  {name:<18} {_bar(share)} {share:5.1%}  ${m['cost']:.4f}  "
                     f"{m['calls']} call{'s' if m['calls'] != 1 else ''}  {m['tokens']:,} tokens{extra}")
        lines.append(f"  {'':<18} model id(s): {', '.join(m['model_ids'])}")
    lines += ["", "🧾 WHERE THE MONEY WENT (by job)"]
    for role, cost in d["by_role"].items():
        share = cost / total if total else 0
        lines.append(f"  {ROLE_LABELS.get(role, role):<28} {_bar(share, 14)} {share:5.1%}  ${cost:.4f}")
    lines += ["", "📚 BY TASK TYPE"]
    for task, t in d["by_type"].items():
        avg = f"${t['avg_cost']:.4f}" if t["avg_cost"] is not None else "unknown"
        lines.append(f"  {task:<14} {t['requests']:>3} requests  avg {avg}  moved up {t['moved_up']}  "
                     f"verified {t['verified']}")
    if d["opus_repriced_hypothetical"] is not None:
        lines += ["", "💡 HYPOTHETICAL COMPARISON (not a measurement)",
                  f"  Final-answer tokens repriced at the Opus rate: ${d['opus_repriced_hypothetical']:.4f}",
                  f"  Thrift's calculated cost (all calls):          ${total:.4f}",
                  "  A direct Opus call would have used a different number of tokens and might have",
                  "  answered differently. Use `thrift-router compare` for a real comparison."]
    try:
        from . import paths, playbook
        cfg = paths.load_config()
        if playbook.enabled(cfg):
            c = playbook.cost_estimate(playbook.folder(cfg))
            lines += ["", "📒 PLAYBOOK",
                      f"  {c['notes']} note(s). Loaded in full it would add ~{c['full_tokens']:,} tokens to every question; "
                      f"with retrieval (index + a few notes) ~{c['retrieved_tokens']:,} (estimates).",
                      f"  Requests that used playbook notes: {d.get('requests_with_playbook_notes', 0)} of {d['requests']}"]
    except Exception:
        pass
    if d.get("reads"):
        lines += ["", "📚 LONG-CONTEXT QUESTIONS (thrift-router read)"]
        for mode, r in sorted(d["reads"].items()):
            unk = f" (+{r['unknown']} with unknown cost)" if r["unknown"] else ""
            lines.append(f"  {mode:<9} {r['questions']} question(s), {r['calls']} call(s), ${r['cost']:.4f}{unk}")
    sub = d.get("subscription") or {}
    if sub.get("runs"):
        lines += ["", "🎟️ SUBSCRIPTION (Claude Code backend: not charged in dollars)",
                  f"  Runs: {sub['runs']}   Tokens: {sub['tokens']:,}"
                  + (f" (measured runs only)   Runs with unknown usage: {sub['unknown_runs']}"
                     if sub["unknown_runs"] else ""),
                  f"  The same tokens on the API would have cost "
                  + ("at least" if sub["unknown_runs"] else "about")
                  + f" ${sub['api_equivalent_usd']:.4f} (API-equivalent, not charged).",
                  "  These runs use your plan's allowance, which Thrift reads from Claude Code when it can."]
    outside = d.get("outside") or {}
    if outside:
        lines += ["", "🌐 OUTSIDE MODELS (Nexus stage B, optional)"]
        for backend, r in outside.items():
            how = {"codex": "ChatGPT through Codex (your ChatGPT plan, not charged by Thrift)",
                   "openai-api": "ChatGPT through the OpenAI API (your key, paid)"}.get(backend, backend)
            money = "" if backend == "codex" else f"   ${r['cost']:.4f}"
            lines.append(f"  {how}: {r['runs']} run(s)   {r['tokens']:,} tokens{money}"
                         + (f"   {r['unknown']} with unknown usage" if r["unknown"] else ""))
    if d["held"]:
        lines += ["", "⏳ BUDGET HELD (not confirmed spending; each amount is an upper bound)"]
        for h in d["held"]:
            lines.append(f"  ${h['amount_usd']:.4f}  {h['status']}  {h['detail']}".rstrip())
        lines.append("  Held amounts stay unavailable until resolved (for batches: thrift-router batch-resolve REF ...).")
    s = d["spend"]
    daily, monthly = budget.get("daily_usd"), budget.get("monthly_usd")
    lines += ["", "🎯 BUDGET (spent or reserved)"]
    if daily:
        lines.append(f"  Today:      ${s['today']:.4f} of ${daily:.2f}  {_bar(s['today'] / daily, 14)}")
    if monthly:
        lines.append(f"  This month: ${s['month']:.4f} of ${monthly:.2f}  {_bar(s['month'] / monthly, 14)}")
    lines.append(f"  Fable today: {s['fable_today']} of {budget.get('fable_calls_per_day', '-')} calls")
    return "\n".join(lines)
