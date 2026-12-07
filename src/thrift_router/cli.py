"""
cli.py - the thrift-router command.

  thrift-router                               chat (with memory)
  thrift-router "your request"                one request
  thrift-router --mode code "a CSV parser"    use a mode
  thrift-router -f report.pdf "Summarise"     attach files (PDF, Word, images, code)
  thrift-router --save answer.docx "..."      save the answer (.md .txt .html .docx)
  thrift-router --session work "..."          remember the conversation
  thrift-router --batch prompts.txt           many requests at half price
  thrift-router --web                         open the web page
  thrift-router --mcp                         run as an MCP server
  thrift-router --report                      money and token report
  thrift-router --demo ...                    practise with no API key
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__, paths
from .core import BudgetExceeded, Thrift
from .files import FileError
from .memory import Session, list_sessions

HELP = """Commands:
  /MODE <text>      use a mode, e.g. /code, /debug, /review, /write, /summarise, /plan
  /file <path>      attach a file to your next message (repeat for more files)
  /save <path>      save the last answer (.md .txt .html .docx)
  /clear            forget this conversation
  /report           money and token report for the last 7 days
  /models           show the models Thrift found
  /help             show this help
  /quit             exit
Anything else goes to Haiku, who chooses the step for you."""


def ask_and_print(thrift, text, mode=None, files=None, session=None, save_as=None):
    """Ask, handle the budget question and print the result. Returns the Result or None."""
    try:
        try:
            result = thrift.ask(text, mode=mode, files=files, session=session, save_as=save_as,
                                on_event=lambda m: print("   " + m))
        except BudgetExceeded as err:
            if not sys.stdin.isatty() or input(f"⚠️ {err} Continue anyway? (y/n) ").strip().lower() != "y":
                print("Stopped.")
                return None
            result = thrift.ask(text, mode=mode, files=files, session=session, save_as=save_as,
                                allow_over_budget=True, on_event=lambda m: print("   " + m))
    except (FileError, ValueError) as err:
        print(f"❌ {err}")
        return None
    print(result.label)
    print(f"   💷 this request: ${result.cost_usd:.4f}")
    if result.saved_to:
        print(f"   💾 saved to {result.saved_to}")
    print()
    print(result.answer)
    return result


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
    session = Session(session_name)
    print("🪙 Thrift - spend tokens wisely" + ("  (demo mode)" if thrift.demo else ""))
    print("Ladder: " + "  →  ".join(f"{r['model']} ({r['effort']})" for r in thrift.info()["ladder"]))
    if not session.is_empty:
        print(f"Continuing conversation '{session_name}'. Type /clear to start fresh.")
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


def main(argv=None):
    p = argparse.ArgumentParser(prog="thrift-router",
                                description="Thrift - spend tokens wisely. A money-saving Claude model router.")
    p.add_argument("request", nargs="*", help="a request to answer once (start with /MODE to use a mode)")
    p.add_argument("-m", "--mode", help="write, code, debug, review, summarise, plan or your own")
    p.add_argument("-f", "--file", action="append", default=[], help="attach a file (repeat for more)")
    p.add_argument("-s", "--save", help="save the answer: .md .txt .html or .docx")
    p.add_argument("--session", help="remember the conversation under this name")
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

    overrides = {"run_code": {"enabled": True}} if args.run_code else None
    thrift = Thrift(config=overrides, demo=args.demo, refresh_models=args.refresh_models)

    if args.report:
        print(thrift.report(args.days))
    elif args.web:
        from .web import serve
        serve(thrift, args.port)
    elif args.batch_results:
        rows = thrift.batch_collect(args.batch_results, args.out)
        print("⏳ Not finished yet. Try again later." if rows is None else _batch_summary(rows))
    elif args.batch:
        items, is_folder = read_batch_items(args.batch)
        if is_folder and not args.prompt:
            sys.exit("With a folder, add --prompt to say what to do with each file.")
        if args.no_wait:
            batch_id = thrift.batch_submit(items, args.mode, args.step, args.prompt)
            print(f"📦 Batch sent: {batch_id}\nCollect it later with: thrift-router --batch-results {batch_id}")
        else:
            batch_id, rows = thrift.batch_run(items, args.mode, args.step, args.prompt, args.out,
                                              on_event=print)
            print(_batch_summary(rows))
    elif args.request:
        mode, text = parse_mode(" ".join(args.request), thrift.modes)
        ask_and_print(thrift, text, args.mode or mode, args.file, args.session, args.save)
    else:
        chat(thrift, args.session or "chat")


def _batch_summary(rows):
    ok = sum(1 for r in rows if r["passed"])
    cost = sum(r["cost_usd"] for r in rows)
    lines = [f"✅ {ok} of {len(rows)} passed the checks. Total cost: ${cost:.4f} (half price)"]
    lines += [f"   ❌ {r['name']}: {r['problems']}" for r in rows if not r["passed"]]
    if rows and rows[0].get("saved_to"):
        lines.append(f"💾 Answers saved in {Path(rows[0]['saved_to']).parent}")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
