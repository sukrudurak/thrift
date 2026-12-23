"""
doctor.py - thrift-router doctor: is Thrift ready to use, and if not, what is the one thing to fix?

It makes no model calls, so it costs nothing and uses no allowance. With a Claude API key it asks the free
Models list which models the key can use, because that is the only way to see a brand-new model that has no
price yet. `--offline` skips that. Keys are never printed.

Each check gives a status:
  ok       ready
  info     good to know, nothing to do
  warn     works, but something is worth changing
  problem  Thrift can't work this way until it's fixed
"""

import json
import os
import platform
import subprocess
import sys

from . import __version__, allowance, ledger, paths
from .accounting import ceiling_rate, exact_rate

MARK = {"ok": "✅", "info": "ℹ️", "warn": "⚠️", "problem": "❌"}
BACKENDS = {"api": "Claude API key (paid per call)", "claude-code": "Claude subscription, through Claude Code",
            "openai": "OpenAI API key (paid per call)", "codex": "ChatGPT plan, through Codex"}


def _row(name, status, text, fix=None):
    return {"check": name, "status": status, "text": text, "fix": fix}


def _settings():
    """(config, row). A broken settings file is the only check that stops the others."""
    f = paths.user_config_file()
    if not f.exists():
        return paths.load_config(), _row("Settings", "ok", "using the defaults (you have no settings file of your own)")
    try:
        own = json.loads(paths.read_text_shared(f))
        if not isinstance(own, dict):
            raise ValueError("it must be a JSON object")
        return paths.load_config(), _row("Settings", "ok", f"your file is valid: {f}")
    except (OSError, ValueError) as err:
        return None, _row("Settings", "problem", f"{f} can't be read: {err}",
                          "Correct that line, or rename the file to go back to the defaults.")


def _data_folder():
    try:
        probe = paths.data_dir() / ".doctor-check"
        paths.atomic_write_text(probe, "ok")
        probe.unlink()
        return _row("Data folder", "ok", str(paths.DATA_DIR))
    except OSError as err:
        return _row("Data folder", "problem", f"{paths.DATA_DIR} can't be written: {err}",
                    "Check the folder's permissions, or choose another one with the THRIFT_HOME variable.")


def _claude_status(cli):
    """Claude Code's own sign-in report. It is a local command: no model call. None if it can't tell."""
    from .claude_code import BILLING_ENV
    env = {k: v for k, v in os.environ.items() if k not in BILLING_ENV}  # as Thrift runs it
    try:
        done = subprocess.run([cli, "auth", "status"], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=20, env=env)
        data = json.loads(done.stdout)
        return data if isinstance(data, dict) and "loggedIn" in data else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def check_subscription():
    """Can Thrift use a Claude plan through Claude Code?"""
    import shutil
    from .claude_code import api_key_setting
    name = "Claude subscription"
    cli = shutil.which("claude")
    if not cli:
        return _row(name, "problem", "Claude Code (the `claude` command) was not found",
                    "Install Claude Code, run `claude` once and sign in with your plan.")
    setting = api_key_setting()
    if setting:
        return _row(name, "problem", f"{setting} sets an API key, so Claude Code could bill it instead of your plan",
                    "Remove the key from that file.")
    said = _claude_status(cli)
    if said is None:
        return _row(name, "warn", "Claude Code is installed, but it didn't say whether you are signed in",
                    "Run `claude` once to check, and update Claude Code if it is old.")
    if not said["loggedIn"]:
        return _row(name, "problem", "Claude Code is installed, but not signed in", "Run: claude auth login")
    return _row(name, "ok", "Claude Code is installed and signed in")


def _client():
    import anthropic
    return anthropic.Anthropic(max_retries=1, timeout=20)


