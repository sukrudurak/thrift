"""
cli.py - the thrift-router command.

  Free:   thrift-router audit --no-measure   thrift-router --report   anything with --demo
  Paid:   requests, chat, --web, --mcp, --batch, compare, benchmark (your API key, budget-limited)

  thrift-router                               chat (with memory)
  thrift-router "your request"                one request
  thrift-router --mode code "a CSV parser"    use a mode
  thrift-router -f report.pdf "Summarise"     attach files (PDF, Word, images, code)
  thrift-router --output answer.pdf "..."     save the answer (.md .txt .html .docx .pdf .pptx .xlsx)
  thrift-router --session work "..."          remember the conversation
  thrift-router --try-once --model sonnet "..."   exactly one model request, you choose what happens next
  thrift-router providers                 list configured API providers
  thrift-router --backend openai "..."    use a GPT API model with configured tariffs
  thrift-router --backend codex "..."     use your ChatGPT sign-in through Codex CLI
  thrift-router --backend claude-code "..."   use your Pro or Max subscription through Claude Code (no API key)
  thrift-router helpers --write            add Claude Code helpers on cheaper models (quick-edit, feature-work, deep-review)
  thrift-router handover                   a fresh-start handover from your latest Claude Code session (no model calls)
  thrift-router rules                      did each saved rule deliver the saving its benchmark predicted?
  thrift-router playbook init|add|ingest   your own notes, added to a request only when they match it
  thrift-router read FILES -q "..."        a question about many files: read all, retrieve or fan out
  thrift-router model-day [--run]          new Claude model? re-run your saved workloads on it (capped)
  thrift-router agent "cut my costs"       a cost coach: audit, benchmark, report; asks before any change
  thrift-router nexus run "task"           Claude models working together, only when it beats one model
  thrift-router work start "task"          brief, work, verify and remember: Thrift Work (see work --help)
  thrift-router --batch prompts.txt           many requests at half price (never retried automatically)
  thrift-router batch-resolve REF --batch-id ID | --not-accepted   settle a batch with an unknown outcome
  thrift-router --web                         open the web page
  thrift-router --mcp                         run as an MCP server
  thrift-router --report                      money and token report
  thrift-router --demo ...                    practise with no API key
  thrift-router audit [FOLDER]                find wasted tokens in a project and its Claude Code setup
  thrift-router compare --inputs F --models opus,sonnet   test a cheaper model on real inputs
  thrift-router benchmark --spec bench.json   current setup vs direct models vs the full Thrift route
  thrift-router benchmark ... --resume        continue a stopped run without repeating calls
  thrift-router allowance keep --five-hour 25 --weekly 10   pause optional work to keep allowance for you
  thrift-router classroar-csv bank.csv        check a ClassRoar question bank locally (zero model calls)
  thrift-router xray [FOLDER]                 Usage X-ray: what your Claude Code sessions spent effort on (zero model calls)
  thrift-router slim [FOLDER]                 Setup Slimmer: what loads every time vs what you used, one change to try
"""

import argparse
import json
import time
import re
import sys
from pathlib import Path

from . import __version__, paths
from .accounting import BatchSubmissionUnknown, BudgetExceeded, CannotEnforceBudget, describe_cost
from .core import Thrift
from .files import FileError
from .memory import Session, list_sessions

HELP = """Commands:
  /MODE <text>      use a mode, e.g. /code, /debug, /review, /write, /summarise, /plan
  /file <path>      attach a file to your next message (repeat for more files)
  /save <path>      save the last answer (.md .txt .html .docx .pdf .pptx .xlsx)
  /clear            forget this conversation
  /report           money and token report for the last 7 days
  /models           show the models Thrift found
  /help             show this help
  /quit             exit
Anything else goes to Haiku, who chooses the step for you."""


def ask_and_print(thrift, text, mode=None, files=None, session=None, save_as=None, workload=None,
                  try_once=False, model=None):
    """Ask, handle the budget question and print the result. Returns the Result or None."""
    once = {"try_once": True, "model": model} if try_once else {}
    try:
        try:
            result = thrift.ask(text, mode=mode, files=files, session=session, save_as=save_as,
                                workload=workload, on_event=lambda m: print("   " + m), **once)
        except CannotEnforceBudget as err:
            print(f"🛑 {err}")
            return None
        except BudgetExceeded as err:
            if not sys.stdin.isatty() or input(f"⚠️ {err} Continue anyway? (y/n) ").strip().lower() != "y":
                print("Stopped.")
                return None
            result = thrift.ask(text, mode=mode, files=files, session=session, save_as=save_as,
                                workload=workload, allow_over_budget=True, on_event=lambda m: print("   " + m),
                                **once)
    except (FileError, ValueError) as err:
        print(f"❌ {err}")
        return None
    print(result.label)
    print(f"   🧾 request id: {result.op_id} (tell Thrift if it was right: thrift-router feedback {result.op_id} good|bad)")
    calls = sum(v['calls'] for v in result.cost_breakdown.values())
    if result.backend in ("claude-code", "codex"):
        tok = sum((result.tokens or {}).values()) if isinstance(result.tokens, dict) else result.tokens
        equiv = f" · API-equivalent ${result.api_equivalent_usd:.4f}" if result.api_equivalent_usd else ""
        label = "ChatGPT (Codex)" if result.backend == "codex" else "Claude Code"
        used = f"{tok:,} tokens" if isinstance(tok, int) else f"allowance used: unknown ({label} didn't report it)"
        print(f"   🎟️ this request: not charged (your subscription) · {calls} {label} run(s) · {used}{equiv}")
    else:
        print(f"   💷 this request: {describe_cost(result.cost_usd, result.cost_complete)} "
              f"(calculated API cost of {calls} call(s), prices {result.pricing_version})")
    if result.saved_to:
        print(f"   💾 saved to {result.saved_to}")
    print()
    print(result.answer)
    if result.try_once and result.next_steps:
        try_once_choice(thrift, result, model=model, workload=workload, mode=mode)
    return result


def try_once_choice(thrift, result, model=None, workload=None, mode=None):
    """After a failed check in Try once: show it and let the person choose. Never spends on its own."""
    step = result.next_steps[0]
    print("\n✋ Try once stopped after one request. A check failed:")
    for f in step["failed"]:
        print(f"   ❌ {f['check']}{' (required)' if f['required'] else ''}: {f['problem']}")
    if not sys.stdin.isatty():
        print("   Choices: repair only the failed part · show me the problem · finish here. Nothing more was spent.")
        return None
    choice = input("   [r] repair (one more request)  ·  [s] show the problem  ·  [f] finish here: ").strip().lower()
    if choice == "s":
        for f in step["failed"]:
            print(f"   {f['check']}: {f['problem']}")
        return None
    if choice != "r":
        print("   Finished. Nothing more was spent.")
        return None
    problems = "; ".join(f"{f['check']}: {f['problem']}" for f in step["failed"])
    fixed = thrift.repair(result.answer, problems, model=model, workload=workload, mode=mode,
                          on_event=lambda m: print("   " + m))
    print(fixed.label)
    print(fixed.answer)
    return fixed


def parse_mode(text, modes):
    match = re.match(r"^/(\w+)\s*(.*)$", text.strip(), re.DOTALL)
    if match and match.group(1) in modes:
        return match.group(1), match.group(2)
    return None, text


def read_batch_items(source):
    """A .txt file (one prompt per line), a .jsonl file, or a folder of files."""
    path = Path(source).expanduser()
    if path.is_dir():
        return [str(f) for f in sorted(path.iterdir()) if f.is_file() and not f.name.startswith(".")], True
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in lines], False
    return lines, False


