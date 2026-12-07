"""
core.py - the Thrift class. Use it in your own Python code:

    from thrift_router import Thrift

    thrift = Thrift()                       # reads ANTHROPIC_API_KEY
    result = thrift.ask("Explain recursion simply")
    print(result.label)                     # 🔹 Sonnet 5.5 · high · question task · step 1
    print(result.answer)
    print(result.cost_usd)

How one request travels:
  1. Haiku (the receptionist) reads the request and suggests a step.
     A mode such as "code" or "review" skips this and uses a fixed step.
  2. The learning log can change the starting step.
  3. The chosen model answers. Free checks test the answer.
  4. Small style problems -> one cheap retry with the same model.
     Low confidence, broken code or failed rules -> move up one step.
  5. Every call is logged for the learning log, the budget and the report.
"""

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from pathlib import Path

from . import checks, discovery, ledger, paths
from . import files as filetools
from .memory import Session

TASK_TYPES = ["writing", "question", "summary", "analysis", "coding",
              "debugging", "planning", "review", "other"]

RECEPTIONIST_PROMPT = """You are a receptionist who sends each request to the cheapest AI model that can do it well.

Steps:
1 = Sonnet: clear everyday tasks with one main goal (writing, emails, explanations, summaries, questions, small code changes, single-file scripts, simple data work).
2 = Opus: big connected tasks (changes across many files, project plans, long documents, hard debugging, deep analysis, anything a step-1 model already failed).
3 = Fable: hard but SHORT questions where expert judgement matters (final reviews, architecture decisions, subtle problems others missed). Never for long output.

Most requests are step 1. Choose a higher step only with a clear reason.
task_type must be one of: {types}.{hint}
Reply with JSON only: {{"step": 1, "task_type": "writing", "reason": "max 8 words"}}"""

CONFIDENCE_RULE = """

After your answer, add one final line exactly like this:
CONFIDENCE: n/10
where n shows how sure you are that the answer is fully correct and complete."""


class BudgetExceeded(Exception):
    """Raised when the daily or monthly budget is used up (unless allow_over_budget=True)."""


@dataclass
class Result:
    answer: str
    label: str
    model: str
    model_id: str
    effort: str
    step: int
    start_step: int
    task_type: str
    reason: str
    cost_usd: float
    events: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    alerts: list = field(default_factory=list)
    saved_to: str = None

    def __str__(self):
        return self.answer

    def to_dict(self):
        return asdict(self)


def short_name(model):
    return model["display_name"].replace("Claude ", "")