def _models(config, client):
    """Which model each family would use, and whether a strict budget can pay for it. Free: no model call."""
    from . import discovery
    try:
        catalogue = discovery.fetch_catalogue(client)
    except Exception as err:  # noqa: BLE001 - whatever went wrong, say it in plain words
        code = getattr(err, "status_code", None)
        if code in (401, 403):
            return [_row("Claude API key", "problem", f"Anthropic refused the key (HTTP {code})",
                         "Check or replace the key in the Claude Console, then set ANTHROPIC_API_KEY again.")]
        return [_row("Claude API key", "warn", f"a key is set, but the models list didn't load ({type(err).__name__})",
                     "Check your internet connection and try again.")]
    rows = [_row("Claude API key", "ok", "accepted by Anthropic")]
    prices = config["prices_usd_per_million_tokens"]
    strict = config["budget"].get("strict", True)

    def priced(model):
        return bool(exact_rate(model, prices) or ceiling_rate(model, prices))

    wanted = {r.get("line") for r in config["ladder"]} | {config["receptionist"].get("line")}
    models, skipped = discovery.choose({k: v for k, v in catalogue.items() if k in wanted}, priced if strict else None)
    blocked = [m["id"] for line, m in models.items() if strict and not priced({**m, "line": line})]
    how = "Update Thrift, or add the price under prices_usd_per_million_tokens in your settings."
    if not models:
        return rows + [_row("Models", "problem", "this key can't use any of the models in your settings",
                            "Check the key's workspace in the Claude Console.")]
    if blocked:
        rows.append(_row("Models and prices", "problem",
                         f"no price for {', '.join(blocked)}, so your strict budget stops every call to it", how))
    if skipped:
        rows.append(_row("Models and prices", "warn", "; ".join(
            f"{new['display_name']} is out but has no price here, so Thrift uses {models[line]['display_name']}"
            for line, new in skipped.items()), how))
    if not blocked and not skipped:
        names = ", ".join(m["display_name"] for m in models.values())
        rows.append(_row("Models and prices", "ok", f"{names} · prices from {prices.get('_version', 'your settings')}"))
    return rows


def _route(config, offline, client):
    """The provider Thrift would use now, checked in full."""
    from .providers import available, choose
    chosen = os.environ.get("THRIFT_BACKEND") or None
    saved = config.get("default_backend")
    backend = choose(chosen, None, None, False, saved)
    if backend not in BACKENDS:
        return backend, [_row("Provider", "problem", f"unknown provider '{backend}'",
                              "Choose one: thrift-router providers --use claude-code (or api, openai, codex)")]
    if backend == "claude-code":
        return backend, [check_subscription()]
    if backend == "codex":
        from .providers import check_codex
        try:
            check_codex()
            return backend, [_row("ChatGPT plan", "ok", "Codex is installed and signed in with ChatGPT")]
        except (ValueError, OSError, subprocess.SubprocessError) as err:
            return backend, [_row("ChatGPT plan", "problem", str(err), "Run: codex login")]
    if backend == "openai":
        from .openai_api import configure
        if not available()["openai"]:
            return backend, [_row("OpenAI API key", "problem", "OPENAI_API_KEY is not set", "Set it, then try again.")]
        try:
            configure(paths.load_config())
            return backend, [_row("OpenAI API key", "ok", "a key is set and your models have prices")]
        except ValueError as err:
            return backend, [_row("OpenAI models and prices", "problem", str(err), "See docs/openai.md.")]
    if client is None and not available()["api"]:
        plan = check_subscription()
        use = "thrift-router providers --use claude-code"
        if plan["status"] in ("ok", "warn"):
            fix = f"You have Claude Code, so use your Claude plan: {use}"
        elif "not signed in" in plan["text"]:
            fix = f"To use your Claude plan: claude auth login, then {use}. To pay per call instead: set ANTHROPIC_API_KEY."
        else:
            fix = ("Set ANTHROPIC_API_KEY to pay per call, or install Claude Code to use your Claude plan. "
                   "To practise free, add --demo.")
        return None, [_row("Provider", "problem", "none is set up yet, so Thrift can't ask a model anything", fix)]
    if offline:
        return backend, [_row("Claude API key", "info", "a key is set (not checked: --offline)")]
    return backend, _models(config, client or _client())


