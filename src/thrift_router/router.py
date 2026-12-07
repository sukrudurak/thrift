"""
router.py - Thrift, the money-saving Claude model router.

How one request travels:
  1. Haiku (the receptionist) reads the request and suggests a step.
     A mode such as /worksheet skips this and uses a fixed step instead.
  2. The learning log can change the starting step.
  3. The chosen model answers. Free Python checks test the answer.
  4. Small style problems -> one cheap retry with the same model.
     Low confidence or broken code -> move up one step.
  5. Every call is written to the learning log for the report.

Run:  thrift-router                    (chat)
      thrift-router "your request"     (one request)
      thrift-router --report           (money report)
      thrift-router --demo             (practise with no API key)
      thrift-router --init-config      (make your own settings file)
"""

import argparse
import json
import re
import sys

from . import checks
from . import discovery
from . import ledger, paths
from . import __version__

CONFIG = paths.load_config()

TASK_TYPES = ["worksheet", "marking", "lesson", "writing", "question",
              "coding", "debugging", "planning", "review", "other"]

RECEPTIONIST_PROMPT = """You are a receptionist who sends each request to the cheapest model that can do it well.

Steps:
1 = Sonnet: clear everyday tasks with one main goal (worksheets, emails, explanations, quiz questions, small code fixes, single-file scripts, marking with a mark scheme, summaries).
2 = Opus: big connected tasks (changes across many files, project plans, long documents, hard debugging, anything a step-1 model already failed).
3 = Fable: hard but SHORT questions where expert judgement matters (final reviews, architecture decisions, "what is wrong" after others failed). Never for long output.

Most requests are step 1. Choose a higher step only with a clear reason.
task_type must be one of: {types}.
Reply with JSON only: {{"step": 1, "task_type": "worksheet", "reason": "max 8 words"}}"""

WORKER_SYSTEM = """You are a helpful assistant for a programming teacher in the UK.
Always use British English. Never put a comma before the words "and" or "but".
Write in simple, clear sentences for beginners.

After your answer, add one final line exactly like this:
CONFIDENCE: n/10
where n shows how sure you are that the answer is fully correct and complete."""


# ---------------------------------------------------------------- API helpers