def chat(thrift, session_name):
    session = Session(thrift.backend + "-" + session_name if thrift.backend in ("openai", "codex") else session_name)
    print("🪙 Thrift - spend tokens wisely" + ("  (demo mode)" if thrift.demo else ""))
    print("Ladder: " + "  →  ".join(f"{r['model']} ({r['effort']})" for r in thrift.info()["ladder"]))
    if not session.is_empty:
        print(f"Continuing conversation '{session_name}'. Type /clear to start fresh.")
    elif session.legacy:
        print(f"An older conversation called '{session_name}' (from before projects) was not opened. To bring it "
              f"into this project, run: thrift-router memory adopt {session_name}")
    print("Type /help for commands.\n")
    attached, last = [], None
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        command, _, arg = text.partition(" ")
        if command in ("/quit", "/exit"):
            break
        elif command == "/help":
            print(HELP)
        elif command == "/report":
            print(thrift.report())
        elif command == "/models":
            for r in thrift.info()["ladder"]:
                print(f"  step {r['step']}: {r['model_id']}  (effort {r['effort']})")
        elif command == "/clear":
            session.clear()
            print("Conversation forgotten.")
        elif command == "/file":
            if Path(arg).expanduser().is_file():
                attached.append(arg)
                print(f"📎 {arg} will be sent with your next message.")
            else:
                print(f"❌ File not found: {arg}")
        elif command == "/save":
            if last:
                from .files import save_answer
                try:
                    print(f"💾 saved to {save_answer(last.answer, arg)}")
                except FileError as err:
                    print(f"❌ {err}")
            else:
                print("Nothing to save yet.")
        else:
            mode, request = parse_mode(text, thrift.modes)
            print()
            last = ask_and_print(thrift, request, mode, attached, session) or last
            attached = []
        print()


def audit_main(argv):
    p = argparse.ArgumentParser(prog="thrift-router audit",
                                description="Find where Claude tokens and money are wasted. Reads and measures only; "
                                            "changes nothing in the project.")
    p.add_argument("project", nargs="?", default=".", help="project folder (default: this folder)")
    p.add_argument("--no-measure", action="store_true", help="free: skip the 4 tiny claude -p test calls")
    p.add_argument("--allow-uncapped", action="store_true",
                   help="measure even if your Claude Code version can't cap the test calls")
    p.add_argument("--measure-model", help="model for the test calls (default: your normal model)")
    p.add_argument("--cap", type=float, default=0.10, help="spending cap per test call in USD (default 0.10)")
    p.add_argument("--out", help="also copy the report to this folder")
    p.add_argument("--json", action="store_true", help="print all results as JSON")
    args = p.parse_args(argv)
    from .audit.report import run_audit, summary_text, write_report
    data = run_audit(args.project, not args.no_measure, args.measure_model, args.cap,
                     on_event=(lambda m: None) if args.json else print, allow_uncapped=args.allow_uncapped)
    run_dir, previous = write_report(data, args.out)
    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(summary_text(data, run_dir))
        if previous:
            print(f"   🔁 Before → after compared with the audit from {previous['time']}")


def compare_main(argv):
    p = argparse.ArgumentParser(prog="thrift-router compare",
                                description="Paid: compare your current model with cheaper ones on real inputs. "
                                            "Every call is reserved against --max-usd first.")
    p.add_argument("--inputs", required=True, help=".jsonl (with optional 'expected'), .txt or a folder of files")
    p.add_argument("--models", required=True, help="current model first, e.g. opus,sonnet,haiku")
    p.add_argument("--system", help="file with the system prompt this step uses")
    p.add_argument("--prompt", help="instructions added before every input")
    p.add_argument("--effort", help="effort for the current model")
    p.add_argument("--required", help="comma-separated checks that must pass, e.g. json,expected")
    p.add_argument("--max-usd", type=float, default=1.0, help="hard limit for the whole run (default 1.00)")
    p.add_argument("--no-judge", action="store_true", help="don't use a model judge for unverifiable answers")
    p.add_argument("--out", help="folder for the results (default ./thrift-compare)")
    p.add_argument("--demo", action="store_true", help="simulated responses, no API key, no cost")
    _add_run_flags(p)
    args = p.parse_args(argv)
    from .audit.compare import run_compare
    system = Path(args.system).read_text(encoding="utf-8") if args.system else ""
    required = [x.strip() for x in args.required.split(",")] if args.required else None
    report, folder = run_compare(args.inputs, args.models, system, args.prompt, args.max_usd,
                                 not args.no_judge, args.demo, args.out, args.effort, required_checks=required,
                                 run_options=_run_options(args))
    _print_benchmark(report, folder)


def draft_main(argv):
    from .audit import draft
    p = argparse.ArgumentParser(prog="thrift-router benchmark draft",
                                description="Turn a model-choice audit finding into an editable benchmark draft. "
                                            "Offline: nothing is sent and nothing is spent.")
    p.add_argument("finding", help="the finding id from the audit report, e.g. F-3a91c2d0 (its start is enough)")
    p.add_argument("--project", default=".", help="the audited project (default: this folder)")
    p.add_argument("--audit", help="an audit's data.json (default: the newest audit of --project)")
    p.add_argument("--out", help="folder for the draft (default: a new folder named after the finding)")
    args = p.parse_args(argv)
    source = Path(args.audit) if args.audit else draft.latest_audit(args.project)
    if not source or not source.exists():
        print("No saved audit found for this project. Run `thrift-router audit` first.")
        return 1
    try:
        f = draft.find(args.finding, json.loads(source.read_text(encoding="utf-8")))
        folder, spec = draft.write(f, args.out)
    except ValueError as err:
        print(f"❌ {err}")
        return 1
    print(draft.to_text(folder, spec))


def review_main(argv, action):
    from . import review
    p = argparse.ArgumentParser(prog=f"thrift-router benchmark {action}",
                                description="Blind human review of generated questions: cost per question accepted "
                                            "without editing. Offline.")
    p.add_argument("folder", help="the benchmark's results folder (its --out)")
    args = p.parse_args(argv)
    try:
        if action == "review-sheet":
            sheet, key, n = review.make_sheet(args.folder)
            print(f"🧑‍🏫 {n} question(s) to review, shuffled, with no strategy names: {sheet}")
            print(f"   The key is kept apart in {key}; don't open it until you've finished.")
            print("   Fill the verdict column with accept, edit or reject, then run: "
                  f"thrift-router benchmark review-score {args.folder}")
        else:
            demo = json.loads((Path(args.folder) / "benchmark.json").read_text(encoding="utf-8")).get("demo")
            print(review.score_text(review.score(args.folder), demo))
    except (ValueError, OSError) as err:
        print(f"❌ {err}")
        return 1


def benchmark_main(argv):
    if argv and argv[0] == "draft":
        return draft_main(argv[1:])
    if argv and argv[0] in ("review-sheet", "review-score"):
        return review_main(argv[1:], argv[0])
    p = argparse.ArgumentParser(prog="thrift-router benchmark",
                                description="Paid unless --demo: run the same inputs through your current setup and "
                                            "alternatives (direct models, rules and the full Thrift route).")
    p.add_argument("--spec", help="your benchmark file (JSON)")
    p.add_argument("--example", choices=["invoices", "invoices-hard", "classroar-bingo", "classroar-generate"], help="use a bundled example instead")
    p.add_argument("--max-usd", type=float, default=2.0, help="hard limit for the whole run (default 2.00)")
    p.add_argument("--out", help="folder for the results (default ./thrift-benchmark)")
    p.add_argument("--demo", action="store_true", help="simulated responses, no API key, no cost")
    p.add_argument("--save-rule", metavar="NAME", help="save the recommended route as a workload rule")
    p.add_argument("--strategy", help="with --save-rule: save this strategy instead of the recommended one")
    p.add_argument("--force-save", action="store_true",
                   help="save a rule even when the run had insufficient evidence (not recommended)")
    p.add_argument("--allow-function-spend", action="store_true",
                   help="run a baseline function even though Thrift can't cap what it spends")
    p.add_argument("--providers", choices=["api", "openai", "both"],
                   help="compare direct models on the selected APIs. Both shares every input with both providers")
    _add_run_flags(p)
    args = p.parse_args(argv)
    from .benchmark import example_path, load_spec, run_benchmark, save_rule
    if not args.spec and not args.example:
        p.error("give --spec FILE or --example invoices")
    spec = load_spec(args.spec or example_path(args.example))
    try:
        runner = None
        if args.providers:
            from .providers import comparison
            if args.demo:
                p.error("Provider comparison requires live API calls.")
            runner, spec = comparison(Thrift(backend="api" if args.providers == "both" else args.providers),
                                      spec, args.providers)
        elif args.example and not args.demo:
            runner = Thrift()
            if runner.backend in ("openai", "codex"):
                from .providers import single_example
                spec = single_example(runner, spec)
        report, folder = run_benchmark(spec, demo=args.demo, thrift=runner, max_usd=args.max_usd, out=args.out,
                                       allow_function_spend=args.allow_function_spend, **_run_options(args))
    except ValueError as err:
        print(f"❌ {err}")
        return
    _print_benchmark(report, folder)
    if args.save_rule:
        try:
            file, rule = save_rule(args.save_rule, report, spec, args.strategy, force=args.force_save)
            print(f"💾 Saved workload rule '{args.save_rule}' to {file} (models pinned: "
                  f"{', '.join(s['model'] for s in rule['route'])})")
            print(f"   Use it with: thrift.ask(text, workload=\"{args.save_rule}\")")
        except ValueError as err:
            print(f"ℹ️ Rule not saved: {err}")