def _budget(config, backend):
    if backend in ("claude-code", "codex"):
        cap = (config.get("subscription") or {}).get("max_tokens_per_day")
        return [_row("Daily limit", "ok", f"at most {cap:,} plan tokens a day; no money is charged")] \
            if backend == "claude-code" and cap else []
    b, rows = config["budget"], []
    day, month = b.get("daily_usd"), b.get("monthly_usd")
    if not day and not month:
        rows.append(_row("Budget", "warn", "no spending limit is set",
                         'Add one to your settings, for example "budget": {"daily_usd": 5}.'))
    else:
        spend = ledger.spend_summary()
        parts = [f"${spend[k]:.2f} of ${limit:.2f} {label}" for k, limit, label in
                 (("today", day, "today"), ("month", month, "this month")) if limit]
        full = any(limit and spend[k] >= limit for k, limit in (("today", day), ("month", month)))
        rows.append(_row("Budget", "warn" if full else "ok", " · ".join(parts) + (" (limit reached)" if full else ""),
                         "Wait for the next day or month, or raise the limit in your settings." if full else None))
        if not b.get("strict", True):
            rows.append(_row("Strict budget", "warn", "off, so a call with an unknown price can go over your limit",
                             'Set "strict": true under "budget".'))
    held = ledger.held_reservations()
    if held:
        rows.append(_row("Held money", "info", f"{len(held)} call(s) have an unknown outcome and still count as spent",
                         "See them with: thrift-router --report"))
    return rows


def _allowance(config):
    """The pause rule can't work without readings: say so before a job waits for them."""
    if not allowance.enabled(config):
        return []
    if allowance.load_readings():
        return [_row("Allowance pause", "ok", "on, and usage readings have arrived")]
    return [_row("Allowance pause", "warn", "on, but no usage reading has arrived, so optional work stays paused",
                 "Run: thrift-router allowance setup, then use Claude Code once in a terminal.")]


def run(offline=False, client=None):
    """All checks. Returns {"ready", "backend", "checks", "next"}. No model calls, nothing changed."""
    py = sys.version_info
    checks = [_row("Thrift", "ok", f"{__version__} · Python {py.major}.{py.minor} · {platform.system()}")]
    config, row = _settings()
    checks += [row, _data_folder()]
    backend = None
    if config is not None:
        backend, rows = _route(config, offline, client)
        if backend in BACKENDS:
            checks.append(_row("Provider", "info", BACKENDS[backend]))
        checks += rows
        checks += _budget(config, backend) + _allowance(config)
    problems = [c for c in checks if c["status"] == "problem"]
    step = next((c["fix"] for status in ("problem", "warn") for c in checks if c["status"] == status and c["fix"]), None)
    return {"ready": not problems, "backend": backend, "checks": checks, "next": step}


def text(result):
    lines = ["🩺 Thrift doctor · free: no model calls, nothing changed", ""]
    for c in result["checks"]:
        lines.append(f"{MARK[c['status']]} {c['check']}: {c['text']}")
        if c["fix"]:
            lines.append(f"   👉 {c['fix']}")
    lines.append("")
    if result["ready"]:
        unsure = any(c["status"] == "info" and "not checked" in c["text"] for c in result["checks"])
        lines += [("No problem found, but your key wasn't checked." if unsure else "Ready.")
                  + " Try a free audit of your project: thrift-router audit --no-measure"]
    else:
        lines += [f"Not ready yet. Start here: {result['next']}",
                  "These work without a provider: audit --no-measure, xray, slim, and anything with --demo."]
    return "\n".join(lines)


def main(argv):
    import argparse
    p = argparse.ArgumentParser(prog="thrift-router doctor",
                                description="Checks that Thrift is ready and says what to fix. Free: no model calls.")
    p.add_argument("--offline", action="store_true", help="don't ask Anthropic for the models list")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    args = p.parse_args(argv)
    result = run(offline=args.offline)
    print(json.dumps(result, indent=2, ensure_ascii=False) if args.json else text(result))
    return 0 if result["ready"] else 1
