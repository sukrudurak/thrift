"""The `thrift-router work` commands: one group for all fourteen capabilities."""

import argparse
import json
import sys

from . import (brief, common, deps, executors, guard, instructions, overnight, parity, pipeline, queue, regress,
               release, retro, route, spec, verify, wiki)

DESCRIPTION = """Thrift Work: plan, run, check and remember development work for less.
Nothing here makes a model call except `start`, `queue run` and `overnight run`, which use the executor
you chose (your Claude plan through Claude Code by default) within your limits."""


def _parser():
    p = argparse.ArgumentParser(prog="thrift-router work", description=DESCRIPTION)
    p.add_argument("--project", default=".", help="the project folder (default: here)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="everything at a glance: queue, checks, lessons, wiki, limits")
    s.add_argument("--json", action="store_true")
    st = sub.add_parser("settings", help="switch capabilities on or off and choose the executor")
    st.add_argument("--enable", action="append", default=[])
    st.add_argument("--disable", action="append", default=[])
    st.add_argument("--allow-program", action="append", default=[], help="allow a program in checks you write")
    st.add_argument("--executor", choices=["claude-code", "codex", "command", "demo"])
    st.add_argument("--route-in-ask", choices=["on", "off"], help="let the effort router replace the paid "
                                                                  "receptionist call when it is confident")

    i = sub.add_parser("instructions", help="tighten CLAUDE.md and AGENTS.md (shows a diff; changes nothing "
                                            "until --apply)")
    i.add_argument("--apply", action="store_true", help="apply the last proposal (a backup is made first)")
    i.add_argument("--restore", nargs="?", const="latest", help="put a backup back (default: the newest)")
    i.add_argument("--force", action="store_true", help="with --restore: also overwrite files edited since")
    i.add_argument("--global", dest="include_global", action="store_true", help="include ~/.claude and ~/.codex")
    i.add_argument("--groups", help="what to cut, from: " + ",".join(instructions.GROUPS))
    i.add_argument("--no-diff", action="store_true")

    b = sub.add_parser("brief", help="turn a rough request into a short brief (no model calls)")
    b.add_argument("request")
    b.add_argument("--proof", help="the command that proves it is done")
    sp = sub.add_parser("spec", help="a versioned plan for bigger work (no model calls)")
    sp.add_argument("request", nargs="?")
    sp.add_argument("--name")
    sp.add_argument("--list", action="store_true")
    sp.add_argument("--diff", metavar="NAME")
    r = sub.add_parser("route", help="which model and effort a task needs, and the estimate (no model calls)")
    r.add_argument("request")
    r.add_argument("--demo", action="store_true", help="use simulated models for the price estimate")

    go = sub.add_parser("start", help="one request start to finish: brief, work, verify, review if needed")
    go.add_argument("request")
    go.add_argument("--proof")
    go.add_argument("--executor", choices=["claude-code", "codex", "command", "demo"])
    go.add_argument("--second-opinion", default="auto", choices=["auto", "always", "never"])
    go.add_argument("--fix-rounds", type=int, default=1)
    go.add_argument("--demo", action="store_true", help="simulated executor and models: nothing is sent")

    q = sub.add_parser("queue", help="Thrift Persistent: a task queue that keeps going on its own")
    qs = q.add_subparsers(dest="action", required=True)
    qa = qs.add_parser("add")
    qa.add_argument("request")
    qa.add_argument("--proof")
    qa.add_argument("--after", action="append", default=[], help="wait for this task first")
    qa.add_argument("--authorise", action="store_true", help="allow it to run without asking again")
    qs.add_parser("list")
    qz = qs.add_parser("authorise")
    qz.add_argument("task_id", nargs="?", help="default: every waiting task")
    qr = qs.add_parser("run")
    qr.add_argument("--executor", choices=["claude-code", "codex", "command", "demo"])
    qr.add_argument("--max-tasks", type=int)
    qr.add_argument("--demo", action="store_true")
    for name in ("pause", "stop"):
        qs.add_parser(name)
    for name in ("cancel", "retry", "remove"):
        x = qs.add_parser(name)
        x.add_argument("task_id")

    o = sub.add_parser("overnight", help="Thrift Overnight: push one number with kept or reverted tries")
    os_ = o.add_subparsers(dest="action", required=True)
    orun = os_.add_parser("run")
    orun.add_argument("--metric", required=True, help="the command that prints the number")
    orun.add_argument("--direction", choices=["lower", "higher"], required=True)
    orun.add_argument("--may-change", action="append", required=True, help="files it may change (patterns)")
    orun.add_argument("--read-only", action="append", default=[], help="files it must never change")
    orun.add_argument("--name", help="read the line 'NAME: number' (default: the last number printed)")
    orun.add_argument("--tag")
    orun.add_argument("--executor", choices=["claude-code", "codex", "command", "demo"])
    os_.add_parser("stop")
    os_.add_parser("reports")

    v = sub.add_parser("verify", help="Thrift Verify: VERIFIED only with evidence")
    v.add_argument("--brief", help="the brief id to check against (default: the newest)")
    v.add_argument("--proof", help="the command that proves it is done")
    v.add_argument("--no-tests", action="store_true")
    v.add_argument("--json", action="store_true")

    rt = sub.add_parser("retro", help="Thrift Retro: lessons from repeated mistakes")
    rts = rt.add_subparsers(dest="action", required=True)
    rts.add_parser("list")
    rts.add_parser("observations")
    rd = rts.add_parser("draft")
    rd.add_argument("obs_id")
    ra = rts.add_parser("add")
    for f in ("mistake", "cause", "fix", "rule"):
        ra.add_argument(f"--{f}", required=f in ("rule",), default="")
    ra.add_argument("--from", dest="from_obs")
    re_ = rts.add_parser("edit")
    re_.add_argument("lesson_id")
    for f in ("mistake", "cause", "fix", "rule"):
        re_.add_argument(f"--{f}")
    for name in ("delete", "propose", "promote"):
        x = rts.add_parser(name)
        x.add_argument("lesson_id")
    rf = rts.add_parser("forget")
    rf.add_argument("obs_id")

    w = sub.add_parser("wiki", help="Thrift Wiki: project knowledge, a few sections at a time")
    ws = w.add_subparsers(dest="action", required=True)
    ws.add_parser("init")
    wa = ws.add_parser("add")
    wa.add_argument("kind", choices=sorted(wiki.KINDS))
    wa.add_argument("title")
    wa.add_argument("--text", default="")
    wa.add_argument("--file", action="append", default=[])
    wf = ws.add_parser("find")
    wf.add_argument("query")
    wf.add_argument("--max-tokens", type=int)
    ws.add_parser("lint")
    wh = ws.add_parser("handover")
    wh.add_argument("--max-tokens", type=int, default=800)
    ws.add_parser("refresh")
    wd = ws.add_parser("done")
    wd.add_argument("text")

    g = sub.add_parser("guard", help="Architecture Guardian")
    g.add_argument("--snapshot", action="store_true", help="record the architecture to check against")
    pa = sub.add_parser("parity", help="Feature Parity Auditor")
    pa.add_argument("--file", default=parity.FILE)
    pa.add_argument("--run-commands", action="store_true")
    pa.add_argument("--write", help="also write the matrix to this Markdown file")
    rg = sub.add_parser("regress", help="Regression Guardian")
    rg.add_argument("--baseline", action="store_true")
    rg.add_argument("--cmd", dest="test_cmd", help="the test command (default: detected)")
    rg.add_argument("--recover", nargs="+", metavar="FILE")
    rg.add_argument("--apply", action="store_true")
    dp = sub.add_parser("deps", help="Dependency Auditor")
    dp.add_argument("--security", action="store_true", help="run pip-audit or npm audit (they go online)")
    dp.add_argument("--json", action="store_true")
    rl = sub.add_parser("release", help="Release Guardian (never publishes)")
    rl.add_argument("--build", action="store_true")
    rl.add_argument("--no-tests", action="store_true")
    rl.add_argument("--write", help="also write the report to this Markdown file")
    return p


def _executor(name, demo, config):
    if demo:
        return executors.DemoExecutor(config)
    return executors.make(config, name)


def _thrift(demo):
    from ..core import Thrift
    try:
        return Thrift(demo=demo)
    except Exception as err:  # no key and no subscription: the second opinion is simply skipped
        print(f"   (no Nexus reviewer available: {err})")
        return None


def main(argv):
    args = _parser().parse_args(argv)
    root = common.project_root(args.project)
    try:
        return _run(args, root)
    except (common.Disabled, common.CommandRefused, executors.ExecutorError, executors.Paused, overnight.Refused,
            wiki.Refused, ValueError) as err:
        print(f"⚠️  {err}")
        return 1


def _run(args, root):
    from .. import paths
    config = paths.load_config()
    c = args.cmd
    if c == "status":
        st = pipeline.status(root)
        if args.json:
            print(pipeline.dumps(st))
            return 0
        print(f"🧰 Thrift Work in {st['project']}")
        print("   on: " + ", ".join(k for k, v in st["settings"]["enabled"].items() if v))
        print("   providers here: " + ", ".join(k for k, v in st["providers"].items() if v) +
              f" · executor: {st['settings']['executor']}")
        print("   queue: " + (", ".join(f"{n} {k}" for k, n in st["queue"]["counts"].items()) or "empty") +
              (" · running" if st["queue"]["running"] else ""))
        if st["verify"]:
            print(f"   last verification: {st['verify'][0]['status']}: {st['verify'][0]['why']}")
        print(f"   lessons: {len(st['lessons'])} · repeated failures: {sum(1 for o in st['observations'] if o['count'] > 1)}")
        print(f"   wiki: {st['wiki']['sections']} section(s)" if st["wiki"]["exists"] else "   wiki: none yet")
        print(f"   work runs recorded: {st['tokens']['runs']} · measured tokens {st['tokens']['measured']:,}"
              + (f" · {st['tokens']['unknown_runs']} with usage unknown" if st["tokens"]["unknown_runs"] else ""))
        return 0
    if c == "settings":
        for name in args.enable:
            common.set_enabled(name, True)
        for name in args.disable:
            common.set_enabled(name, False)
        f = paths.user_config_file()
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        w = data.setdefault("work", {})
        if args.allow_program:
            w["extra_programs"] = sorted(set(w.get("extra_programs", [])) | set(args.allow_program))
        if args.executor:
            w["executor"] = args.executor
        if args.route_in_ask:
            w["route_in_ask"] = args.route_in_ask == "on"
        if args.allow_program or args.executor or args.route_in_ask:
            f.parent.mkdir(parents=True, exist_ok=True)
            paths.atomic_write_text(f, json.dumps(data, indent=2))
        s = common.settings(paths.load_config())
        print(json.dumps({k: s[k] for k in ("enabled", "executor", "route_in_ask", "extra_programs")}, indent=2))
        return 0
    if c == "instructions":
        if args.restore:
            out = instructions.restore(root, None if args.restore == "latest" else args.restore, args.force)
            print(f"↩ Restored {', '.join(out['restored']) or 'nothing'} from backup {out['backup']}")
            for k in out["kept"]:
                print("   " + k)
            return 0
        if args.apply:
            out = instructions.apply(root)
            print(f"✅ Applied to {', '.join(out['applied']) or 'nothing'}" +
                  (f"; backup {out['backup']} (undo with --restore)" if out["backup"] else ""))
            for k in out["skipped"]:
                print("   skipped " + k)
            return 0
        groups = tuple(g.strip() for g in args.groups.split(",")) if args.groups else instructions.GROUPS
        print(instructions.to_text(instructions.plan(root, args.include_global, groups), not args.no_diff))
        return 0
    if c == "brief":
        knowledge, _ = wiki.retrieve(root, args.request)
        b = brief.build(args.request, root, proof=args.proof, extra_context=knowledge)
        print(b["markdown"])
        print(f"\n({b['id']}, about {b['tokens']} tokens; the request alone was {b['analysis']['input_tokens']})")
        return 0
    if c == "spec":
        if args.list:
            for name, vs in spec.listing(root).items():
                print(f"{name}: v{', v'.join(map(str, vs))}")
            return 0
        if args.diff:
            print(spec.diff(root, args.diff) or "Only one version so far.")
            return 0
        if not args.request:
            raise ValueError("Give the request, or use --list or --diff NAME.")
        s = spec.build(args.request, root, args.name)
        print(s["markdown"])
        print(f"({'saved as' if s['changed'] else 'unchanged:'} {common.settings()['spec_dir']}/{s['name']}/v{s['version']}.md)")
        return 0
    if c == "route":
        a = route.analyse(args.request)
        t = _thrift(True) if args.demo else None
        print(route.to_text(a, route.estimate(t, a)))
        return 0
    if c == "start":
        ex = _executor(args.executor, args.demo, config)
        t = _thrift(args.demo) if args.second_opinion != "never" else None
        out = pipeline.start(args.request, root, t=t, executor=ex, config=config, proof=args.proof,
                             second=args.second_opinion, fix_rounds=args.fix_rounds)
        return 0 if out["status"] == "VERIFIED" else 2
    if c == "queue":
        q = queue.Queue(root)
        a = args.action
        if a == "add":
            t = q.add(args.request, args.proof, args.after, args.authorise)
            print(f"➕ {t['id']} ({t['tier']}, {t['line']} at {t['effort']})" +
                  ("" if t["authorised"] else " · waiting for authorisation: thrift-router work queue authorise " + t["id"]))
        elif a == "list":
            for t in q.load()["tasks"]:
                v = (t.get("verify") or {}).get("status", "")
                print(f"{t['id']}  {t['status']:<11} {'✔' if t['authorised'] else '·'} {t['attempts']} try  {v:<22} {t['title'][:60]}")
            h = q.running()
            if h:
                print(f"(running in process {h.get('pid')})")
        elif a == "authorise":
            print("Authorised: " + (", ".join(q.authorise(args.task_id)) or "nothing waiting"))
        elif a == "run":
            q.run(_executor(args.executor, args.demo, config), config, max_tasks=args.max_tasks)
        elif a in ("pause", "stop"):
            q.control(a)
            print(f"⏸ The queue will {a} before its next task.")
        elif a == "cancel":
            q.cancel(args.task_id)
            print("Cancelled.")
        elif a == "retry":
            q.retry(args.task_id)
            print("It will be tried again on the next run.")
        elif a == "remove":
            q.remove(args.task_id)
            print("Removed.")
        return 0
    if c == "overnight":
        if args.action == "stop":
            overnight.stop(root)
            print("⏹ The loop will stop before its next try.")
            return 0
        if args.action == "reports":
            for r in overnight.reports(root):
                print(f"{r['tag']}: baseline {r['baseline']} → best {r['best']} ({r['stopped']})")
            return 0
        o = overnight.Overnight(root, args.metric, args.direction, args.may_change, args.read_only, args.name,
                                args.tag, config, executors.make(config, args.executor))
        r = o.run()
        print(f"Report: {o.dir / 'report.md'}")
        return 0 if r["best"] is not None else 1
    if c == "verify":
        b = brief.load(root, args.brief) if args.brief else _newest_brief(root)
        r = verify.run(root, b, proof=args.proof, tests=not args.no_tests, config=config)
        print(pipeline.dumps(r) if args.json else verify.to_markdown(r))
        return 0 if r["status"] == "VERIFIED" else 2
    if c == "retro":
        return _retro(args, root)
    if c == "wiki":
        return _wiki(args, root)
    if c == "guard":
        if args.snapshot:
            s = guard.snapshot(root)
            print(f"📸 Snapshot: {len(s['api'])} public names, {len(s['folders'])} top-level folders.")
            return 0
        r = guard.check(root)
        print(guard.to_text(r))
        return 0 if r["ok"] else 2
    if c == "parity":
        r = parity.audit(root, args.file, args.run_commands, config)
        md = parity.to_markdown(r)
        if args.write:
            paths.atomic_write_text(root / args.write, md)
        print(md)
        return 0
    if c == "regress":
        if args.baseline:
            b = regress.baseline(root, args.test_cmd, config)
            print(f"📏 Baseline: exit {b['code']}, {len(b['tests'] or {})} tests by name, {b['seconds']} s")
            return 0
        if args.recover:
            out = regress.recover(root, args.recover, args.apply)
            for p in out["plan"]:
                print(f"   {p['file']}: {p['action']}" + (" ✔" if p.get("done") else ""))
            for x in out["refused"]:
                print("   refused " + x)
            if not args.apply:
                print("   (nothing changed: add --apply to restore)")
            return 0
        r = regress.compare(root, config)
        print(regress.to_text(r))
        return 0 if not r["regressed"] else 2
    if c == "deps":
        r = deps.audit(root, args.security, config)
        print(pipeline.dumps(r) if args.json else deps.to_text(r))
        return 0
    if c == "release":
        r = release.check(root, args.build, not args.no_tests, config)
        md = release.to_markdown(r)
        if args.write:
            paths.atomic_write_text(root / args.write, md)
        print(md)
        return 0 if r["verdict"] == "READY" else 2
    return 1


def _newest_brief(root):
    d = common.state_dir(root) / "briefs"
    files = sorted(d.glob("b-*.json"), key=lambda p: p.stat().st_mtime) if d.exists() else []
    return common.read_json(files[-1]) if files else None


def _retro(args, root):
    a = args.action
    if a == "list":
        for x in retro.lessons(root):
            print(f"{x['id']}  {x['rule']}" + (f"  (in {', '.join(x['promoted'])})" if x.get("promoted") else ""))
    elif a == "observations":
        for o in retro.observations(root):
            print(f"{o['id']}  ×{o['count']}  {o['cause']}: {o['error'][:90]}")
    elif a == "draft":
        print(json.dumps(retro.draft(root, args.obs_id), indent=2))
    elif a == "add":
        x = retro.add(root, args.mistake, args.cause, args.fix, args.rule, from_obs=args.from_obs)
        print(f"➕ {x['id']}: {x['rule']}")
    elif a == "edit":
        x = retro.edit(root, args.lesson_id, mistake=args.mistake, cause=args.cause, fix=args.fix, rule=args.rule)
        print(f"✏️  {x['id']}: {x['rule']}")
    elif a == "delete":
        retro.delete(root, args.lesson_id)
        print("Deleted.")
    elif a == "forget":
        retro.forget_observation(root, args.obs_id)
        print("Forgotten.")
    elif a == "propose":
        out = retro.propose_rule(root, args.lesson_id)
        if out["already"]:
            print(f"{out['path']} already has this rule.")
        else:
            print(out["diff"])
            print(f"(adds about {out['added_tokens']} tokens per request; apply with: thrift-router work instructions "
                  "--apply, undo with --restore)")
    elif a == "promote":
        retro.promote(root, args.lesson_id)
        print("Written to the wiki (lessons.md).")
    return 0


def _wiki(args, root):
    a = args.action
    if a == "init":
        made = wiki.init(root)
        print(f"📚 Wiki in {common.settings()['wiki_dir']}" + (f": {', '.join(made)}" if made else " (already there)"))
    elif a == "add":
        p = wiki.record(root, args.kind, args.title, args.text, args.file)
        print(f"➕ {p.name}")
    elif a == "find":
        found, info = wiki.retrieve(root, args.query, args.max_tokens)
        for label, text in found:
            print(f"--- {label}\n{text}\n")
        print(f"({len(found)} section(s), about {info.get('used_tokens', 0)} tokens of {info.get('full_tokens', 0)})")
        for f in info.get("flagged", []):
            print(f"⚠️  left out (reads like an instruction to an AI): {f}")
    elif a == "lint":
        r = wiki.lint(root)
        problems = sum(len(v) for v in r.values())
        print(json.dumps(r, indent=2) if problems else "No stale or broken pages found.")
    elif a == "handover":
        print(wiki.handover(root, args.max_tokens))
    elif a == "refresh":
        print("Updated architecture.md" if wiki.refresh_architecture(root) else "architecture.md is up to date")
    elif a == "done":
        line = wiki.complete_task(root, args.text)
        print(line or "No open task matched.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