def _print_benchmark(report, folder):
    from .accounting import describe_cost as dc
    if report.get("paused"):
        print("\n⏸️ " + report["paused"].replace("\n", "\n   "))
        print("   Resume when allowance is available:  add --resume --wait-for-allowance")
        print("   Continue this job now:               add --resume --continue-now")
        done = sum(len(rows) for rows in report["rows"].values())
        if report["evidence"]["shared"] < report["evidence"]["min_shared_cases"]:
            print(f"   ({done} attempt(s) saved so far. Results and a recommendation appear when the run can finish.)")
            return
    if report.get("unknown_outcomes"):
        print(f"\n❓ Outcome unknown (may have been charged, not repeated): {', '.join(report['unknown_outcomes'])}")
        print("   Repeat them only if you choose to: add --resume --retry-unknown")
    if report["demo"]:
        print("⚠️ DEMO: simulated responses. Not live results.")
    ev = report["evidence"]
    print(f"\nEvidence: {ev['planned']} planned, {ev['shared']} completed by every strategy, {ev['excluded']} excluded "
          f"(minimum {ev['min_shared_cases']}).")
    print(f"{'Strategy':<22} {'Accepted':>9} {'Failed':>7} {'Inconcl.':>9} {'Per accepted':>13} {'Spent (all)':>12}")
    for s, v in report["comparison"].items():
        full = report["strategies"][s]
        per = dc(v["cost_per_accepted_usd"]) if v["cost_per_accepted_usd"] is not None else "unavailable"
        print(f"{s:<22} {v['accepted']:>4}/{v['attempted']:<4} {v['failed']:>7} {v['inconclusive']:>9} "
              f"{per:>13} {dc(full['total_cost_usd'], not full['unknown_cost_items']):>12}")
    print("(Accepted and cost per accepted use the shared inputs only; 'Spent (all)' includes excluded inputs.)")
    rec = report["recommendation"]
    print(f"\n✅ Recommended: {rec['strategy'] or 'none'}. {rec['why']}")
    if report.get("judge_model"):
        print(f"   Judging cost (separate): {dc(report['judge_cost_usd'])}")
    print(f"📄 {folder / 'benchmark.html'}")


def _add_run_flags(p):
    """Safe resume and allowance options shared by compare and benchmark."""
    p.add_argument("--resume", action="store_true", help="continue a saved run without repeating calls")
    p.add_argument("--fresh", action="store_true", help="start again (the old progress file is kept aside)")
    p.add_argument("--retry-unknown", action="store_true",
                   help="with --resume: repeat attempts whose outcome is unknown (they may already be charged)")
    p.add_argument("--continue-now", action="store_true",
                   help="ignore the allowance pause for this run only")
    p.add_argument("--wait-for-allowance", action="store_true",
                   help="when paused, wait and check both allowance windows again instead of stopping")


def _run_options(args):
    return {"resume": args.resume, "fresh": args.fresh, "retry_unknown": args.retry_unknown,
            "continue_now": args.continue_now, "wait_for_allowance": args.wait_for_allowance}


def allowance_main(argv):
    from . import allowance
    p = argparse.ArgumentParser(prog="thrift-router allowance",
                                description="Subscription Saver: keep some of your Claude allowance for your own work. "
                                            "Checking uses zero model calls.")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="show the latest readings and whether optional work would pause")
    k = sub.add_parser("keep", help="how much of each window to keep for yourself")
    k.add_argument("--five-hour", type=float, help="percent of the five-hour allowance to keep, e.g. 25")
    k.add_argument("--weekly", type=float, help="percent of the weekly allowance to keep, e.g. 10")
    k.add_argument("--off", action="store_true", help="stop pausing")
    st = sub.add_parser("setup", help="wrap your Claude Code status line so it saves usage readings")
    st.add_argument("--yes", action="store_true", help="apply without asking")
    sub.add_parser("remove", help="put your original status line back")
    sm = sub.add_parser("simulate", help="write SIMULATED readings to test the pause rule")
    sm.add_argument("--five-hour-used", type=float)
    sm.add_argument("--weekly-used", type=float)
    sm.add_argument("--resets-in", type=float, default=60, help="minutes until the five-hour window resets")
    sm.add_argument("--clear", action="store_true", help="delete all saved readings")
    sm.add_argument("--only-these", action="store_true",
                    help="the windows given are all your plan has (for example Ultra: weekly only)")
    sub.add_parser("forecast", help="when each window would run out at your recent pace (an estimate)")
    args = p.parse_args(argv)
    if args.action == "keep":
        section = allowance.keep(args.five_hour, args.weekly, args.off)
        print(f"✅ Keeping five-hour: {section.get('keep_five_hour_percent')}%, weekly: "
              f"{section.get('keep_weekly_percent')}% (None = no pause for that window)")
    elif args.action == "setup":
        plan = allowance.setup_plan()
        if plan["already_installed"]:
            print("✅ Already set up.")
            return
        print(f"Thrift will change {plan['settings_file']}:")
        print(f"   your status line now: {plan['current_status_line'] or '(none)'}")
        print(f"   new status line:      Thrift's reader, which saves the reading and then runs yours unchanged")
        print("   A backup is saved next to it, and `thrift-router allowance remove` puts it back.")
        if not args.yes and (not sys.stdin.isatty() or input("Apply? (y/n) ").strip().lower() != "y"):
            print("Nothing changed.")
            return
        allowance.setup()
        print("✅ Done. Readings appear after Claude Code's next response (subscribers only).")
    elif args.action == "remove":
        print("✅ Original status line restored." if allowance.remove() else "Nothing to remove.")
    elif args.action == "simulate":
        if args.clear:
            allowance.clear_readings()
            print("🧹 Readings cleared.")
        else:
            allowance.simulate(args.five_hour_used, args.weekly_used, args.resets_in, only_these=args.only_these)
            print("🧪 SIMULATED readings saved.")
    if args.action in ("status", "keep", "simulate"):
        cfg = paths.load_config()
        d = allowance.check(cfg)
        if not d.enabled:
            print("ℹ️ Allowance pausing is off. Turn it on with: thrift-router allowance keep --weekly 10 "
                  "(add --five-hour 25 if your plan has a five-hour window)")
            if args.action == "status":
                print(allowance.forecast_text(allowance.forecast(cfg)))
            return
        print(d.message())
        print("⏸️ Optional Thrift work would pause now." if d.pause else "▶️ Optional Thrift work can run.")
    if args.action in ("status", "forecast"):
        print(allowance.forecast_text(allowance.forecast(paths.load_config())))


