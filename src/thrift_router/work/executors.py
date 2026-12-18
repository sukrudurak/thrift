"""executors.py - who does the work for Thrift Persistent, Overnight and the Nexus pipeline.

One small adapter per provider, all recorded in Thrift's ledger in the same way:

  claude-code  your Claude plan through Claude Code (`claude -p`), in your project folder, allowed to read
               and edit files only: no shell, no web, no MCP servers. No API money: it uses your plan.
               Today's subscription token cap and Subscription Saver are checked first.
  codex        your ChatGPT plan through the Codex CLI, sandboxed to the project folder. Off unless you
               choose it (OpenAI is never picked automatically).
  command      a program you name in your settings (for example a local-model agent), given the brief on
               standard input. It must be on your list of allowed programs.
  demo         for tests and --demo: changes nothing unless a test gives it a function.

Each run reserves tokens before it starts and records what it used (or "unknown", never 0) afterwards.
"""

import json
import os
import shutil
import subprocess
import time
from types import SimpleNamespace

from .. import accounting, allowance, ledger, paths
from ..claude_code import BILLING_ENV, api_key_setting
from . import common

ALIASES = {"haiku": "haiku", "sonnet": "sonnet", "opus": "opus", "fable": "opus"}  # fable needs an explicit opt-in
EFFORTS = ("low", "medium", "high")
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


class ExecutorError(RuntimeError):
    pass


class Paused(RuntimeError):
    """Subscription Saver or a token cap says no more work now. Nothing was sent."""


def subscription_tokens_today(backend):
    from ..core import Thrift
    return Thrift.subscription_tokens_today(SimpleNamespace(backend=backend, TOKEN_FIELDS=Thrift.TOKEN_FIELDS),
                                            backend)


def guard(config, backend, hold):
    """Before any run: Subscription Saver, then today's token cap (with a reservation). Returns the hold id."""
    d = allowance.check(config)
    if d.pause:
        raise Paused("Subscription Saver paused the work: " + d.message().replace("\n", " "))
    cap = int((config.get("subscription") or {}).get("max_tokens_per_day", 1_000_000))
    res = accounting.new_id("tok")
    with accounting.locked():
        used = subscription_tokens_today(backend)
        if used + hold > cap:
            raise Paused(f"Today's {backend} token cap is {cap:,} and {used:,} are used or held, so the next task "
                         f"(holding {hold:,}) was not started.")
        ledger.write({"kind": "token_reserve", "token_res_id": res, "tokens": hold, "backend": backend,
                      "op_id": None})
    return res


def record(op_id, backend, model, effort, usage, res_id, outcome="ok", role="work", seconds=0.0, note=""):
    usage = accounting.trusted_usage(usage) if usage else None
    entry = {"kind": "call", "op_id": op_id, "call_id": accounting.new_id("call"), "role": role, "model_id": model,
             "model_name": model, "line": model, "effort": effort, "step": 0, "task_type": "work", "cost_usd": 0.0,
             "backend": backend, "token_res_id": res_id, "latency_ms": int(seconds * 1000),
             "cost_source": f"{backend} plan: not charged by Thrift{note}"}
    if usage is None:
        entry.update(outcome="no_usage" if outcome == "ok" else "lost", usage_unknown=True)
    else:
        entry.update(outcome=outcome, **usage)
    return ledger.write(entry)


def start_op(kind, **details):
    op_id = accounting.new_id("op")
    ledger.write({"kind": "op", "op_id": op_id, "op_kind": kind, **details})
    return op_id


