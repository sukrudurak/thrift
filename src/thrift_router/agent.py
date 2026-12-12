"""
agent.py - Thrift Agent: a cost coach (roadmap item 16).

You give it a goal ("cut my costs") and it takes the steps with Thrift's own tested features:

  1. audit        the free, offline audit of your project
  2. choose       pick the most promising model-choice finding (a cheap model helps decide)
  3. draft        write an editable benchmark for it (offline)
  4. test         when your real examples are in place, run the benchmark within your budget
  5. report       "Tested on 12 of your examples: 40% cheaper and just as good. Save this rule?"

Rules it follows:
- It only uses Thrift's existing commands; every step can still be run by hand.
- It must not waste what it saves: its own thinking uses the cheapest model, with its own small
  budget and a step limit, and that cost is in the report.
- It always asks before changing anything (saving a rule); without someone to ask, it only
  prints the command.
- Budget caps, "insufficient evidence", safe resume and Claude-only all apply as usual.
"""

import json
import re
from pathlib import Path

from . import ledger

MAX_STEPS = 6
THINK_BUDGET = 0.05


def _think(t, op, prompt, say):
    """One small decision by the cheapest model. Returns its text, or None if it couldn't decide."""
    line = next((ln for ln in ("haiku", "sonnet") if ln in t.models), None)
    if not line:
        return None
    try:
        text, _ = t._call(op, t._chosen_rung(line), 200, "You are a careful cost coach. Reply with JSON only.",
                          [{"role": "user", "content": prompt}], "agent", 1, "agent")
        return text
    except Exception as err:  # the agent's thinking is optional; the plain rule decides instead
        say(f"   (the cheap model couldn't help: {type(err).__name__}; using Thrift's plain rule)")
        return None


def choose(t, op, findings, say, ready=None):
    """The finding to test first. ready(finding) -> bool says whether its benchmark already has your
    examples. The cheap model may only choose among ready findings, so it can never pick one that would
    stop for examples; with fewer than two ready findings the choice is made locally, with no call."""
    options = [f for f in findings if f.get("check") == 2][:3]
    if not options:
        return None, "no model-choice finding to test"
    if ready is not None:
        usable = [f for f in options if ready(f)]
        if not usable:
            return options[0], "the highest-scoring model-choice finding (chosen without a model call, because " \
                               "no benchmark has your examples yet)"
        if len(usable) == 1:
            return usable[0], "the only finding whose benchmark already has your examples (no model call)"
        options = usable
    if len(options) == 1:
        return options[0], "the only model-choice finding"
    listing = "\n".join(f"- {f['id']}: {f['issue']} at {f['where']} ({f['evidence'][:160]})" for f in options)
    text = _think(t, op, "Which finding should be tested first to cut costs without lowering quality? Prefer work "
                         "that repeats often and has checkable output.\n" + listing +
                         '\nReply as {"pick": "F-...", "why": "one sentence"}.', say)
    if text:
        m = re.search(r"\{.*\}", text, re.S)
        try:
            data = json.loads(m.group(0)) if m else {}
        except ValueError:
            data = {}
        pick = next((f for f in options if f["id"] == data.get("pick")), None)
        if pick:
            return pick, data.get("why") or "chosen by the cheap model"
    return options[0], "the highest-scoring model-choice finding"


def _ready(project, finding):
    """A drafted benchmark for this finding that already has your real examples."""
    from .audit import draft
    from .benchmark import load_spec
    bench = Path(project) / f"thrift-bench-{finding['id'].lower()}" / "bench.json"
    if not bench.exists():
        return False
    try:
        left, base = draft.still_placeholder(load_spec(str(bench)))
    except (OSError, ValueError):
        return False
    return not left and not base


