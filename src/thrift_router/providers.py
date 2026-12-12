"""Provider selection is local. Never retry on another provider."""
import copy
import json
import os
import re
import subprocess
from pathlib import Path

from . import guests, paths


def available():
    return {"api": bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")),
            "openai": bool(os.getenv("OPENAI_API_KEY"))}


def choose(backend, api_key, client, demo, saved=None):
    """The backend to use. An explicit choice wins, then the one saved with `providers --use`. Otherwise the
    Claude API, as before 0.28: a key that happens to be set (an OpenAI key for another tool, say) never
    switches anyone to a paid provider they didn't choose. Without a Claude key that ends in NoApiKey, whose
    message lists every option."""
    if backend or api_key or client is not None or demo:
        return backend
    if saved in ("api", "openai", "codex", "claude-code"):
        return saved
    return "api"


def use(backend):
    """Save the provider Thrift uses when none is given (`thrift-router providers --use NAME`)."""
    if backend not in ("api", "openai", "codex", "claude-code", "none"):
        raise ValueError("Choose api, openai, codex, claude-code or none.")
    with paths.named_lock("config"):
        target = paths.user_config_file()
        paths.data_dir()
        cfg = json.loads(paths.read_text_shared(target)) if target.exists() else {}
        if backend == "none":
            cfg.pop("default_backend", None)
        else:
            cfg["default_backend"] = backend
        paths.atomic_write_text(target, json.dumps(cfg, indent=2) + "\n")


CODEX_MIN_VERSION = (0, 122, 0)  # the first with --ignore-user-config and --ignore-rules


def check_codex():
    exe = guests.find_codex()
    if not exe:
        raise ValueError("Install Codex CLI and sign in with ChatGPT.")
    env = guests.codex_env()
    try:
        version = subprocess.run([exe, "--version"], capture_output=True, text=True, env=env, timeout=15)
        found = re.search(r"(\d+)\.(\d+)\.(\d+)", (version.stdout or "") + (version.stderr or ""))
    except Exception:  # noqa: BLE001 - version unknown: an older Codex rejects the flags before sending anything
        found = None
    if found and tuple(int(x) for x in found.groups()) < CODEX_MIN_VERSION:
        raise ValueError("Update Codex CLI to %d.%d.%d or newer: Thrift runs it without your Codex settings "
                         "(--ignore-user-config), which older versions don't support." % CODEX_MIN_VERSION)
    proc = subprocess.run([exe, "login", "status"], capture_output=True, text=True, env=env, timeout=15)
    if proc.returncode or "logged in using chatgpt" not in (proc.stdout + proc.stderr).lower():
        raise ValueError("Codex requires a ChatGPT sign-in. No API fallback.")


def codex_call(t, op, model, system, messages, role, step, task_type, timeout, extra, limit, allow_over):
    from . import ledger
    from .accounting import BudgetExceeded, locked, new_id
    from .openai_api import _text
    prompt = "\n\n".join(m["role"] + ": " + _text(m["content"]) for m in messages)
    token_id = new_id("tok")
    cap = int(t.config.get("codex_max_tokens_per_day", 1_000_000))
    # Codex adds its own instructions and tool descriptions to every run, often thousands of tokens
    overhead = int(t.config.get("codex_overhead_tokens", 20_000))
    hold = len((system + prompt).encode()) + overhead + limit
    with locked():
        if not allow_over and t.subscription_tokens_today() + hold > cap:
            raise BudgetExceeded("The daily Codex token cap would be exceeded.")
        ledger.write(dict(kind="token_reserve", backend="codex", token_res_id=token_id,
                          op_id=op.op_id, tokens=hold))
    base = {**(extra or {}), "token_res_id": token_id, "kind": "call", "role": role, "step": step, "op_id": op.op_id,
            "task_type": task_type, "line": model["line"], "effort": None}
    try:
        return guests._call_codex(t, op, {"model": None if model["id"] == "codex-default" else model["id"]},
                                  base, system, prompt, timeout, None)
    except guests.GuestError as exc:
        if not exc.charged:
            ledger.write(dict(kind="token_release", token_res_id=token_id))
        raise ValueError(str(exc)) from exc


