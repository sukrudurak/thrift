"""
benchmark.py - test your current setup against cheaper alternatives on real inputs.

    thrift-router benchmark --spec bench.json

Strategies (pick any):
  baseline        your current setup: a model with your settings, or your own Python function
  haiku, sonnet,  one direct call to that model family (newest model), or an exact model id
  opus, fable
  thrift          the full Thrift route: real paid sorting, retries, escalation and checks
  rule:A>B        a saved-rule style route with no sorting, e.g. rule:haiku>sonnet

For every strategy the report shows inputs attempted / accepted / failed /
inconclusive, the cost and its source, cost per accepted result (failed attempts
included), response time, failures by input, model ids, settings and the
pricing version. Judging costs are kept separate from workload costs.
Every paid call is reserved against --max-usd before it is made.
"""

import importlib
import hashlib
import json
import os
import random
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

from . import checks
from . import allowance
from . import ledger
from .accounting import BudgetExceeded, CannotEnforceBudget, Operation, describe_cost
from .core import Thrift, short_name

FAMILIES = ("haiku", "sonnet", "opus", "fable", "mythos")

JUDGE_PROMPT = """You are grading one answer to a task. Judge it on its own: is it correct and complete for the task,
using the source material below? Small wording differences don't matter.
Reply with JSON only: {{"verdict": "PASS" or "FAIL", "reason": "max 20 words"}}

TASK AND SOURCE:
{task}

ANSWER:
{answer}"""


# ------------------------------------------------------------------ spec

EXAMPLES = {"invoices": "invoices/bench.json", "invoices-hard": "invoices/bench_hard.json",
            "classroar-bingo": "classroar/bench.json", "classroar-generate": "classroar/generate.json"}


def example_path(name):
    """Bundled examples: 'invoices', 'invoices-hard', 'classroar-bingo' and 'classroar-generate'."""
    from importlib import resources
    if name not in EXAMPLES:
        raise ValueError(f"Unknown example '{name}'. Examples: {', '.join(EXAMPLES)}")
    return Path(str(resources.files("thrift_router").joinpath("examples", EXAMPLES[name])))


def load_spec(path=None, **overrides):
    spec = {}
    base = Path(".")
    if path:
        base = Path(path).expanduser().resolve().parent
        spec = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    spec.update({k: v for k, v in overrides.items() if v is not None})
    inputs = spec.get("inputs", [])
    if isinstance(inputs, str):
        file = (base / inputs) if not Path(inputs).is_absolute() else Path(inputs)
        if file.is_dir():
            inputs = [{"id": f.name, "text": "", "files": [str(f)]} for f in sorted(file.iterdir()) if f.is_file()]
        elif file.suffix == ".jsonl":
            inputs = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]
        else:
            inputs = [{"id": f"input {i}", "text": line} for i, line in
                      enumerate(file.read_text(encoding="utf-8").splitlines(), 1) if line.strip()]
    for i, item in enumerate(inputs, 1):
        item.setdefault("id", f"input {i}")
        item["files"] = [str((base / f) if not Path(f).is_absolute() else Path(f)) for f in item.get("files", [])]
    spec["inputs"] = inputs
    if spec.get("system_file"):
        spec["system"] = (base / spec["system_file"]).read_text(encoding="utf-8")
    if isinstance(spec.get("schema"), str):
        spec["schema"] = json.loads((base / spec["schema"]).read_text(encoding="utf-8"))
    spec.setdefault("strategies", ["baseline", "haiku", "sonnet", "thrift"])
    spec.setdefault("max_tokens", 1000)
    spec["_base"] = str(base)
    if path:
        spec["_path"] = str(Path(path).expanduser().resolve())
    return spec


def _prompt(spec, item):
    text = item.get("prompt") or item.get("text") or ""
    return ((spec.get("instructions", "") + "\n\n") if spec.get("instructions") else "") + text


def _specs(spec, item):
    names = list(spec.get("checks", []))
    required = list(spec.get("required_checks", []))
    if spec.get("schema"):
        names.append({"type": "json_schema", "name": "json_schema", "value": spec["schema"]})
        if "json_schema" not in required:
            required.append("json_schema")
    if item.get("expected") is not None and "expected" not in required:
        required.append("expected")
    critical = [c for c in spec.get("critical_checks", []) if c != "expected" or item.get("expected") is not None]
    return checks.normalise_specs(names, required, critical=critical)


# ------------------------------------------------------------------ runners

