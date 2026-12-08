"""
measure.py - compares a tiny `claude -p` call in your setup with a stripped-down one.

Four tiny calls ("Reply with ok"):
  baseline 1 and 2   in your project, the way you normally run it
  minimal 1 and 2    in an empty folder with no settings, MCP, skills or tools
Each pair is run twice because the first call usually writes the cache
(cache_creation) and the second reads it (cache_read). One call alone gives a
misleading number. Every call has a spending cap if your version supports it.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PROMPT = "Reply with ok"
FLAG_NAMES = ["--output-format", "--max-budget-usd", "--system-prompt", "--setting-sources",
              "--strict-mcp-config", "--mcp-config", "--disable-slash-commands", "--tools", "--model"]


def cli_info():
    path = shutil.which("claude")
    if not path:
        return None
    def run(args):
        try:
            return subprocess.run([path] + args, capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    help_text = run(["--help"])
    flags = {f for f in FLAG_NAMES if re.search(re.escape(f) + r"[\s,=\[]", help_text)}
    return {"path": path, "version": run(["--version"]).strip(), "flags": sorted(flags)}


def plan_type(project):
    """API key or subscription? Decided from the environment and settings, without asking."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "api", "ANTHROPIC_API_KEY is set, so calls are billed per token (money)."
    for f in (Path.home() / ".claude" / "settings.json", Path(project) / ".claude" / "settings.json"):
        try:
            data = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if data.get("apiKeyHelper") or (data.get("env") or {}).get("ANTHROPIC_API_KEY"):
            return "api", f"{f} sets an API key, so calls are billed per token (money)."
    if os.environ.get("CLAUDE_CODE_USE_BEDROCK") or os.environ.get("CLAUDE_CODE_USE_VERTEX"):
        return "cloud", "Bedrock or Vertex is set, so calls are billed by your cloud provider."
    return "subscription", ("No API key found, so Claude Code most likely uses your Claude subscription. "
                            "Savings then mean more work within your usage limits, not money.")


def _parse(stdout):
    """Take the last JSON object from the output."""
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        return None


def _call(cmd, cwd):
    try:
        done = subprocess.run(cmd, input=PROMPT, cwd=cwd, capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return {"error": "timed out after 180 seconds"}
    data = _parse(done.stdout)
    if not data:
        message = (done.stderr or done.stdout).strip().splitlines()
        return {"error": (message[-1] if message else f"exit code {done.returncode}")[:200]}
    usage = data.get("usage") or {}
    result = {k: usage.get(k, 0) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                 "cache_read_input_tokens", "output_tokens")}
    result["total_input"] = result["input_tokens"] + result["cache_creation_input_tokens"] + result["cache_read_input_tokens"]
    result["cost_usd"] = data.get("total_cost_usd")
    result["models"] = list((data.get("modelUsage") or {}).keys())
    if data.get("is_error"):
        result["error"] = str(data.get("result", "error"))[:200]
    return result


def measure(project, info, model=None, cap_usd=0.10):
    """Run the four tiny calls. Returns a dictionary with the numbers and notes."""
    flags = set(info["flags"])
    base = [info["path"], "-p", "--output-format", "json"]
    if "--max-budget-usd" in flags:
        base += ["--max-budget-usd", str(cap_usd)]
    if model and "--model" in flags:
        base += ["--model", model]
    minimal = list(base)
    used, missing = [], []
    for flag, value in (("--system-prompt", "Reply briefly."), ("--setting-sources", ""),
                        ("--strict-mcp-config", None), ("--mcp-config", '{"mcpServers":{}}'),
                        ("--disable-slash-commands", None), ("--tools", "")):
        if flag in flags:
            minimal += [flag] + ([value] if value is not None else [])
            used.append(flag)
        else:
            missing.append(flag)

    out = {"baseline": [], "minimal": [], "minimal_flags": used, "missing_flags": missing, "notes": []}
    for _ in range(2):
        out["baseline"].append(_call(base, project))
    with tempfile.TemporaryDirectory() as empty:
        for _ in range(2):
            result = _call(minimal, empty)
            if result.get("error") and "--setting-sources" in minimal and "setting" in result["error"].lower():
                i = minimal.index("--setting-sources")
                del minimal[i:i + 2]
                out["notes"].append("This version rejected an empty --setting-sources, so it was left out.")
                result = _call(minimal, empty)
            out["minimal"].append(result)

    ok = lambda runs: [r for r in runs if not r.get("error")]
    b, m = ok(out["baseline"]), ok(out["minimal"])
    out["baseline_tokens"] = max((r["total_input"] for r in b), default=None)
    out["minimal_tokens"] = max((r["total_input"] for r in m), default=None)
    costs = [r.get("cost_usd") for r in b + m]
    out["test_cost_usd"] = None if (not costs or any(c is None for c in costs)) else round(sum(costs), 4)
    if out["baseline_tokens"] and out["minimal_tokens"]:
        out["overhead_tokens"] = out["baseline_tokens"] - out["minimal_tokens"]
    return out


def find_headless(project, files):
    """Places where Claude Code runs without a person: scripts, CI and cron."""
    pattern = re.compile(r"claude\s+(-p|--print)\b|claude_agent_sdk|@anthropic-ai/claude-agent-sdk|"
                         r"anthropics/claude-code-action|claude-code-base-action")
    hits = []
    for f in files:
        try:
            for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if pattern.search(line):
                    hits.append({"where": f"{f.relative_to(project)}:{n}", "line": line.strip()[:120]})
        except OSError:
            continue
    try:
        cron = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10).stdout
        for n, line in enumerate(cron.splitlines(), 1):
            if pattern.search(line) and not line.strip().startswith("#"):
                hits.append({"where": f"crontab:{n}", "line": line.strip()[:120]})
    except (OSError, subprocess.TimeoutExpired):
        pass
    return hits