def import_prices(file):
    """Apply an ordered, user-reviewed flat tariff table without changing Claude settings."""
    from .openai_api import configure
    table = json.loads(Path(file).read_text(encoding="utf-8"))
    if not isinstance(table, dict) or not isinstance(table.get("models"), dict) or not table.get("version"):
        raise ValueError("Supply a version and a models object.")
    with paths.named_lock("openai-prices"):
        target = paths.user_config_file()
        cfg = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        prices = cfg.setdefault("prices_usd_per_million_tokens", {}).setdefault("models", {})
        for old in cfg.get("openai_models") or []:  # tariffs from an earlier import that is now replaced
            if old not in table["models"]:
                prices.pop(old, None)
        cfg["openai_models"] = list(table["models"])
        cfg["openai_price_version"] = str(table["version"])
        prices.update(table["models"])
        from .openai_api import batch_prices
        checked = paths.load_config(cfg)
        configure(checked)
        for mid, rate in table["models"].items():
            if "batch" in rate:
                batch_prices(checked["prices_usd_per_million_tokens"], mid)
        paths.atomic_write_text(target, json.dumps(cfg, indent=2) + "\n")


def comparison(t, spec, choice):
    """Use the same inputs and checks for all selected API models."""
    from .core import Thrift
    if choice not in ("api", "openai", "both"):
        raise ValueError("Choose api, openai or both.")
    if t.demo or t.backend not in ("api", "openai"):
        raise ValueError("Provider comparison needs a live API dashboard or CLI.")
    needed = ["api", "openai"] if choice == "both" else [choice]
    if any(k != t.backend and not available()[k] for k in needed):
        raise ValueError("A selected API key is missing. Select just the available provider.")
    runners = {k: t.isolated() if t.backend == k else Thrift(backend=k) for k in needed}
    runner = runners[needed[0]]
    ids = [r["model"]["id"] for provider in runners.values() for r in provider.ladder]
    if choice == "both":
        runner.gpt_peer = runners["openai"]
        runner.models = {**runner.models, **runner.gpt_peer.models}
    spec = copy.deepcopy(spec)
    baseline = (spec.get("baseline") or {}).get("model")
    baseline = runner.models.get(baseline, {}).get("id", baseline)
    if baseline not in ids:
        baseline = runner.ladder[-1]["model"]["id"]
    spec.update(baseline={"model": baseline}, strategies=["baseline"] + [i for i in ids if i != baseline],
                judge={"enabled": False}, provider_selection=choice)
    return runner, spec


def single_example(t, spec):
    ids = [r["model"]["id"] for r in t.ladder]
    return {**spec, "baseline": {"model": ids[-1]}, "strategies": ["baseline", *ids[:-1], "thrift"],
            "judge": {"enabled": False}}


CROSS_PROVIDER_MIN_SHARED = 10  # a cross-provider claim rests on prices you typed in: ask for more evidence


def _is_gpt(model_ids):
    return any(str(m).startswith(("gpt-", "codex-", "o1", "o3", "o4", "chatgpt-")) for m in model_ids or [])


def record_savings(report, run_id):
    """Persist only evidence-backed unit cost differences, never projected lifetime savings. Each record says
    where its prices came from; a difference between providers needs at least 10 shared inputs."""
    from . import ledger
    winner = report["recommendation"].get("strategy")
    rows = report["comparison"]
    base, best = rows.get("baseline"), rows.get(winner)
    if not base or not best or winner == "baseline" or report["unknown_outcomes"]:
        return
    cross = _is_gpt(base.get("model_ids")) != _is_gpt(best.get("model_ids"))
    if cross and (report.get("sample_size") or 0) < CROSS_PROVIDER_MIN_SHARED:
        return
    if base["critical_failures"] or best["accepted"] < base["accepted"]:
        return
    for row in (base, best):
        if not row["cost_per_accepted_usd"] or row["accepted_by_judge"]:
            return
    delta = base["cost_per_accepted_usd"] - best["cost_per_accepted_usd"]
    if delta > 0:
        gpt = _is_gpt(base.get("model_ids")) or _is_gpt(best.get("model_ids"))
        ledger.write(dict(kind="benchmark_savings", run_id=run_id, winner=winner,
                          baseline=base["model_ids"], shared=report["sample_size"],
                          unit_usd=round(delta, 6), accepted=best["accepted"],
                          prices=report.get("pricing_version"),
                          price_origin="GPT prices you entered" if gpt else "Thrift's Claude tariffs"))


def default_model(t, family):
    """The model a command means by "haiku" (the cheapest) or "sonnet"/"opus" (the strongest) on any backend.
    On Claude the family name itself; on GPT the first or last model on your configured ladder."""
    if t.backend not in ("openai", "codex") or family not in ("haiku", "sonnet", "opus"):
        return family
    return t.ladder[0 if family == "haiku" else -1]["model"]["id"]
