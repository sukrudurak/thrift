"""
core.py - the Thrift class. Use it in your own Python code:

    from thrift_router import Thrift

    thrift = Thrift()                       # reads ANTHROPIC_API_KEY
    result = thrift.ask("Explain recursion simply")
    print(result.status)                    # verified / accepted_unverified / failed / budget_stopped
    print(result.answer, result.cost_usd)

How one request travels:
  1. Where to start: a named workload rule (no paid sorting), a mode, or Haiku
     sorting an open-ended request (a small paid call).
  2. For open-ended requests the learning log can start higher, but only from
     verified results or user feedback.
  3. The model answers and local checks test the answer. Required checks
     decide acceptance; optional checks and model confidence are reported.
  4. A failed required check gets one cheap retry when the same model can
     usually fix it, otherwise the request moves up the route.
  5. Every paid call is reserved first, then recorded with its real cost and
     attributed to this request. The returned cost includes sorting, retries,
     escalation and memory summaries.
"""

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import checks, discovery, ledger, paths
from . import files as filetools
from .accounting import (BatchSubmissionUnknown, Budget, trusted_usage, BudgetExceeded, CannotEnforceBudget, Operation,
                         UnknownPrice, byte_bound, ceiling_rate, cost_upper_bound,
                         describe_cost, exact_rate, locked, new_id, price_usage)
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

__all__ = ["Thrift", "Result", "BudgetExceeded", "CannotEnforceBudget"]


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
    cost_usd: float                     # calculated API cost of every attributable call; None if none known
    events: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    alerts: list = field(default_factory=list)
    saved_to: str = None
    status: str = "accepted_unverified"  # verified / accepted_unverified / failed / budget_stopped
    op_id: str = None
    cost_complete: bool = True          # False when a call's cost is unknown (for example a lost response)
    cost_source: str = "calculated from returned token usage and configured prices"
    cost_breakdown: dict = field(default_factory=dict)
    tokens: dict = field(default_factory=dict)
    models_used: list = field(default_factory=list)
    pricing_version: str = None
    latency_ms: int = None
    try_once: bool = False
    backend: str = "api"                # "api" (money) or "claude-code" (subscription allowance, not charged)
    api_equivalent_usd: float = None    # claude-code: what the same tokens would cost on the API (not charged)
    next_steps: list = field(default_factory=list)  # Try once: what failed and what you can do next
    playbook_notes: list = field(default_factory=list)  # Thrift playbook notes added to this request

    def __str__(self):
        return self.answer

    def to_dict(self):
        return asdict(self)


def _next_steps(results):
    """Try once: plain choices after a failed check. Nothing is spent until the user picks one."""
    failed = [r for r in results if r["status"] == checks.FAILED]
    if not failed:
        return []
    steps = [{"check": r["name"], "required": r["required"], "problem": r["reason"]} for r in failed]
    return [{"failed": steps,
             "choices": ["repair only the failed part (one more request)",
                         "show me the problem",
                         "finish here (no more requests)"]}]


def short_name(model):
    return model["display_name"].replace("Claude ", "")


def _cost_source(op):
    kinds = {c.get("cost_kind", "exact") for c in op.calls}
    if kinds <= {"exact"}:
        return "calculated from returned token usage and exact configured tariffs"
    parts = []
    if "estimate" in kinds:
        parts.append("includes family-price estimates")
    if "unknown" in kinds:
        parts.append("some costs unknown")
    return "calculated from returned token usage; " + ", ".join(parts)


class NoApiKey(ValueError):
    """No way to reach Claude was set up, so nothing was sent."""

    def __init__(self):
        super().__init__(
            "No Claude API key was found and no provider was chosen, so nothing was sent. Choose one:\n"
            "  • set ANTHROPIC_API_KEY to use the API (paid per call)\n"
            "  • add --backend claude-code to use your Claude subscription through Claude Code\n"
            "  • for GPT use --backend openai (OPENAI_API_KEY and your tariffs) or --backend codex (ChatGPT plan);\n"
            "    save a default with: thrift-router providers --use openai\n"
            "  • add --demo to practise with simulated answers\n"
            "Not sure which? thrift-router doctor checks your setup and tells you the next step (free).\n"
            "Free commands need no key: audit --no-measure, xray, slim, helpers, session, allowance, --report.")


def _status_code(err):
    code = getattr(err, "status_code", None)
    return code if isinstance(code, int) else None