class ClaudeCodeExecutor:
    name = "claude-code"
    backend = "claude-code"

    def __init__(self, config, cli=None, runner=None):
        self.config, self.runner = config, runner
        self.cli = cli or shutil.which("claude")
        if runner is None:
            if api_key_setting():
                raise ExecutorError("Claude Code is set to use an API key, which would bill money instead of your "
                                    "plan. Remove it, then try again.")
            if not self.cli:
                raise ExecutorError("Claude Code (the `claude` command) was not found. Install it and sign in with "
                                    "your plan.")

    def command(self, line, effort):
        cmd = [self.cli or "claude", "-p", "--output-format", "json", "--model", ALIASES.get(line, "sonnet"),
               "--permission-mode", "acceptEdits", "--allowedTools", "Read,Edit,Write,Glob,Grep",
               "--disallowedTools", "Bash,WebFetch,WebSearch",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--no-session-persistence"]
        # your project's CLAUDE.md, hooks and deny rules stay on: they protect your files during the work
        if effort in EFFORTS:
            cmd += ["--effort", effort]
        return cmd

    def run(self, brief_text, project, line="sonnet", effort="medium", timeout=1800, op_id=None, hold=60_000):
        res = guard(self.config, self.backend, hold)
        env = {k: v for k, v in os.environ.items() if k not in BILLING_ENV and not common.SECRET_ENV.search(k)}
        started = time.monotonic()
        try:
            if self.runner:
                done = self.runner(self.command(line, effort), brief_text, str(project))
            else:
                done = subprocess.run(self.command(line, effort), input=brief_text, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=timeout, cwd=str(project), env=env)
        except subprocess.TimeoutExpired:
            record(op_id, self.backend, line, effort, None, res, outcome="lost", seconds=time.monotonic() - started,
                   note=" (timed out: usage unknown)")
            return {"ok": False, "error": f"timed out after {timeout} s", "usage": None, "unknown": True}
        except OSError as err:
            ledger.write({"kind": "token_release", "token_res_id": res, "why": "could not start"})
            raise ExecutorError(f"Claude Code could not be started: {err}") from err
        data = None
        for ln in reversed((done.stdout or "").strip().splitlines()):
            if ln.strip().startswith("{"):
                try:
                    data = json.loads(ln)
                    break
                except ValueError:
                    continue
        seconds = time.monotonic() - started
        if data is None:
            msg = ((done.stderr or done.stdout or "").strip().splitlines() or [f"exit code {done.returncode}"])[-1]
            pre = any(x in msg.lower() for x in ("not logged in", "/login", "unknown option", "usage:"))
            if pre:
                ledger.write({"kind": "token_release", "token_res_id": res, "why": "failed before sending"})
                return {"ok": False, "error": common.scrub(msg[:300]), "usage": {}, "unknown": False}
            record(op_id, self.backend, line, effort, None, res, outcome="lost", seconds=seconds)
            return {"ok": False, "error": common.scrub(msg[:300]), "usage": None, "unknown": True}
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else None
        ok = not data.get("is_error") and done.returncode == 0
        entry = record(op_id, self.backend, line, effort, usage, res, outcome="ok" if ok else "error",
                       seconds=seconds)
        return {"ok": ok, "text": common.scrub(str(data.get("result", "")))[:4000],
                "error": None if ok else common.scrub(str(data.get("result", ""))[:300]),
                "usage": {k: entry.get(k, 0) for k in TOKEN_FIELDS} if not entry.get("usage_unknown") else None,
                "unknown": bool(entry.get("usage_unknown"))}


class CodexExecutor:
    name = "codex"
    backend = "codex"

    def __init__(self, config, runner=None):
        from .. import guests
        self.config, self.runner, self.guests = config, runner, guests
        if runner is None and not guests.find_codex():
            raise ExecutorError("The Codex CLI was not found.")

    def run(self, brief_text, project, line=None, effort="medium", timeout=1800, op_id=None, hold=60_000):
        res = guard(self.config, self.backend, hold)
        cmd = [self.guests.find_codex() or "codex", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write",
               "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules", "--config",
               'approval_policy="never"', "-"]
        started = time.monotonic()
        try:
            done = (self.runner(cmd, brief_text, str(project)) if self.runner else
                    subprocess.run(cmd, input=brief_text, capture_output=True, text=True, encoding="utf-8",
                                   errors="replace", timeout=timeout, cwd=str(project), env=self.guests.codex_env()))
        except subprocess.TimeoutExpired:
            record(op_id, self.backend, "codex-default", effort, None, res, outcome="lost")
            return {"ok": False, "error": f"timed out after {timeout} s", "usage": None, "unknown": True}
        seen = self.guests.parse_codex(done.stdout or "")
        if done.returncode > 0 and not seen["dispatched"]:
            ledger.write({"kind": "token_release", "token_res_id": res, "why": "stopped before sending"})
            return {"ok": False, "error": seen["error"] or (done.stderr or "").strip()[-200:], "usage": {},
                    "unknown": False}
        ok = done.returncode == 0 and bool(seen["text"])
        entry = record(op_id, self.backend, "codex-default", effort, seen["usage"], res, outcome="ok" if ok else "error",
                       seconds=time.monotonic() - started)
        return {"ok": ok, "text": common.scrub(seen["text"] or "")[:4000], "error": None if ok else seen["error"],
                "usage": None if entry.get("usage_unknown") else {k: entry.get(k, 0) for k in TOKEN_FIELDS},
                "unknown": bool(entry.get("usage_unknown"))}


class CommandExecutor:
    name = "command"
    backend = "command"

    def __init__(self, config):
        self.config = config
        cmd = (common.settings(config).get("executor_command") or "").strip()
        if not cmd:
            raise ExecutorError("Set work.executor_command in your settings to the program that should do the work.")
        prog = os.path.basename(common.split_command(cmd)[0]).lower()
        allowed = {p.lower() for p in common.settings(config).get("extra_programs", [])}
        if prog not in allowed:
            raise ExecutorError(f"Add '{prog}' to work.extra_programs first: Thrift runs only programs you allowed.")
        self.argv = common.split_command(cmd)

    def run(self, brief_text, project, line=None, effort=None, timeout=1800, op_id=None, hold=0):
        started = time.monotonic()
        try:
            done = subprocess.run(self.argv, input=brief_text, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout, cwd=str(project), env=common.clean_env())
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"timed out after {timeout} s", "usage": None, "unknown": True}
        ledger.write({"kind": "call", "op_id": op_id, "call_id": accounting.new_id("call"), "role": "work",
                      "backend": "command", "model_id": self.argv[0], "cost_usd": None, "usage_unknown": True,
                      "outcome": "ok" if done.returncode == 0 else "error",
                      "cost_source": "unknown: a program you chose (Thrift can't see its usage)",
                      "latency_ms": int((time.monotonic() - started) * 1000)})
        return {"ok": done.returncode == 0, "text": common.scrub((done.stdout or "")[-4000:]),
                "error": None if done.returncode == 0 else common.scrub((done.stderr or "")[-300:]),
                "usage": None, "unknown": True}