class Runner:
    def __init__(self, thrift, spec, cap_usd, allow_function_spend=False):
        self.t, self.spec, self.cap = thrift, spec, cap_usd
        self.allow_function_spend = allow_function_spend
        self.ops = {"workload": Operation("benchmark"), "judge": Operation("benchmark-judge")}
        self.thrift_spend = 0.0  # spend inside full-route requests (their own operations)

    def spent(self):
        return self.ops["workload"].cost_known + self.ops["judge"].cost_known + self.thrift_spend

    def _remaining(self):
        return max(0.0, self.cap - self.spent())

    def resolve(self, name):
        """'haiku' -> newest Haiku; an exact model id is used as it is."""
        if name in self.t.models:
            return {**self.t.models[name], "line": name}
        for line, m in self.t.models.items():
            if m["id"] == name:
                return {**m, "line": line}
        line = next((f for f in FAMILIES if f in name), None)
        return {"id": name, "display_name": name, "line": line, "effort_supported": False, "effort_levels": []}

    def direct(self, model, item, settings, label):
        """One direct call with your system prompt and settings; checks run locally."""
        op = self.ops["workload"]
        op.cap_usd = self.cap - (self.ops["judge"].cost_known + self.thrift_spend)
        rung = {"model": model, "effort": settings.get("effort"), "max_tokens": settings.get("max_tokens",
                                                                                              self.spec["max_tokens"])}
        blocks = []
        from .files import file_to_blocks
        for f in item.get("files", []):
            blocks += file_to_blocks(f)
        content = blocks + [{"type": "text", "text": _prompt(self.spec, item)}]
        before = len(op.calls)
        started = time.monotonic()
        text, entry = self.t._call(op, rung, rung["max_tokens"], self.spec.get("system") or "You are a helpful assistant.",
                                   [{"role": "user", "content": content}], "benchmark", 0, label,
                                   extra={"strategy": label, "input_id": item["id"]})
        calls = op.calls[before:]
        answered = [c.get("model_id") for c in calls if c.get("model_id")] or [model["id"]]  # the id that answered
        return self._judge_local(text, item, calls, int((time.monotonic() - started) * 1000), answered)

    def local(self, item):
        """A local Python route: plain code, zero model calls, so its cost is exactly $0."""
        module_name, _, attr = self.spec["local"]["function"].partition(":")
        sys.path.insert(0, str(Path(self.spec["_base"]) / self.spec["local"].get("python_path", ".")))
        try:
            func = getattr(importlib.import_module(module_name), attr)
        finally:
            sys.path.pop(0)
        started = time.monotonic()
        out = func(dict(item))
        text = out.get("text") if isinstance(out, dict) else out
        row = self._judge_local(str(text), item, [{"cost_usd": 0.0, "tokens": 0,
                                                   "cost_source": "local Python: no model calls"}],
                                int((time.monotonic() - started) * 1000), [])
        row["path"] = "local Python · 0 model calls"
        row["model_calls"] = 0
        return row

    def function(self, item):
        """Your own application function, called with the input."""
        b = self.spec["baseline"]
        module_name, _, attr = b["function"].partition(":")
        sys.path.insert(0, str(Path(self.spec["_base"]) / b.get("python_path", ".")))
        try:
            func = getattr(importlib.import_module(module_name), attr)
        finally:
            sys.path.pop(0)
        started = time.monotonic()
        out = func(dict(item))
        latency = int((time.monotonic() - started) * 1000)
        text, cost, model_ids, source = out, None, [], "unknown: your function did not return usage"
        if isinstance(out, dict):
            text = out.get("text") or json.dumps(out.get("result", out))
            model_ids = [out["model"]] if out.get("model") else []
            if out.get("cost_usd") is not None:
                cost, source = float(out["cost_usd"]), "reported by your function"
            elif out.get("usage") and out.get("model"):
                from .accounting import cost_from_usage, UnknownPrice
                try:
                    cost, _ = cost_from_usage(out["usage"], self.resolve(out["model"]), self.t.prices)
                    source = "calculated from the usage your function returned"
                except UnknownPrice:
                    pass
        call = {"cost_usd": cost, "cost_source": source, "model_id": ",".join(model_ids) or "?"}
        if cost is not None:
            self.thrift_spend += cost
        return self._judge_local(str(text), item, [call], latency, model_ids)

    def route(self, item, workload=None):
        """The full Thrift route (or a saved-rule route): real sorting, retries, escalation and checks."""
        remaining = self._remaining()
        # The route decides with the checks it would have in production (no expected values),
        # then the final answer is graded with the expected values like every other strategy.
        runtime_required = [c for c in self.spec.get("required_checks", []) if c != "expected"]
        result = self.t.ask(_prompt(self.spec, item), files=item.get("files"), system=self.spec.get("system"),
                            required_checks=runtime_required, checks_list=self.spec.get("checks", []),
                            schema=self.spec.get("schema"), max_usd=remaining, workload=workload,
                            use_learning=False, use_playbook=False)  # same instructions for every strategy
        if result.cost_usd is not None:
            self.thrift_spend += result.cost_usd
        steps = [f"{role}: {v['calls']} call(s)" for role, v in result.cost_breakdown.items()]
        graded = self._judge_local(result.answer, item, [{"cost_usd": result.cost_usd}], result.latency_ms,
                                   result.models_used)
        graded.update({"tokens": sum((result.tokens or {}).values()) if result.tokens else None,
                       "equiv_usd": getattr(result, "api_equivalent_usd", None),
                       "backend": result.backend,
                       "cost_usd": result.cost_usd, "cost_complete": result.cost_complete,
                       "route_status": result.status,
                       "path": "; ".join(steps) + (" · " + " ".join(result.events) if result.events else "")})
        return graded

    def _judge_local(self, text, item, calls, latency, model_ids):
        answer, confidence = checks.split_confidence(text)
        ctx = {"confidence": confidence, "expected": item.get("expected"), "schema": self.spec.get("schema"),
               "input": item,
               "reference": item.get("reference"),
               "run_code": self.t.config["run_code"], "threshold": self.t.config["confidence_threshold"]}
        results = checks.run_checks(answer, _specs(self.spec, item), ctx)
        for c in calls:  # an answer the provider cut off is a failed attempt with a known cost, not an error
            results += checks.incomplete_result(c)
        v = checks.verdict(results)
        known = [c["cost_usd"] for c in calls if c.get("cost_usd") is not None]
        fields = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        tokens = (sum(c.get(k, 0) or 0 for c in calls for k in fields)
                  if calls and all("input_tokens" in c or c.get("tokens") == 0 for c in calls) else None)
        equiv = ([c.get("api_equivalent_usd") for c in calls] if calls else [None])
        return {"tokens": tokens, "backend": next((c.get("backend") for c in calls if c.get("backend")), None),
                "equiv_usd": round(sum(equiv), 6) if all(e is not None for e in equiv) else None,
                "critical_failures": checks.critical_failures(results),
                "status": "verified" if v == "verified" else ("failed" if v == "failed" else "inconclusive"),
                "answer": answer, "cost_usd": round(sum(known), 6) if known else None,
                "cost_complete": all(c.get("cost_usd") is not None for c in calls), "latency_ms": latency,
                "problems": _problems(results), "model_ids": model_ids,
                "cost_source": calls[0].get("cost_source") if calls else None, "path": "1 direct call"}

    def judge(self, item, answer, model):
        """Optional model judge: grades each answer on its own with the source, never against the incumbent."""
        op = self.ops["judge"]
        op.cap_usd = self.cap - (self.ops["workload"].cost_known + self.thrift_spend)
        blocks = []
        from .files import file_to_blocks
        for f in item.get("files", []):
            blocks += file_to_blocks(f)
        text, _ = self.t._call(op, {"model": model, "effort": "low", "max_tokens": 300}, 300,
                               "You only reply with JSON.",
                               [{"role": "user", "content": blocks + [{"type": "text", "text": JUDGE_PROMPT.format(
                                   task=_prompt(self.spec, item)[:6000], answer=answer[:6000])}]}],
                               "judge", 0, "judge", extra={"input_id": item["id"]})
        try:
            v = json.loads(re.search(r"\{.*\}", text, re.DOTALL).group(0))
            return v.get("verdict", "?"), v.get("reason", "")
        except (AttributeError, json.JSONDecodeError):
            return "?", "judge reply unclear"