def xray_main(argv):
    from . import allowance, ledger
    from .audit import xray as xr
    p = argparse.ArgumentParser(prog="thrift-router xray",
                                description="Usage X-ray: what happened in your Claude Code sessions and what to change "
                                            "next time. Reads local logs only: zero model calls.")
    p.add_argument("project", nargs="?", default=".", help="project folder (default: this folder)")
    p.add_argument("--days", type=int, default=7, help="how many days of sessions to read (default 7)")
    p.add_argument("--json", action="store_true", help="print the findings as JSON")
    args = p.parse_args(argv)
    sessions = xr.read_sessions(args.project, args.days)
    findings = xr.xray(sessions, ledger.read_all(), allowance.load_readings())
    if args.json:
        print(json.dumps({"summary": xr.summary(sessions), "findings": findings}, indent=2, default=str))
    else:
        print(xr.to_text(Path(args.project).resolve().name, sessions, findings, args.days))


def slim_main(argv):
    from .audit import slimmer
    p = argparse.ArgumentParser(prog="thrift-router slim",
                                description="Setup Slimmer: what Claude Code loads for this project, what your sessions "
                                            "actually used, and one reversible change to try. Offline, changes nothing.")
    p.add_argument("project", nargs="?", default=".", help="project folder (default: this folder)")
    p.add_argument("--days", type=int, default=14, help="how many days of sessions to sample (default 14)")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    args = p.parse_args(argv)
    r = slimmer.slim(args.project, args.days)
    print(json.dumps(r, indent=2, default=str) if args.json else slimmer.to_text(r))


def handover_main(argv):
    from .audit import handover
    p = argparse.ArgumentParser(prog="thrift-router handover",
                                description="Build an editable handover from a Claude Code session log, so you can "
                                            "continue in a fresh session. Zero model calls; the session is left as it is.")
    p.add_argument("project", nargs="?", default=".", help="project folder (default: this folder)")
    p.add_argument("--session", help="session id (or its start); default: the newest session in this project")
    p.add_argument("--transcript", help="path to a session log (.jsonl)")
    args = p.parse_args(argv)
    log = handover.find_log(args.project, args.session, args.transcript)
    if not log or not Path(log).exists():
        print("No Claude Code session log found for this project. Run it inside the project folder, or pass "
              "--transcript PATH.")
        return 1
    text, _ = handover.build(log)
    out = handover.save(text, log)
    print(text)
    print(f"💾 Saved on this computer only: {out}")
    print("   Edit it, then start a fresh session (/clear, or a new `claude`) and paste it in.")