class DemoExecutor:
    """Simulated work for tests and --demo. `act(brief_text, project)` may change files; returns text."""
    name = "demo"
    backend = "demo"

    def __init__(self, config=None, act=None, usage=None):
        self.act, self.usage, self.calls = act, usage or {"input_tokens": 1200, "output_tokens": 400}, 0

    def run(self, brief_text, project, line="sonnet", effort="medium", timeout=0, op_id=None, hold=0):
        self.calls += 1
        try:
            text = self.act(brief_text, project) if self.act else "Simulated: nothing changed."
        except Exception as err:  # a scripted failure
            return {"ok": False, "error": str(err), "usage": dict(self.usage), "unknown": False}
        return {"ok": True, "text": text or "", "usage": dict(self.usage), "unknown": False}


def make(config, name=None, **kw):
    name = name or common.settings(config).get("executor", "claude-code")
    if name == "claude-code":
        return ClaudeCodeExecutor(config, **kw)
    if name == "codex":
        from .. import guests
        if not guests.enabled("chatgpt", config):
            raise ExecutorError("Codex is off. It is used only when you turn it on: thrift-router nexus guests "
                                "enable chatgpt --via codex")
        return CodexExecutor(config, **kw)
    if name == "command":
        return CommandExecutor(config)
    if name == "demo":
        return DemoExecutor(config, **kw)
    raise ExecutorError(f"Unknown executor '{name}'. Use claude-code, codex, command or demo.")


def available(config=None):
    """Which providers can do work here (checked locally, nothing is sent)."""
    from .. import guests
    config = config if config is not None else paths.load_config()
    out = {"claude-code": bool(shutil.which("claude")) and not api_key_setting(),
           "codex": bool(guests.find_codex()) and guests.enabled("chatgpt", config),
           "command": bool(common.settings(config).get("executor_command")),
           "api": bool(os.environ.get("ANTHROPIC_API_KEY"))}
    out["gemini"] = False  # not built: Thrift has no Gemini adapter (see FEATURE_MATRIX.md)
    return out
