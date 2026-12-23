"""
modelday.py - Model Day: release notes for your own prompts (roadmap item 11).

When a new Claude model appears, Thrift re-runs your saved workloads on it and gives a short
verdict, for example: "On the new model: 3 workloads got better, 1 got worse, cost went down 18%."

  check   (free) asks the Models API what's available and compares it with the last check
  run     (paid, capped) re-runs each saved rule's own benchmark: the rule's pinned route
          against the new model, with the usual fair-comparison rules (shared inputs,
          minimum cases, "insufficient evidence")

Pinned rules are never changed. The report suggests an update and you decide.
Re-running costs money (or subscription allowance), so it never spends past the Model Day budget.
"""

import json
import time
from pathlib import Path

from . import paths
from . import ledger

FILE = "model_day.json"


def _state_file():
    return paths.data_dir() / FILE


def _load():
    try:
        return json.loads(paths.read_text_shared(_state_file()))
    except (OSError, ValueError):
        return {}


def check(t):
    """New models since the last check. The first check only records what exists."""
    state = _load()
    current = {line: {"id": m["id"], "created_at": m.get("created_at")}
               for line, m in {**t.models, **t.unpriced_models}.items()  # a new model may have no price yet
               if m["id"] != line}  # Claude Code lists family names only, which never reveal a new model
    known = set(state.get("known_ids") or [])
    first = not known
    new = [] if first else [{"line": line, **m} for line, m in current.items() if m["id"] not in known]
    state.update({"known_ids": sorted(known | {m["id"] for m in current.values()}),
                  "last_check": time.time()})
    paths.atomic_write_text(_state_file(), json.dumps(state, indent=2))
    return {"first_check": first, "new": new, "models": current}


def _pinned(rule):
    return [step["model"] for step in rule.get("route", [])]


def upgrades(t, rules):
    """Newer models in the families your saved rules pin. Needs no saved state, so it works in CI."""
    out = {}
    for rule in rules.values():
        for mid in _pinned(rule):
            line = next((ln for ln in t.models if ln in mid), None)
            newest = t.models.get(line) if line else None
            if newest and newest["id"] == line:
                continue  # a family name ("haiku" via Claude Code), not a model id: it can't show a newer model
            if newest and newest["id"] != mid and newest["id"] not in out:
                out[newest["id"]] = {"line": line, "id": newest["id"], "created_at": newest.get("created_at")}
    return list(out.values())


def plan(rules, new_models):
    """Which saved rules to test on which new model. Rules without a benchmark file can't be re-run."""
    jobs, skipped = [], []
    for name, rule in rules.items():
        spec = (rule.get("validated") or {}).get("spec_path")
        if not spec or not Path(spec).exists():
            skipped.append((name, "no benchmark file recorded (save rules from a benchmark file to include them)"))
            continue
        for m in new_models:
            if m["id"] in _pinned(rule):
                continue
            jobs.append({"rule": name, "spec": spec, "current": _pinned(rule), "new": m["id"], "line": m["line"]})
    return jobs, skipped


def _verdict(cur, new):
    rc = cur["accepted"] / cur["attempted"] if cur["attempted"] else 0
    rn = new["accepted"] / new["attempted"] if new["attempted"] else 0
    cc, cn = cur.get("cost_per_accepted_usd"), new.get("cost_per_accepted_usd")
    what = "cheaper"
    if not cc and cur.get("subscription") and new.get("subscription"):  # $0 runs: compare allowance use instead
        cc, cn, what = cur.get("equiv_per_accepted_usd"), new.get("equiv_per_accepted_usd"), "allowance"
    if rn < rc - 1e-9:
        return "worse", f"passed {new['accepted']}/{new['attempted']} vs {cur['accepted']}/{cur['attempted']}"
    if rn > rc + 1e-9:
        return "better", f"passed {new['accepted']}/{new['attempted']} vs {cur['accepted']}/{cur['attempted']}"
    if cc is None or cn is None:  # unknown is not "the same": no change in cost or allowance is claimed
        return "same", ("same pass rate; " + ("allowance use" if what == "allowance" else "cost")
                        + " is unknown for at least one side, so no saving or extra cost is claimed")
    if cc and cn is not None:
        change = (cn - cc) / cc
        if what == "allowance":
            if change <= -0.05:
                return "better", (f"same pass rate, about {-change:.0%} less of your allowance per accepted result "
                                  "(estimated from API-equivalent cost)")
            if change >= 0.05:
                return "worse", (f"same pass rate, about {change:.0%} more of your allowance per accepted result "
                                 "(estimated from API-equivalent cost)")
            return "same", "same pass rate and about the same allowance use"
        if change <= -0.05:
            return "better", f"same pass rate, {-change:.0%} cheaper per accepted result"
        if change >= 0.05:
            return "worse", f"same pass rate, {change:.0%} dearer per accepted result"
    return "same", "same pass rate and about the same cost"


