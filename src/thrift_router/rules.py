"""
rules.py - Did a saved rule deliver its saving? (roadmap item 9)

A rule saved from a benchmark keeps its evidence: the benchmark, the strategy, how many inputs
it passed and its cost per accepted result (plus the baseline's, when there was one). This
compares that prediction with what the rule has actually done since it was saved, using
Thrift's own ledger. Zero model calls.

  observed   what the ledger recorded: requests, how many passed their checks, money spent
  estimated  the saving against the baseline's benchmark cost; a calculation, not a measurement

With too few requests the answer is "insufficient evidence", never a verdict.
"""

from . import ledger, paths

MIN_REQUESTS = 10
COST_MARGIN = 1.25   # observed cost per passed result may be this much above the prediction
RATE_MARGIN = 0.10   # and the pass rate this much below it, before the rule counts as off track


def _rate(text):
    """'7/8 shared inputs' -> 0.875"""
    try:
        a, b = str(text).split()[0].split("/")
        return int(a) / int(b) if int(b) else None
    except (ValueError, IndexError):
        return None


def delivery(name, rule, entries=None, min_requests=MIN_REQUESTS):
    v = rule.get("validated") or {}
    since = v.get("saved_at")
    rows = [e for e in (ledger.read_all() if entries is None else entries)
            if e.get("kind") == "request" and e.get("workload") == name and (not since or e.get("time", "") >= since)]
    n = len(rows)
    passed = sum(1 for e in rows if e.get("status") == "verified")
    failed = sum(1 for e in rows if e.get("status") == "failed")
    known = [e["cost_usd"] for e in rows if e.get("cost_usd") is not None]
    spent = round(sum(known), 6)
    out = {"rule": name, "since": since, "benchmark": v.get("benchmark"), "strategy": v.get("strategy"),
           "demo_evidence": bool(v.get("demo")),
           "observed": {"requests": n, "passed_checks": passed, "failed": failed,
                        "other": n - passed - failed, "spent_usd": spent, "unknown_cost": n - len(known),
                        "pass_rate": round(passed / n, 3) if n else None,
                        "cost_per_passed_usd": round(spent / passed, 6) if passed and len(known) == n else None},
           "predicted": {"pass_rate": _rate(v.get("accepted")), "cost_per_passed_usd": v.get("cost_per_accepted_usd"),
                         "baseline_cost_per_passed_usd": v.get("baseline_cost_per_accepted_usd")}}
    o, p = out["observed"], out["predicted"]
    if n < min_requests:
        out["verdict"] = "insufficient evidence"
        out["why"] = f"{n} request(s) since the rule was saved; at least {min_requests} are needed to compare."
        return out
    problems = []
    if p["pass_rate"] is not None and o["pass_rate"] is not None and o["pass_rate"] < p["pass_rate"] - RATE_MARGIN:
        problems.append(f"passes its checks {o['pass_rate']:.0%} of the time, against {p['pass_rate']:.0%} "
                        "in the benchmark")
    if p["cost_per_passed_usd"] and o["cost_per_passed_usd"] is not None \
            and o["cost_per_passed_usd"] > p["cost_per_passed_usd"] * COST_MARGIN:
        problems.append(f"costs ${o['cost_per_passed_usd']:.4f} per passed result, against "
                        f"${p['cost_per_passed_usd']:.4f} predicted")
    if o["cost_per_passed_usd"] is None:
        out["verdict"] = "insufficient evidence"
        out["why"] = ("no request passed its checks yet" if not passed else
                      f"{o['unknown_cost']} request(s) have an unknown cost, so cost per result can't be worked out")
        return out
    out["verdict"] = "below prediction" if problems else "on track"
    out["why"] = ("It " + "; it ".join(problems) + ".") if problems else \
        "Its pass rate and cost per passed result are within the benchmark's prediction."
    if p["baseline_cost_per_passed_usd"]:
        est = (p["baseline_cost_per_passed_usd"] - o["cost_per_passed_usd"]) * passed
        out["estimated_saving_usd"] = round(est, 6)
    return out


def all_rules(config=None):
    return (config or paths.load_config()).get("workloads") or {}


def to_text(d):
    o, p = d["observed"], d["predicted"]
    icon = {"on track": "✅", "below prediction": "⚠️", "insufficient evidence": "❔"}[d["verdict"]]
    lines = [f"{icon} {d['rule']}: {d['verdict']}"]
    if d.get("benchmark"):
        lines.append(f"   Evidence: benchmark '{d['benchmark']}', strategy {d['strategy']}"
                     + (" (SIMULATED answers: the prediction isn't real evidence)" if d["demo_evidence"] else ""))
    since = d["since"][:16].replace("T", " ") if d.get("since") else "the start of the ledger"
    lines.append(f"   Observed since {since}: {o['requests']} request(s), {o['passed_checks']} passed their checks, "
                 f"{o['failed']} failed, ${o['spent_usd']:.4f} spent"
                 + (f" (+{o['unknown_cost']} with unknown cost)" if o["unknown_cost"] else ""))
    if p["cost_per_passed_usd"] is not None or p["pass_rate"] is not None:
        rate = f"{p['pass_rate']:.0%}" if p["pass_rate"] is not None else "?"
        cost = f"${p['cost_per_passed_usd']:.4f}" if p["cost_per_passed_usd"] is not None else "?"
        got_rate = f"{o['pass_rate']:.0%}" if o["pass_rate"] is not None else "-"
        got_cost = f"${o['cost_per_passed_usd']:.4f}" if o["cost_per_passed_usd"] is not None else "-"
        lines.append(f"   Predicted: {rate} pass, {cost} per passed result · Observed: {got_rate}, {got_cost}")
    lines.append(f"   {d['why']}")
    if "estimated_saving_usd" in d:
        lines.append(f"   Estimated saving so far: ${d['estimated_saving_usd']:.4f} against the baseline's benchmark "
                     "cost (a calculation, not a measurement)")
    return "\n".join(lines)


def stamp(rule):
    """Called when a rule is saved: the time real use starts being compared from."""
    rule.setdefault("validated", {})["saved_at"] = ledger._now().isoformat(timespec="seconds")  # same clock as the ledger
    return rule
