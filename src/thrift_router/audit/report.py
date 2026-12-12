"""
report.py - runs the whole audit and writes the report.

Output (in ~/.thrift-router/audits/<project>/<time>/):
  report.md / report.html   the report
  data.json                 all numbers (used for before -> after next time)
  phase2-prompt.md          a ready prompt for Claude Code to apply the fixes you tick
"""

import json
import re
import time
from datetime import datetime
from pathlib import Path

from .. import paths
from .. import ledger as _ledger_mod
from ..files import markdown_to_html
from . import finding, measure, scan, sessions, setup

RISK_ORDER = {"none": 0, "low": 1, "needs a test": 2}
CHECK_NAMES = {
    1: "Hidden per-call overhead", 2: "Model choice", 3: "Prompt caching", 4: "Images and files",
    5: "One call per item", 6: "Rework (no content-hash cache)", 7: "Output waste",
    8: "Paid generation settings", 9: "Loops without a ceiling", 10: "Missing logging", 11: "Session habits",
}


def _slug(project):
    return re.sub(r"[^A-Za-z0-9_-]", "_", Path(project).resolve().name) or "project"


@_ledger_mod.pinned_to(lambda *a, **k: _ledger_mod.LIVE_LEDGER)  # test calls are always real: the live ledger
def run_audit(project=".", do_measure=True, measure_model=None, cap_usd=0.10, on_event=print,
              allow_uncapped=False):
    project = Path(project).resolve()
    started = time.time()
    why = []
    on_event(f"🔎 Auditing {project}")

    files = scan.list_files(project)
    on_event(f"   {len(files)} code files found")

    # A) Claude Code setup
    inv = setup.inventory(project, files)
    plan, plan_reason = measure.plan_type(project)
    why.append(f"**Plan type: {plan}.** {plan_reason} The audit decided this from your environment instead of "
               "asking, and reports savings in tokens (and in money where the API reports a cost).")
    cli = measure.cli_info()
    headless = measure.find_headless(project, files)
    meas = None
    if not cli:
        why.append("**No `claude` command found**, so the real per-call overhead could not be measured. "
                   "The setup sizes in this report are estimates (about 4 characters per token).")
    elif not do_measure:
        why.append("**Measurement skipped** because you used `--no-measure`. Setup sizes are estimates.")
    elif "--max-budget-usd" not in cli["flags"] and not allow_uncapped:
        why.append("**Measurement skipped**: your Claude Code version has no `--max-budget-usd` flag, so the "
                   "test calls could not be capped. Run with `--allow-uncapped` if you accept that, or update "
                   "Claude Code. Setup sizes are estimates.")
    else:
        capped = "--max-budget-usd" in cli["flags"]
        reservation = None
        if plan == "api":
            from ..accounting import Budget, Operation
            from .. import ledger as _ledger
            budget = Budget(paths.load_config(), _ledger)
            op = Operation("audit_measure")
            if capped:
                reservation = (budget, budget.reserve(op, round(cap_usd * 4, 6),
                                                      f"4 claude -p test calls capped at ${cap_usd:.2f} each"), op)
            elif budget.has_limits() and budget.strict:
                raise SystemExit("Stopped before spending: a strict budget is set and the test calls can't be capped "
                                 "on this Claude Code version. Use --no-measure.")
        on_event(f"📏 Measuring 4 tiny `claude -p` calls ({cli['version']})"
                 + (f"; each is capped at ${cap_usd:.2f}" if capped else "; NOT capped (--allow-uncapped)"))
        meas = measure.measure(project, cli, measure_model, cap_usd)
        if reservation:
            budget, res_id, op = reservation
            reported = [r.get("cost_usd") for r in meas["baseline"] + meas["minimal"]]
            if any(c is None for c in reported):
                budget.settle(res_id, "unknown")
            else:
                from .. import ledger as _ledger
                from ..accounting import locked
                with locked():
                    budget.settle(res_id, "settled", round(sum(reported), 6))
                    _ledger.write({"kind": "call", "op_id": op.op_id, "call_id": f"call_{res_id[4:]}",
                                   "role": "audit", "model_id": ",".join(sorted({m for r in meas["baseline"]
                                                                                 for m in r.get("models", [])})) or "?",
                                   "model_name": "Claude Code (audit test)", "line": "claude-code",
                                   "cost_usd": round(sum(reported), 6),
                                   "cost_source": "provider-reported by Claude Code (total_cost_usd)",
                                   "input_tokens": sum(r.get("total_input", 0) for r in meas["baseline"] + meas["minimal"]),
                                   "output_tokens": sum(r.get("output_tokens", 0) for r in meas["baseline"] + meas["minimal"])})
        cost_note = (f"Claude Code reported ${meas['test_cost_usd']:.4f} for them"
                     + (" (on a subscription this is usage, not money charged)" if plan == "subscription" else "")
                     if meas.get("test_cost_usd") is not None else "Their cost was not reported")
        why.append("**Measured with 4 tiny real calls** (\"Reply with ok\"): one way of running Claude Code compared "
                   "with a stripped-down one. The difference shows what your setup adds to a small call in this "
                   f"configuration; it does not prove how much can safely be removed from every session. {cost_note}.")
        why.append("**Each test ran twice**, because the first call usually writes the cache "
                   "(cache_creation) and the second reads it (cache_read). One call alone is misleading.")
        why.append("**The minimal test ran in an empty temporary folder** with "
                   f"{', '.join('`' + f + '`' for f in meas['minimal_flags'])}, so nothing from your setup "
                   "was loaded. The difference between the two numbers is what your setup adds to a small call in this configuration.")
        if meas["missing_flags"]:
            why.append(f"Your Claude Code version doesn't have {', '.join(meas['missing_flags'])}, "
                       "so those were left out of the minimal test (checked with `claude --help` first).")
        why += meas["notes"]
        if measure_model:
            why.append(f"The tests used `--model {measure_model}` because you asked for it.")
        else:
            why.append("The tests used your normal default model, so the numbers match what you really pay.")

    findings = list(inv["findings"])
    answers = {}

    # B) model calls in the code
    sites = scan.scan_calls(project, files)
    code_findings, code_answers = scan.check_sites(sites)
    findings += code_findings
    answers.update(code_answers)
    logs = scan.spend_from_logs(project)
    if logs["ranked"]:
        why.append(f"**Real spend** comes from your own log files ({', '.join(logs['files'][:3])}).")
    elif sites:
        why.append("**No usage logs were found**, so savings for code calls are estimates from the code, "
                   "and are labelled as estimates.")

    # check 1 with the measurement
    if meas and meas.get("overhead_tokens") is not None:
        over, base = meas["overhead_tokens"], meas["baseline_tokens"]
        share = over / base if base else 0
        where = ", ".join(h["where"] for h in headless[:4]) or "every Claude Code request in this project"
        if over > 2000:
            findings.append(finding(
                "Large fixed context on small calls", where,
                f"a tiny test call used {base:,} input tokens in your setup vs {meas['minimal_tokens']:,} in a "
                f"stripped-down configuration ({over:,} more, {share:.0%})",
                "For scripts: add the minimal flags (" + " ".join(meas["minimal_flags"]) + ") or `--bare`, "
                "plus only the tools the script needs. For daily use: trim the items in the setup table.",
                f"up to ~{over:,} input tokens per small call, if your scripts don't need what's loaded",
                min(90, int(share * 100)), "low" if headless else "none",
                "This is the difference between two configurations on a tiny prompt. It shows what your setup adds; "
                "it doesn't prove that all of it can be removed, because some of it may be needed.", check=1,
                confidence="high", next_test="Run one real script call with the minimal flags plus only the tools "
                "it needs and check the result is still correct.",
                missing="how many headless calls run per day"))
        state, text = answers.get(1, ("not found", ""))
        answers[1] = ("found" if over > 2000 or state == "found" else "not found",
                      f"Measured: {base:,} tokens per call in your setup, {meas['minimal_tokens']:,} minimal "
                      f"({over:,} extra). {text}")
    elif 1 in answers and not sites:
        answers[1] = ("can't tell", "Not measured and no SDK calls found.")

    # session habits
    sess = sessions.read_sessions(project)
    sess_findings, answers[11], tokens_by_model = sessions.check_sessions(sess)
    findings += sess_findings
    if inv["mcp_servers"] and len(inv["mcp_servers"]) >= 5:
        answers[11] = ("found", answers[11][1] + f" {len(inv['mcp_servers'])} MCP servers always on.")
    why.append("**Session habits** use only numbers from Claude Code's session logs (models, token counts, "
               "compactions). No conversation text is read into the report.")
    why.append("**Nothing in your project was changed.** Skills, plugins and MCP servers are only suggested "
               "for removal; the audit never turns anything off.")

    findings = _merge(findings)
    try:  # Thrift playbook: what it would cost per question, in full and with retrieval
        from .. import playbook
        if playbook.enabled():
            c = playbook.cost_estimate(playbook.folder())
            why.append(f"**Thrift playbook:** {c['notes']} note(s). Loaded in full it would add ~{c['full_tokens']:,} "
                       f"tokens to every question; with retrieval (the index plus a few matching notes) about "
                       f"~{c['retrieved_tokens']:,}. Estimates at about 4 characters per token.")
            lines = playbook.index_lines(playbook.folder())
            if lines > playbook.INDEX_LIMIT:
                findings.append(finding(
                    "Playbook index over 200 lines", str(playbook.folder() / "index.md"), f"{lines} lines",
                    "Shorten the one-line summaries or merge notes; the index is sent with every matching request.",
                    f"~{(lines - playbook.INDEX_LIMIT) * 15:,} tokens per matching request (estimate)", 15, "none",
                    "Thrift always sends the whole index with the notes it picks.", check=1, confidence="high"))
    except Exception:
        pass
    findings.sort(key=lambda f: (RISK_ORDER.get(f["risk"], 3), -f["score"]))
    from .draft import with_ids
    with_ids(findings)  # stable ids: `thrift-router benchmark draft ID` builds a benchmark from one
    data = {"project": str(project), "time": datetime.now().isoformat(timespec="seconds"),
            "seconds": round(time.time() - started, 1), "plan": plan, "cli": cli, "measurement": meas,
            "headless": headless, "setup": {k: v for k, v in inv.items() if k != "findings"},
            "calls": sites, "spend_logs": logs, "sessions": {"count": len(sess), "tokens_by_model": tokens_by_model},
            "answers": {str(k): v for k, v in sorted(answers.items())}, "findings": findings, "why": why}
    return data