class Thrift:
    """Routes Claude requests, checks answers and keeps every cost accountable."""

    def __init__(self, api_key=None, config=None, client=None, demo=False,
                 data_dir=None, refresh_models=False, backend=None):
        """
        backend   "api" (Claude), "openai" (GPT), "codex" (ChatGPT plan) or "claude-code".
                  None uses THRIFT_BACKEND, then the provider you saved with `thrift-router providers --use`,
                  then the Claude API. A paid provider is never picked just because its key is present.
        """
        if data_dir:
            paths.set_data_dir(data_dir)
        self.backend = "api"
        backend = backend or (os.environ.get("THRIFT_BACKEND") or None)
        from .providers import choose
        backend = choose(backend, api_key, client, demo, paths.load_config(config).get("default_backend"))
        demo_note = None
        if backend in ("codex", "openai") and demo and client is None:
            backend = "api"  # always use offline fixtures for a demo
            demo_note = ("Demo mode uses simulated Claude models: there are no simulated GPT models yet. "
                         "Costs and answers are made up either way.")
        if backend not in (None, "api", "openai", "codex", "claude-code"):
            raise ValueError(f"Unknown backend '{backend}'. Use 'api', 'openai', 'codex' or 'claude-code'.")
        if backend == "claude-code" and client is None and not demo:
            from .claude_code import ClaudeCodeClient
            client = ClaudeCodeClient()
        if backend == "claude-code" and client is not None and getattr(client, "backend", None) != "claude-code" \
                and not demo:
            raise ValueError("The claude-code backend needs the Claude Code client; the client given would bill an API key.")
        if getattr(client, "backend", None) == "claude-code" or (backend == "claude-code" and demo):
            self.backend = "claude-code"  # subscription accounting only for that client (or a demo of it)
        self.before_paid_call = None  # optional check run before every outbound model call (benchmarks: allowance)
        self.call_context = {}        # optional labels added to every call entry (benchmarks: {"context": "benchmark"})
        self.config = paths.load_config(config)
        if backend == "openai":
            from .openai_api import Client, configure
            if demo or client is not None:
                raise ValueError("OpenAI requires its own API client and does not support demo mode.")
            self.backend = backend
            self.models = configure(self.config)
            client = Client(api_key)
        if backend == "codex":
            from .openai_api import configure
            from .providers import check_codex
            if client is not None or api_key or demo:
                raise ValueError("Codex uses ChatGPT sign-in only.")
            check_codex()
            self.backend = backend
            self.models = configure(self.config, subscription=True)
            client = object()
        self.demo = demo
        self.cache_name = "models_cache.json"
        self.ledger_name = ledger.DEMO_LEDGER if demo else ledger.LIVE_LEDGER  # where this object's entries belong
        if demo:
            if not ledger.overridden():  # a --demo process: demo is its default. Inside `ledger.using()` the
                ledger.LEDGER_NAME = ledger.DEMO_LEDGER  # caller already chose, so the default is left alone
            self.cache_name = "demo_models_cache.json"
        if client is None:
            if demo:
                from .demo_client import DemoClient
                client = DemoClient()
            else:
                if not (api_key or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
                    raise NoApiKey()
                import anthropic
                client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
        self.client = client
        self.books = ledger.Books(self.ledger_name)  # this object's own ledger, whatever other threads do
        self.budget = Budget(self.config, self.books)
        self.prices = self.config["prices_usd_per_million_tokens"]
        if self.backend == "openai":
            self.prices = dict(self.prices, _version=self.config.get("openai_price_version", "user GPT tariffs"))
        if demo:
            # the pretend models get fixture prices, clearly labelled, so demo numbers are never mistaken for tariffs
            fixture = json.loads(json.dumps(self.prices))
            fixture["_version"] = "demo fixture prices (not real tariffs)"
            self.prices = fixture

        if self.backend == "claude-code":
            self.cache_name = "claude_code_" + self.cache_name
        price_notes, self.unpriced_models = [], {}  # newer models a strict budget can't use yet
        if self.backend not in ("openai", "codex"):
            catalogue = discovery.get_catalogue(client, self.config["models_cache_hours"], refresh_models,
                                                self.cache_name)
            # a strict budget needs a price: until a brand-new model has one, use the newest model that does
            needs_price = self.backend == "api" and self.config["budget"].get("strict", True)
            self.models, self.unpriced_models = discovery.choose(catalogue, self._has_price if needs_price else None)
            price_notes = [f"{new['display_name']} is out, but Thrift has no price for it yet, so your strict budget "
                           f"can't cover it. Using {self.models[line]['display_name']}. To use the new model, update "
                           "Thrift or add its price under prices_usd_per_million_tokens in your settings."
                           for line, new in self.unpriced_models.items()]
        self.ladder = [r for r in (self._rung(s) for s in self.config["ladder"]) if r]
        if not self.ladder:
            raise RuntimeError("No Sonnet, Opus or Fable model was found for this API key.")
        self.receptionist = self._rung(self.config["receptionist"])
        self.summariser = self._rung(self.config["summariser"]) or self.ladder[0]
        self.notices = price_notes + self._workload_notices() + ([demo_note] if demo_note else [])

    def _has_price(self, model):
        """Whether a strict budget can reserve money for this model (an exact tariff or a ceiling you set)."""
        return bool(exact_rate(model, self.prices) or ceiling_rate(model, self.prices))

    def _rung(self, settings):
        line = settings.get("line")
        if line not in self.models:
            return None
        return {**settings, "model": {**self.models[line], "line": line}}

    # ------------------------------------------------------------ information

    @property
    def modes(self):
        return self.config["modes"]

    @property
    def workloads(self):
        return self.config.get("workloads") or {}

    def info(self):
        return {
            "ladder": [{"step": r["step"], "model": short_name(r["model"]), "model_id": r["model"]["id"],
                        "effort": r["effort"]} for r in self.ladder],
            "receptionist": short_name(self.receptionist["model"]) if self.receptionist else None,
            "modes": {name: {"start_step": m["start_step"], "task_type": m["task_type"]}
                      for name, m in self.modes.items()},
            "workloads": list(self.workloads),
            "pricing_version": self.prices.get("_version"),
            "notices": self.notices,
            "demo": self.demo,
        }

    def report(self, days=7):
        return ledger.build_report(self.prices, self.config["budget"], days)

    def report_data(self, days=7):
        return ledger.report_data(self.prices, self.config["budget"], days)

    def rung(self, step):
        """The ladder rung for a step (or the nearest one that exists)."""
        for r in self.ladder:
            if r["step"] >= step:
                return r
        return self.ladder[-1]

    def feedback(self, op_id, accepted, note=""):
        """Tell Thrift whether an answer was right. Learning trusts this more than escalation history."""
        ledger.write({"kind": "feedback", "op_id": op_id, "accepted": bool(accepted), "note": note})

    # ------------------------------------------------------------ the only place that spends money

    def isolated(self):
        """A copy for work in another thread (the dashboard's Nexus runs). It shares settings, prices, models and
        the budget (whose ledger is locked across threads and processes), but not the per-run state another job
        changes while it runs: benchmark labels, the allowance check and the Claude Code client's time limit."""
        import copy
        c = copy.copy(self)
        c.call_context, c.before_paid_call = {}, None
        if hasattr(self.client, "clone"):
            c.client = self.client.clone()
        return c

    def _call(self, op, rung, max_tokens, system, messages, role, step, task_type,
              allow_over=False, extra=None, once=False, timeout=None):
        """
        Make one paid call for operation 'op':
        reserve an upper bound -> call -> record the real cost (or unknown).
        Returns (text, call entry).

        once=True (Try once): exactly one outbound request. The SDK's automatic retries are off,
        the cost bound uses the byte count (no count_tokens request) and there is no second
        attempt without the effort setting.

        timeout (seconds): the longest this request may take. A request that runs out of time has
        an unknown outcome: its reservation stays counted, like any lost response.
        """
        if getattr(self, "gpt_peer", None) and rung["model"]["id"] in self.gpt_peer.models:
            peer = self.gpt_peer.isolated()
            peer.before_paid_call, peer.call_context = self.before_paid_call, self.call_context
            return peer._call(op, rung, max_tokens, system, messages, role, step, task_type,
                              allow_over, extra, once, timeout)
        if self.before_paid_call:
            self.before_paid_call()  # may raise to stop before anything is sent
        if self.call_context:
            extra = {**self.call_context, **(extra or {})}
        model = rung["model"]
        if self.backend == "codex":
            from .providers import codex_call
            if model["id"] not in self.models:
                raise ValueError("Choose a configured Codex model.")
            return codex_call(self, op, model, system, messages, role, step, task_type, timeout, extra,
                              max_tokens, allow_over)
        if self.backend == "openai":
            if model["id"] not in self.models or type(max_tokens) is not int or max_tokens <= 0:
                raise ValueError("Use a configured OpenAI model and a positive token limit.")
            extra = {**(extra or {}), "backend": "openai"}
            self._check_flat_tariff(model, system, messages)
        elif model["id"].startswith(("gpt-", "codex-")):
            raise ValueError("GPT models require --backend openai.")
        effort = discovery.pick_effort(model, rung.get("effort")) if rung.get("effort") else None
        system_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        kwargs = dict(model=model["id"], max_tokens=max_tokens, messages=messages, system=system_blocks)
        if effort:
            kwargs["extra_body"] = {"output_config": {"effort": effort}}
        if self.backend == "openai":
            effort = (self.config.get("openai_reasoning_effort") or {}).get(model["id"])
            if effort:
                kwargs["reasoning_effort"] = effort

        if self.backend == "claude-code":
            return self._call_subscription(op, rung, model, effort, kwargs, system_blocks, messages, role, step,
                                           task_type, allow_over, extra, timeout)
        strict = ((self.budget.strict and self.budget.has_limits()) or op.cap_usd is not None) and not allow_over
        try:
            amount, basis, rate_kind = cost_upper_bound(None if once else self.client, model, system_blocks,
                                                        messages, max_tokens, self.prices, strict=strict)
        except (UnknownPrice, CannotEnforceBudget) as err:
            if strict:
                raise CannotEnforceBudget(f"{err} A strict spending limit is set, so Thrift stopped before spending. "
                                          "Add the missing price or ceiling, send text instead of files, or set "
                                          "budget.strict to false.") from err
            amount, basis, rate_kind = 0.0, f"not bounded: {err}", "unbounded"

        sender = self.client
        if hasattr(self.client, "with_options"):
            sender = self.client.with_options(max_retries=0)
        if timeout and hasattr(sender, "with_options"):
            sender = sender.with_options(timeout=max(1.0, float(timeout)))
        for attempt in (1, 2):
            if attempt == 2 and self.before_paid_call:
                self.before_paid_call()  # the fallback is a second request: check again
            res_id = self.budget.reserve(op, amount, basis, allow_over, labels=self.call_context)
            started = time.monotonic()
            try:
                response = sender.messages.create(**kwargs)
                break
            except Exception as err:
                code = _status_code(err)
                if code is not None:
                    # the API answered with an error: the request was not processed, so nothing was charged
                    self.budget.settle(res_id, "released", 0.0)
                    if attempt == 1 and effort and code == 400 and "effort" in str(err).lower() and not once:
                        kwargs.pop("extra_body", None)  # safety rule: try once without the effort setting
                        effort = None
                        continue
                    raise
                # timeout or lost connection: the provider may have charged, so keep the reservation counted
                with locked():
                    self.budget.settle(res_id, "unknown")
                    entry = ledger.write({"kind": "call", "op_id": op.op_id, "call_id": new_id("call"),
                                          "res_id": res_id, "role": role, "model_id": model["id"],
                                          "model_name": short_name(model), "line": model["line"], "effort": effort,
                                          "step": step, "task_type": task_type, "cost_usd": None,
                                          "cost_source": "unknown: the response was lost (the provider may have charged)",
                                          "reserved_usd": amount, "outcome": "lost", **(extra or {})})
                op.add(entry)
                raise

        latency = int((time.monotonic() - started) * 1000)
        text = "".join(b.text for b in (getattr(response, "content", None) or []) if getattr(b, "type", "") == "text")
        provider_bits = {}
        if isinstance(getattr(response, "id", None), str) and self.backend == "openai":
            provider_bits["provider_request_id"] = response.id[:120]  # to match OpenAI's own records
        if getattr(response, "incomplete", None):
            # cut off (for example the token limit used up by reasoning): paid for, recorded, and treated by
            # routing and benchmarks as a failed check, never as an error that loses the request
            provider_bits["incomplete"] = str(response.incomplete)[:80]
        if provider_bits:
            extra = {**(extra or {}), **provider_bits}
        usage = trusted_usage(getattr(response, "usage", None))
        if usage is None:  # answered, but how much it used is unknown: never settled as free
            with locked():
                self.budget.settle(res_id, "unknown")
                entry = ledger.write({"kind": "call", "op_id": op.op_id, "call_id": new_id("call"), "res_id": res_id,
                                      "role": role, "model_id": getattr(response, "model", None) or model["id"],
                                      "model_name": short_name(model), "line": model["line"], "effort": effort,
                                      "step": step, "task_type": task_type, "cost_usd": None,
                                      "cost_source": "unknown: the answer had no usable usage figures "
                                                     "(the reservation stays counted)",
                                      "reserved_usd": amount, "outcome": "no_usage", "usage_unknown": True,
                                      "latency_ms": latency, **(extra or {})})
            op.add(entry)
            return text, entry
        priced = price_usage(usage, model, self.prices)
        cost = priced["cost"]
        with locked():
            if priced["kind"] == "exact":
                self.budget.settle(res_id, "settled", cost)
            elif priced["ceiling"] is not None:
                # no exact tariff: the budget keeps the usage priced at the ceiling (an upper bound);
                # reports show the estimate or "unknown", never the ceiling as real spend
                self.budget.settle(res_id, "bounded", priced["ceiling"])
            elif cost is not None:
                self.budget.settle(res_id, "settled", cost)  # non-strict family estimate
            else:
                self.budget.settle(res_id, "unknown")
            entry = ledger.write({"kind": "call", "op_id": op.op_id, "call_id": new_id("call"), "res_id": res_id,
                                  "role": role, "model_id": getattr(response, "model", None) or model["id"],
                                  "model_name": short_name(model), "line": model["line"], "effort": effort,
                                  "step": step, "task_type": task_type, "cost_usd": cost,
                                  "cost_source": priced["source"], "cost_kind": priced["kind"],
                                  "cost_ceiling_usd": priced["ceiling"], "reserved_usd": amount,
                                  "reserve_rate": rate_kind, "reserve_basis": basis, "latency_ms": latency,
                                  **usage, **(extra or {})})
        op.add(entry)
        return text, entry

    def _check_flat_tariff(self, model, system, messages):
        """OpenAI charges a higher rate above a context size (272K input tokens on current GPT-5 models). When no
        long_context tariff is configured for the model, an input that could be above that size is refused
        before sending: reserving or pricing it at the ordinary rate could let real spending pass your cap.
        The check uses the byte count, which is never smaller than the token count, so it errs on the safe side."""
        rate = (self.prices.get("models") or {}).get(model["id"]) or {}
        if rate.get("long_context"):
            return
        from .accounting import byte_bound
        limit = int(self.config.get("openai_flat_up_to_tokens", 272_000))
        bound = byte_bound([{"type": "text", "text": system}], messages)
        if bound is None or bound > limit:
            raise CannotEnforceBudget(
                f"This input could be over {limit:,} tokens, where OpenAI charges its long-context rate, and no "
                f"long_context tariff is configured for {model['id']}. Nothing was sent. Add long_context prices "
                "to your prices.json (see docs/openai.md) and import it again, or send a shorter input.")

    TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")

    def subscription_tokens_today(self, backend=None):
        """Tokens used today on the subscription, plus runs reserved but not finished (or lost)."""
        today = ledger._now().date().isoformat()
        rows = [e for e in ledger._raw(2) if str(e.get("time", "")).startswith(today)]
        backend = backend or ("codex" if self.backend == "codex" else "claude-code")
        rows = [e for e in rows if e.get("kind") != "token_reserve" or e.get("backend", "claude-code") == backend]
        done = {e.get("token_res_id") for e in rows if e.get("kind") == "token_release" or
                (e.get("kind") == "call" and e.get("backend") == backend
                 and e.get("outcome") not in ("lost", "no_usage") and not e.get("usage_unknown"))}
        used = sum(sum(e.get(k, 0) or 0 for k in self.TOKEN_FIELDS) for e in rows
                   if e.get("kind") == "call" and e.get("backend") == backend)
        held = sum(e.get("tokens", 0) for e in rows if e.get("kind") == "token_reserve" and e["token_res_id"] not in done)
        return used + held

    def _call_subscription(self, op, rung, model, effort, kwargs, system_blocks, messages, role, step, task_type,
                           allow_over, extra, timeout=None):
        """One `claude -p` run on the subscription: a token cap instead of money, cost recorded as not charged."""
        cap = int((self.config.get("subscription") or {}).get("max_tokens_per_day", 1_000_000))
        bound = byte_bound(system_blocks, messages) or 0
        token_res = new_id("tok")
        with locked():  # two processes can't both take the last tokens
            used = self.subscription_tokens_today()
            if not allow_over and used + bound > cap:
                raise BudgetExceeded(f"Today's subscription token cap is {cap:,} tokens and {used:,} are used or held, "
                                     f"so this run (at least {bound:,} input tokens) was stopped before calling "
                                     "Claude Code. The cap is best-effort: one run's output can't be capped.")
            ledger.write({"kind": "token_reserve", "token_res_id": token_res, "tokens": bound + kwargs["max_tokens"],
                          "op_id": op.op_id})
        extra = {**(extra or {}), "token_res_id": token_res}
        started = time.monotonic()
        old_timeout = getattr(self.client, "timeout", None)
        if timeout and isinstance(old_timeout, (int, float)):
            self.client.timeout = max(1, min(old_timeout, int(timeout)))
        try:
            response = self.client.messages.create(**kwargs)
        except Exception as err:
            usage = getattr(err, "usage", None)
            if usage:  # the run reported an error but also used tokens: record them
                entry = ledger.write({"kind": "call", "op_id": op.op_id, "call_id": new_id("call"), "role": role,
                                      "model_id": model["id"], "model_name": short_name(model), "line": model["line"],
                                      "effort": effort, "step": step, "task_type": task_type, "cost_usd": 0.0,
                                      "cost_source": "subscription: not charged (the run ended with an error)",
                                      "backend": "claude-code", "outcome": "error", **usage, **extra})
                op.add(entry)
            elif _status_code(err) is None:  # usage unknown: keep the token reservation and record a lost run
                entry = ledger.write({"kind": "call", "op_id": op.op_id, "call_id": new_id("call"), "res_id": None,
                                      "role": role, "model_id": model["id"], "model_name": short_name(model),
                                      "line": model["line"], "effort": effort, "step": step, "task_type": task_type,
                                      "cost_usd": None, "cost_source": "unknown: the Claude Code run's usage is unknown",
                                      "backend": "claude-code", "outcome": "lost", **extra})
                op.add(entry)
            else:  # failed before anything was sent: release the reservation
                ledger.write({"kind": "token_release", "op_id": op.op_id, "token_res_id": extra["token_res_id"],
                              "why": "the run failed before anything was sent"})
            raise
        finally:
            if timeout and isinstance(old_timeout, (int, float)):
                self.client.timeout = old_timeout
        text = "".join(b.text for b in (getattr(response, "content", None) or []) if getattr(b, "type", "") == "text")
        usage = trusted_usage(getattr(response, "usage", None))
        unknown = usage is None  # it ran, but how much allowance it used is unknown: the token hold stays counted
        if unknown:
            usage, extra = {}, {**(extra or {}), "outcome": "no_usage", "usage_unknown": True}
        equiv = getattr(response, "api_equivalent_usd", None)
        equiv = equiv if isinstance(equiv, (int, float)) and not isinstance(equiv, bool) and equiv >= 0 else None
        entry = ledger.write({"kind": "call", "op_id": op.op_id, "call_id": new_id("call"), "role": role,
                              "model_id": getattr(response, "model", None) or model["id"],
                              "model_name": short_name(model), "line": model["line"], "effort": effort, "step": step,
                              "task_type": task_type, "cost_usd": 0.0, "backend": "claude-code",
                              "cost_source": "subscription: not charged" + (f" (API-equivalent ${equiv:.4f})"
                                                                            if equiv is not None else ""),
                              "api_equivalent_usd": equiv, "latency_ms": int((time.monotonic() - started) * 1000),
                              **usage, **(extra or {})})
        op.add(entry)
        return text, entry

    def _start_op(self, kind, cap_usd=None, **details):
        op = Operation(kind, cap_usd=cap_usd)
        ledger.write({"kind": "op", "op_id": op.op_id, "op_kind": kind, **details})
        return op

    # ------------------------------------------------------------ prompts

    def _system_prompt(self, extra=""):
        style = self.config.get("style", {})
        lines = ["You are a helpful, accurate assistant. Answer the request fully and clearly."]
        if style.get("language"):
            lines.append(f"Always write in {style['language']}.")
        lines += [f"- {rule}" for rule in style.get("rules", [])]
        return "\n".join(lines) + extra + CONFIDENCE_RULE

    def _sort(self, op, request, file_names, session, allow_over):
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
        text, _ = self._call(op, r, r["max_tokens"], "You only reply with JSON.",
                             [{"role": "user", "content": prompt}], "receptionist", 0, "sorting", allow_over)
        try:
            data = json.loads(re.search(r"\{.*\}", text, re.DOTALL).group(0))
            step = min(max(int(data.get("step", 1)), 1), 3)
            task = data.get("task_type", "other")
            return step, task if task in TASK_TYPES else "other", data.get("reason", "")
        except (AttributeError, ValueError, TypeError):
            return 1, "other", "receptionist reply was unclear, starting cheap"

    def _summarise(self, op, old_summary, transcript, allow_over):
        prompt = ("Summarise this conversation for later use. Keep every fact, decision, name, number, "
                  "requirement, constraint, open task and question, and any code that later messages may "
                  "need (copy it exactly). Be short otherwise.\n\n"
                  f"Earlier summary:\n{old_summary or '(none)'}\n\nNew messages:\n{transcript}")
        r = self.summariser
        text, _ = self._call(op, r, r["max_tokens"], "You write short, complete summaries.",
                             [{"role": "user", "content": prompt}], "memory", 0, "memory", allow_over)
        return checks.split_confidence(text)[0]

    # ------------------------------------------------------------ workloads (saved routing rules)

    def _pinned_rung(self, step_rule, index):
        model_id = step_rule["model"]
        line = step_rule.get("line") or next((ln for ln, m in self.models.items() if m["id"] == model_id), None) \
            or next((ln for ln in ("haiku", "sonnet", "opus", "fable", "mythos") if ln in model_id), None)
        known = next((m for m in self.models.values() if m["id"] == model_id), None)
        model = {**(known or {"id": model_id, "display_name": model_id, "effort_supported": bool(step_rule.get("effort")),
                              "effort_levels": []}), "line": line}
        return {"step": index + 1, "model": model, "effort": step_rule.get("effort"),
                "max_tokens": step_rule.get("max_tokens", 4000)}

    def _workload_notices(self):
        """Tell the user when a newer model exists for a pinned rule. Never replace it silently."""
        notes = []
        for name, rule in self.workloads.items():
            for step_rule in rule.get("route", []):
                pinned = step_rule.get("model", "")
                line = step_rule.get("line") or next((ln for ln in ("haiku", "sonnet", "opus", "fable") if ln in pinned), None)
                newest = self.models.get(line, {}).get("id")
                if newest and newest != pinned:
                    notes.append(f"Workload '{name}' is pinned to {pinned}; {newest} is now available. "
                                 f"Re-run its benchmark before changing the rule.")
        return notes

    # ------------------------------------------------------------ main entry

    def ask(self, prompt, mode=None, files=None, session=None, save_as=None, allow_over_budget=False,
            on_event=None, workload=None, required_checks=None, checks_list=None, expected=None,
            schema=None, max_usd=None, system=None, use_learning=True, try_once=False, model=None,
            use_playbook=True):
        """
        Answer one request and account for every paid call it makes.

        prompt             your request
        mode               optional: "write", "code", "debug", "review", "summarise", "plan" or your own
        workload           optional: a saved routing rule (pinned models, no paid sorting)
        files              optional list of file paths (PDF, Word, images, code, text)
        session            optional session name: Thrift remembers the conversation
        save_as            optional file path: .md, .txt, .html, .docx, .pdf, .pptx or .xlsx
        required_checks    names of checks that must pass for the answer to count as verified
                           (replaces the mode's or task type's default required checks)
        checks_list        extra checks to run (names or rule dictionaries)
        expected           expected values for this input (dict of field -> value, or text)
        schema             a JSON schema the answer must match
        max_usd            a spending limit for this one request (strictly enforced)
        system             replace Thrift's system prompt (used by benchmarks to match your app)
        allow_over_budget  answer even if the daily or monthly budget is used up
        on_event           optional function that receives progress messages
        try_once           Try once: exactly one model request. No paid sorting, no retry, no moving up,
                           no memory summary. If a check fails, the result says what failed and what you
                           can do next; nothing else is spent until you choose.
        model              with try_once and no workload or mode: the model to use ("haiku", "sonnet",
                           "opus", "fable" or a model id). No classifier is used to choose it.
        """
        cfg = self.config
        events = []

        def emit(message):
            events.append(message)
            if on_event:
                on_event(message)

        if mode and mode not in self.modes:
            raise ValueError(f"Unknown mode '{mode}'. Modes: {', '.join(self.modes)}")
        if workload and workload not in self.workloads:
            raise ValueError(f"Unknown workload '{workload}'. Saved workloads: {', '.join(self.workloads) or 'none'}")
        problem = ledger.over_budget(cfg["budget"]) if self.backend in ("api", "openai") else None
        if problem and not allow_over_budget:
            raise BudgetExceeded(problem)
        if self.backend == "claude-code" and files:
            raise filetools.FileError("Files and images can't be sent through the Claude Code backend yet. "
                                      "Paste the text instead, or run this request with an API key.")

        started = time.monotonic()
        op = self._start_op("ask", cap_usd=max_usd, mode=mode, workload=workload)
        if self.backend in ("openai", "codex") and isinstance(session, str):
            session = self.backend + "-" + session
        sess = Session(session) if isinstance(session, str) else session
        blocks, file_names = [], []
        for path in files or []:
            blocks += filetools.file_to_blocks(path, cfg["files"]["max_mb"])
            if self.backend in ("openai", "codex") and any(b["type"] != "text" for b in blocks):
                raise ValueError("GPT attachments must be text or DOCX.")
            file_names.append(str(path).replace("\\", "/").split("/")[-1])

        # 1. where to start, and the route
        learned_note, critical = "", []
        if try_once and not workload and not mode and not model:
            raise ValueError("Try once needs a saved workload, a mode or a model (for example model='sonnet'), "
                             "so no allowance is spent on choosing one.")
        if try_once and model and not workload:
            chosen = self._chosen_rung(model)
            route, start_index = [chosen], 0
            task_type, reason = "try once", f"you chose {short_name(chosen['model'])} (no paid sorting)"
            request, names, required = prompt, [], []
            if mode:
                m = self.modes[mode]
                task_type, request = m["task_type"], m["instructions"] + "\n\n" + prompt
                names, required = m["checks"], list(m.get("required_checks", []))
        elif workload:
            rule = self.workloads[workload]
            route = [self._pinned_rung(s, i) for i, s in enumerate(rule["route"])]
            task_type, reason = workload, f"saved rule '{workload}' (no paid sorting)"
            request = (rule.get("instructions", "") + "\n\n" + prompt).strip()
            names = rule.get("checks", [])
            required = list(rule.get("required_checks", []))
            critical = list(rule.get("critical_checks", []))
            schema = schema if schema is not None else rule.get("schema")
            system = system or rule.get("system")
            start_index = 0
        else:
            if mode:
                m = self.modes[mode]
                step, task_type, reason = m["start_step"], m["task_type"], f"{mode} mode starts at step {m['start_step']}"
                request = m["instructions"] + "\n\n" + prompt
                names = m["checks"]
                required = list(m.get("required_checks", []))
            else:
                from .work import route as work_route
                local = None if sess and sess.last_task_type else work_route.ask_route(prompt, file_names, cfg)
                # a confident local reading replaces the paid receptionist call; otherwise the receptionist decides
                step, task_type, reason = local or self._sort(op, prompt, file_names, sess, allow_over_budget)
                request = prompt
                by_type = cfg["checks_by_task_type"]
                names = by_type.get(task_type, by_type["default"])
                required = list((cfg.get("required_by_task_type") or {}).get(task_type, []))
            if use_learning:
                topic = self.backend + "-" + task_type if self.backend in ("openai", "codex") else task_type
                step, learned_note = ledger.learned_start_step(topic, step, cfg["learning"])
            fable_limit = (self.backend not in ("openai", "codex") and
                           ledger.spend_summary()["fable_today"] >= cfg["budget"]["fable_calls_per_day"])
            max_step = 2 if fable_limit else 3
            route = [r for r in self.ladder if r["step"] <= max_step] or self.ladder[:1]
            start_index = next((i for i, r in enumerate(route) if r["step"] >= min(step, max_step)), len(route) - 1)
            if max_step == 2 and step >= 3:
                learned_note = (learned_note + "; " if learned_note else "") + "Fable daily limit reached"
        if required_checks is not None:
            # the caller's acceptance criteria replace the defaults (default checks still run as optional)
            required = list(required_checks)
        names = list(names) + list(checks_list or [])
        if expected is not None:
            required.append("expected")
        if schema is not None:
            names.append({"type": "json_schema", "name": "json_schema", "value": schema})
            required.append("json_schema")
        specs = checks.normalise_specs(names, required, cfg.get("custom_checks", []), task_type, critical=critical)
        start_step = route[start_index]["step"]

        # 2 and 3. answer, check, retry or move up
        history = sess.history() if sess else []
        notes_text, notes_used = "", []
        if use_playbook:
            from . import playbook
            provider = "openai" if self.backend in ("openai", "codex") else "anthropic"
            allowed = (cfg.get("playbook") or {}).get("providers", ["anthropic"])
            if provider in allowed:
                notes_text, notes_used = playbook.context_for(prompt, cfg)
            elif (cfg.get("playbook") or {}).get("enabled"):
                # your notes (people, projects) only go to a provider you have allowed for them
                emit("📒 Playbook notes were not added: they are shared with OpenAI only if you add \"openai\" "
                     "to playbook.providers in your settings.")
            if notes_used:
                emit(f"📒 Playbook notes added: {', '.join(notes_used)}")
        system_text = ((system + notes_text + CONFIDENCE_RULE) if system else
                       self._system_prompt((sess.system_note(prompt, cfg.get("memory")) if sess else "") + notes_text))
        ctx = {"threshold": cfg["confidence_threshold"], "run_code": cfg["run_code"],
               "expected": expected, "schema": schema}
        current, index = request, start_index
        retries_left = 0 if try_once else cfg["retries_at_same_step"]
        if try_once:
            route = route[start_index:start_index + 1]
            index = start_index = 0
        answer, results, status, rung, entry = "", [], "accepted_unverified", route[start_index], None
        while True:
            rung = route[index]
            messages = history + [{"role": "user", "content": blocks + [{"type": "text", "text": current}]}]
            try:
                text, entry = self._call(op, rung, rung["max_tokens"], system_text, messages,
                                         "answer", rung["step"], task_type, allow_over_budget, once=try_once)
            except (BudgetExceeded, CannotEnforceBudget) as err:
                if not answer:
                    raise
                emit(f"🛑 Stopped: {err}")
                status = "budget_stopped"
                break
            answer, ctx["confidence"] = checks.split_confidence(text)
            results = checks.run_checks(answer, specs, ctx) + checks.incomplete_result(entry)
            status = checks.verdict(results)
            failed_required = [r for r in results if r["required"] and r["status"] == checks.FAILED]
            failed_optional = [r for r in results if not r["required"] and r["status"] == checks.FAILED]
            can_move_up = index + 1 < len(route)
            has_required = any(r["required"] for r in results)
            low_confidence = any(r["name"] == "confidence" and r["status"] == checks.FAILED for r in results)

            if try_once:
                break  # one request only: any failed check is in result.next_steps for you to decide
            if failed_required:
                problems = "; ".join(f"{r['name']}: {r['reason']}" for r in failed_required)
                if all(r["fixable"] for r in failed_required) and retries_left > 0:
                    action = "retry"
                elif can_move_up:
                    action = "up"
                else:
                    emit(f"❌ Every model on the route failed a required check: {problems}")
                    break
            elif failed_optional and all(r["fixable"] for r in failed_optional) and retries_left > 0:
                problems = "; ".join(f"{r['name']}: {r['reason']}" for r in failed_optional)
                action = "retry"
            elif low_confidence and not has_required and cfg.get("escalate_on_low_confidence", True) and can_move_up:
                problems = "low self-reported confidence (no required checks to rely on)"
                action = "up"
            else:
                break

            if action == "retry":
                retries_left -= 1
                emit(f"🔁 Retrying with the same model: {problems}")
                ledger.set_role(entry["call_id"], "retry")
                entry["role"] = "retry"
                current = (f"{request}\n\nYour previous answer had these problems: {problems}.\n"
                           f"Previous answer:\n{answer}\n\nWrite the full corrected answer.")
            else:
                emit(f"⬆️ Moving up from {short_name(rung['model'])}: {problems}")
                ledger.set_role(entry["call_id"], "failed")
                entry["role"] = "failed"
                index += 1
                retries_left = cfg["retries_at_same_step"]
                current = (f"{request}\n\n---\nA cheaper model tried this first. Problems found: {problems}.\n"
                           f"Its answer (shortened):\n{answer[:cfg['escalation_answer_chars']]}\n---\n"
                           "Give a complete, correct answer.")

        # memory (its cost belongs to this request)
        if sess:
            note = f"[attached: {', '.join(file_names)}]\n" if file_names else ""
            sess.add(note + prompt, answer, task_type)
            if sess.needs_summary(cfg["memory"]) and try_once:
                emit("🧠 Memory not summarised: Try once makes only one request")
            elif sess.needs_summary(cfg["memory"]):
                emit("🧠 Summarising older messages to keep the chat cheap")
                try:
                    sess.compress(lambda old, tr: self._summarise(op, old, tr, allow_over_budget), cfg["memory"])
                except (BudgetExceeded, CannotEnforceBudget) as err:
                    emit(f"🧠 Memory not summarised: {err}")
            sess.save()

        model = rung["model"]
        effort = entry.get("effort") if entry else None
        actual_id = (entry or {}).get("model_id") or model["id"]  # the model that answered (Claude Code: from the reply)
        cost = op.cost_or_none
        topic = self.backend + "-" + task_type if self.backend in ("openai", "codex") else task_type
        ledger.write({"kind": "request", "op_id": op.op_id, "task_type": topic, "mode": mode,
                      "workload": workload, "start_step": start_step, "final_step": rung["step"],
                      "final_model": short_name(model), "final_model_id": actual_id, "status": status,
                      "cost_usd": cost, "cost_complete": op.complete, "playbook_notes": len(notes_used)})

        notes = [n for n in (reason, learned_note, f"playbook: {', '.join(notes_used)}" if notes_used else "") if n]
        label = f"🔹 {short_name(model)} · {effort or 'default'} · {task_type} task · step {rung['step']} · {status}"
        if try_once:
            label = "✋ Try once · " + label[2:]
        if notes:
            label += f"   ({'; '.join(notes)})"
        alerts = ledger.new_alerts(cfg["budget"])
        for alert in alerts:
            emit(f"🔔 {alert}")
        saved = filetools.save_answer(answer, save_as) if save_as else None
        return Result(answer=answer, label=label, model=short_name(model), model_id=actual_id, effort=effort,
                      step=rung["step"], start_step=start_step, task_type=task_type, reason=reason,
                      cost_usd=cost, events=events, checks=results, alerts=alerts, saved_to=saved,
                      status=status, op_id=op.op_id, cost_complete=op.complete, cost_breakdown=op.by_role(),
                      cost_source=_cost_source(op),
                      tokens=None if op.usage_unknown() else op.tokens(),
                      models_used=sorted({c["model_id"] for c in op.calls}),
                      pricing_version=self.prices.get("_version"),
                      latency_ms=int((time.monotonic() - started) * 1000),
                      try_once=try_once, next_steps=_next_steps(results) if try_once else [],
                      playbook_notes=notes_used,
                      backend=self.backend,
                      api_equivalent_usd=(round(sum(c["api_equivalent_usd"] for c in op.calls), 6)
                                          if self.backend == "claude-code" and op.calls and not op.usage_unknown()
                                          and all(c.get("api_equivalent_usd") is not None for c in op.calls)
                                          else None))  # unknown is never shown as a smaller total

    def _chosen_rung(self, model):
        """The rung for a model the user chose by line ("sonnet") or id. No paid sorting."""
        if model in self.models:
            line = model
        else:
            line = next((ln for ln, m in self.models.items() if m["id"] == model), None)
        if line is None and model.lower() in ("haiku", "sonnet", "opus", "fable", "mythos"):
            raise ValueError(f"No {model} model was found for this account. Found: {', '.join(self.models)}")
        if line is None:
            return self._pinned_rung({"model": model}, 0)
        own = next((r for r in self.ladder if r["model"]["line"] == line), None)
        if own:
            return own
        rung = self._rung({"line": line, "step": 1, "max_tokens": 4000})
        return rung

    def repair(self, part, problem, requirements="", model=None, workload=None, mode=None, max_usd=None,
               allow_over_budget=False, on_event=None):
        """
        Try once on just the part that failed (for example one CSV row).
        Sends only that part, the problem and the requirements. You merge the answer back yourself
        and check the whole result again. Exactly one model request.
        """
        prompt = ("Fix only this part. Keep everything that is already correct and keep the same format. "
                  "Reply with the corrected part only, nothing else.\n\n"
                  f"Problem found by a check: {problem}\n")
        if requirements:
            prompt += f"\nRequirements:\n{requirements}\n"
        prompt += f"\nPart to fix:\n{part}"
        if not (model or workload or mode):
            from .providers import default_model
            model = self.ladder[0]["model"]["id"] if self.backend in ("openai", "codex") else default_model(self, "sonnet")
        return self.ask(prompt, mode=mode, workload=workload, model=model,
                        try_once=True, max_usd=max_usd, allow_over_budget=allow_over_budget, on_event=on_event,
                        use_learning=False)

    # ------------------------------------------------------------ batch mode (half price)

    def batch_submit(self, items, mode=None, step=None, prompt=None, allow_over_budget=False):
        """
        Send many requests at once through the Batch API (half price, results
        usually within an hour). There is no moving up during a batch, so pick
        the step with 'mode' or 'step'. The upper bound for the whole batch is
        reserved before it is sent.

        items   list of prompts (strings) or file paths, or dicts with "prompt", "files" and "name"
        prompt  used for every file item, e.g. "Summarise this document"
        """
        self._need_api()
        cfg = self.config
        if mode and mode not in self.modes:
            raise ValueError(f"Unknown mode '{mode}'")
        problem = ledger.over_budget(cfg["budget"])
        if problem and not allow_over_budget:
            raise BudgetExceeded(problem)
        m = self.modes.get(mode, {})
        step = step or m.get("start_step") or cfg["batch"]["default_step"]
        task_type = m.get("task_type", "batch")
        rung = self.rung(step)
        model = rung["model"]
        effort = discovery.pick_effort(model, rung["effort"])
        if self.backend == "openai":
            from .openai_api import batch_prices
            batch_rates = batch_prices(self.prices, model["id"])
        else:
            batch_rates = self.prices
        system = self._system_prompt()
        system_blocks = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        op = self._start_op("batch", mode=mode, step=rung["step"])

        requests, meta, total, bases = [], {}, 0.0, set()
        strict = self.budget.strict and self.budget.has_limits()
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
            messages = [{"role": "user", "content": blocks + [{"type": "text", "text": text}]}]
            if self.backend == "openai":
                self._check_flat_tariff(model, system, messages)  # before anything is uploaded
            try:
                amount, basis, _kind = cost_upper_bound(self.client, model, system_blocks, messages,
                                                        rung["max_tokens"], batch_rates, batch=True,
                                                        strict=strict and not allow_over_budget)
                total += amount
                bases.add(basis.split(", ", 1)[-1])
            except (UnknownPrice, CannotEnforceBudget) as err:
                if self.backend == "openai" or (strict and not allow_over_budget):
                    raise CannotEnforceBudget(f"Batch item {custom_id}: {err} Stopped before sending the batch.")
            params = {"model": model["id"], "max_tokens": rung["max_tokens"], "system": system_blocks,
                      "messages": messages}
            if self.backend == "openai" and (self.config.get("openai_reasoning_effort") or {}).get(model["id"]):
                params["reasoning_effort"] = self.config["openai_reasoning_effort"][model["id"]]
            if effort:
                params["output_config"] = {"effort": effort}
            requests.append({"custom_id": custom_id, "params": params})
            meta[custom_id] = {"name": str(item.get("name", custom_id)), "preview": text[:80],
                               "expected": item.get("expected")}

        res_id = self.budget.reserve(op, round(total, 6), f"{len(requests)} batch item(s), upper bound "
                                     f"({'; '.join(sorted(bases)) or 'unbounded'})", allow_over_budget)
        local_ref = new_id("batchref")  # usable even if the provider never returns a batch id
        record = {"id": None, "ledger_name": self.ledger_name, "local_ref": local_ref, "status": "submitting", "op_id": op.op_id, "res_id": res_id,
                  "reserved_usd": round(total, 6),
                  "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                  "mode": mode, "step": rung["step"], "task_type": task_type, "effort": effort, "model": model,
                  "checks": m.get("checks", ["confidence"]), "required_checks": m.get("required_checks", []),
                  "items": meta}
        if self.backend == "openai":
            record.update(backend="openai", batch_prices=batch_rates, task_type="openai-" + task_type)
        folder = paths.data_dir() / "batches"
        folder.mkdir(exist_ok=True)
        ref_file = folder / f"{local_ref}.json"
        with paths.named_lock(local_ref):
            paths.atomic_write_text(ref_file, json.dumps(record, indent=2))

            # Batch creation has no provider idempotency key, so a repeat could create a second batch.
            # Thrift never retries it and turns off the SDK's own automatic retries for this request.
            sender = self.client.with_options(max_retries=0) if hasattr(self.client, "with_options") else self.client
            try:
                batch = sender.messages.batches.create(requests=requests)
            except Exception as err:
                code = _status_code(err)
                if code is not None and 400 <= code < 500 and code not in (408, 409):
                    # a definite rejection (bad request, auth, rate limit...): nothing was accepted
                    self.budget.settle(res_id, "released", 0.0)
                    record.update(status="rejected", reason=f"{type(err).__name__} {code}: {str(err)[:200]}")
                    ledger.write({"kind": "batch_submission", "local_ref": local_ref, "op_id": op.op_id,
                                  "res_id": res_id, "outcome": "rejected", "reason": record["reason"]})
                    paths.atomic_write_text(ref_file, json.dumps(record, indent=2))
                    raise
                # timeout, lost connection or server error: the provider may have accepted the batch
                reason = f"{type(err).__name__}{f' {code}' if code else ''}: {str(err)[:200]}"
                with locked():
                    self.budget.settle(res_id, "unknown")
                    ledger.write({"kind": "batch_submission", "local_ref": local_ref, "op_id": op.op_id,
                                  "res_id": res_id, "outcome": "unknown", "reserved_usd": round(total, 6),
                                  "reason": reason})
                record.update(status="submission_outcome_unknown", reason=reason)
                paths.atomic_write_text(ref_file, json.dumps(record, indent=2))
                raise BatchSubmissionUnknown(
                    f"The batch may or may not have been accepted ({reason}). Its reserved upper bound of "
                    f"${total:.4f} stays held against your budget; this is not confirmed spending. Local reference: "
                    f"{local_ref}. Check your batches in the provider console, then run "
                    f"'thrift-router batch-resolve {local_ref} --batch-id <id>' or '... --not-accepted'.") from err
            record.update(id=batch.id, status="submitted")
            if getattr(batch, "input_file_id", None):
                record["input_file_id"] = batch.input_file_id  # deleted from the provider after collection
            ledger.write({"kind": "batch_submission", "local_ref": local_ref, "op_id": op.op_id, "res_id": res_id,
                          "outcome": "accepted", "batch_id": batch.id})
            paths.atomic_write_text(folder / f"{batch.id}.json", json.dumps(record, indent=2))
            paths.atomic_write_text(ref_file, json.dumps(record, indent=2))
            return batch.id

    def _check_batch_owner(self, record):
        if record.get("backend", "api") != self.backend:
            raise ValueError("Select the backend that submitted this batch.")
        owner = record.get("ledger_name")
        if owner is None and record.get("res_id"):
            if any(row.get("kind") == "reserve" and row.get("res_id") == record["res_id"]
                   for row in ledger._raw()):
                return
        if owner != self.ledger_name:
            raise ValueError("Select the ledger that submitted this batch.")

    def batch_resolve(self, local_ref, batch_id=None, not_accepted=False):
        """
        Settle a batch whose submission outcome was unknown, after checking the provider yourself:
        attach the batch id it really received, or confirm it was not accepted (releases the reservation).
        """
        if not re.fullmatch(r"batchref_[0-9a-f]+", local_ref):
            raise ValueError("Invalid local batch reference.")
        if batch_id and not re.fullmatch(r"[A-Za-z0-9_-]+", batch_id):
            raise ValueError("Invalid provider batch id.")
        folder = paths.data_dir() / "batches"
        ref_file = folder / f"{local_ref}.json"
        if not ref_file.exists():
            raise ValueError(f"Unknown local reference: {local_ref}")
        with paths.named_lock(ref_file.stem), paths.named_lock("batch-resolve"):
            record = json.loads(ref_file.read_text(encoding="utf-8"))
            self._check_batch_owner(record)
            if record.get("status") not in ("submitting", "submission_outcome_unknown"):
                raise ValueError(f"{local_ref} is not waiting for a decision (status: {record.get('status')}).")
            if not_accepted == bool(batch_id):
                raise ValueError("Give either a batch id or --not-accepted.")
            previous = [e for e in ledger._raw() if e.get("kind") == "batch_submission"
                        and e.get("res_id") == record["res_id"]]
            if any(e.get("batch_id") and e["batch_id"] != batch_id for e in previous):
                raise ValueError("A different outcome is already recorded for this batch.")
            if batch_id:
                destination = folder / f"{batch_id}.json"
                if destination.exists() and json.loads(paths.read_text_shared(destination)).get("res_id") != record["res_id"]:
                    raise ValueError("That batch id already belongs to another reservation.")
                final = ledger.latest_settle(record["res_id"])
                if final and final.get("status") == "released":
                    raise ValueError("This reservation was already released.")
            if not_accepted:
                self.budget.settle(record["res_id"], "released", 0.0, evidence="you confirmed the batch was not accepted")
                record.update(status="not_accepted")
                ledger.write({"kind": "batch_submission", "local_ref": local_ref, "op_id": record["op_id"],
                              "res_id": record["res_id"], "outcome": "not accepted (confirmed by user)"})
            else:
                record.update(id=batch_id, status="submitted")
                ledger.write({"kind": "batch_submission", "local_ref": local_ref, "op_id": record["op_id"],
                              "res_id": record["res_id"], "outcome": "accepted (confirmed by user)", "batch_id": batch_id})
                paths.atomic_write_text(folder / f"{batch_id}.json", json.dumps(record, indent=2))
            paths.atomic_write_text(ref_file, json.dumps(record, indent=2))
            return record

    def _need_api(self):
        if self.backend == "codex":
            raise ValueError("Codex does not support batches.")
        if self.backend == "claude-code":
            raise ValueError("Batches need the API (an API key). Run this with the API backend instead.")

    def batch_status(self, batch_id):
        self._need_api()
        b = self.client.messages.batches.retrieve(batch_id)
        counts = getattr(b, "request_counts", None)
        return {"id": batch_id, "status": b.processing_status,
                "counts": {k: getattr(counts, k, 0) for k in
                           ("processing", "succeeded", "errored", "canceled", "expired")} if counts else {}}

    def batch_collect(self, batch_id, out_dir=None):
        self._need_api()
        """
        Get the results of a finished batch, check them, record each item's cost
        once (collecting again never counts twice) and save each answer.
        """
        record_file = paths.data_dir() / "batches" / f"{batch_id}.json"
        if not record_file.exists():
            raise ValueError(f"Unknown batch: {batch_id}")
        record = json.loads(record_file.read_text(encoding="utf-8"))
        self._check_batch_owner(record)
        if self.batch_status(batch_id)["status"] != "ended":
            return None
        entries = list(self.client.messages.batches.results(batch_id))  # network first, then lock briefly
        ids = [entry.custom_id for entry in entries]
        if len(set(ids)) != len(ids) or set(ids) - set(record["items"]):
            raise ValueError("The batch results don't match what was sent. The reservation stays held.")
        if self.backend == "openai":
            final = self.client.messages.batches.retrieve(batch_id).final_status
            missing = set(record["items"]) - set(ids)
            if missing and final == "completed":
                raise ValueError("OpenAI says the batch completed, but some results are missing. The reservation "
                                 "stays held; check the batch in the OpenAI dashboard.")
            # an expired, cancelled or failed batch returns only the work it finished, and OpenAI charges only
            # for that work: the rest were not run, so they are recorded as not charged and the hold is released
            entries += [SimpleNamespace(custom_id=m, result=SimpleNamespace(type=f"not run, batch {final}"))
                        for m in sorted(missing)]
        elif set(ids) != set(record["items"]):
            raise ValueError("The batch has missing results. The reservation stays held.")
        for entry in entries:
            if entry.result.type == "succeeded":
                if trusted_usage(getattr(entry.result.message, "usage", None)) is None:
                    raise ValueError("A batch answer came back without usable usage figures. The reservation stays held.")
            elif entry.result.type not in ("errored", "expired", "canceled") and not (
                    self.backend == "openai" and entry.custom_id in missing):
                raise ValueError("Unrecognised batch result. The reservation stays held.")
        out = Path(out_dir or f"thrift-batch-{batch_id[-8:]}")
        out.mkdir(parents=True, exist_ok=True)
        ctx = {"threshold": self.config["confidence_threshold"], "run_code": self.config["run_code"]}
        specs_base = checks.normalise_specs(record["checks"], record.get("required_checks", []),
                                            self.config.get("custom_checks", []), record["task_type"])
        model = record["model"]
        rows = []
        with locked():
            already = ledger.recorded_batch_items(batch_id)
            for entry in entries:
                info = record["items"].get(entry.custom_id, {"name": entry.custom_id})
                row = {"id": entry.custom_id, "name": info["name"], "status": "failed", "problems": "",
                       "cost_usd": 0.0, "newly_recorded": entry.custom_id not in already}
                if entry.result.type != "succeeded":
                    row["problems"] = f"request {entry.result.type} (not charged)"
                    if row["newly_recorded"]:
                        ledger.write({"kind": "call", "op_id": record.get("op_id"), "call_id": new_id("call"),
                                      "batch_id": batch_id, "custom_id": entry.custom_id, "role": "batch",
                                      "model_id": model["id"], "model_name": short_name(model), "line": model["line"],
                                      "cost_usd": 0.0, "cost_source": f"not charged ({entry.result.type})",
                                      "input_tokens": 0, "output_tokens": 0})
                    rows.append(row)
                    continue
                message = entry.result.message
                text = "".join(b.text for b in message.content if getattr(b, "type", "") == "text")
                answer, ctx["confidence"] = checks.split_confidence(text)
                usage = trusted_usage(message.usage)
                priced = price_usage(usage, model, record.get("batch_prices", self.prices), batch=True)
                cost = priced["cost"]
                row["cost_usd"] = cost
                if row["newly_recorded"]:
                    ledger.write({"kind": "call", "op_id": record.get("op_id"), "call_id": new_id("call"),
                                  "batch_id": batch_id, "custom_id": entry.custom_id, "role": "batch",
                                  "model_id": model["id"], "model_name": short_name(model), "line": model["line"],
                                  "effort": record["effort"], "step": record["step"], "task_type": record["task_type"],
                                  "cost_usd": cost, "cost_source": priced["source"] + " (batch price)",
                                  "cost_kind": priced["kind"], "cost_ceiling_usd": priced["ceiling"], **usage})
                ctx["expected"] = info.get("expected")
                specs = specs_base + ([{"type": "expected", "name": "expected", "required": True}]
                                      if info.get("expected") else [])
                results = checks.run_checks(answer, specs, ctx)
                row["status"] = checks.verdict(results) if getattr(message, "complete", True) else "failed"
                row["problems"] = "; ".join(f"{r['name']}: {r['reason']}" for r in results
                                            if r["status"] in (checks.FAILED, checks.INCONCLUSIVE))
                if row["newly_recorded"]:
                    ledger.write({"kind": "request", "op_id": record.get("op_id"), "batch_id": batch_id,
                                  "custom_id": entry.custom_id, "task_type": record["task_type"],
                                  "mode": record["mode"], "start_step": record["step"], "final_step": record["step"],
                                  "final_model": short_name(model), "status": row["status"], "cost_usd": cost})
                safe = re.sub(r"[^A-Za-z0-9._-]", "_", info["name"].replace("\\", "/").split("/")[-1])[:60]
                row["saved_to"] = filetools.save_answer(answer, out / f"{entry.custom_id}_{safe}.md")
                rows.append(row)
            # once every item is recorded, the batch's reservation is no longer needed
            priced_items = {e.get("custom_id") for e in ledger._raw() if e.get("kind") == "call"
                            and e.get("batch_id") == batch_id and e.get("cost_usd") is not None}
            latest = ledger.latest_settle(record.get("res_id"))
            already_released = latest is not None and latest.get("status") == "released"
            if record.get("res_id") and not already_released and set(record["items"]) <= priced_items:
                self.budget.settle(record["res_id"], "released",  # the items now carry their own costs
                                   evidence="every batch item is recorded with its own cost")
        if self.backend == "openai" and set(record["items"]) <= ledger.recorded_batch_items(batch_id):
            self._delete_batch_files(record, batch_id)
        summary = ["# Batch results", "", f"Batch: {batch_id}", "",
                   "| Item | Name | Result | Problems | Cost |", "|---|---|---|---|---|"]
        summary += [f"| {r['id']} | {r['name']} | {r['status']} | {r['problems'] or '-'} | "
                    f"{describe_cost(r['cost_usd'])} |" for r in rows]
        (out / "_summary.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
        return rows

    def _delete_batch_files(self, record, batch_id):
        """Prompts and answers sit in OpenAI's file storage until deleted (store=false doesn't cover batch files).
        Once every item is recorded, Thrift deletes the input, output and error files, unless
        openai_keep_batch_files is true. A failed deletion is reported, never hidden."""
        if self.config.get("openai_keep_batch_files"):
            return
        data = self.client.messages.batches.retrieve(batch_id).data
        files = [f for f in (record.get("input_file_id"), data.get("output_file_id"), data.get("error_file_id")) if f]
        done, failed = [], []
        for f in files:
            try:
                self.client.delete_file(f)
                done.append(f)
            except Exception as err:  # noqa: BLE001 - reported below and in the ledger
                failed.append(f"{f} ({type(err).__name__})")
        ledger.write({"kind": "provider_files_deleted", "batch_id": batch_id, "deleted": done, "failed": failed})
        if failed:
            self.notices.append("Some OpenAI batch files could not be deleted: " + ", ".join(failed)
                                + ". Delete them in the OpenAI dashboard.")

    def batch_run(self, items, mode=None, step=None, prompt=None, out_dir=None, poll_seconds=30, on_event=None,
                  allow_over_budget=False):
        """Submit a batch and wait until it is finished. Returns (batch id, result rows)."""
        batch_id = self.batch_submit(items, mode, step, prompt, allow_over_budget)
        if on_event:
            on_event(f"📦 Batch {batch_id} sent with {len(items)} item(s). Waiting for results...")
        while True:
            rows = self.batch_collect(batch_id, out_dir)
            if rows is not None:
                return batch_id, rows
            time.sleep(poll_seconds)


# Every Thrift method records into this object's own ledger (live or demo) for the whole operation.
ledger.pin_methods(Thrift, lambda self: getattr(self, "ledger_name", None))
