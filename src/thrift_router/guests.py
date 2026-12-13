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
import math
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from . import ledger, paths
from .accounting import BudgetExceeded, CannotEnforceBudget, byte_bound, locked, new_id

GUESTS = {"chatgpt": {"provider": "OpenAI", "backends": ("codex", "api"), "label": "ChatGPT"}}
PRIVACY = ("Privacy: when ChatGPT takes part, the goal, requirements and the other models' answers for that run "
           "are sent to OpenAI and handled under OpenAI's terms, not Anthropic's. Don't use it for anything "
           "you wouldn't share with OpenAI.")
API_URL = "https://api.openai.com/v1/chat/completions"
MAX_PROMPT_CHARS = 60000
REMOVED_ENV = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_API_KEY")


def codex_env(environ=None):
    """The environment for a Codex run: everything Codex, Node and Windows need (PATH, home, temp, proxy and
    certificate settings, COMSPEC, PATHEXT...) but no credentials, so Codex can only use the ChatGPT sign-in.
    Removed: the named OpenAI and Codex variables, and anything that looks like a key, token or secret."""
    out = {}
    for k, v in (environ if environ is not None else os.environ).items():
        up = k.upper()
        if k in REMOVED_ENV or up.startswith(("OPENAI_", "ANTHROPIC_", "AZURE_OPENAI")) or \
                up.endswith(("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_ACCESS_KEY")):
            continue
        out[k] = v
    return out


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
        if _price(price_in) is None or _price(price_out) is None:
            raise ValueError("Prices must be finite numbers of zero or more.")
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

@ledger.pinned_to(lambda t, *a, **k: getattr(t, "ledger_name", None))
def call(t, op, name, system, prompt, max_tokens, role, timeout=None, runner=None, opener=None):
    """One answer from a guest, recorded in `t`'s ledger. Returns (text, entry). Raises GuestError."""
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
        return reserved_codex_call(t, op, g, base, system, prompt, timeout, runner, max_tokens)
    return _call_api(t, op, g, base, system, prompt, max_tokens, timeout, opener)


def find_codex():
    return shutil.which("codex") or shutil.which("codex.cmd")


def codex_command(model=None):
    # hermetic: no user config.toml (so no MCP servers, custom providers or profiles), no exec rules and no
    # saved session files; an empty folder and a read-only sandbox (Codex can still read files elsewhere)
    cmd = [find_codex() or "codex", "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--json",
           "--ephemeral", "--ignore-user-config", "--ignore-rules",
           # nobody is there to answer an approval prompt: without this a run that wants to try a command stops
           # with an error after the request was sent (seen live, 13 December 2026). The sandbox stays read-only.
           "--config", 'approval_policy="never"']
    if model:
        cmd += ["--model", model]
    return cmd + ["-"]  # the prompt is read from stdin: no command-line length or quoting limits


def _count(value):
    """A token count we can trust: a whole, non-negative number (not a bool, not text, not infinite)."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _price(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def parse_codex(stdout):
    """What `codex exec --json` reported (one JSON event per line): the final message, token usage and whether
    the request reached the model ("turn.started" or anything after it). `usage` is None unless every count is
    a trustworthy number; `partial` keeps the counts that were trustworthy when some were not."""
    text, usage, partial, dispatched, error = None, None, None, False, None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        kind = str(ev.get("type") or "")
        if kind.startswith(("turn.", "item.")):
            dispatched = True
        if kind in ("error", "turn.failed"):  # Codex's own reason (for example a usage limit), in its words
            said = ev.get("error") if isinstance(ev.get("error"), dict) else ev
            if isinstance(said.get("message"), str) and said["message"].strip():
                error = " ".join(said["message"].split())[:300]
        item = ev.get("item") if isinstance(ev.get("item"), dict) else {}
        if kind == "item.completed" and item.get("type") in ("agent_message", "assistant_message"):
            text = item.get("text") if isinstance(item.get("text"), str) else text
        u = ev.get("usage")
        if kind in ("turn.completed", "turn.failed") and isinstance(u, dict):
            names = {"input_tokens": "input_tokens", "cached_input_tokens": "cache_read_input_tokens",
                     "output_tokens": "output_tokens"}
            counts = {ours: _count(u.get(theirs)) for theirs, ours in names.items()}
            if counts["cache_read_input_tokens"] is None and "cached_input_tokens" not in u:
                counts["cache_read_input_tokens"] = 0  # no cached figure at all means none were cached
            if None not in counts.values() and counts["cache_read_input_tokens"] > counts["input_tokens"]:
                counts["input_tokens"] = None  # more cached than sent: the figures don't make sense
            if None not in counts.values():
                # Codex's input_tokens already include the cached ones: keep them apart so nothing counts twice
                counts["input_tokens"] -= counts["cache_read_input_tokens"]
                usage, partial = counts, None
            else:
                usage, partial = None, {k: v for k, v in counts.items() if v is not None} or None
    return {"text": text, "usage": usage, "partial": partial, "dispatched": dispatched, "error": error}


def reserved_codex_call(t, op, g, base, system, prompt, timeout, runner, limit, allow_over=False):
    """Direct and guest Codex turns share a daily allowance in the operation's ledger."""
    if runner is None:
        from .providers import check_codex
        try:
            check_codex()
        except (ValueError, OSError, subprocess.SubprocessError) as err:
            raise GuestError(f"Could not verify the Codex sign-in: {err}") from err
    cap = int(t.config.get("codex_max_tokens_per_day", 1_000_000))
    overhead = int(t.config.get("codex_overhead_tokens", 20_000))
    hold = len((system + prompt).encode()) + overhead + limit
    token_id = new_id("tok")
    with locked():
        if not allow_over and t.subscription_tokens_today("codex") + hold > cap:
            raise BudgetExceeded("The daily Codex token cap would be exceeded.")
        ledger.write(dict(kind="token_reserve", backend="codex", token_res_id=token_id,
                          op_id=op.op_id, tokens=hold))
    try:
        return _call_codex(t, op, g, {**base, "token_res_id": token_id}, system, prompt, timeout, runner)
    except GuestError as err:
        if not err.charged:
            ledger.write(dict(kind="token_release", token_res_id=token_id))
        raise