def _merge(findings):
    """One row per kind of problem: the same issue at several places becomes one row."""
    merged = {}
    for f in findings:
        key = (f["issue"], f["risk"], f["fix"], f.get("confidence"))
        if key not in merged:
            merged[key] = dict(f, places=[f["where"]], evidences=[f["evidence"]])
        else:
            m = merged[key]
            m["places"].append(f["where"])
            m["evidences"].append(f["evidence"])
            m["score"] = max(m["score"], f["score"])
    out = []
    for m in merged.values():
        n = len(m["places"])
        if n > 1:
            m["where"] = ", ".join(m["places"])
            m["evidence"] = m["evidences"][0] + (f" (and {n - 1} more place{'s' if n > 2 else ''})")
            m["score"] = min(100, m["score"] + 5 * (n - 1))
        del m["places"], m["evidences"]
        out.append(m)
    return out


# ------------------------------------------------------------------ writing

def _previous(folder):
    runs = sorted(p for p in folder.glob("*/data.json"))
    return json.loads(runs[-1].read_text()) if runs else None


def _metrics(d):
    m = d.get("measurement") or {}
    setup_tokens = sum(r["tokens"] or 0 for r in d["setup"]["ranked"])
    return {"Measured tokens per call": m.get("baseline_tokens"),
            "Minimal tokens per call": m.get("minimal_tokens"),
            "Estimated setup tokens": setup_tokens,
            "Skills loaded": sum(1 for i in d["setup"]["items"] if i["kind"] == "skill"),
            "MCP servers": len(d["setup"]["mcp_servers"]),
            "Model call sites": len(d["calls"]),
            "Findings": len(d["findings"])}