def session_main(argv):
    from . import allowance
    from .audit import handover
    p = argparse.ArgumentParser(prog="thrift-router session",
                                description="Long-session warning for Claude Code: one dismissable line in your status "
                                            "line when a session's context gets large. Zero model calls.")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("status", help="show the context readings of recent sessions")
    w = sub.add_parser("warn", help="when to warn")
    w.add_argument("--at", type=float, help="warn at this percent of context used (default 70)")
    w.add_argument("--off", action="store_true", help="never warn")
    d = sub.add_parser("dismiss", help="hide the warning for a session (default: the newest one)")
    d.add_argument("session", nargs="?")
    sub.add_parser("setup", help="add the warning to your status line (same as `thrift-router allowance setup`)")
    args = p.parse_args(argv)
    if args.action == "setup":
        return allowance_main(["setup"])
    if args.action == "warn":
        if args.off:
            handover.warn_at(None)
            print("✅ Long-session warnings are off.")
        else:
            at = args.at if args.at is not None else 70
            if not 1 <= at <= 100:
                print("Choose a percent between 1 and 100.")
                return 1
            handover.warn_at(at)
            print(f"✅ Warning when a session reaches {at:g}% of its context.")
        return
    if args.action == "dismiss":
        sid = handover.dismiss(args.session)
        print(f"✅ Warning hidden for session {sid[:8]}." if sid else
              "No session readings yet. They appear after Claude Code's next response once the status line is set up.")
        return
    sessions = allowance.load_readings().get("sessions") or {}
    at = handover.settings().get("warn_context_percent", 70)
    print(f"🧵 Long-session warning: {'off' if not at else f'at {at:g}% of context'}")
    if not sessions:
        try:
            ready = allowance.setup_plan()["already_installed"]
        except (OSError, ValueError):
            ready = False
        print("   No readings yet. The status line is set up: readings appear after Claude Code's next response in "
              "an interactive session." if ready else
              "   No readings yet. Set up the status line with: thrift-router session setup")
        return
    dismissed = set(handover.settings().get("dismissed") or [])
    for sid, r in sorted(sessions.items(), key=lambda kv: -kv[1]["observed_at"])[:10]:
        age = int((time.time() - r["observed_at"]) // 60)
        note = " (warning hidden)" if sid in dismissed else ""
        print(f"   {sid[:8]}  {r['context_percent']:5.1f}% of context  seen {age} min ago  {r.get('cwd') or ''}{note}")


def agent_main(argv):
    from . import agent
    p = argparse.ArgumentParser(prog="thrift-router agent",
                                description="Thrift Agent, a cost coach: audit, pick a finding, build a benchmark, "
                                            "test it on your examples and report. It asks before changing anything.")
    p.add_argument("goal", nargs="?", default="cut my costs")
    p.add_argument("--project", default=".", help="the project to coach (default: this folder)")
    p.add_argument("--budget", type=float, default=1.0, help="the most the benchmark may spend (default 1.00)")
    p.add_argument("--think-budget", type=float, default=agent.THINK_BUDGET,
                   help="the most the agent's own thinking may spend (default 0.05)")
    p.add_argument("--steps", type=int, default=agent.MAX_STEPS, help="step limit (default 6)")
    p.add_argument("--demo", action="store_true", help="simulated responses, no API key, no cost")
    args = p.parse_args(argv)
    t = Thrift(demo=args.demo)
    ask = (lambda q: input(f"❓ {q} (y/n) ").strip().lower() == "y") if sys.stdin.isatty() else None
    try:
        out = agent.run(t, args.goal, args.project, args.budget, args.think_budget, args.steps, ask, args.demo)
    except (BudgetExceeded, CannotEnforceBudget, ValueError) as err:
        print(f"🛑 {err}")
        return 1
    print(agent.summary(out))


def memory_main(argv):
    from . import memory
    p = argparse.ArgumentParser(prog="thrift-router memory",
                                description="Saved conversations. Each belongs to one project folder.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="this project's conversations")
    sub.add_parser("legacy", help="older conversations (from before projects) waiting to be adopted")
    a = sub.add_parser("adopt", help="bring an older conversation into this project")
    a.add_argument("name")
    a.add_argument("--project", help="the project folder (default: this folder)")
    args = p.parse_args(argv)
    if args.cmd == "list":
        print("\n".join(memory.list_sessions()) or "No saved conversations in this project.")
    elif args.cmd == "legacy":
        names = memory.legacy_names()
        print("\n".join(names) if names else "No older conversations are waiting.")
    else:
        try:
            s = memory.adopt(args.name, args.project)
        except ValueError as err:
            print(f"🛑 {err}")
            return 1
        print(f"'{s.name}' now belongs to {s.project} ({len(s.messages)} messages).")
    return 0


def nexus_main(argv):
    from . import nexus
    from .benchmark import load_spec
    p = argparse.ArgumentParser(prog="thrift-router nexus",
                                description="Thrift Nexus: Claude models working together, only when it beats one "
                                            "model. Paid unless --demo, always within your limits.")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start a run")
    r.add_argument("goal")
    r.add_argument("--mode", default="auto", choices=nexus.MODES)
    r.add_argument("--max-usd", type=float, default=nexus.LIMITS["max_usd"], help="money limit (default 1.00)")
    r.add_argument("--rounds", type=int, default=nexus.LIMITS["max_rounds"], help="review or debate rounds (default 2)")
    r.add_argument("--max-models", type=int, default=nexus.LIMITS["max_models"], help="how many models may take part")
    r.add_argument("--models", help="allowed models, for example haiku,sonnet")
    r.add_argument("--minutes", type=float, default=nexus.LIMITS["max_seconds"] / 60, help="time limit (default 15)")
    r.add_argument("--check", action="append", default=[], help="a check that must pass (repeat for more)")
    r.add_argument("--requirements", default="", help="requirements every model is given")
    r.add_argument("--part", action="append", default=[], help="for parallel: one independent part (repeat)")
    r.add_argument("--max-parts", type=int, default=nexus.LIMITS["max_parts"], help="most parts for parallel (default 5)")
    r.add_argument("--with", dest="with_guests", action="append", default=[], choices=sorted(nexus.guests.GUESTS),
                   help="stage B: let an outside model you turned on (chatgpt) review or answer too")
    r.add_argument("--demo", action="store_true", help="simulated responses, no API key, no cost")
    g = sub.add_parser("guests", help="stage B: outside models (off by default)")
    gs = g.add_subparsers(dest="action", required=True)
    gs.add_parser("list", help="which outside models are on")
    ge = gs.add_parser("enable", help="turn an outside model on (shows a privacy warning)")
    ge.add_argument("name", choices=sorted(nexus.guests.GUESTS))
    ge.add_argument("--via", dest="via", required=True, choices=["codex", "api"],
                    help="codex: your ChatGPT sign-in through the Codex CLI; api: your OPENAI_API_KEY, paid per call")
    ge.add_argument("--model", help="the model (required with --backend api)")
    ge.add_argument("--price-in", type=float, help="api: dollars per million input tokens")
    ge.add_argument("--price-out", type=float, help="api: dollars per million output tokens")
    ge.add_argument("--yes", action="store_true", help="accept the privacy warning without asking")
    gd = gs.add_parser("disable", help="turn an outside model off")
    gd.add_argument("name", choices=sorted(nexus.guests.GUESTS))
    for name in ("status", "report", "pause", "stop"):
        x = sub.add_parser(name, help=f"{name} a run (default: the newest)")
        x.add_argument("run_id", nargs="?")
    x = sub.add_parser("resume", help="carry on a paused run; finished tasks are never repeated")
    x.add_argument("run_id", nargs="?")
    x.add_argument("--retry-unknown", action="store_true", help="send again a task whose outcome is unknown")
    x.add_argument("--demo", action="store_true")
    b = sub.add_parser("benchmark", help="compare one model with a Nexus mode on your examples")
    b.add_argument("--spec", required=True, help="your benchmark file (JSON)")
    b.add_argument("--mode", default="review", choices=[m for m in nexus.MODES if m not in ("auto", "solo", "recovery")])
    b.add_argument("--max-usd", type=float, default=2.0)
    b.add_argument("--demo", action="store_true")
    args = p.parse_args(argv)
    if args.cmd == "guests":
        return _guests_cmd(args)
    try:
        if args.cmd == "run":
            t = Thrift(demo=args.demo)
            limits = {"max_usd": args.max_usd, "max_rounds": args.rounds, "max_models": args.max_models,
                      "max_seconds": int(args.minutes * 60), "max_parts": args.max_parts,
                      "models": [m.strip() for m in args.models.split(",")] if args.models else None}
            w = nexus.run(t, args.goal, args.mode, limits=limits, check_names=args.check, required=args.check,
                          requirements=args.requirements, parts=args.part, with_guests=args.with_guests)
        elif args.cmd == "resume":
            w = nexus.resume(Thrift(demo=args.demo), args.run_id, args.retry_unknown)
        elif args.cmd == "benchmark":
            out = nexus.benchmark(Thrift(demo=args.demo), load_spec(args.spec), args.mode, args.max_usd)
            print(f"\n{out['verdict']}: {out['why']}")
            for name in ("solo", "nexus"):
                v = out[name]
                used = ("unknown" if v["used"] is None else
                        f"{v['used']:,} plan tokens" if out.get("unit") == "tokens" else f"${v['used']:.4f}")
                print(f"  {name}: {v['verified']}/{out['cases']} verified · {used} · {v['calls']} calls")
            print(f"  ({out['note']})")
            return 0
        else:
            w = nexus.load(args.run_id)
            if not w:
                print("No Nexus run was found.")
                return 1
            if args.cmd in ("pause", "stop"):
                nexus.control(w["run_id"], args.cmd)
                print(f"{w['run_id']} will {args.cmd} before its next call.")
                return 0
    except (BudgetExceeded, CannotEnforceBudget, ValueError, nexus.Busy) as err:
        print(f"🛑 {err}")
        return 1
    print(nexus.summary(w))
    if args.cmd == "report" and w.get("result"):
        print("\n" + w["result"]["answer"])
    return 0


def _guests_cmd(args):
    from . import guests
    if args.action == "list":
        for name in guests.GUESTS:
            print("🌐 " + guests.describe(name))
        print("   Outside models are optional and off by default. Turn one on with: "
              "thrift-router nexus guests enable chatgpt --via codex")
        return 0
    if args.action == "disable":
        guests.disable(args.name)
        print(f"✅ {guests.GUESTS[args.name]['label']} is off. Nexus runs use Claude models only.")
        return 0
    print("⚠️  " + guests.PRIVACY)
    if args.via == "codex":
        print("   Backend: your ChatGPT sign-in through the Codex CLI. It uses your ChatGPT plan's limits; Thrift "
              "removes API key variables from the run, so it never falls back to a paid key.")
    else:
        print("   Backend: the OpenAI API with your OPENAI_API_KEY, paid per call at the prices you give. A ChatGPT plan "
              "doesn't include API access.")
    if not args.yes and (not sys.stdin.isatty() or input("Turn it on? (y/n) ").strip().lower() != "y"):
        print("Nothing changed.")
        return 1
    try:
        guests.enable(args.name, args.via, args.model, args.price_in, args.price_out)
    except ValueError as err:
        print(f"❌ {err}")
        return 1
    print(f"✅ {guests.describe(args.name)}. Use it in a run with: thrift-router nexus run \"...\" --mode review "
          f"--with {args.name}")
    return 0


def model_day_main(argv):
    from . import modelday, rules
    p = argparse.ArgumentParser(prog="thrift-router model-day",
                                description="Model Day: when a new Claude model appears, re-run your saved workloads "
                                            "on it and get a short verdict. Checking is free; --run is paid and capped.")
    p.add_argument("--run", action="store_true", help="re-run your saved rules' benchmarks on newer models (paid)")
    p.add_argument("--budget", type=float, default=2.0, help="the most a Model Day run may spend (default 2.00)")
    p.add_argument("--model", help="test this model instead of the newest in each pinned family")
    p.add_argument("--workflow", action="store_true", help="print a GitHub Actions workflow that runs it weekly")
    p.add_argument("--demo", action="store_true", help="simulated responses, no API key, no cost")
    args = p.parse_args(argv)
    if args.workflow:
        print(modelday.WORKFLOW)
        return
    t = Thrift(demo=args.demo, refresh_models=True)
    saved = rules.all_rules()
    seen = modelday.check(t)
    if not seen["models"]:
        print("ℹ️ Claude Code lists model families (haiku, sonnet, opus), not model versions, so new models can't be "
              "detected this way. Detection needs the Models API (an API key; listing models is free). You can still "
              "test a model against your saved rules with --model, for example --model sonnet --run.")
    elif seen["first_check"]:
        print(f"🗓️ First check: {len(seen['models'])} model famil(ies) recorded. Future checks report new models.")
    for m in seen["new"]:
        print(f"🆕 New model since the last check: {m['id']} ({m['line']})")
    targets = ([{"line": args.model, "id": t._chosen_rung(args.model)["model"]["id"]}] if args.model
               else modelday.upgrades(t, saved))
    if not targets:
        if seen["models"]:
            print("Your saved rules already use the newest model in each family. Nothing to test.")
        return
    print("Newer models for your saved rules: " + ", ".join(m["id"] for m in targets))
    if not args.run:
        print(f"Run them (paid, at most ${args.budget:.2f}): thrift-router model-day --run --budget {args.budget:g}")
        return
    try:
        r = modelday.run(t, saved, targets, args.budget, demo=args.demo)
    except (BudgetExceeded, CannotEnforceBudget, ValueError) as err:
        print(f"🛑 {err}")
        return 1
    print(modelday.summary(r))


def read_main(argv):
    from . import longctx
    p = argparse.ArgumentParser(prog="thrift-router read",
                                description="Paid unless --demo: answer a question about many files. Thrift estimates "
                                            "reading everything, retrieval and fan-out first, and picks one.")
    p.add_argument("files", nargs="+", help="files or folders")
    p.add_argument("--question", "-q", required=True)
    p.add_argument("--mode", default="auto", choices=["auto", "long", "retrieve", "fanout"])
    p.add_argument("--model", default="sonnet", help="the model that answers (default sonnet)")
    p.add_argument("--worker", default="haiku", help="the model that reads parts in fan-out (default haiku)")
    p.add_argument("--max-usd", type=float, default=1.0, help="hard limit for this question (default 1.00)")
    p.add_argument("--plan", action="store_true", help="only show the estimates; no model calls")
    p.add_argument("--output", help="also save the answer: .md .txt .html .docx .pdf .pptx or .xlsx")
    p.add_argument("--demo", action="store_true", help="simulated responses, no API key, no cost")
    args = p.parse_args(argv)
    t = Thrift(demo=args.demo)
    from .providers import default_model
    args.model, args.worker = default_model(t, args.model), default_model(t, args.worker)
    files = longctx.load(args.files)
    if not files:
        print("No readable text files found.")
        return 1
    if args.plan:
        plan = longctx.plan(t, files, args.question, args.model, args.worker)
        print(longctx.label(plan, plan["choice"]))
        return
    try:
        r = longctx.run(t, files, args.question, args.mode, args.model, args.worker, args.max_usd, on_event=print)
    except (BudgetExceeded, CannotEnforceBudget, ValueError) as err:
        print(f"🛑 {err}")
        return 1
    print("\n" + r["answer"])
    if args.output:
        from .files import save_answer
        print(f"   💾 saved to {save_answer(r['answer'], args.output)}")
    cost = f"${r['cost_usd']:.4f}" if r["cost_complete"] else f"at least ${r['cost_usd']:.4f}"
    print(f"\n   {r['calls']} call(s), {cost}. Read: {', '.join(r['sources'][:8])}"
          + (" …" if len(r["sources"]) > 8 else ""))


def playbook_main(argv):
    from . import playbook
    p = argparse.ArgumentParser(prog="thrift-router playbook",
                                description="Thrift playbook: your notes and know-how, added to a request only when "
                                            "they match it. Plain Markdown files you can edit anywhere.")
    sub = p.add_subparsers(dest="action", required=True)
    i = sub.add_parser("init", help="create the playbook folder")
    i.add_argument("--path", help="where to keep it (default: Thrift's data folder)")
    a = sub.add_parser("add", help="add a note")
    a.add_argument("title")
    a.add_argument("--text", help="the note (or use --file)")
    a.add_argument("--file", help="read the note from this file")
    a.add_argument("--to", default="notes", choices=playbook.KINDS)
    a.add_argument("--tags", default="", help="comma-separated tags")
    g = sub.add_parser("ingest", help="add a web page, an HTML/Markdown/text file or a bookmarks file")
    g.add_argument("source", help="a URL or a file")
    g.add_argument("--to", default="notes", choices=playbook.KINDS)
    g.add_argument("--tags", default="")
    f = sub.add_parser("find", help="show which notes a request would use (no model calls)")
    f.add_argument("query", nargs="+")
    sub.add_parser("status", help="where it is, how many notes, and what it costs per question")
    args = p.parse_args(argv)
    tags = tuple(t.strip() for t in getattr(args, "tags", "").split(",") if t.strip())
    try:
        if args.action == "init":
            root = playbook.init(args.path)
            print(f"📒 Playbook ready: {root}\n   Add a note: thrift-router playbook add \"Title\" --text \"...\"")
        elif args.action == "add":
            text = Path(args.file).read_text(encoding="utf-8") if args.file else (args.text or "")
            if not text.strip():
                print("Give the note with --text or --file.")
                return 1
            print(f"✅ Added {playbook.add(args.title, text, args.to, tags)}")
        elif args.action == "ingest":
            for path in playbook.ingest(args.source, args.to, tags):
                print(f"✅ Added {path}")
        elif args.action == "find":
            found = playbook.search(" ".join(args.query))
            if not found:
                print("No note matches. The request would be sent without playbook notes.")
            for n in found:
                print(f"   {n['score']:>5}  {n['rel']}  {n['title']}")
        else:
            root = playbook.folder()
            if not (root / "index.md").exists():
                print("No playbook yet. Create one with: thrift-router playbook init")
                return
            c = playbook.cost_estimate(root)
            lines = playbook.index_lines(root)
            print(f"📒 {root}: {c['notes']} note(s), index {lines} lines"
                  + (" (over 200: shorten it)" if lines > playbook.INDEX_LIMIT else ""))
            print(f"   Per question: ~{c['full_tokens']:,} tokens if loaded in full, ~{c['retrieved_tokens']:,} with "
                  "the index plus a few matching notes (estimates).")
    except (ValueError, OSError) as err:
        print(f"❌ {err}")
        return 1


def rules_main(argv):
    from . import rules
    p = argparse.ArgumentParser(prog="thrift-router rules",
                                description="Did each saved rule deliver the saving its benchmark predicted? "
                                            "Compares the benchmark evidence with real use in Thrift's ledger. "
                                            "Zero model calls.")
    p.add_argument("name", nargs="?", help="one rule (default: all)")
    p.add_argument("--min", type=int, default=rules.MIN_REQUESTS, help="requests needed before comparing (default 10)")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    saved = rules.all_rules()
    if args.name:
        if args.name not in saved:
            print(f"No saved rule '{args.name}'. Saved rules: {', '.join(saved) or 'none'}")
            return 1
        saved = {args.name: saved[args.name]}
    if not saved:
        print("No saved rules yet. Save one from a benchmark with --save-rule NAME.")
        return
    results = [rules.delivery(n, r, min_requests=args.min) for n, r in saved.items()]
    print(json.dumps(results, indent=2) if args.json else "\n\n".join(rules.to_text(r) for r in results))


def helpers_main(argv):
    from .audit import helpers
    p = argparse.ArgumentParser(prog="thrift-router helpers",
                                description="Cheaper helpers: Claude Code subagents that run simple work on Haiku, "
                                            "ordinary work on Sonnet and careful reviews on Opus. Offline; previews "
                                            "unless you add --write.")
    p.add_argument("project", nargs="?", default=".", help="project folder (default: this folder)")
    p.add_argument("--user", action="store_true", help="for all your projects (~/.claude/agents) instead of this one")
    p.add_argument("--write", action="store_true", help="create the files (existing files are never changed)")
    p.add_argument("--remove", action="store_true", help="delete the helpers Thrift wrote, if you haven't edited them")
    p.add_argument("--days", type=int, default=14, help="how many days of sessions to look at (default 14)")
    p.add_argument("--json", action="store_true", help="print the plan as JSON")
    args = p.parse_args(argv)
    scope = "user" if args.user else "project"
    if args.remove:
        removed, kept = helpers.remove(args.project, scope)
        for f in removed:
            print(f"🗑️ removed {f}")
        for f in kept:
            print(f"✋ kept {f} (you edited it)")
        if not removed and not kept:
            print("Nothing to remove: Thrift hasn't written any helpers here.")
        return
    plan = helpers.plan(args.project, scope, days=args.days)
    written = helpers.write(plan) if args.write else None
    print(json.dumps({**plan, "written": written}, indent=2, default=str) if args.json
          else helpers.to_text(plan, written))


def classroar_csv_main(argv):
    from .localtools import classroar_csv as cc
    p = argparse.ArgumentParser(prog="thrift-router classroar-csv",
                                description="Check a ClassRoar question-bank CSV with plain Python: zero model calls.")
    p.add_argument("file", help="the CSV file")
    p.add_argument("--out", help="write it back to this file (kept byte for byte when nothing changes)")
    args = p.parse_args(argv)
    raw = Path(args.file).read_bytes()
    try:
        bank = cc.read(raw)
    except ValueError as err:
        print(f"❌ {err}")
        return 1
    problems = cc.check(bank)
    print(f"📄 {args.file}: {len(bank.rows)} questions, {len(bank.comments)} template comment line(s)")
    for prob in problems:
        print(f"   ❌ question {prob['question']} ({prob['type']}): {prob['problem']}")
    if not problems:
        print("   ✅ every question passed the checks")
    if args.out:
        data = cc.write(bank)
        Path(args.out).write_bytes(data)
        print(f"   💾 written to {args.out}" + (" (identical to the original)" if data == raw else ""))
    print("   🧮 model calls: 0 · cost: $0.00 (local Python)")
    print("   ℹ️ The rules are inferred from the ClassRoar template. Importing into the game is the final check.")
    return 1 if problems else 0


def _utf8_output():
    """Windows consoles and pipes may not be UTF-8; print emoji safely instead of crashing."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def main(argv=None):
    """The command line. A missing API key or Claude Code ends with a short message, not a traceback."""
    from .claude_code import ClaudeCodeError
    from .core import NoApiKey
    import urllib.error
    try:
        return _main(argv)
    except (NoApiKey, ClaudeCodeError) as err:
        sys.exit(f"⚠️ {err}")
    except urllib.error.HTTPError as err:  # OpenAI answered with an error: say why, without a traceback
        charged = ("Nothing was charged." if getattr(err, "status_code", None) else
                   "It may have been processed, so its reserved amount stays held: see thrift-router reconcile.")
        sys.exit(f"⚠️ OpenAI answered HTTP {err.code} ({err.msg}). {charged}")


def _main(argv=None):
    _utf8_output()
    argv = sys.argv[1:] if argv is None else argv
    options = argv[:argv.index("--")] if "--" in argv else argv  # after "--" everything is prompt text
    flag = next((a for a in options if a == "--backend" or a.startswith("--backend=")), None)
    if flag:  # works with every command: thrift-router --backend claude-code ...
        import os
        i = argv.index(flag)
        if flag == "--backend":
            value = argv[i + 1] if i + 1 < len(argv) else ""
            argv = argv[:i] + argv[i + 2:]
        else:
            value = flag.split("=", 1)[1]
            argv = argv[:i] + argv[i + 1:]
        if value not in ("api", "openai", "codex", "claude-code"):  # a typo must never fall back to the paid API
            sys.exit(f"thrift-router: --backend must be 'api' or 'claude-code' for Claude, or 'openai' or 'codex' for GPT, not '{value}'. Nothing was sent.")
        os.environ["THRIFT_BACKEND"] = value
    from .claude_code import ClaudeCodeError
    try:
        return _dispatch(argv)
    except ClaudeCodeError as err:  # Claude Code missing, not signed in, or a run that failed
        sys.exit(f"⚠️ {err}")


def reconcile_main(argv):
    """Money held for calls whose outcome is unknown, and settling one from a reliable figure."""
    from . import ledger
    from .accounting import Budget, SettlementConflict
    p = argparse.ArgumentParser(prog="thrift-router reconcile",
                                description="List reservations whose outcome is unknown, or settle one once you "
                                            "know the real figure (for example from the provider's usage page). "
                                            "Until then the full reserved amount stays counted against your limits.")
    p.add_argument("res_id", nargs="?", help="the reservation (res_...) to settle")
    p.add_argument("amount", nargs="?", type=float, help="what it really cost, in dollars")
    p.add_argument("--source", help="where the figure comes from (required when settling)")
    p.add_argument("--demo", action="store_true", help="the demo ledger")
    a = p.parse_args(argv)
    name = ledger.DEMO_LEDGER if a.demo else ledger.LIVE_LEDGER
    books = ledger.Books(name)
    if not a.res_id:
        held = books.held_reservations()
        if not held:
            print("✅ Nothing is waiting: every reservation has a known outcome.")
            return 0
        print("⏳ Waiting for a reliable figure (each amount is the most it could have cost, and stays counted):")
        for h in held:
            print(f"   {h['res_id']}  ${h['amount_usd']:.4f}  {h['status']}  {h['time']}")
        print("   Settle one with: thrift-router reconcile RES_ID AMOUNT --source \"provider usage page\"")
        return 0
    if a.amount is None:
        p.error("give the amount it really cost")
    try:
        entry = Budget(paths.load_config(), books).reconcile(a.res_id, a.amount, a.source)
    except (ValueError, SettlementConflict) as err:
        print(f"❌ {err}")
        return 1
    print(f"✅ {a.res_id} settled at ${entry['actual_usd']:.4f} ({entry['source']}). It was {entry['was']}.")
    return 0


COMMANDS = ("doctor", "providers", "audit", "compare", "benchmark", "allowance", "classroar-csv", "xray", "slim", "helpers",
            "rules", "playbook", "read", "model-day", "agent", "memory", "work", "nexus", "handover", "session",
            "reconcile", "batch-resolve", "feedback")
# words people type as commands that are really options
OPTION_WORDS = {"report": "--report", "status": "--report", "web": "--web", "dashboard": "--web", "help": "--help",
                "version": "--version", "demo": "--demo", "sessions": "--sessions", "batch": "--batch",
                "mcp": "--mcp", "config": "--init-config", "init": "--init-config"}


def _meant_command(words):
    """What a mistyped command was probably meant to be, or None for a real question. Without this check,
    `thrift-router benchmrk` would be sent to a paid model as a question."""
    import difflib
    first = words[0].lower()
    if any(ch.isspace() for ch in first) or first.startswith("/") or len(words) > 3:
        return None  # a quoted request, a /mode or a sentence
    if len(words) == 1 and first in OPTION_WORDS:
        return OPTION_WORDS[first]
    if len(words) == 1 and len(first) > 3:
        short = [c for c in COMMANDS if c.startswith(first)]  # "bench" for "benchmark"
        if short:
            return short[0]
    close = difflib.get_close_matches(first, COMMANDS, n=1, cutoff=0.75)
    return close[0] if close and len(first) > 3 else None


def _dispatch(argv):
    if argv and argv[0] == "doctor":
        from .doctor import main as doctor_main
        return doctor_main(argv[1:])
    if argv and argv[0] == "providers":
        from .providers import available, import_prices
        from .openai_api import Client
        p = argparse.ArgumentParser(prog="thrift-router providers")
        p.add_argument("--discover-openai", action="store_true")
        p.add_argument("--import-prices")
        p.add_argument("--use", choices=["api", "openai", "codex", "claude-code", "none"],
                       help="the provider Thrift uses when you don't give --backend (none: the Claude API, as before)")
        args = p.parse_args(argv[1:])
        try:
            print("Configured API credentials:", ", ".join(k for k, v in available().items() if v) or "none")
            if args.discover_openai:
                print("GPT model IDs (check text compatibility):", ", ".join(Client(None).models()))
            if args.import_prices:
                import_prices(args.import_prices)
                print("Updated GPT model order and tariffs. To use GPT without --backend: thrift-router providers --use openai")
            if args.use:
                from .providers import use
                use(args.use)
                print(f"Default provider: {args.use}." if args.use != "none" else "Default provider removed: the Claude API is used unless you give --backend.")
        except (ValueError, OSError) as err:
            p.error(str(err))
        return
    if argv and argv[0] == "audit":
        return audit_main(argv[1:])
    if argv and argv[0] == "compare":
        return compare_main(argv[1:])
    if argv and argv[0] == "benchmark":
        return benchmark_main(argv[1:])
    if argv and argv[0] == "allowance":
        return allowance_main(argv[1:])
    if argv and argv[0] == "classroar-csv":
        return classroar_csv_main(argv[1:])
    if argv and argv[0] == "xray":
        return xray_main(argv[1:])
    if argv and argv[0] == "slim":
        return slim_main(argv[1:])
    if argv and argv[0] == "helpers":
        return helpers_main(argv[1:])
    if argv and argv[0] == "rules":
        return rules_main(argv[1:])
    if argv and argv[0] == "playbook":
        return playbook_main(argv[1:])
    if argv and argv[0] == "read":
        return read_main(argv[1:])
    if argv and argv[0] == "model-day":
        return model_day_main(argv[1:])
    if argv and argv[0] == "agent":
        return agent_main(argv[1:])
    if argv and argv[0] == "memory":
        return memory_main(argv[1:])
    if argv and argv[0] == "work":
        from .work import cli as work_cli
        return work_cli.main(argv[1:])
    if argv and argv[0] == "nexus":
        return nexus_main(argv[1:])
    if argv and argv[0] == "handover":
        return handover_main(argv[1:])
    if argv and argv[0] == "session":
        return session_main(argv[1:])
    if argv and argv[0] == "reconcile":
        return reconcile_main(argv[1:])
    if argv and argv[0] == "batch-resolve":
        r = argparse.ArgumentParser(prog="thrift-router batch-resolve",
                                    description="Decide a batch whose submission outcome was unknown, after checking "
                                                "your batches in the Claude Console.")
        r.add_argument("local_ref", help="the local reference Thrift printed (batchref_...)")
        r.add_argument("--batch-id", help="the provider's batch id, if the batch was accepted")
        r.add_argument("--not-accepted", action="store_true", help="the provider has no such batch: release the hold")
        r.add_argument("--demo", action="store_true")
        a = r.parse_args(argv[1:])
        record = Thrift(demo=a.demo).batch_resolve(a.local_ref, a.batch_id, a.not_accepted)
        print(f"✅ {a.local_ref}: {record['status']}"
              + (f". Collect it with: thrift-router --batch-results {a.batch_id}" if a.batch_id else
                 ". The held amount has been released."))
        return
    if argv and argv[0] == "feedback" and len(argv) == 3 and argv[2] in ("good", "bad"):
        from . import ledger
        ledger.write({"kind": "feedback", "op_id": argv[1], "accepted": argv[2] == "good"})
        print(f"Thanks. Learning will treat {argv[1]} as {'accepted' if argv[2] == 'good' else 'not accepted'}.")
        return
    p = argparse.ArgumentParser(prog="thrift-router",
                                description="Thrift - find where Claude spending goes and test cheaper routes.",
                                epilog="New here? thrift-router doctor checks your setup. Free: doctor, audit --no-measure, --report, --demo. Paid (your API key): requests, "
                                       "chat, --web, --mcp, --batch, compare and benchmark without --demo. "
                                       "audit without --no-measure makes 4 tiny capped Claude Code calls.")
    p.add_argument("request", nargs="*", help="a request to answer once (start with /MODE to use a mode)")
    p.add_argument("-m", "--mode", help="write, code, debug, review, summarise, plan or your own")
    p.add_argument("-f", "--file", action="append", default=[], help="attach a file (repeat for more)")
    p.add_argument("-s", "--save", "--output", dest="save",
                   help="save the answer as a file: .md .txt .html .docx .pdf .pptx or .xlsx")
    p.add_argument("--session", help="remember the conversation under this name")
    p.add_argument("-w", "--workload", help="use a saved routing rule (no paid sorting)")
    p.add_argument("--try-once", action="store_true",
                   help="exactly one model request; if a check fails, you choose what happens next")
    p.add_argument("--model", help="with --try-once: haiku, sonnet, opus, fable or a model id (no paid sorting)")
    p.add_argument("--sessions", action="store_true", help="list saved conversations")
    p.add_argument("--batch", metavar="FILE_OR_FOLDER", help="many requests at half price")
    p.add_argument("--prompt", help="with --batch and a folder: the request for every file")
    p.add_argument("--step", type=int, choices=[1, 2, 3], help="with --batch: which step to use")
    p.add_argument("--no-wait", action="store_true", help="with --batch: send and exit")
    p.add_argument("--batch-results", metavar="BATCH_ID", help="collect a batch sent with --no-wait")
    p.add_argument("--out", help="folder for batch results")
    p.add_argument("--web", action="store_true", help="open the web page")
    p.add_argument("--port", type=int, default=8765, help="port for --web")
    p.add_argument("--mcp", action="store_true", help="run as an MCP server (for Claude Desktop / Code)")
    p.add_argument("--report", action="store_true", help="show the money report")
    p.add_argument("--days", type=int, default=7, help="days for the report")
    p.add_argument("--run-code", action="store_true", help="test code answers by running them")
    p.add_argument("--refresh-models", action="store_true", help="look for new models now")
    p.add_argument("--demo", action="store_true", help="practise without an API key")
    p.add_argument("--init-config", action="store_true", help="copy the settings to ~/.thrift-router to edit")
    p.add_argument("--version", action="version", version=f"thrift-router {__version__}")
    args = p.parse_args(argv)

    if args.request and "--" not in argv and not (args.mode or args.file or args.workload):
        meant = _meant_command(args.request)
        if meant:
            typed = " ".join(args.request)
            sys.exit(f"⚠️ '{args.request[0]}' is not a Thrift command. Did you mean: thrift-router {meant}\n"
                     f"   Nothing was sent. To ask it as a question: thrift-router -- {typed}")

    if args.init_config:
        print(paths.init_config())
        return
    if args.sessions:
        print("\n".join(list_sessions()) or "No saved conversations.")
        return
    if args.mcp:
        from .mcp_server import run
        run(demo=args.demo, run_code=args.run_code)
        return

    if args.report:  # free and offline: reads the local ledger only
        from . import ledger
        if args.demo:
            ledger.LEDGER_NAME = ledger.DEMO_LEDGER
        cfg = paths.load_config()
        print(ledger.build_report(cfg["prices_usd_per_million_tokens"], cfg["budget"], args.days))
        return

    overrides = {"run_code": {"enabled": True}} if args.run_code else None
    try:
        thrift = Thrift(config=overrides, demo=args.demo, refresh_models=args.refresh_models)
    except (ValueError, RuntimeError) as err:  # e.g. Claude Code missing, or it would bill an API key
        sys.exit(f"⚠️ {err}")
    for notice in thrift.notices:
        print(f"ℹ️ {notice}")

    if args.web:
        from .web import serve
        serve(thrift, args.port, project_dir=Path.cwd())
    elif args.batch_results:
        try:
            rows = thrift.batch_collect(args.batch_results, args.out)
        except ValueError as err:
            sys.exit(f"⚠️ {err}")
        print("⏳ Not finished yet. Try again later." if rows is None else _batch_summary(rows))
    elif args.batch:
        items, is_folder = read_batch_items(args.batch)
        if is_folder and not args.prompt:
            sys.exit("With a folder, add --prompt to say what to do with each file.")
        if args.no_wait:
            try:
                batch_id = thrift.batch_submit(items, args.mode, args.step, args.prompt)
            except (BatchSubmissionUnknown, ValueError) as err:
                sys.exit(f"⚠️ {err}")
            print(f"📦 Batch sent: {batch_id}\nCollect it later with: thrift-router --batch-results {batch_id}")
        else:
            try:
                batch_id, rows = thrift.batch_run(items, args.mode, args.step, args.prompt, args.out, on_event=print)
            except (BatchSubmissionUnknown, ValueError) as err:
                sys.exit(f"⚠️ {err}")
            print(_batch_summary(rows))
    elif args.request:
        mode, text = parse_mode(" ".join(args.request), thrift.modes)
        ask_and_print(thrift, text, args.mode or mode, args.file, args.session, args.save, args.workload,
                      try_once=args.try_once, model=args.model)
    else:
        chat(thrift, args.session or "chat")


def _batch_summary(rows):
    verified = sum(1 for r in rows if r["status"] == "verified")
    failed = [r for r in rows if r["status"] == "failed"]
    known = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    unknown = len(rows) - len(known)
    lines = [f"📦 {len(rows)} item(s): {verified} verified, {len(failed)} failed, "
             f"{len(rows) - verified - len(failed)} unverified (no required checks passed or ran).",
             f"   Calculated cost (batch price): ${sum(known):.4f}" + (f" + {unknown} unknown" if unknown else "")]
    if rows and not any(r["newly_recorded"] for r in rows):
        lines.append("   These results were already collected before, so nothing was charged or recorded twice.")
    lines += [f"   ❌ {r['name']}: {r['problems']}" for r in failed]
    if rows and rows[0].get("saved_to"):
        lines.append(f"💾 Answers saved in {Path(rows[0]['saved_to']).parent}")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