class Thrift:
    """The money-saving Claude model router."""

    def __init__(self, api_key=None, config=None, client=None, demo=False,
                 data_dir=None, refresh_models=False):
        if data_dir:
            paths.set_data_dir(data_dir)
        self.config = paths.load_config(config)
        self.demo = demo
        cache_name = "models_cache.json"
        if demo:
            ledger.LEDGER_NAME = "demo_ledger.jsonl"
            cache_name = "demo_models_cache.json"
        if client is None:
            if demo:
                from .demo_client import DemoClient
                client = DemoClient()
            else:
                import anthropic
                client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.client = client

        models = discovery.get_models(client, self.config["models_cache_hours"], refresh_models, cache_name)

        def rung(settings):
            line = settings["line"]
            return {**settings, "model": {**models[line], "line": line}} if line in models else None

        self.ladder = [r for r in (rung(s) for s in self.config["ladder"]) if r]
        if not self.ladder:
            raise RuntimeError("No Sonnet, Opus or Fable model was found for this API key.")
        self.receptionist = rung(self.config["receptionist"])
        self.summariser = rung(self.config["summariser"]) or self.ladder[0]

    # ------------------------------------------------------------ information

    @property
    def modes(self):
        return self.config["modes"]

    def info(self):
        return {
            "ladder": [{"step": r["step"], "model": short_name(r["model"]), "model_id": r["model"]["id"],
                        "effort": r["effort"]} for r in self.ladder],
            "receptionist": short_name(self.receptionist["model"]) if self.receptionist else None,
            "modes": {name: {"start_step": m["start_step"], "task_type": m["task_type"]}
                      for name, m in self.modes.items()},
            "demo": self.demo,
        }

    def report(self, days=7):
        return ledger.build_report(self.config["prices_usd_per_million_tokens"], self.config["budget"], days)

    def report_data(self, days=7):
        return ledger.report_data(self.config["prices_usd_per_million_tokens"], self.config["budget"], days)

    def rung(self, step):
        """The ladder rung for a step (or the nearest one that exists)."""
        for r in self.ladder:
            if r["step"] >= step:
                return r
        return self.ladder[-1]

    # ------------------------------------------------------------ API call

    def _call(self, rung, max_tokens, system, messages, role, step, task_type):
        model = rung["model"]
        effort = discovery.pick_effort(model, rung["effort"])
        kwargs = dict(model=model["id"], max_tokens=max_tokens, messages=messages,
                      # the same system prompt is sent every time, so caching makes it cheaper
                      system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}])
        if effort:
            kwargs["extra_body"] = {"output_config": {"effort": effort}}
        try:
            response = self.client.messages.create(**kwargs)
        except Exception as err:
            if effort and "effort" in str(err).lower():  # safety rule: try once without effort
                kwargs.pop("extra_body")
                effort = None
                response = self.client.messages.create(**kwargs)
            else:
                raise
        text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        cost = self._log_call(model, effort, response.usage, role, step, task_type)
        return text, cost, effort

    def _log_call(self, model, effort, usage_obj, role, step, task_type, batch=False):
        usage = {k: getattr(usage_obj, k, 0) or 0 for k in
                 ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
        cost = ledger.cost_usd(usage, model["line"], self.config["prices_usd_per_million_tokens"], batch)
        ledger.write({"kind": "call", "role": role, "model_id": model["id"], "model_name": short_name(model),
                      "line": model["line"], "effort": effort, "step": step, "task_type": task_type,
                      "cost_usd": cost, **usage})
        return cost

    # ------------------------------------------------------------ prompts

    def _system_prompt(self, extra=""):
        style = self.config.get("style", {})
        lines = ["You are a helpful, accurate assistant. Answer the request fully and clearly."]
        if style.get("language"):
            lines.append(f"Always write in {style['language']}.")
        lines += [f"- {rule}" for rule in style.get("rules", [])]
        return "\n".join(lines) + extra + CONFIDENCE_RULE

    def _sort(self, request, file_names, session):
        if not self.receptionist:
            return 1, "other", "no receptionist model found"
        hint = ""
        if session and session.last_task_type:
            hint = (f"\nThis is a follow-up in a conversation. The previous task type was "
                    f"{session.last_task_type}. Keep it unless the topic clearly changes.")
        prompt = RECEPTIONIST_PROMPT.format(types=", ".join(TASK_TYPES), hint=hint)
        prompt += "\n\nRequest:\n" + request[:3000]
        if file_names:
            prompt += "\nAttached files: " + ", ".join(file_names)
        r = self.receptionist
        text, _, _ = self._call(r, r["max_tokens"], "You only reply with JSON.",
                                [{"role": "user", "content": prompt}], "receptionist", 0, "sorting")
        try:
            data = json.loads(re.search(r"\{.*\}", text, re.DOTALL).group(0))
            step = min(max(int(data.get("step", 1)), 1), 3)
            task = data.get("task_type", "other")
            return step, task if task in TASK_TYPES else "other", data.get("reason", "")
        except (AttributeError, ValueError, TypeError):
            return 1, "other", "receptionist reply was unclear, starting cheap"

    def _summarise(self, old_summary, transcript):
        prompt = ("Summarise this conversation for later use. Keep every fact, decision, name, number, "
                  "requirement and open question. Be short.\n\n"
                  f"Earlier summary:\n{old_summary or '(none)'}\n\nNew messages:\n{transcript}")
        r = self.summariser
        text, _, _ = self._call(r, r["max_tokens"], "You write short, complete summaries.",
                                [{"role": "user", "content": prompt}], "memory", 0, "memory")
        return checks.split_confidence(text)[0]

    # ------------------------------------------------------------ main entry

    def ask(self, prompt, mode=None, files=None, session=None, save_as=None,
            allow_over_budget=False, on_event=None):
        """
        Answer one request with the cheapest model that passes the checks.

        prompt             your request
        mode               optional: "write", "code", "debug", "review", "summarise", "plan" or your own
        files              optional list of file paths (PDF, Word, images, code, text)
        session            optional session name: Thrift remembers the conversation
        save_as            optional file path: .md, .txt, .html or .docx
        allow_over_budget  answer even if the budget is used up
        on_event           optional function that receives progress messages
        """
        cfg = self.config
        events = []

        def emit(message):
            events.append(message)
            if on_event:
                on_event(message)

        if mode and mode not in self.modes:
            raise ValueError(f"Unknown mode '{mode}'. Modes: {', '.join(self.modes)}")
        problem = ledger.over_budget(cfg["budget"])
        if problem and not allow_over_budget:
            raise BudgetExceeded(problem)

        sess = Session(session) if isinstance(session, str) else session
        blocks, file_names = [], []
        for path in files or []:
            blocks += filetools.file_to_blocks(path, cfg["files"]["max_mb"])
            file_names.append(str(path).replace("\\", "/").split("/")[-1])

        # 1. where to start
        if mode:
            m = self.modes[mode]
            step, task_type, reason = m["start_step"], m["task_type"], f"{mode} mode"
            request = m["instructions"] + "\n\n" + prompt
            check_names = m["checks"]
        else:
            step, task_type, reason = self._sort(prompt, file_names, sess)
            request = prompt
            check_names = cfg["checks_by_task_type"].get(task_type, cfg["checks_by_task_type"]["default"])

        # 2. learning log
        step, learned_note = ledger.learned_start_step(task_type, step, cfg["learning"])
        start_step = step
        max_step = 3
        if ledger.spend_summary()["fable_today"] >= cfg["budget"]["fable_calls_per_day"]:
            max_step = 2
        step = min(step, max_step)

        # 3 and 4. answer, check, retry or move up
        history = sess.history() if sess else []
        system = self._system_prompt(sess.system_note() if sess else "")
        ctx = {"threshold": cfg["confidence_threshold"], "run_code": cfg["run_code"]}
        current = request
        retries_left = cfg["retries_at_same_step"]
        total_cost = 0.0
        while True:
            rung = self.rung(step)
            messages = history + [{"role": "user", "content": blocks + [{"type": "text", "text": current}]}]
            text, cost, effort = self._call(rung, rung["max_tokens"], system, messages,
                                            "answer", rung["step"], task_type)
            total_cost += cost
            answer, ctx["confidence"] = checks.split_confidence(text)
            results = checks.run_checks(answer, check_names, task_type, ctx, cfg.get("custom_checks", []))
            failed = [r for r in results if not r["passed"]]
            if not failed:
                break

            problems = "; ".join(r["message"] for r in failed)
            can_move_up = rung["step"] < min(max_step, self.ladder[-1]["step"])
            if all(r["fixable"] for r in failed) and retries_left > 0:
                retries_left -= 1
                emit(f"🔁 Fixing at the same step: {problems}")
                ledger.relabel_last_call("retry")
                current = (f"{request}\n\nYour previous answer had these problems: {problems}.\n"
                           f"Previous answer:\n{answer}\n\nWrite the full corrected answer.")
                continue
            if can_move_up:
                emit(f"⬆️ Moving up from {short_name(rung['model'])}: {problems}")
                ledger.relabel_last_call("failed")
                step = rung["step"] + 1
                retries_left = cfg["retries_at_same_step"]
                short = answer[:cfg["escalation_answer_chars"]]
                current = (f"{request}\n\n---\nA cheaper model tried this first. Problems found: {problems}.\n"
                           f"Its answer (shortened):\n{short}\n---\nGive a complete, correct answer.")
                continue
            emit(f"⚠️ Best available answer, but: {problems}")
            break

        model = rung["model"]
        ledger.write({"kind": "request", "task_type": task_type, "mode": mode, "start_step": start_step,
                      "final_step": rung["step"], "final_model": short_name(model),
                      "cost_usd": round(total_cost, 6)})

        # memory
        if sess:
            note = f"[attached: {', '.join(file_names)}]\n" if file_names else ""
            sess.add(note + prompt, answer, task_type)
            if sess.needs_summary(cfg["memory"]):
                emit("🧠 Summarising older messages to keep the chat cheap")
                sess.compress(self._summarise, cfg["memory"])
            sess.save()

        # 5. label, alerts and saving
        notes = [n for n in (reason, learned_note) if n]
        if max_step == 2 and start_step >= 3:
            notes.append("Fable daily limit reached")
        label = f"🔹 {short_name(model)} · {effort or 'default'} · {task_type} task · step {rung['step']}"
        if notes:
            label += f"   ({'; '.join(notes)})"
        alerts = ledger.new_alerts(cfg["budget"])
        for alert in alerts:
            emit(f"🔔 {alert}")
        saved = filetools.save_answer(answer, save_as) if save_as else None

        return Result(answer=answer, label=label, model=short_name(model), model_id=model["id"],
                      effort=effort, step=rung["step"], start_step=start_step, task_type=task_type,
                      reason=reason, cost_usd=round(total_cost, 6), events=events, checks=results,
                      alerts=alerts, saved_to=saved)

    # ------------------------------------------------------------ batch mode (half price)

    def batch_submit(self, items, mode=None, step=None, prompt=None):
        """
        Send many requests at once through the Batch API (half price, results
        usually within an hour). There is no moving up during a batch, so pick
        the step with 'mode' or 'step'. Failed checks are listed in the results.

        items   list of prompts (strings) or file paths, or dicts with
                "prompt", "files" and "name"
        prompt  used for every file item, e.g. "Summarise this document"
        """
        cfg = self.config
        if mode and mode not in self.modes:
            raise ValueError(f"Unknown mode '{mode}'")
        m = self.modes.get(mode, {})
        step = step or m.get("start_step") or cfg["batch"]["default_step"]
        task_type = m.get("task_type", "batch")
        rung = self.rung(step)
        effort = discovery.pick_effort(rung["model"], rung["effort"])
        system = self._system_prompt()

        requests, meta = [], {}
        for i, item in enumerate(items, start=1):
            if isinstance(item, str) and not prompt:
                item = {"prompt": item, "name": item[:40]}
            elif isinstance(item, str):
                item = {"prompt": prompt, "files": [item], "name": item}
            custom_id = f"item-{i:04d}"
            text = (m["instructions"] + "\n\n" if m else "") + item.get("prompt", prompt or "")
            blocks = []
            for path in item.get("files", []):
                blocks += filetools.file_to_blocks(path, cfg["files"]["max_mb"])
            params = {"model": rung["model"]["id"], "max_tokens": rung["max_tokens"],
                      "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                      "messages": [{"role": "user", "content": blocks + [{"type": "text", "text": text}]}]}
            if effort:
                params["output_config"] = {"effort": effort}
            requests.append({"custom_id": custom_id, "params": params})
            meta[custom_id] = {"name": str(item.get("name", custom_id)), "preview": text[:80]}

        batch = self.client.messages.batches.create(requests=requests)
        record = {"id": batch.id, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "mode": mode, "step": rung["step"], "task_type": task_type, "effort": effort,
                  "model": rung["model"], "checks": m.get("checks", ["confidence"]), "items": meta}
        folder = paths.data_dir() / "batches"
        folder.mkdir(exist_ok=True)
        (folder / f"{batch.id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
        return batch.id

    def batch_status(self, batch_id):
        b = self.client.messages.batches.retrieve(batch_id)
        counts = getattr(b, "request_counts", None)
        return {"id": batch_id, "status": b.processing_status,
                "counts": {k: getattr(counts, k, 0) for k in
                           ("processing", "succeeded", "errored", "canceled", "expired")} if counts else {}}

    def batch_collect(self, batch_id, out_dir=None):
        """Get the results of a finished batch, check them, log the cost and save each answer."""
        record_file = paths.data_dir() / "batches" / f"{batch_id}.json"
        if not record_file.exists():
            raise ValueError(f"Unknown batch: {batch_id}")
        record = json.loads(record_file.read_text(encoding="utf-8"))
        if self.batch_status(batch_id)["status"] != "ended":
            return None
        out = Path(out_dir or f"thrift-batch-{batch_id[-8:]}")
        out.mkdir(parents=True, exist_ok=True)
        ctx = {"threshold": self.config["confidence_threshold"], "run_code": self.config["run_code"]}
        rows = []
        for entry in self.client.messages.batches.results(batch_id):
            info = record["items"].get(entry.custom_id, {"name": entry.custom_id})
            row = {"id": entry.custom_id, "name": info["name"], "passed": False, "problems": "", "cost_usd": 0}
            if entry.result.type != "succeeded":
                row["problems"] = f"request {entry.result.type}"
                rows.append(row)
                continue
            message = entry.result.message
            text = "".join(b.text for b in message.content if getattr(b, "type", "") == "text")
            answer, ctx["confidence"] = checks.split_confidence(text)
            row["cost_usd"] = self._log_call(record["model"], record["effort"], message.usage, "batch",
                                             record["step"], record["task_type"], batch=True)
            ledger.write({"kind": "request", "task_type": record["task_type"], "mode": record["mode"],
                          "start_step": record["step"], "final_step": record["step"],
                          "final_model": short_name(record["model"]), "cost_usd": row["cost_usd"]})
            results = checks.run_checks(answer, record["checks"], record["task_type"], ctx,
                                        self.config.get("custom_checks", []))
            failed = [r["message"] for r in results if not r["passed"]]
            row.update(passed=not failed, problems="; ".join(failed))
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", info["name"].replace("\\", "/").split("/")[-1])[:60]
            row["saved_to"] = filetools.save_answer(answer, out / f"{entry.custom_id}_{safe}.md")
            rows.append(row)
        summary = ["# Batch results", "", f"Batch: {batch_id}", "",
                   "| Item | Name | Checks | Cost |", "|---|---|---|---|"]
        summary += [f"| {r['id']} | {r['name']} | {'✅' if r['passed'] else '❌ ' + r['problems']} | "
                    f"${r['cost_usd']:.4f} |" for r in rows]
        (out / "_summary.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
        return rows

    def batch_run(self, items, mode=None, step=None, prompt=None, out_dir=None, poll_seconds=30, on_event=None):
        """Submit a batch and wait until it is finished. Returns the result rows."""
        batch_id = self.batch_submit(items, mode, step, prompt)
        if on_event:
            on_event(f"📦 Batch {batch_id} sent with {len(items)} item(s). Waiting for results...")
        while True:
            rows = self.batch_collect(batch_id, out_dir)
            if rows is not None:
                return batch_id, rows
            time.sleep(poll_seconds)