def call_model(client, model, effort, max_tokens, system, prompt, role, step, task_type):
    """Send one request, log its tokens and cost, return the text."""
    kwargs = dict(
        model=model["id"],
        max_tokens=max_tokens,
        # cache_control: the same system prompt is sent every time, so caching makes it cheaper
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": prompt}],
    )
    if effort:
        kwargs["extra_body"] = {"output_config": {"effort": effort}}
    try:
        response = client.messages.create(**kwargs)
    except Exception as err:
        # Safety rule: if the effort setting is the problem, try once without it.
        if effort and "effort" in str(err).lower():
            kwargs.pop("extra_body")
            effort = None
            response = client.messages.create(**kwargs)
        else:
            raise

    text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
    u = response.usage
    usage = {k: getattr(u, k, 0) or 0 for k in
             ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
    cost = ledger.cost_usd(usage, model["line"], CONFIG["prices_usd_per_million_tokens"])
    ledger.write({"kind": "call", "role": role, "model_id": model["id"],
                  "model_name": short_name(model), "line": model["line"], "effort": effort,
                  "step": step, "task_type": task_type, "cost_usd": cost, **usage})
    return text, cost


def short_name(model):
    return model["display_name"].replace("Claude ", "")


# ---------------------------------------------------------------- the router

class Thrift:
    def __init__(self, client, refresh_models=False):
        self.client = client
        models = discovery.get_models(client, CONFIG["models_cache_hours"], refresh_models)
        # Build the ladder from whichever families this account really has.
        self.ladder = []
        for rung in CONFIG["ladder"]:
            if rung["line"] in models:
                self.ladder.append({**rung, "model": {**models[rung["line"]], "line": rung["line"]}})
        if not self.ladder:
            sys.exit("No Sonnet, Opus or Fable model was found for this API key.")
        rec = CONFIG["receptionist"]
        self.receptionist = ({**rec, "model": {**models[rec["line"]], "line": rec["line"]}}
                             if rec["line"] in models else None)

    def rung(self, step):
        """Return the ladder rung for a step (or the nearest one that exists)."""
        for r in self.ladder:
            if r["step"] >= step:
                return r
        return self.ladder[-1]

    # -------------------------------------------------- 1. receptionist
    def sort_request(self, request):
        if not self.receptionist:
            return 1, "other", "no receptionist model found"
        r = self.receptionist
        prompt = RECEPTIONIST_PROMPT.format(types=", ".join(TASK_TYPES)) + "\n\nRequest:\n" + request[:3000]
        text, _ = call_model(self.client, r["model"], discovery.pick_effort(r["model"], r["effort"]),
                             r["max_tokens"], "You only reply with JSON.", prompt,
                             "receptionist", 0, "sorting")
        try:
            data = json.loads(re.search(r"\{.*\}", text, re.DOTALL).group(0))
            step = min(max(int(data.get("step", 1)), 1), 3)
            task = data.get("task_type", "other")
            return step, task if task in TASK_TYPES else "other", data.get("reason", "")
        except (AttributeError, ValueError, TypeError):
            return 1, "other", "receptionist reply was unclear, starting cheap"

    # -------------------------------------------------- main flow
    def handle(self, request, mode=None, show=print, ask=input):
        # Step 1: decide where to start
        if mode:
            m = CONFIG["modes"][mode]
            step, task_type, reason = m["start_step"], m["task_type"], f"/{mode} mode"
            request = m["instructions"] + "\n\n" + request
            check_names = m["checks"]
        else:
            step, task_type, reason = self.sort_request(request)
            check_names = CONFIG["checks_by_task_type"].get(task_type, CONFIG["checks_by_task_type"]["default"])

        # Step 2: the learning log may change the start
        step, learned_note = ledger.learned_start_step(task_type, step, CONFIG["learning"])
        start_step = step

        # Budget rules
        spent, fable_calls = ledger.today_spend()
        max_step = 3
        if fable_calls >= CONFIG["budget"]["fable_calls_per_day"]:
            max_step = 2
        if spent >= CONFIG["budget"]["daily_usd"]:
            answer = ask(f"⚠️ Today's budget (${CONFIG['budget']['daily_usd']:.2f}) is used up "
                         f"(${spent:.2f} spent). Continue anyway? (y/n) ")
            if answer.strip().lower() != "y":
                return None
        step = min(step, max_step)

        # Steps 3 and 4: answer, check, retry or move up
        prompt = request
        retries_left = CONFIG["retries_at_same_step"]
        total_cost = 0.0
        while True:
            rung = self.rung(step)
            model = rung["model"]
            effort = discovery.pick_effort(model, rung["effort"])
            text, cost = call_model(self.client, model, effort, rung["max_tokens"],
                                    WORKER_SYSTEM, prompt, "answer", rung["step"], task_type)
            total_cost += cost
            answer, confidence = checks.split_confidence(text)
            results = checks.run_checks(answer, check_names, confidence, CONFIG["confidence_threshold"])
            failed = [(n, msg) for n, ok, msg in results if not ok]

            if not failed:
                break

            only_style = all(n in checks.FIXABLE_AT_SAME_STEP for n, _ in failed)
            problems = "; ".join(msg for _, msg in failed)
            can_move_up = rung["step"] < min(max_step, self.ladder[-1]["step"])

            if only_style and retries_left > 0:
                retries_left -= 1
                show(f"   🔁 Fixing at the same step: {problems}")
                prompt = (f"{request}\n\nYour previous answer had these problems: {problems}.\n"
                          f"Previous answer:\n{answer}\n\nWrite the full corrected answer.")
                relabel_last_call("retry")
                continue

            if can_move_up:
                show(f"   ⬆️  Moving up from {short_name(model)}: {problems}")
                relabel_last_call("failed")
                step = rung["step"] + 1
                retries_left = CONFIG["retries_at_same_step"]
                short = answer[:CONFIG["escalation_answer_chars"]]
                prompt = (f"{request}\n\n---\nA cheaper model tried this first. Problems found: {problems}.\n"
                          f"Its answer (shortened):\n{short}\n---\nGive a complete, correct answer.")
                continue

            show(f"   ⚠️  Best available answer, but: {problems}")
            break

        ledger.write({"kind": "request", "task_type": task_type, "mode": mode,
                      "start_step": start_step, "final_step": rung["step"],
                      "final_model": short_name(model), "cost_usd": round(total_cost, 6)})

        # Step 5: the label that shows the decision
        notes = [n for n in (reason, learned_note) if n]
        if max_step == 2 and step == 2 and start_step >= 3:
            notes.append("Fable daily limit reached")
        label = f"🔹 {short_name(model)} · {effort or 'default'} · {task_type} task · step {rung['step']}"
        show(label + (f"   ({'; '.join(notes)})" if notes else ""))
        show(f"   💷 this request: ${total_cost:.4f}\n")
        show(answer)
        return answer


def relabel_last_call(role):
    """Change the role of the last logged call (answer -> retry or failed)."""
    lines = ledger.LEDGER_FILE.read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    last["role"] = role
    lines[-1] = json.dumps(last)
    ledger.LEDGER_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- command line

HELP = """Commands:
  /worksheet <text>   worksheet mode (starts at Sonnet)
  /marking <text>     marking mode (starts at Sonnet)
  /debug <text>       debugging mode (starts at Opus)
  /review <text>      expert review mode (starts at Fable)
  /report             money and token report for the last 7 days
  /models             show the models found today
  /help               show this help
  /quit               exit
Anything else goes to Haiku, who chooses the step for you."""


def parse_mode(text):
    match = re.match(r"^/(\w+)\s*(.*)$", text.strip(), re.DOTALL)
    if match and match.group(1) in CONFIG["modes"]:
        return match.group(1), match.group(2)
    return None, text


def main():
    parser = argparse.ArgumentParser(description="Thrift - money-saving Claude model router")
    parser.add_argument("request", nargs="*", help="a request to answer once")
    parser.add_argument("--report", action="store_true", help="show the money report")
    parser.add_argument("--days", type=int, default=7, help="days for the report")
    parser.add_argument("--refresh-models", action="store_true", help="look for new models now")
    parser.add_argument("--demo", action="store_true", help="practise without an API key")
    parser.add_argument("--init-config", action="store_true", help="copy the settings to ~/.thrift-router to edit")
    parser.add_argument("--version", action="version", version=f"thrift-router {__version__}")
    args = parser.parse_args()

    if args.init_config:
        print(paths.init_config())
        return

    if args.demo:
        ledger.LEDGER_FILE = ledger.LEDGER_FILE.with_name("demo_ledger.jsonl")
        discovery.CACHE_FILE = discovery.CACHE_FILE.with_name("demo_models_cache.json")

    if args.report:
        print(ledger.build_report(CONFIG["prices_usd_per_million_tokens"], CONFIG["budget"], args.days))
        return

    if args.demo:
        from . import demo_client
        client = demo_client.DemoClient()
    else:
        import anthropic
        client = anthropic.Anthropic()

    router = Thrift(client, args.refresh_models)

    if args.request:
        mode, text = parse_mode(" ".join(args.request))
        router.handle(text, mode)
        return

    print("🪙 Thrift - spend tokens wisely" + (" (demo mode)" if args.demo else ""))
    print("Ladder: " + "  →  ".join(f"{short_name(r['model'])} ({r['effort']})" for r in router.ladder))
    print("Type /help for commands.\n")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text in ("/quit", "/exit"):
            break
        if text == "/help":
            print(HELP)
        elif text == "/report":
            print(ledger.build_report(CONFIG["prices_usd_per_million_tokens"], CONFIG["budget"], args.days))
        elif text == "/models":
            for r in [router.receptionist] + router.ladder:
                if r:
                    print(f"  {r['line']:<7} {r['model']['id']}  (effort {r['effort']})")
        else:
            mode, request = parse_mode(text)
            print()
            router.handle(request, mode)
        print()


if __name__ == "__main__":
    main()
