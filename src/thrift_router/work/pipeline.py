"""pipeline.py - one request, start to finish, through Thrift Nexus (`thrift-router work start`).

  1. analyse the request (effort router, no model call)
  2. take only the relevant project knowledge from the wiki, within a token budget
  3. write a concise brief
  4. write a spec first when the work is complex
  5. choose the cheapest suitable provider, model line and effort
  6. the chosen executor does the work
  7. Thrift Verify checks it
  8. a second, independent opinion through Thrift Nexus only when it is justified (complex work in risky
     files, or the hardest tier), never by default
  9. one fix round when verification or the review found problems
 10. the wiki is updated, failures are noted for Thrift Retro, and a final report is saved

Every stage's overhead in tokens is measured from its own text and shown next to the executor's real
usage, so the extra cost of the process is visible. Nothing is sent to a second provider unless you
chose it. Zero model calls except the executor's run and the optional second opinion.
"""

import json
import re

from .. import paths
from . import brief as brief_mod
from . import common, executors, retro, route, spec, verify, wiki


def second_opinion(t, report, b, line, say=print, max_usd=0.5, root="."):
    """A Nexus run in solo mode on a different, stronger line: reviews the change as data, PASS or FAIL."""
    from .. import nexus
    root = common.project_root(root)
    diff = ""
    for f in report["changed_files"][:12]:
        _, d = common.git(["diff", (b.get("base") or "HEAD"), "--", f], root)
        diff += d[:6000]
    reviewer = "opus" if line != "opus" else "sonnet"
    goal = ("Review this change against the brief. Reply only with JSON: {\"verdict\": \"PASS\" or \"FAIL\", "
            "\"problems\": [\"...\"]}. FAIL only for a real defect, a missed requirement or a broken behaviour.")
    req = common.as_data("brief", b["markdown"][:4000]) + "\n\n" + common.as_data("change (git diff)", diff or "(none)")
    w = nexus.run(t, goal, "solo", say=say, limits={"max_usd": max_usd, "models": [reviewer], "max_models": 1},
                  check_names=["json"], required=["json"], requirements=req)
    answer = ((w.get("result") or {}).get("answer")) or ""
    parsed = nexus.parse_review(answer)
    return {"run_id": w["run_id"], "reviewer": reviewer, "status": w["status"], **parsed}