def _call_codex(t, op, g, base, system, prompt, timeout, runner):
    if not runner and not find_codex():
        raise GuestError("The Codex CLI (the `codex` command) was not found. Install it and sign in with your ChatGPT "
                         "account, or switch the guest off.")
    env = codex_env()  # the ChatGPT sign-in only, never a key; proxy and system settings are kept
    started = time.monotonic()
    entry_base = {**base, "model_id": g.get("model") or "codex-default", "model_name": "ChatGPT (via Codex)",
                  "backend": "codex", "cost_usd": 0.0}

    def unknown(why, seen=None):
        """The request may have reached ChatGPT: recorded as unknown use of your limits, never as free, and
        not repeated automatically. Any usage Codex did report is kept."""
        seen = seen or {}
        op.add(ledger.write({**entry_base, "call_id": new_id("call"), **(seen.get("usage") or seen.get("partial") or {}),
                             "usage_unknown": not seen.get("usage"), "usage_partial": bool(seen.get("partial")),
                             "outcome": "lost",
                             "cost_source": f"unknown: {why} (it may have used your ChatGPT limits)",
                             "latency_ms": int((time.monotonic() - started) * 1000)}))
        raise GuestError(f"ChatGPT (Codex): {why}", charged=True, lost=True)

    work = tempfile.mkdtemp(prefix="thrift-guest-")  # an empty, read-only place: Codex sees none of your files
    try:
        run = runner or subprocess.run
        try:
            proc = run(codex_command(g.get("model")), input=f"{system}\n\n{prompt}", capture_output=True, text=True,
                       encoding="utf-8", errors="replace", cwd=work, env=env, timeout=timeout or 600)
        except OSError as err:  # Codex could not be started at all: nothing was sent
            raise GuestError(f"The Codex CLI could not be started ({err}). Nothing was sent.") from err
        except subprocess.TimeoutExpired as err:
            out = err.stdout.decode("utf-8", "replace") if isinstance(err.stdout, bytes) else (err.stdout or "")
            unknown("the run timed out", parse_codex(out))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    seen = parse_codex(proc.stdout or "")
    why = seen["error"] or ((getattr(proc, "stderr", "") or "").strip().splitlines()[-1:] or ["no message"])[0][:200]
    if proc.returncode > 0 and not seen["dispatched"] and not seen["usage"]:
        # positive evidence that it stopped before sending (for example not signed in): it exited normally with
        # an error and never started a turn. Codex writes each event line as it happens, so a turn that had
        # started would show. A run killed by a signal (negative code) is never taken as this evidence.
        raise GuestError(f"ChatGPT (Codex) stopped before sending anything: {why}")
    if proc.returncode != 0 or not seen["text"]:
        state = f"ended with code {proc.returncode}" if proc.returncode != 0 else "ended without an answer"
        unknown(f"{state} after the request was sent ({why})", seen)
    entry = ledger.write({**entry_base, "call_id": new_id("call"), **(seen["usage"] or seen["partial"] or {}),
                          "usage_unknown": not seen["usage"], "usage_partial": bool(seen["partial"]),
                          "cost_source": "ChatGPT plan through Codex: not charged by Thrift (it uses your ChatGPT limits)"
                                         + ("" if seen["usage"] else "; Codex didn't report how much it used"),
                          "latency_ms": int((time.monotonic() - started) * 1000)})
    op.add(entry)
    return seen["text"], entry