@ledger.pinned_to(lambda t, *a, **k: getattr(t, "ledger_name", None))
def run(t, rules, new_models, budget_usd, out_dir=None, on_event=print, demo=False):
    """Re-run each rule's benchmark on the new models, within budget_usd in total."""
    from .benchmark import load_spec, run_benchmark
    jobs, skipped = plan(rules, new_models)
    results, spent = [], 0.0
    out_root = Path(out_dir or paths.data_dir() / "model_day" / time.strftime("%Y%m%d-%H%M%S"))
    for i, job in enumerate(jobs):
        left = budget_usd - spent
        share = left / (len(jobs) - i)
        if share <= 0:
            results.append({**job, "verdict": "not run", "why": "the Model Day budget was used up"})
            continue
        spec = load_spec(job["spec"])
        current = "rule:" + ">".join(job["current"])
        spec["strategies"] = [current, job["new"]]
        spec.pop("baseline", None)
        report, _ = run_benchmark(spec, demo=demo, thrift=t, max_usd=share, out=out_root / job["rule"],
                                  on_event=lambda m: None, fresh=True)
        cost = sum(v.get("total_cost_usd") or 0 for v in report["strategies"].values()) + (report.get("judge_cost_usd") or 0)
        unknown = any(v.get("unknown_cost_items") for v in report["strategies"].values())
        if unknown:  # an unknown cost is never counted as $0: the whole share counts as spent
            cost = max(cost, share)
        spent += cost
        rec = report["recommendation"]
        if rec.get("status") == "insufficient_evidence" or report.get("stopped"):
            verdict, why = "insufficient evidence", report.get("stopped") or rec["why"]
        else:
            cmp_ = report["comparison"]
            verdict, why = _verdict(cmp_[current], cmp_[job["new"]])
            if job["new"] in (rec.get("disqualified") or []):
                verdict, why = "worse", "failed a critical check"
        results.append({**job, "verdict": verdict, "why": why, "cost_usd": round(cost, 6), "cost_complete": not unknown,
                        "current_cpa": report["comparison"][current].get("cost_per_accepted_usd"),
                        "new_cpa": report["comparison"][job["new"]].get("cost_per_accepted_usd"),
                        "report": str(out_root / job["rule"] / "benchmark.md"), "demo": report["demo"]})
        on_event(f"   {job['rule']} on {job['new']}: {verdict} ({why})")
    return {"results": results, "skipped": skipped, "spent_usd": round(spent, 6), "budget_usd": budget_usd}


def summary(r):
    res = [x for x in r["results"] if x["verdict"] in ("better", "worse", "same")]
    counts = {v: sum(1 for x in res if x["verdict"] == v) for v in ("better", "worse", "same")}
    pairs = [(x["current_cpa"], x["new_cpa"]) for x in res if x.get("current_cpa") and x.get("new_cpa") is not None]
    line = (f"On the new model: {counts['better']} workload(s) got better, {counts['worse']} got worse, "
            f"{counts['same']} stayed the same")
    if pairs:
        before, after = sum(a for a, _ in pairs), sum(b for _, b in pairs)
        change = (after - before) / before
        line += f", cost per accepted result went {'down' if change < 0 else 'up'} {abs(change):.0%}"
    lines = ["🗓️ Model Day" + ("  [DEMO: simulated answers]" if any(x.get("demo") for x in r["results"]) else ""),
             "   " + line + "."]
    for x in r["results"]:
        icon = {"better": "⬆️", "worse": "⬇️", "same": "➡️"}.get(x["verdict"], "❔")
        lines.append(f"   {icon} {x['rule']} on {x['new']}: {x['verdict']} ({x['why']})")
        if x["verdict"] == "better":
            lines.append(f"      To switch, re-run its benchmark and save: --save-rule {x['rule']} --strategy {x['new']}")
    for name, why in r["skipped"]:
        lines.append(f"   ⏭️ {name}: {why}")
    lines.append(f"   Spent ${r['spent_usd']:.4f} of the ${r['budget_usd']:.2f} Model Day budget. "
                 "No saved rule was changed.")
    return "\n".join(lines)


WORKFLOW = """# Thrift Model Day: checks for new Claude models every Monday and re-runs your saved workloads.
# Needs a repository secret ANTHROPIC_API_KEY. The run is capped by --budget.
name: Thrift Model Day
on:
  schedule:
    - cron: "17 6 * * 1"
  workflow_dispatch:
jobs:
  model-day:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install thrift-router
      - run: thrift-router model-day --run --budget 2
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
          THRIFT_HOME: .thrift   # a folder in this repository with your Thrift settings and benchmark files
"""