def start(request, project=".", t=None, executor=None, config=None, proof=None, say=print, second="auto",
          fix_rounds=1, executor_name=None):
    config = config if config is not None else paths.load_config()
    root = common.project_root(project)
    stages = {}
    a = route.analyse(request)
    stages["route"] = {"tier": a["tier"], "line": a["line"], "effort": a["effort"], "overhead_tokens": 0}
    say(route.to_text(a, route.estimate(t, a)))
    knowledge, kinfo = wiki.retrieve(root, request)
    stages["knowledge"] = {"sections": [k for k, _ in knowledge], "overhead_tokens": kinfo.get("used_tokens", 0),
                           "full_wiki_tokens": kinfo.get("full_tokens", 0), "flagged": kinfo.get("flagged", [])}
    if knowledge:
        say(f"📚 {len(knowledge)} wiki section(s), about {kinfo['used_tokens']:,} tokens "
            f"(the whole wiki would be {kinfo['full_tokens']:,})")
    b = brief_mod.build(request, root, proof=proof, extra_context=knowledge)
    stages["brief"] = {"id": b["id"], "overhead_tokens": b["tokens"] - kinfo.get("used_tokens", 0)}
    text = b["markdown"]
    if route.needs_spec(a) and common.settings(config)["enabled"].get("spec"):
        s = spec.build(request, root)
        stages["spec"] = {"name": s["name"], "version": s["version"], "overhead_tokens": s["tokens"]}
        say(f"🗺 Spec {s['name']} v{s['version']} saved in {common.settings(config)['spec_dir']}")
        text += "\n\nPlan to follow (build in this order):\n" + "\n".join(
            f"{st['n']}. {st['what']}" for st in s["stages"])
        stages["spec"]["overhead_tokens"] = common.tokens("\n".join(st["what"] for st in s["stages"]))
    ex = executor or executors.make(config, executor_name)
    say(f"🔧 {ex.name} works on it ({a['line']} at {a['effort']} effort)")
    op = executors.start_op("work", request=request[:120], tier=a["tier"])
    result = ex.run(text, root, a["line"], a["effort"], common.settings(config)["queue"]["task_timeout_seconds"], op)
    usage = sum((result.get("usage") or {}).values())
    unknown = bool(result.get("unknown"))
    report = verify.run(root, b, proof=proof, source="user", config=config)
    say(f"🔎 {report['status']}: {report['why']}")
    review = None
    risky = [f for f in report["changed_files"] if re.search(r"(auth|secur|payment|billing|ledger|account|crypt|"
                                                              r"migrat|schema)", f, re.I)]
    want = second == "always" or (second == "auto" and route.needs_second_opinion(a, risky))
    if want and t is not None and report["status"] in ("VERIFIED", "PARTIALLY IMPLEMENTED"):
        review = second_opinion(t, report, b, a["line"], say, root=root)
        say(f"🧑‍⚖️ second opinion ({review['reviewer']} via Nexus): " +
            (review["verdict"] if review.get("verdict") in ("PASS", "FAIL") else "no usable verdict, so it changes nothing"))
    elif want and t is None:
        review = {"verdict": "skipped", "problems": [], "why": "no Thrift backend for Nexus was given"}
    rounds = 0
    while rounds < fix_rounds and (report["status"] in ("FAILED", "PARTIALLY IMPLEMENTED") or
                                   (review and review.get("verdict") == "FAIL")):
        rounds += 1
        problems = report["why"] + ("\nReview: " + "; ".join(review.get("problems", [])) if review and
                                    review.get("verdict") == "FAIL" else "")
        say(f"🔁 fix round {rounds}: {problems[:160]}")
        fix = ex.run(text + "\n\n" + common.as_data("what the checks found", problems[:1500]), root, a["line"],
                     a["effort"], common.settings(config)["queue"]["task_timeout_seconds"], op)
        usage += sum((fix.get("usage") or {}).values())
        unknown = unknown or bool(fix.get("unknown"))
        report = verify.run(root, b, proof=proof, source="user", config=config)
        say(f"🔎 {report['status']}: {report['why']}")
        if review and review.get("verdict") == "FAIL" and t is not None and report["status"] == "VERIFIED":
            review = second_opinion(t, report, b, a["line"], say, root=root)
    if report["status"] == "VERIFIED" and (not review or review.get("verdict") != "FAIL"):
        if wiki.exists(root):
            wiki.record(root, "feature", b["goal"][:80], f"Verified by Thrift ({report['id']}).",
                        report["changed_files"][:8])
    else:
        retro.observe(root, "work start", report["why"] + "\n" + "\n".join(e["tail"][-400:] for e in report["commands"]),
                      report["changed_files"][:5])
    overhead = sum(v.get("overhead_tokens", 0) for v in stages.values())
    final = {"at": common.now(), "request": request, "status": report["status"], "why": report["why"],
             "verify_id": report["id"], "second_opinion": review, "fix_rounds": rounds, "stages": stages,
             "executor": ex.name, "executor_tokens": usage, "executor_usage_unknown": unknown,
             "overhead_tokens": overhead, "changed_files": report["changed_files"]}
    common.write_json(common.state_dir(root) / "pipeline" / f"{b['id']}.json", final)
    common.audit(root, "pipeline", report["status"], brief=b["id"], overhead=overhead, executor_tokens=usage)
    say(f"📋 {report['status']} · Thrift's own overhead about {overhead:,} tokens (estimate) · "
        f"executor {'usage unknown' if unknown and not usage else f'{usage:,} tokens'}")
    return final


def status(project="."):
    """Everything the dashboard's Work tab shows, read from saved files. Zero model calls."""
    from . import parity, queue, retro as retro_mod, overnight
    root = common.project_root(project)
    d = common.state_dir(root)
    q = queue.Queue(root).summary()
    pipelines = sorted((d / "pipeline").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:10] \
        if (d / "pipeline").exists() else []
    from .. import ledger
    rows = [e for e in ledger.read_all(32) if e.get("kind") == "call" and e.get("role") == "work"] \
        if hasattr(ledger, "read_all") else []
    pipes = [common.read_json(p) for p in pipelines]
    # what the executors reported for this project's queue tasks and pipeline runs (the ledger holds the same calls)
    measured = sum(t.get("usage_tokens", 0) for t in q["tasks"]) + sum((p or {}).get("executor_tokens", 0) for p in pipes)
    unknown_runs = sum(t.get("usage_unknown_runs", 0) for t in q["tasks"]) + \
        sum(1 for p in pipes if (p or {}).get("executor_usage_unknown"))
    hist = parity.history(root)
    return {"project": str(root), "settings": common.settings(), "providers": executors.available(),
            "queue": {"counts": q["counts"], "tasks": q["tasks"][-30:], "runs": q["runs"], "running": q["running"],
                      "requested": q["requested"]},
            "verify": verify.latest(root, 8), "pipelines": pipes,
            "lessons": retro_mod.lessons(root), "observations": retro_mod.observations(root)[:10],
            "wiki": {"exists": wiki.exists(root), "sections": len(wiki.sections(root)) if wiki.exists(root) else 0,
                     "lint": wiki.lint(root) if wiki.exists(root) else None},
            "parity": hist[-10:], "release": common.read_json(d / "release" / "last.json"),
            "regress": common.read_json(d / "regress" / "last.json"),
            "overnight": overnight.reports(root)[:5], "tokens": {"measured": measured, "unknown_runs": unknown_runs,
                                                                  "runs": sum(t.get("attempts", 0) for t in q["tasks"]) + len(pipes),
                                                                  "ledger_work_calls_32_days": len(rows)},
            "audit": common.audit_history(root, 30)}


def dumps(x):
    return json.dumps(x, indent=2, default=str)