def _table(rows, headers):
    clean = lambda v: str(v if v is not None else "-").replace("|", "\\|").replace("\n", " ")
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(clean(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def to_markdown(d, previous=None):
    L = [f"# 🪙 Thrift audit: {Path(d['project']).name}", "",
         f"{d['time']} · plan: **{d['plan']}** · {len(d['calls'])} model call site(s) · "
         f"{len(d['findings'])} finding(s) · took {d['seconds']}s", "",
         "The audit reads and parses your files; it does not run your code. It recognises supported call "
         "patterns and can miss calls behind your own wrappers, dynamic code or files outside its limits.", ""]

    L += ["## 💡 Findings (no-risk fixes first, then biggest saving)", ""]
    if d["findings"]:
        rows = [(i, f.get("id", "-"), ("🔬 " if f.get("kind") == "investigate" else "") + f["issue"], f["where"],
                 f["evidence"], f.get("confidence", "-"), f["fix"], f["saving"], f["risk"], f.get("next_test", "-"))
                for i, f in enumerate(d["findings"], 1)]
        L += [_table(rows, ["#", "Id", "Issue", "Where", "Evidence", "Confidence", "Fix", "Potential impact",
                            "Risk to quality", "Next test"]), ""]
        if any(f.get("check") == 2 for f in d["findings"]):
            L += ["**Model-choice findings can become a benchmark:** `thrift-router benchmark draft ID` writes an "
                  "editable draft (offline, nothing spent).", ""]
        L += ["🔬 = worth investigating: the saving is a hypothesis until the next test confirms it.", "",
              "**Confidence**: high = seen in the call itself; medium = followed to a constant or a clear pattern; "
              "low = a file-level clue, a wrapper or a variable the audit can't follow.", "",
              "**Why each one matters, and what the source code can't tell**", ""]
        L += [f"{i}. **{f['issue']}**: {f['why']}" + (f" *Runtime data missing: {f['missing']}.*"
                                                       if f.get("missing", "-") != "-" else "")
              for i, f in enumerate(d["findings"], 1)] + [""]
    else:
        L += ["No waste found. 🎉", ""]

    L += ["## ✅ The 11 checks", ""]
    L += [_table([(n, CHECK_NAMES[n], *d["answers"].get(str(n), ("can't tell", "-"))) for n in range(1, 12)],
                 ["#", "Check", "Answer", "Evidence"]), ""]

    m = d.get("measurement")
    L += ["## 📏 Measured fixed cost (`claude -p`)", ""]
    if m:
        rows = []
        for kind in ("baseline", "minimal"):
            for i, r in enumerate(m[kind], 1):
                if r.get("error"):
                    rows.append((f"{kind} {i}", "error: " + r["error"], "", "", "", ""))
                else:
                    rows.append((f"{kind} {i}", f"{r['total_input']:,}", f"{r['input_tokens']:,}",
                                 f"{r['cache_creation_input_tokens']:,}", f"{r['cache_read_input_tokens']:,}",
                                 f"${r['cost_usd']:.4f}" if r.get("cost_usd") is not None else "-"))
        L += [_table(rows, ["Call", "Total input", "input", "cache_creation", "cache_read", "Cost"]), ""]
    else:
        L += ["Not measured (see below why).", ""]

    L += ["## 🧱 What loads before you type (estimated)", ""]
    L += [_table([(r["what"], f"~{r['tokens']:,}" if r["tokens"] else "not countable without connecting")
                  for r in d["setup"]["ranked"]], ["Item", "Tokens"]), ""]
    if d["setup"]["default_model_setting"]:
        L += [f"Default model in your settings: `{d['setup']['default_model_setting']}`", ""]

    L += ["## 🤖 Model calls in the code", ""]
    if d["calls"]:
        rows = [(c["where"], c["provider"], c["model"] or ("from a variable" if c["model_from_variable"] else "not set"),
                 c["max_tokens"] or "-", "yes" if c["cache"] else "no", "yes" if c["in_loop"] else "no",
                 "yes" if c["usage_logged"] else "no") for c in d["calls"]]
        L += [_table(rows, ["Where", "API", "Model", "max_tokens", "Cached", "In a loop", "Usage logged"]), ""]
    else:
        L += ["No model or paid generation calls found.", ""]
    if d["headless"]:
        L += ["**Headless Claude Code use:**", ""] + [f"- `{h['where']}`: `{h['line']}`" for h in d["headless"]] + [""]

    L += ["## 💷 Real spend by step", ""]
    if d["spend_logs"]["ranked"]:
        L += [_table([(r["step"], r["calls"], f"{r['tokens']:,}", f"${r['cost_usd']:.4f}")
                      for r in d["spend_logs"]["ranked"][:15]], ["Step · model", "Calls", "Tokens", "Cost"]), ""]
    else:
        L += ["No usage logs found in the project, so spend per step is **estimated from the code**.", ""]
    if d["sessions"]["tokens_by_model"]:
        L += ["**Claude Code sessions (last 30 days), tokens by model:**", ""]
        L += [f"- {model}: {tokens:,}" for model, tokens in d["sessions"]["tokens_by_model"].items()] + [""]

    if previous:
        before, after = _metrics(previous), _metrics(d)
        L += [f"## 🔁 Before → after (compared with {previous['time']})", ""]
        L += [_table([(k, before[k] if before[k] is not None else "-", after[k] if after[k] is not None else "-")
                      for k in before], ["Measure", "Before", "After"]), ""]

    L += ["## 🧭 Why the audit did it this way", ""] + [f"- {w}" for w in d["why"]] + [""]
    L += ["## ▶️ Phase 2", "",
          "Nothing has been changed. Open `phase2-prompt.md`, tick the fixes you approve and give it to "
          "Claude Code in this project. Before moving a step to a cheaper model, test it with "
          "`thrift-router compare`. Afterwards, run `thrift-router audit` again to see before → after.", ""]
    return "\n".join(L)


def phase2_prompt(d):
    L = ["# Phase 2: apply the approved Thrift audit fixes", "",
         "Tick the fixes you approve ([x]). Then give this whole file to Claude Code in this project.", ""]
    for i, f in enumerate(d["findings"], 1):
        L.append(f"- [ ] {i}. **{f['issue']}** at `{f['where']}`: {f['fix']} (risk: {f['risk']})")
    L += ["", "## Rules", "",
          "- Apply only the ticked fixes, one at a time, keeping behaviour the same.",
          "- Before moving any step to a cheaper model, run the current and the cheaper model on 5-10 real "
          "inputs from this project, including hard ones (`thrift-router compare --inputs FILE --models "
          "CURRENT,CHEAPER`), and show me the comparison. If the cheaper model gets a case wrong that "
          "matters, keep the current model for that step.",
          "- Never remove or disable skills, plugins or MCP servers yourself; tell me what to change.",
          "- Never print API keys or tokens.",
          "- After the fixes, run `thrift-router audit` again and give me the before → after numbers.",
          "- Reply in the language I write to you in."]
    return "\n".join(L) + "\n"


def write_report(d, out_dir=None):
    folder = paths.data_dir() / "audits" / _slug(d["project"])
    previous = _previous(folder) if folder.exists() else None
    run_dir = folder / datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    md = to_markdown(d, previous)
    (run_dir / "report.md").write_text(md, encoding="utf-8")
    (run_dir / "report.html").write_text(markdown_to_html(md, "Thrift audit"), encoding="utf-8")
    (run_dir / "data.json").write_text(json.dumps(d, indent=2, default=str), encoding="utf-8")
    (run_dir / "phase2-prompt.md").write_text(phase2_prompt(d), encoding="utf-8")
    if out_dir:
        target = Path(out_dir)
        target.mkdir(parents=True, exist_ok=True)
        for name in ("report.md", "report.html", "phase2-prompt.md"):
            (target / name).write_text((run_dir / name).read_text(encoding="utf-8"), encoding="utf-8")
    return run_dir, previous


def summary_text(d, run_dir):
    lines = ["", f"📋 {len(d['findings'])} finding(s), sorted: no-risk fixes first, then biggest saving"]
    for i, f in enumerate(d["findings"][:8], 1):
        tag = "investigate" if f.get("kind") == "investigate" else f["risk"]
        lines.append(f"  {i}. {f.get('id', '')} [{tag} · {f.get('confidence', '-')} confidence] {f['issue']} - "
                     f"{f['where'][:55]}")
    if len(d["findings"]) > 8:
        lines.append(f"  ... and {len(d['findings']) - 8} more in the report")
    m = d.get("measurement")
    if m and m.get("baseline_tokens"):
        reported = (f"Claude Code reported ${m['test_cost_usd']:.4f} for the test calls"
                    if m.get("test_cost_usd") is not None else "test-call cost not reported")
        lines.append(f"\n📏 A small call: {m['baseline_tokens']:,} input tokens in your setup vs "
                     f"{m['minimal_tokens']:,} stripped down ({reported})")
    lines.append(f"\n📄 Report:  {run_dir / 'report.html'}")
    lines.append(f"   Phase 2: {run_dir / 'phase2-prompt.md'}")
    return "\n".join(lines)
