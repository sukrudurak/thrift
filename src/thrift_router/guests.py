"""Nexus stage B: outside models (guests) that can join a Nexus run. Optional and off by default.

Only ChatGPT for now, through one of two backends you choose:
- "codex": your ChatGPT sign-in through the Codex CLI (`codex exec`). Thrift doesn't charge it in dollars;
  it uses your ChatGPT plan's own limits. API key variables are removed, so it can't fall back to a key.
- "api": the OpenAI API with your own OPENAI_API_KEY, paid per call. You give the model and its prices,
  because Thrift can't read OpenAI's tariffs; every call is reserved against your Nexus limit first.

Your goal and other models' answers leave Anthropic's services when a guest takes part. Enabling a guest
needs you to accept that warning. A ChatGPT plan is never assumed to include API access, and the other way
round. Guests are only ever reviewers or extra independent answers: Claude stays the builder.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from . import ledger, paths
from .accounting import CannotEnforceBudget, byte_bound, locked, new_id

GUESTS = {"chatgpt": {"provider": "OpenAI", "backends": ("codex", "api"), "label": "ChatGPT"}}
PRIVACY = ("Privacy: when ChatGPT takes part, the goal, requirements and the other models' answers for that run "
           "are sent to OpenAI and handled under OpenAI's terms, not Anthropic's. Don't use it for anything "
           "you wouldn't share with OpenAI.")
API_URL = "https://api.openai.com/v1/chat/completions"
MAX_PROMPT_CHARS = 60000
REMOVED_ENV = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_API_KEY")


class GuestError(Exception):
    """The guest could not answer. `charged` says whether it may have used money or allowance."""

    def __init__(self, message, charged=False, lost=False):
        super().__init__(message)
        self.charged, self.lost = charged, lost


# ---------------------------------------------------------------- settings

def settings(config=None):
    return ((config or paths.load_config()).get("guests") or {})


def enabled(name, config=None):
    g = settings(config).get(name) or {}
    return bool(g.get("enabled") and g.get("privacy_accepted_at"))


def describe(name, config=None):
    g = settings(config).get(name) or {}
    if not enabled(name, config):
        return f"{GUESTS[name]['label']}: off"
    how = "your ChatGPT sign-in through the Codex CLI" if g.get("backend") == "codex" else \
        f"the OpenAI API, model {g.get('model')}, paid per call"
    return f"{GUESTS[name]['label']}: on, via {how}"


def enable(name, backend, model=None, price_in=None, price_out=None):
    """Turn a guest on. The caller has shown PRIVACY and the user accepted it."""
    if name not in GUESTS:
        raise ValueError(f"Unknown guest '{name}'. Known: {', '.join(GUESTS)}.")
    if backend not in GUESTS[name]["backends"]:
        raise ValueError(f"--via must be one of: {', '.join(GUESTS[name]['backends'])}")
    entry = {"enabled": True, "backend": backend, "privacy_accepted_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if backend == "api":
        if not model:
            raise ValueError("With --via api, give the model with --model (Thrift doesn't guess OpenAI model names).")
        if price_in is None or price_out is None:
            raise ValueError("With --via api, give its prices in dollars per million tokens with --price-in and "
                             "--price-out (from OpenAI's pricing page). Thrift can't read OpenAI's tariffs, and every "
                             "call must be reserved against your limit before it is sent.")
        if price_in < 0 or price_out < 0:
            raise ValueError("Prices can't be negative.")
        entry.update({"model": model, "prices_usd_per_million": {"input": float(price_in), "output": float(price_out)}})
    elif model:
        entry["model"] = model
    _save(name, entry)
    return entry


def disable(name):
    if name not in GUESTS:
        raise ValueError(f"Unknown guest '{name}'. Known: {', '.join(GUESTS)}.")
    _save(name, {"enabled": False})


def _save(name, entry):
    with paths.named_lock("config"):
        file = paths.user_config_file()
        paths.data_dir()
        data = json.loads(paths.read_text_shared(file)) if file.exists() else {}
        data.setdefault("guests", {})[name] = entry
        paths.atomic_write_text(file, json.dumps(data, indent=2))


# ---------------------------------------------------------------- calling a guest

def call(t, op, name, system, prompt, max_tokens, role, timeout=None, runner=None, opener=None):
    """One answer from a guest, recorded in the ledger. Returns (text, entry). Raises GuestError."""
    g = settings(t.config).get(name) or {}
    if not enabled(name, t.config):
        raise GuestError(f"{GUESTS[name]['label']} is off. Turn it on with: thrift-router nexus guests enable {name}")
    if len(system) + len(prompt) > MAX_PROMPT_CHARS:
        raise GuestError(f"The request for {GUESTS[name]['label']} is longer than {MAX_PROMPT_CHARS:,} characters, "
                         "so it was not sent.")
    base = {"kind": "call", "op_id": op.op_id, "role": role, "line": name, "provider": "openai",
            "step": 1, "task_type": "nexus"}
    if getattr(t, "demo", False):
        text = '{"verdict": "PASS", "problems": []}' if "JSON" in system else "SIMULATED answer from ChatGPT"
        entry = ledger.write({**base, "call_id": new_id("call"), "model_id": "chatgpt-demo",
                              "model_name": "ChatGPT (demo)", "backend": "demo", "cost_usd": 0.0,
                              "cost_source": "demo: simulated, not sent", "input_tokens": 0, "output_tokens": 0})
        op.add(entry)
        return text, entry
    if g.get("backend") == "codex":
        return _call_codex(t, op, g, base, system, prompt, timeout, runner)
    return _call_api(t, op, g, base, system, prompt, max_tokens, timeout, opener)


def find_codex():
    return shutil.which("codex") or shutil.which("codex.cmd")


def codex_command(model=None):
    cmd = [find_codex() or "codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--json"]
    if model:
        cmd += ["--model", model]
    return cmd + ["-"]  # the prompt is read from stdin: no command-line length or quoting limits


def parse_codex(stdout):
    """The final message and token usage from `codex exec --json` output (one JSON event per line)."""
    text, usage = None, None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        item = ev.get("item") or {}
        if ev.get("type") == "item.completed" and item.get("type") in ("agent_message", "assistant_message"):
            text = item.get("text") if isinstance(item.get("text"), str) else text
        u = ev.get("usage")
        if ev.get("type") == "turn.completed" and isinstance(u, dict):
            usage = {"input_tokens": int(u.get("input_tokens") or 0),
                     "cache_read_input_tokens": int(u.get("cached_input_tokens") or 0),
                     "output_tokens": int(u.get("output_tokens") or 0)}
    return text, usage


def _call_codex(t, op, g, base, system, prompt, timeout, runner):
    if not runner and not find_codex():
        raise GuestError("The Codex CLI (the `codex` command) was not found. Install it and sign in with your ChatGPT "
                         "account, or switch the guest off.")
    env = {k: v for k, v in os.environ.items() if k not in REMOVED_ENV}  # the ChatGPT sign-in only, never a key
    if base.get("token_res_id"):
        env = {k: v for k, v in env.items() if k in {
            "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SystemRoot", "APPDATA", "LOCALAPPDATA", "TMP",
            "TEMP", "TMPDIR", "LANG", "CODEX_HOME"}}
    started = time.monotonic()
    work = tempfile.mkdtemp(prefix="thrift-guest-")  # an empty, read-only place: Codex sees none of your files
    try:
        run = runner or subprocess.run
        try:
            proc = run(codex_command(g.get("model")), input=f"{system}\n\n{prompt}", capture_output=True, text=True,
                       encoding="utf-8", errors="replace", cwd=work, env=env, timeout=timeout or 600)
        except OSError as err:  # Codex could not be started: nothing was sent
            raise GuestError(f"The Codex CLI could not be started ({err})") from err
        except subprocess.TimeoutExpired:
            entry = ledger.write({**base, "call_id": new_id("call"), "model_id": g.get("model") or "codex-default",
                                  "model_name": "ChatGPT (via Codex)", "backend": "codex", "cost_usd": None,
                                  "cost_source": "unknown: the Codex run timed out (it may have used your ChatGPT limits)",
                                  "outcome": "lost"})
            op.add(entry)
            raise GuestError("ChatGPT (Codex) ran out of time", charged=True, lost=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    text, usage = parse_codex(proc.stdout or "")
    if base.get("token_res_id") and usage:
        usage["input_tokens"] = max(0, usage["input_tokens"] - usage["cache_read_input_tokens"])
    entry_base = {**base, "call_id": new_id("call"), "model_id": g.get("model") or "codex-default",
                  "model_name": "ChatGPT (via Codex)", "backend": "codex", "cost_usd": 0.0,
                  "cost_source": "ChatGPT plan through Codex: not charged by Thrift (it uses your ChatGPT limits)",
                  "latency_ms": int((time.monotonic() - started) * 1000), **(usage or {})}
    if proc.returncode != 0 or not text:
        why = ((proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["no answer"])[0][:200]
        if usage:
            op.add(ledger.write({**entry_base, "outcome": "error"}))
            raise GuestError(f"ChatGPT (Codex) gave no answer: {why}", charged=True)
        # Codex started but reported no usage: it may still have used your ChatGPT limits, so this is
        # recorded as unknown (never as free) and is not repeated automatically
        op.add(ledger.write({**entry_base, "cost_usd": None, "outcome": "lost",
                             "cost_source": "unknown: Codex ended without an answer or usage (it may have used "
                                            "your ChatGPT limits)"}))
        raise GuestError(f"ChatGPT (Codex) ended without an answer or usage: {why}", charged=True, lost=True)
    entry = ledger.write(entry_base)
    op.add(entry)
    return text, entry


def _call_api(t, op, g, base, system, prompt, max_tokens, timeout, opener):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise GuestError("OPENAI_API_KEY is not set, so ChatGPT could not take part. Nothing was sent.")
    prices = g.get("prices_usd_per_million") or {}
    if "input" not in prices or "output" not in prices or not g.get("model"):
        raise CannotEnforceBudget("ChatGPT's model and prices are not set, so its calls can't be reserved against "
                                  "your limit. Run `thrift-router nexus guests enable chatgpt --via api` again.")
    bound_in = byte_bound([{"type": "text", "text": system}], [{"role": "user", "content": prompt}]) or 0
    amount = round(bound_in * prices["input"] / 1e6 + max_tokens * prices["output"] / 1e6, 6)
    res_id = t.budget.reserve(op, amount, "OpenAI: input bytes and max output tokens at your configured prices")
    body = json.dumps({"model": g["model"], "max_completion_tokens": max_tokens,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
    req = urllib.request.Request(API_URL, data=body.encode("utf-8"), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout or 600) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:  # OpenAI answered with an error: the request was not processed
        t.budget.settle(res_id, "released", 0.0)
        raise GuestError(f"OpenAI refused the request (HTTP {err.code}); nothing was charged") from err
    except Exception as err:  # lost connection or timeout: it may have been charged, so keep the reservation
        with locked():
            t.budget.settle(res_id, "unknown")
            entry = ledger.write({**base, "call_id": new_id("call"), "res_id": res_id, "model_id": g["model"],
                                  "model_name": f"ChatGPT ({g['model']})", "backend": "openai-api", "cost_usd": None,
                                  "cost_source": "unknown: the response was lost (OpenAI may have charged)",
                                  "reserved_usd": amount, "outcome": "lost"})
        op.add(entry)
        raise GuestError(f"ChatGPT's answer was lost ({type(err).__name__})", charged=True, lost=True) from err
    try:
        text = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        text = ""
    u = data.get("usage")
    if not isinstance(u, dict) or u.get("prompt_tokens") is None or u.get("completion_tokens") is None:
        # OpenAI processed it but didn't say how much it used: never recorded as free. The reservation
        # (the most it could cost) stays counted against your limits.
        with locked():
            t.budget.settle(res_id, "unknown")
            entry = ledger.write({**base, "call_id": new_id("call"), "res_id": res_id, "model_id": data.get("model") or g["model"],
                                  "model_name": f"ChatGPT ({g['model']})", "backend": "openai-api", "cost_usd": None,
                                  "cost_source": "unknown: OpenAI returned no usage (the reservation stays counted)",
                                  "reserved_usd": amount, "outcome": "no_usage",
                                  "latency_ms": int((time.monotonic() - started) * 1000)})
        op.add(entry)
        if not text:
            raise GuestError("ChatGPT returned an empty answer", charged=True)
        return text, entry
    cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    usage = {"input_tokens": int(u.get("prompt_tokens") or 0) - cached, "cache_read_input_tokens": cached,
             "output_tokens": int(u.get("completion_tokens") or 0)}
    # cached input is billed at a discount; counting it at the full input price keeps this an upper figure
    cost = round((usage["input_tokens"] + cached) * prices["input"] / 1e6 + usage["output_tokens"] * prices["output"] / 1e6, 6)
    with locked():
        t.budget.settle(res_id, "settled", cost)
        entry = ledger.write({**base, "call_id": new_id("call"), "res_id": res_id, "model_id": data.get("model") or g["model"],
                              "model_name": f"ChatGPT ({g['model']})", "backend": "openai-api", "cost_usd": cost,
                              "cost_source": "calculated from OpenAI's returned usage and the prices you set",
                              "reserved_usd": amount, "latency_ms": int((time.monotonic() - started) * 1000), **usage})
    op.add(entry)
    if not text:
        raise GuestError("ChatGPT returned an empty answer", charged=True)
    return text, entry