def _problems(results):
    return "; ".join(f"{r['name']}: {r['reason']}" for r in results
                     if r["required"] and r["status"] != checks.PASSED)


# ------------------------------------------------------------------ main

class Progress:
    """
    Safe resume. Every attempt is written down before it is sent ("sent") and after its result
    is saved ("done"). If Thrift stops in between, that attempt's outcome is unknown: it may have
    been charged, so it is never repeated without asking.
    """

    def __init__(self, folder, spec, strategies, resume=False, fresh=False):
        self.file = Path(folder) / "progress.jsonl"
        clean = {k: v for k, v in spec.items() if not k.startswith("_")}
        self.fingerprint = hashlib.sha256(json.dumps([clean, strategies], sort_keys=True, default=str)
                                          .encode()).hexdigest()[:16]
        self.done, self.unknown, self.answered = {}, set(), {}
        self.partial_spend, self.judge_spend, self.started_at = 0.0, 0.0, None
        self.judge_unknown, self.run_id = set(), None
        if self.file.exists() and not (resume or fresh):
            raise ValueError(f"A saved run is in {self.file.parent}. Use --resume to continue it without repeating "
                             "calls, or --fresh to start again.")
        if self.file.exists() and fresh:
            self.file.rename(self.file.with_name(f"progress-{int(time.time())}.jsonl.old"))
        if self.file.exists():
            self._load()
        else:
            self.run_id = "bench_" + hashlib.sha256(f"{self.file.resolve()}{time.time()}".encode()).hexdigest()[:12]
            self._write({"event": "start", "fingerprint": self.fingerprint, "run_id": self.run_id,
                         "at": ledger._now().isoformat(timespec="seconds")})

    def _load(self):
        sent = set()
        for line in self.file.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue  # a half-written last line: that attempt stays "sent" (unknown)
            if e.get("event") == "start" and e.get("fingerprint") != self.fingerprint:
                raise ValueError("This saved run used a different benchmark file or strategies. "
                                 "Use --fresh to start again, or a different --out folder.")
            if e.get("event") == "start" and e.get("at") and not self.started_at:
                self.started_at = e["at"]
            if e.get("event") == "start" and e.get("run_id") and not self.run_id:
                self.run_id = e["run_id"]
            key = (e.get("input"), e.get("strategy"))
            if e.get("event") == "sent":
                sent.add(key)
            elif e.get("event") == "not_sent":
                sent.discard(key)
            elif e.get("event") == "partial_spend":  # paid calls made before the attempt stopped
                self.partial_spend += e.get("cost_usd") or 0.0
            elif e.get("event") == "answered":       # answer saved; only the judge may be unfinished
                self.answered[key] = e["row"]
                sent.discard(key)
            elif e.get("event") == "judge_spend":
                self.judge_spend += e.get("cost_usd") or 0.0
            elif e.get("event") == "judge_sent":
                self.judge_unknown.add(key)
            elif e.get("event") == "judge_done":
                self.judge_unknown.discard(key)
            elif e.get("event") == "done":
                self.done[key] = e["row"]
                self.answered.pop(key, None)
                self.judge_unknown.discard(key)
                sent.discard(key)
        self.unknown = sent

    def _write(self, entry):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        with self.file.open("a+b") as f:
            f.seek(0, os.SEEK_END)
            if f.tell():  # a half-written line from a crash must not swallow this event
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    f.write(b"\n")
            f.write((json.dumps(entry, default=str) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())

    def sent(self, input_id, strategy):
        self._write({"event": "sent", "input": input_id, "strategy": strategy, "at": time.time()})

    def finished(self, input_id, strategy, row):
        self._write({"event": "done", "input": input_id, "strategy": strategy, "row": row})
        self.done[(input_id, strategy)] = row
        self.unknown.discard((input_id, strategy))

    def not_sent(self, input_id, strategy):
        self._write({"event": "not_sent", "input": input_id, "strategy": strategy})

    def partial(self, input_id, strategy, cost):
        """Some paid calls were made, then the attempt stopped: the attempt stays unknown, its cost counts."""
        self._write({"event": "partial_spend", "input": input_id, "strategy": strategy, "cost_usd": cost})
        self.partial_spend += cost

    def answered_row(self, input_id, strategy, row):
        self._write({"event": "answered", "input": input_id, "strategy": strategy, "row": row})

    def judge_sent(self, input_id, strategy):
        self._write({"event": "judge_sent", "input": input_id, "strategy": strategy})

    def judge_done(self, input_id, strategy):
        self._write({"event": "judge_done", "input": input_id, "strategy": strategy})
        self.judge_unknown.discard((input_id, strategy))

    def judged(self, input_id, strategy, cost):
        self._write({"event": "judge_spend", "input": input_id, "strategy": strategy, "cost_usd": cost})

    def previous_spend(self):
        rows = list(self.done.values()) + list(self.answered.values())
        return round(sum(r["cost_usd"] for r in rows if r.get("cost_usd") is not None)
                     + self.partial_spend + self.judge_spend, 6)

    def held_since_start(self):
        """Money still held (in flight, lost, unknown) by this saved run's own calls.
        It may have been charged, so it counts against the limit until it is resolved."""
        if not self.run_id:
            return 0.0
        return round(sum(h["amount_usd"] for h in ledger.held_reservations() if h.get("run_id") == self.run_id), 6)


class AllowancePause(Exception):
    """Raised before a call when the allowance you asked to keep would be used."""

    def __init__(self, decision):
        super().__init__("paused to keep the allowance you asked for")
        self.decision = decision


def _spent_in_attempt(runner, before):
    return max(0.0, runner.spent() - before)


def unknown_row(input_id):
    return {"input": input_id, "status": "inconclusive", "answer": "", "cost_usd": None, "cost_complete": False,
            "latency_ms": None, "model_ids": [], "path": "outcome unknown",
            "problems": "sent before Thrift stopped, and the result was not saved: it may have been charged. "
                        "Not repeated without your permission."}


def _benchmark_ledger(spec, demo=False, *a, thrift=None, **k):
    return ledger.DEMO_LEDGER if demo else (getattr(thrift, "ledger_name", None) or ledger.LIVE_LEDGER)


@ledger.pinned_to(_benchmark_ledger)
def run_benchmark(spec, demo=False, max_usd=1.0, out=None, on_event=print, allow_function_spend=False,
                  thrift=None, resume=False, fresh=False, retry_unknown=False, continue_now=False,
                  wait_for_allowance=False, poll_seconds=300, max_wait_hours=12):
    """
    resume / fresh       continue a saved run without repeating calls, or start again
    retry_unknown        on resume: repeat attempts whose outcome is unknown (they may already be charged)
    continue_now         ignore the allowance pause for this run only
    wait_for_allowance   when paused, wait and check both windows again instead of stopping
    """
    t = thrift or Thrift(demo=demo)
    inputs = spec["inputs"]
    if not inputs:
        raise ValueError("The benchmark has no inputs.")
    from .audit.draft import still_placeholder
    left, base = still_placeholder(spec)
    if (left or base) and not t.demo:  # a draft's placeholders would be paid for and prove nothing
        raise ValueError("This benchmark is still a draft: "
                         + (f"replace the placeholder inputs ({', '.join(map(str, left))}) with real ones" if left else "")
                         + (" and " if left and base else "") + ("set the baseline model" if base else "")
                         + ". Nothing was sent. (--demo runs it free with simulated answers.)")
    strategies = list(spec["strategies"])
    baseline = spec.get("baseline") or {}
    if "baseline" in strategies and not baseline:
        strategies.remove("baseline")
    if "local" in strategies and not (spec.get("local") or {}).get("function"):
        raise ValueError('The "local" strategy needs "local": {"function": "module:function"} in the benchmark file.')
    if baseline.get("function") and not allow_function_spend and t.budget.has_limits():
        raise CannotEnforceBudget("Your baseline is your own function, and Thrift can't cap what it spends. "
                                  "Run with --allow-function-spend if you accept that.")
    if t.backend in ("openai", "codex") or getattr(t, "gpt_peer", None):
        from .files import file_to_blocks
        for item in inputs:
            for path in item.get("files", []):
                if any(b["type"] != "text" for b in file_to_blocks(path)):
                    raise ValueError("GPT benchmarks support text and DOCX attachments only.")
    requested = set()
    for strategy in strategies:
        if strategy == "baseline":
            if baseline.get("model"):
                requested.add(baseline["model"])
        elif strategy not in ("local", "thrift"):
            requested.update(strategy.removeprefix("rule:").split(">"))
    if (spec.get("judge") or {}).get("enabled"):
        requested.add(spec["judge"]["model"])
    if t.backend in ("openai", "codex"):
        if requested - t.models.keys():
            raise ValueError("Use configured GPT IDs in the benchmark: " + ", ".join(t.models))
    elif not getattr(t, "gpt_peer", None) and any(str(m).startswith(("gpt-", "codex-")) for m in requested):
        raise ValueError("GPT models require an OpenAI backend or an explicit comparison with --providers both.")
    folder = Path(out or "thrift-benchmark")
    # the backend and demo mode are part of the run: a saved run is not resumed on a different one
    progress = Progress(folder, {**spec, "_run_on": None}, strategies + [f"backend={t.backend}", f"demo={bool(t.demo)}"],
                        resume=resume, fresh=fresh)
    earlier = progress.previous_spend()
    held = progress.held_since_start()  # unknown outcomes may have been charged: their upper bound still counts
    runner = Runner(t, spec, max(0.0, max_usd - earlier - held), allow_function_spend)
    if progress.done:
        on_event(f"↩️ Resuming: {len(progress.done)} attempt(s) already done are reused, not repeated "
                 f"(${earlier:.4f} spent earlier counts towards the ${max_usd:.2f} limit).")
    if progress.unknown:
        what = ", ".join(f"{i} ({s})" for i, s in sorted(progress.unknown, key=str))
        on_event(f"❓ {len(progress.unknown)} attempt(s) were sent before Thrift stopped and have no saved result: "
                 f"{what}. They may have been charged. "
                 + ("They will be repeated, as you asked." if retry_unknown else
                    "They are not repeated; use --retry-unknown if you want to repeat them.")
                 + (f" Up to ${held:.4f} is still held for calls whose outcome is unknown, so it counts towards "
                    f"the ${max_usd:.2f} limit until it is resolved." if held else ""))

    differences = []
    if baseline.get("model"):
        differences.append("The baseline is approximated as a direct call to "
                           f"{baseline['model']} with the spec's system prompt and settings; your application's own "
                           "pre- and post-processing, retries and other calls were not run.")
    on_event(f"⚖️ {len(inputs)} input(s) × {len(strategies)} strategy(ies). Every call is reserved against "
             f"the ${max_usd:.2f} limit before it is made." + ("  [DEMO: simulated responses]" if t.demo else ""))

    def run_strategy(strategy, item):
        if strategy == "baseline":
            if baseline.get("function") and not continue_now:
                allowance_gate()  # your own function doesn't go through Thrift's calls, so check here
            return runner.function(item) if baseline.get("function") else \
                runner.direct(runner.resolve(baseline["model"]), item, baseline, "baseline")
        if strategy == "thrift":
            return runner.route(item)
        if strategy == "local":
            return runner.local(item)
        if strategy.startswith("rule:"):
            route = [runner.resolve(x) for x in strategy[5:].split(">")]
            t.config.setdefault("workloads", {})["__benchmark__"] = {
                "route": [{"model": m["id"], "line": m["line"], "max_tokens": spec["max_tokens"]} for m in route],
                "required_checks": spec.get("required_checks", []), "checks": spec.get("checks", []),
                "critical_checks": [c for c in spec.get("critical_checks", []) if c != "expected"]}
            return runner.route(item, workload="__benchmark__")
        return runner.direct(runner.resolve(strategy), item, {"max_tokens": spec["max_tokens"]}, strategy)

    def allowance_gate():
        """Checked before every outbound call (sorting, retries, moving up, judging), not once per attempt."""
        decision = allowance.check(t.config)
        waited = 0.0
        while decision.pause and wait_for_allowance and waited < max_wait_hours * 3600:
            on_event("⏸️ Waiting for allowance:\n" + decision.message())
            time.sleep(poll_seconds)
            waited += poll_seconds
            decision = allowance.check(t.config)  # both windows are checked again
        if decision.pause:
            raise AllowancePause(decision)

    previous_gate, previous_context = t.before_paid_call, t.call_context
    t.call_context = {**previous_context, "context": "benchmark",  # so Usage X-ray can tell these calls apart
                      "run_id": progress.run_id}                  # so held money is matched to this run only
    if not continue_now and t.backend not in ("openai", "codex"):
        t.before_paid_call = allowance_gate

    try:
        results = {s: [] for s in strategies}
        judge_model = runner.resolve(spec["judge"]["model"]) if (spec.get("judge") or {}).get("enabled") else None
        stopped, paused = None, None
        total = len(inputs) * len(strategies)
        for i, item in enumerate(inputs, 1):
            order = list(strategies)
            random.Random(i).shuffle(order)  # different order per input: no strategy always goes first
            for strategy in order:
                key = (item["id"], strategy)
                if key in progress.done:
                    results[strategy].append(progress.done[key])
                    continue
                if key in progress.unknown and not retry_unknown:
                    results[strategy].append(unknown_row(item["id"]))
                    continue
                if key in progress.judge_unknown and not retry_unknown:
                    row = dict(progress.answered[key])
                    row["judge"] = ("judge outcome unknown: the judge request was sent before Thrift stopped and may "
                                    "have been charged. Not repeated without your permission (--retry-unknown).")
                    results[strategy].append(row)
                    continue
                if key in progress.answered:  # the answer was saved; only judging was unfinished
                    row = progress.answered[key]
                else:
                    reserved_before, spent_before = ledger.RESERVATIONS_WRITTEN, runner.spent()
                    recorded_before = ledger.CALL_COST_WRITTEN
                    progress.sent(*key)
                    try:
                        row = run_strategy(strategy, item)
                    except (BudgetExceeded, CannotEnforceBudget, AllowancePause) as err:
                        if ledger.RESERVATIONS_WRITTEN == reserved_before:
                            progress.not_sent(*key)  # refused before any request was sent
                        else:  # some paid calls were made first: keep their cost; the attempt stays unknown
                            cost = max(_spent_in_attempt(runner, spent_before), ledger.CALL_COST_WRITTEN - recorded_before)
                            runner.thrift_spend += max(0.0, cost - _spent_in_attempt(runner, spent_before))
                            progress.partial(*key, round(cost, 6))
                            progress.unknown.add(key)
                        if isinstance(err, AllowancePause):
                            paused = err.decision.message(f"Your benchmark is paused after {len(progress.done)} of "
                                                          f"{total} attempts. Your results are saved.")
                            stopped = "paused to keep the allowance you asked for"
                        else:
                            stopped = f"Stopped at input {i} ({strategy}): {err}"
                        break
                    except BaseException:
                        if ledger.RESERVATIONS_WRITTEN != reserved_before:  # keep what was already paid, then stop
                            cost = max(_spent_in_attempt(runner, spent_before), ledger.CALL_COST_WRITTEN - recorded_before)
                            if cost:
                                progress.partial(*key, round(cost, 6))
                        raise
                    row["input"] = item["id"]
                    progress.answered_row(*key, row)  # saved before any paid judge call
                judge_paused = False
                if judge_model and row["status"] == "inconclusive" and strategy != "local":
                    judge_before = runner.ops["judge"].cost_known
                    judge_reserved = ledger.RESERVATIONS_WRITTEN
                    progress.judge_sent(*key)
                    try:
                        verdict, reason = runner.judge(item, row["answer"], judge_model)
                        row["judge"] = f"{verdict}: {reason}"
                        if verdict == "PASS":
                            row["status"] = "accepted_by_judge"
                        elif verdict == "FAIL":
                            row["status"] = "failed"
                            row["problems"] = f"judge: {reason}"
                        progress.judge_done(*key)
                    except (BudgetExceeded, CannotEnforceBudget) as err:
                        row["judge"] = f"not judged: {err}"
                        if ledger.RESERVATIONS_WRITTEN == judge_reserved:
                            progress.judge_done(*key)  # nothing was sent
                    except AllowancePause as err:
                        # the answer stays saved and unjudged: a later resume judges it
                        judge_paused = True
                        if ledger.RESERVATIONS_WRITTEN == judge_reserved:
                            progress.judge_done(*key)
                        paused = err.decision.message(f"Your benchmark is paused after {len(progress.done) + 1} of "
                                                      f"{total} attempts. Your results are saved.")
                        stopped = "paused to keep the allowance you asked for"
                    finally:
                        cost = round(runner.ops["judge"].cost_known - judge_before, 6)
                        if cost:
                            progress.judged(*key, cost)
                if judge_paused:
                    results[strategy].append({**row, "judge": "not judged yet: paused to keep your allowance"})
                    break
                progress.finished(*key, row)
                results[strategy].append(row)
                if stopped:
                    break
            if stopped:
                on_event("⏸️ Paused to keep the allowance you asked for. Your results are saved." if paused
                         else ("🛑 " + stopped))
                break
            on_event(f"   {i}/{len(inputs)} inputs done (${runner.spent() + earlier:.4f} spent so far"
                     + (f", including ${earlier:.4f} from before the resume)" if earlier else ")"))

    finally:  # the Thrift you passed in goes back exactly as it was
        t.before_paid_call, t.call_context = previous_gate, previous_context
        t.config.get("workloads", {}).pop("__benchmark__", None)  # the temporary rule route is not a saved rule
    summary = {s: summarise(rows, spec) for s, rows in results.items()}
    comparison, evidence, rec = shared_comparison(results, strategies, [i["id"] for i in inputs], spec, stopped)
    report = {"name": spec.get("name", "Benchmark"), "time": datetime.now().isoformat(timespec="seconds"),
              "demo": t.demo, "sample_size": evidence["shared"], "strategies": summary, "comparison": comparison,
              "evidence": evidence, "rows": results,
              "recommendation": rec, "differences": differences, "stopped": stopped, "paused": paused,
              "unknown_outcomes": sorted([f"{i} ({s})" for i, s in progress.unknown]
                                         + [f"{i} ({s}, judge)" for i, s in progress.judge_unknown]),
              "earlier_spend_usd": earlier,
              "pricing_version": t.prices.get("_version"),
              "judge_cost_usd": round(runner.ops["judge"].cost_known + progress.judge_spend, 6),
              "held_usd": held, "judge_model": judge_model["id"] if judge_model else None,
              "settings": {"max_tokens": spec["max_tokens"], "required_checks": spec.get("required_checks", []),
                           "baseline": baseline}}
    if getattr(t, "gpt_peer", None):
        report["pricing_version"] = f"Claude {t.prices.get('_version')}, GPT {t.gpt_peer.prices['_version']}"
    if not t.demo and t.backend in ("api", "openai") and not stopped and not paused:
        from .providers import record_savings
        record_savings(report, progress.run_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "benchmark.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    md = to_markdown(report, spec)
    (folder / "benchmark.md").write_text(md, encoding="utf-8")
    from .files import markdown_to_html
    (folder / "benchmark.html").write_text(markdown_to_html(md, "Thrift benchmark"), encoding="utf-8")
    return report, folder


def summarise(rows, spec):
    attempted = len(rows)
    accepted = [r for r in rows if r["status"] in ("verified", "accepted_by_judge")]
    by_judge = sum(1 for r in rows if r["status"] == "accepted_by_judge")
    failed = [r for r in rows if r["status"] == "failed"]
    known = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    unknown = attempted - len(known)
    total = round(sum(known), 6) if known else None
    latencies = [r["latency_ms"] for r in rows if r.get("latency_ms") is not None]
    out = {"attempted": attempted, "accepted": len(accepted), "accepted_by_judge": by_judge, "failed": len(failed),
           "inconclusive": attempted - len(accepted) - len(failed),
           "total_cost_usd": total, "unknown_cost_items": unknown,
           "cost_source": next((r.get("cost_source") for r in rows if r.get("cost_source")),
                               "calculated from returned token usage and configured prices"),
           "cost_per_accepted_usd": round(total / len(accepted), 6) if (accepted and total is not None and not unknown)
           else None,
           "latency_ms_mean": int(statistics.mean(latencies)) if latencies else None,
           "latency_ms_max": max(latencies) if latencies else None,
           "model_ids": sorted({m for r in rows for m in r.get("model_ids", []) if m}),
           "tokens": sum(r.get("tokens") or 0 for r in rows),
           "tokens_per_accepted": (sum(r.get("tokens") or 0 for r in rows) // len(accepted))
           if accepted and all(r.get("tokens") is not None for r in rows) else None,
           "equiv_per_accepted_usd": round(sum(r["equiv_usd"] for r in rows) / len(accepted), 6)
           if accepted and all(r.get("equiv_usd") is not None and r.get("tokens") is not None for r in rows)
           else None,  # a run whose usage is unknown makes the strategy's allowance use unknown, not smaller
           "subscription": any(r.get("backend") in ("claude-code", "codex") for r in rows),
           "critical_failures": [(r["input"], r["critical_failures"]) for r in rows if r.get("critical_failures")],
           "failures": [(r["input"], r["problems"]) for r in rows if r["status"] not in ("verified", "accepted_by_judge")]}
    volume = spec.get("volume_per_month")
    if volume and attempted and total is not None and not unknown:
        out["monthly_projection"] = {"volume": volume, "cost_usd": round(total / attempted * volume, 2),
                                     "assumption": f"inputs like these {attempted} sample(s), same mix and lengths, "
                                                   "current prices; not a measurement"}
    return out


DEFAULT_MIN_SHARED_CASES = 3


def shared_comparison(results, strategies, planned_ids, spec, stopped=None):
    """
    Compare strategies only on the inputs that EVERY strategy completed.

    A run can stop part-way (for example at the spending limit) and the order of
    strategies changes from input to input, so different strategies may have
    finished different inputs. Comparing their own rates would let a strategy win
    on an easier sample. A completed input that failed its checks stays in the
    comparison; an input a strategy never finished is excluded for everyone, and
    is never counted as a quality failure.

    Minimum evidence rule: with fewer than min_shared_cases shared inputs
    (default 3, set "min_shared_cases" in the spec) there is no recommendation.
    """
    completed = {s: {r["input"] for r in results.get(s, [])} for s in strategies}
    shared = set.intersection(*completed.values()) if strategies else set()
    shared_ids = [i for i in planned_ids if i in shared]
    excluded = []
    for i in planned_ids:
        if i in shared:
            continue
        missing = [s for s in strategies if i not in completed[s]]
        why = "not completed by " + ", ".join(missing)
        if stopped:
            why += " (the run stopped before finishing it)"
        excluded.append({"input": i, "reason": why})
    comparison = {s: summarise([r for r in results.get(s, []) if r["input"] in shared], spec) for s in strategies}
    for s in strategies:  # a critical failure on ANY input disqualifies, shared or not
        comparison[s]["critical_failures"] = [(r["input"], r["critical_failures"]) for r in results.get(s, [])
                                              if r.get("critical_failures")]
    minimum = int(spec.get("min_shared_cases", DEFAULT_MIN_SHARED_CASES))
    evidence = {"planned": len(planned_ids), "shared": len(shared_ids), "excluded": len(excluded),
                "excluded_inputs": excluded, "min_shared_cases": minimum, "shared_inputs": shared_ids}
    if len(shared_ids) < minimum:
        rec = {"strategy": None, "status": "insufficient_evidence",
               "why": (f"Insufficient evidence: only {len(shared_ids)} input(s) were completed by every strategy, "
                       f"and at least {minimum} are needed for a fair comparison. No strategy is recommended. "
                       "Raise --max-usd or reduce the number of strategies, then run again.")}
    else:
        rec = recommend(comparison, strategies)
        rec["status"] = "ok" if rec["strategy"] else "no_winner"
        rec["why"] += f" Compared on the {len(shared_ids)} input(s) every strategy completed."
    return comparison, evidence, rec


def recommend(summary, strategies):
    """Pick the cheapest cost per accepted result among strategies that accept as many inputs as the best one."""
    disqualified = {s: v["critical_failures"] for s, v in summary.items() if v.get("critical_failures")}
    candidates = {s: v for s, v in summary.items() if v["attempted"] and v["accepted"] and s not in disqualified}
    note = ""
    if disqualified:
        note = " Not considered: " + "; ".join(
            f"{s} failed a critical check ({', '.join(sorted({c for _, cs in f for c in cs}))}) on {len(f)} input(s)"
            for s, f in disqualified.items()) + "."
    rec = _recommend(summary, candidates)
    rec["why"] += note
    if disqualified:
        rec["disqualified"] = sorted(disqualified)
    return rec


def _recommend(summary, candidates):
    if not candidates:
        return {"strategy": None, "why": "No strategy produced a verified result, so no recommendation can be made."}
    best_rate = max(v["accepted"] / v["attempted"] for v in candidates.values())
    good = {s: v for s, v in candidates.items() if v["accepted"] / v["attempted"] >= best_rate - 1e-9}
    if all(v.get("subscription") for v in good.values()):  # subscription runs cost $0: compare allowance use
        if all(v.get("equiv_per_accepted_usd") is not None for v in good.values()):
            choice = min(good, key=lambda s: good[s]["equiv_per_accepted_usd"])
            base = good.get("baseline")
            if base and choice != "baseline" and \
                    base["equiv_per_accepted_usd"] <= good[choice]["equiv_per_accepted_usd"] * 1.05:
                choice = "baseline"  # within 5%: keep what already works
            v = summary[choice]
            why = (f"{choice} accepted {v['accepted']} of {v['attempted']} (the best rate) and used the least of your "
                   f"allowance among equally reliable strategies: about ${v['equiv_per_accepted_usd']:.4f} per accepted "
                   "result in API-equivalent terms. Subscription runs cost $0, so allowance use is compared instead. "
                   "It is an estimate: Claude Code reports what the same tokens would cost on the API, which weighs "
                   "bigger models more, not the allowance itself.")
            return {"strategy": choice, "why": why + (" Keep your current setup." if choice == "baseline" else "")}
        if all(v.get("tokens_per_accepted") is not None for v in good.values()):
            choice = min(good, key=lambda s: good[s]["tokens_per_accepted"])
            v = summary[choice]
            return {"strategy": choice, "why": f"{choice} accepted {v['accepted']} of {v['attempted']} (the best rate) "
                    f"using {v['tokens_per_accepted']:,} tokens per accepted result on your subscription, the fewest among "
                    "equally reliable strategies. Subscription runs cost $0, so tokens are compared instead of dollars. "
                    "Tokens on bigger models usually use more allowance, so this is only a rough guide."}
        # some runs' allowance use is unknown: no strategy is called cheaper, and $0 never decides it
        choice = "baseline" if "baseline" in good else next(iter(good))
        v = summary[choice]
        return {"strategy": choice, "why": f"{choice} accepted {v['accepted']} of {v['attempted']} (the best rate). "
                "Some runs didn't report how much allowance they used, so no strategy can be called cheaper: "
                "insufficient evidence on allowance." + (" Keep your current setup." if choice == "baseline" else "")}
    priced = {s: v for s, v in good.items() if v["cost_per_accepted_usd"] is not None}
    if not priced:
        return {"strategy": None, "why": "The most reliable strategies have unknown costs, so they can't be ranked."}
    choice = min(priced, key=lambda s: priced[s]["cost_per_accepted_usd"])
    base = priced.get("baseline")
    if base and choice != "baseline" and base["cost_per_accepted_usd"] <= priced[choice]["cost_per_accepted_usd"] * 1.05:
        choice = "baseline"  # within 5%: keep what already works
    v = summary[choice]
    why = (f"{choice} accepted {v['accepted']} of {v['attempted']} (the best rate) at "
           f"${v['cost_per_accepted_usd']:.4f} per accepted result, the lowest among equally reliable strategies.")
    if choice == "baseline":
        why += " Keep your current setup."
    return {"strategy": choice, "why": why}


def to_markdown(r, spec):
    L = [f"# ⚖️ {r['name']}", ""]
    if r["demo"]:
        L += ["> **DEMO RUN: simulated responses.** These numbers show how the benchmark works. They are not "
              "live results and say nothing about real model quality or savings.", ""]
    L += [f"{r['time']} · {r['sample_size']} input(s) · prices {r['pricing_version']} · max_tokens "
          f"{r['settings']['max_tokens']} · required checks: {', '.join(r['settings']['required_checks']) or 'none'}", ""]
    if r["stopped"]:
        L += [f"🛑 {r['stopped']}", ""]
    ev = r.get("evidence") or {}
    if ev:
        L += [f"**Evidence:** {ev['planned']} input(s) planned, **{ev['shared']} completed by every strategy** "
              f"(used for the comparison), {ev['excluded']} excluded. Minimum for a recommendation: "
              f"{ev['min_shared_cases']}.", ""]
        L += [f"- Excluded {x['input']}: {x['reason']}" for x in ev["excluded_inputs"]]
        if ev["excluded_inputs"]:
            L += [""]
        L += ["## Comparison on the shared inputs", "",
              "| Strategy | Accepted | Failed | Inconclusive | Cost (shared inputs) | Cost per accepted |",
              "|---|---|---|---|---|---|"]
        for s, v in (r.get("comparison") or {}).items():
            per = describe_cost(v["cost_per_accepted_usd"]) if v["cost_per_accepted_usd"] is not None else "unavailable"
            L.append(f"| {s} | {v['accepted']}/{v['attempted']} | {v['failed']} | {v['inconclusive']} | "
                     f"{describe_cost(v['total_cost_usd'], not v['unknown_cost_items'])} | {per} |")
        L += ["", "## Everything that ran (including excluded inputs)", ""]
    rows = []
    for s, v in r["strategies"].items():
        rows.append((s, f"{v['attempted']}", f"{v['accepted']}", f"{v['failed']}", f"{v['inconclusive']}",
                     describe_cost(v["total_cost_usd"], not v["unknown_cost_items"]),
                     describe_cost(v["cost_per_accepted_usd"]) if v["cost_per_accepted_usd"] is not None else "unavailable",
                     f"{v['latency_ms_mean']} / {v['latency_ms_max']}" if v["latency_ms_mean"] is not None else "-",
                     ", ".join(v["model_ids"])))
    L += ["| Strategy | Attempted | Accepted | Failed | Inconclusive | Workload cost | Cost per accepted | "
          "Time ms (mean / max) | Model ids |", "|---|---|---|---|---|---|---|---|---|"]
    L += ["| " + " | ".join(x.replace("|", "\\|") for x in row) + " |" for row in rows]
    critical = {s: v["critical_failures"] for s, v in (r.get("comparison") or r["strategies"]).items()
                if v.get("critical_failures")}
    if critical:
        L += ["", "⛔ **Critical checks failed** (these strategies can't be recommended or saved as a rule):"]
        L += [f"- {s}: " + "; ".join(f"{i} ({', '.join(c)})" for i, c in f) for s, f in critical.items()]
    if any(v.get("accepted_by_judge") for v in r["strategies"].values()):
        L += ["", "Accepted counts include answers accepted only by the model judge: " + ", ".join(
            f"{s} {v['accepted_by_judge']}" for s, v in r["strategies"].items() if v.get("accepted_by_judge"))
              + ". A judge's verdict is weaker evidence than a deterministic check."]
    L += ["", "Cost per accepted result includes money spent on failed and inconclusive attempts. "
          "Costs are calculated from returned token usage and configured prices unless marked otherwise.", ""]
    if r.get("judge_model"):
        L += [f"Judging (separate from workload cost): {describe_cost(r['judge_cost_usd'])} with {r['judge_model']}. "
              "Each inconclusive answer was graded on its own with the source input, in random order, never "
              "against another strategy's answer.", ""]
    rec = r["recommendation"]
    L += ["## Recommendation", "", f"**{rec['strategy'] or 'None'}**: {rec['why']}",
          f"This describes what happened on {r['sample_size']} shared input(s). A small sample can miss rare "
          "failures; run more inputs before relying on it.", ""]
    for d in r["differences"]:
        L += [f"⚠️ {d}", ""]
    for s, v in r["strategies"].items():
        if v.get("monthly_projection"):
            p = v["monthly_projection"]
            L += [f"- {s}: about ${p['cost_usd']:,.2f} per month at {p['volume']:,} inputs ({p['assumption']})"]
    L += ["", "## Failures by input", ""]
    for s, v in r["strategies"].items():
        for inp, problem in v["failures"]:
            L.append(f"- **{s}** · {inp}: {problem or 'not verified (no required check passed)'}")
    L += ["", "## Every result", ""]
    for s, rows_ in r["rows"].items():
        for row in rows_:
            extra = f" · judge {row['judge']}" if row.get("judge") else ""
            L.append(f"- {s} · {row['input']} · {row['status']} · {describe_cost(row['cost_usd'], row['cost_complete'])}"
                     f" · {row.get('latency_ms', '-')} ms · {row.get('path', '')}{extra}")
    return "\n".join(L) + "\n"


def save_rule(name, report, spec, strategy=None, force=False):
    """Save the recommended strategy as a routing rule in your settings, with its models pinned."""
    from . import paths
    rec = report["recommendation"]
    if rec.get("status") == "insufficient_evidence" and not force:
        raise ValueError("This run has insufficient evidence for a fair comparison, so no rule can be saved from it. "
                         + rec["why"])
    strategy = strategy or rec["strategy"]
    if not strategy:
        raise ValueError("There is no recommended strategy to save.")
    v = (report.get("comparison") or report["strategies"])[strategy]
    if strategy == "thrift":
        raise ValueError("The automatic route can't be pinned as a rule. Benchmark a rule:A>B route and save that.")
    if strategy == "baseline":
        raise ValueError("The baseline is your current setup; there is nothing to change.")
    ids = v["model_ids"] if not strategy.startswith("rule:") else None
    if strategy.startswith("rule:"):
        order = strategy[5:].split(">")
        ids = []
        for fam in order:
            match = fam if fam.startswith("gpt-") else next((m for m in v["model_ids"] if fam in m), fam)
            ids.append(match)
    route = [{"model": mid, "max_tokens": spec["max_tokens"]} for mid in ids]
    # 'expected' values exist only for benchmark inputs, so they can't be required for new inputs
    if v.get("critical_failures"):
        raise ValueError(f"{strategy} failed a critical check in this benchmark, so it can't be saved as a rule.")
    rule = {"route": route, "required_checks": [c for c in spec.get("required_checks", []) if c != "expected"],
            "critical_checks": [c for c in spec.get("critical_checks", []) if c != "expected"],
            "checks": spec.get("checks", []), "instructions": spec.get("instructions", ""),
            "system": spec.get("system"), "schema": spec.get("schema"),
            "validated": {"benchmark": report["name"], "date": report["time"], "strategy": strategy,
                          "accepted": f"{v['accepted']}/{v['attempted']} shared inputs",
                          "cost_per_accepted_usd": v["cost_per_accepted_usd"], "demo": report["demo"],
                          "pricing_version": report["pricing_version"],
                          "spec_path": spec.get("_path"),  # so Model Day can re-run it on new models
                          "baseline_cost_per_accepted_usd": ((report.get("comparison") or report["strategies"])
                                                             .get("baseline") or {}).get("cost_per_accepted_usd")}}
    from .rules import stamp
    stamp(rule)
    file = paths.user_config_file()
    data = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    data.setdefault("workloads", {})[name] = rule
    paths.data_dir()
    file.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return file, rule