# HTTP answers that mean OpenAI did not process the request (nothing charged). Anything else that fails after
# sending (5xx, 408, other codes, lost connections) may have been processed, so it is treated as unknown.
REFUSED = {400, 401, 403, 404, 409, 413, 415, 422, 429}


def _call_api(t, op, g, base, system, prompt, max_tokens, timeout, opener):
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        raise GuestError("OPENAI_API_KEY is not set, so ChatGPT could not take part. Nothing was sent.")
    prices = g.get("prices_usd_per_million") if isinstance(g.get("prices_usd_per_million"), dict) else {}
    p_in, p_out = _price(prices.get("input")), _price(prices.get("output"))
    if p_in is None or p_out is None or not isinstance(g.get("model"), str) or not g.get("model"):
        raise CannotEnforceBudget("ChatGPT's model or prices are missing or not valid numbers, so its calls can't be "
                                  "reserved against your limit. Nothing was sent. Run `thrift-router nexus guests "
                                  "enable chatgpt --via api` again.")
    bound_in = byte_bound([{"type": "text", "text": system}], [{"role": "user", "content": prompt}]) or 0
    amount = round(bound_in * p_in / 1e6 + max_tokens * p_out / 1e6, 6)
    res_id = t.budget.reserve(op, amount, "OpenAI: input bytes and max output tokens at your configured prices")
    body = json.dumps({"model": g["model"], "max_completion_tokens": max_tokens,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
    req = urllib.request.Request(API_URL, data=body.encode("utf-8"), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    started = time.monotonic()
    entry_base = {**base, "res_id": res_id, "model_name": f"ChatGPT ({g['model']})", "backend": "openai-api",
                  "reserved_usd": amount}

    def unknown(why, outcome="lost", model=None, text=None):
        """It may have been processed and charged: the reservation stays counted, nothing is called free and
        nothing is repeated automatically."""
        with locked():
            t.budget.settle(res_id, "unknown")
            entry = ledger.write({**entry_base, "call_id": new_id("call"), "model_id": model or g["model"],
                                  "cost_usd": None, "outcome": outcome,
                                  "cost_source": f"unknown: {why} (the reservation stays counted)",
                                  "latency_ms": int((time.monotonic() - started) * 1000)})
        op.add(entry)
        if text:  # a usable answer whose cost is unknown: use it, but its cost stays unknown
            return text, entry
        raise GuestError(f"ChatGPT: {why}", charged=True, lost=True)

    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout or 600) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as err:
        if err.code in REFUSED:  # OpenAI refused it: not processed, so the reservation is released
            t.budget.settle(res_id, "released", 0.0)
            raise GuestError(f"OpenAI refused the request (HTTP {err.code}); nothing was charged") from err
        return unknown(f"OpenAI answered HTTP {err.code} after the request was sent")
    except Exception as err:  # lost connection or timeout after sending
        return unknown(f"the answer was lost ({type(err).__name__})")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return unknown("OpenAI's answer was not valid JSON", outcome="invalid_response")
    if not isinstance(data, dict):
        return unknown("OpenAI's answer was not a JSON object", outcome="invalid_response")
    model = data.get("model") if isinstance(data.get("model"), str) else None
    if isinstance(data.get("id"), str) and data["id"]:
        entry_base["provider_request_id"] = data["id"][:120]  # to match it with OpenAI's own records
    try:
        text = data["choices"][0]["message"]["content"]
        text = text if isinstance(text, str) else ""
    except (KeyError, IndexError, TypeError):
        text = ""
    u = data.get("usage")
    details = u.get("prompt_tokens_details") if isinstance(u, dict) else None
    prompt_t = _count(u.get("prompt_tokens")) if isinstance(u, dict) else None
    output_t = _count(u.get("completion_tokens")) if isinstance(u, dict) else None
    if details is None:
        details = {}
    cached = _count(details.get("cached_tokens", 0)) if isinstance(details, dict) else None
    if prompt_t is None or output_t is None or cached is None or cached > prompt_t:
        return unknown("OpenAI's answer had no usable usage figures", outcome="no_usage", model=model,
                       text=text or None)
    usage = {"input_tokens": prompt_t - cached, "cache_read_input_tokens": cached, "output_tokens": output_t}
    # cached input is billed at a discount; counting it at the full input price keeps this an upper figure
    cost = round(prompt_t * p_in / 1e6 + output_t * p_out / 1e6, 6)
    with locked():
        t.budget.settle(res_id, "settled", cost)  # the real cost, even when it is above the reservation
        entry = ledger.write({**entry_base, "call_id": new_id("call"), "model_id": model or g["model"],
                              "cost_usd": cost, "over_reservation": cost > amount,
                              "cost_source": "calculated from OpenAI's returned usage and the prices you set",
                              "latency_ms": int((time.monotonic() - started) * 1000), **usage})
    op.add(entry)
    if not text:
        raise GuestError("ChatGPT returned an empty answer (its cost was recorded)", charged=True)
    return text, entry