@ledger.pinned_to(lambda t, *a, **k: getattr(t, "ledger_name", None))
def run(t, goal, project=".", budget_usd=1.0, think_usd=THINK_BUDGET, max_steps=MAX_STEPS, ask=None,
        demo=False, say=print):
    """Work towards the goal. ask(question) -> bool is used before any change; None means don't change anything."""
    from .audit import draft
    from .audit.report import run_audit, write_report
    from .benchmark import load_spec, run_benchmark, save_rule
    project = Path(project).resolve()
    op = t._start_op("agent", cap_usd=think_usd, goal=goal)
    steps, out = 0, {"goal": goal, "steps": [], "stopped": None}

    def step(name, detail):
        nonlocal steps
        steps += 1
        out["steps"].append({"step": name, "detail": detail})
        say(f"🧭 {steps}. {name}: {detail}")
        return steps < max_steps

    say(f"🎯 Goal: {goal}")
    data = run_audit(project, do_measure=False, on_event=lambda m: None)
    run_dir, _ = write_report(data)
    model_findings = [f for f in data["findings"] if f.get("check") == 2]
    if not step("audit", f"{len(data['findings'])} finding(s), {len(model_findings)} about model choice "
                         f"(report: {run_dir / 'report.md'})"):
        return _finish(out, op, "step limit reached")
    # check locally first: the cheap model may only choose among benchmarks that could actually run
    pick, why = choose(t, op, data["findings"], say, ready=None if demo else (lambda f: _ready(project, f)))
    if not pick:
        quick = [f for f in data["findings"] if f.get("risk") == "none"][:3]
        tips = "; ".join(f"{f['issue']} ({f['fix']})" for f in quick) or "no waste found"
        step("choose", f"nothing to benchmark. No-risk fixes to make by hand: {tips}")
        return _finish(out, op, "no model-choice finding")
    if not step("choose", f"{pick['id']} {pick['issue']} at {pick['where']}: {why}"):
        return _finish(out, op, "step limit reached")
    folder = project / f"thrift-bench-{pick['id'].lower()}"
    if not (folder / "bench.json").exists():
        draft.write(pick, folder)
        if not step("draft", f"wrote an editable benchmark in {folder}"):
            return _finish(out, op, "step limit reached")
    spec = load_spec(str(folder / "bench.json"))
    left, base = draft.still_placeholder(spec)
    if (left or base) and not demo:
        step("waiting for you", f"put 5-10 real examples with their right answers in {folder / 'inputs.jsonl'}"
                                + (" and set the baseline model in bench.json" if base else "")
                                + ", then run this agent again. Nothing was spent on a test.")
        return _finish(out, op, "needs your examples")
    report, run_folder = run_benchmark(spec, demo=demo, thrift=t, max_usd=budget_usd, out=folder / "results",
                                       on_event=lambda m: None, resume=(folder / "results" / "progress.jsonl").exists())
    rec = report["recommendation"]
    out["benchmark"] = {"folder": str(run_folder), "recommendation": rec, "demo": report["demo"]}
    if not step("test", f"ran the benchmark on {report['sample_size']} shared example(s) "
                        f"(report: {run_folder / 'benchmark.md'})"):
        return _finish(out, op, "step limit reached")
    strategy = rec.get("strategy")
    if not strategy or rec.get("status") == "insufficient_evidence":
        step("report", rec["why"])
        return _finish(out, op, "no rule to save")
    cmp_ = report["comparison"]
    v, b = cmp_[strategy], cmp_.get("baseline")
    claim = f"Tested on {v['attempted']} of your examples: {strategy} passed {v['accepted']}"
    if b and b.get("cost_per_accepted_usd") and v.get("cost_per_accepted_usd") is not None and strategy != "baseline":
        cut = 1 - v["cost_per_accepted_usd"] / b["cost_per_accepted_usd"]
        claim += (f", {cut:.0%} cheaper per accepted result than your current setup" if cut > 0
                  else ", but not cheaper than your current setup")
    if report["demo"]:
        claim += " (SIMULATED answers: not real evidence)"
    step("report", claim + ".")
    out["claim"] = claim
    if strategy == "baseline":
        return _finish(out, op, "keep your current setup")
    name = re.sub(r"[^a-z0-9]+", "-", pick["issue"].lower()).strip("-")[:30] or "rule"
    if ask and ask(f"Save {strategy} as the workload rule '{name}'?"):
        save_rule(name, report, spec, strategy)
        step("saved", f"workload rule '{name}' (use it with workload=\"{name}\"; check it later with "
                      "thrift-router rules)")
        return _finish(out, op, "rule saved")
    out["suggested"] = f"thrift-router benchmark --spec {folder / 'bench.json'} --save-rule {name} --strategy {strategy}"
    say(f"   To save it yourself: {out['suggested']}")
    return _finish(out, op, "waiting for your decision")


def _finish(out, op, why):
    out["stopped"] = why
    out["agent_cost_usd"] = op.cost_known
    out["agent_calls"] = len(op.calls)
    return out


def summary(out):
    cost = f"${out['agent_cost_usd']:.4f}"
    return (f"🏁 {out['stopped']}. The agent's own thinking: {out['agent_calls']} call(s), {cost} "
            "(kept apart from the benchmark's cost).")
