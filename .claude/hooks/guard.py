#!/usr/bin/env python3
"""PreToolUse guard for working on Thrift with Claude Code.

Blocks, every time:
- reading, editing or writing a .env file
- `git add` of a .env file, and `git commit` when the staged changes hold a .env file or an API key
- uploading to PyPI from this computer (releases publish through GitHub; see the release skill)

It answers with Claude Code's JSON hook output ("deny" with a reason); anything else is allowed.
"""
import json
import os
import re
import subprocess
import sys

KEY = re.compile(r"sk-ant-[A-Za-z0-9_-]{20,}|ANTHROPIC_API_KEY\s*=\s*['\"]?sk-")
PUBLISH = re.compile(r"\b(twine\s+upload|hatch\s+publish|uv\s+publish|poetry\s+publish|flit\s+publish)\b|"
                     r"upload\.pypi\.org")


def is_env(path):
    name = os.path.basename(str(path or "")).lower()
    return name == ".env" or name.startswith(".env.") and not name.endswith((".example", ".sample", ".template"))


def staged(repo):
    try:
        names = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=repo, capture_output=True,
                               text=True, timeout=10).stdout.split()
        diff = subprocess.run(["git", "diff", "--cached", "-U0"], cwd=repo, capture_output=True,
                              text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return [], ""
    added = "\n".join(line for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
    return names, added


def decide(event, repo="."):
    tool = event.get("tool_name", "")
    inp = event.get("tool_input") or {}
    if tool in ("Read", "Edit", "Write", "MultiEdit") and is_env(inp.get("file_path")):
        return ".env files hold secrets: they are never read or changed with Claude."
    if tool != "Bash":
        return None
    cmd = inp.get("command", "")
    if PUBLISH.search(cmd):
        return "Thrift is published to PyPI only by the GitHub publish workflow (see the release skill)."
    if re.search(r"\bgit\s+add\b", cmd) and any(is_env(w) for w in cmd.split()):
        return "A .env file must never be committed."
    if re.search(r"\bgit\s+commit\b", cmd):
        names, added = staged(repo)
        if any(is_env(n) for n in names):
            return "A .env file is staged. Unstage it (git restore --staged FILE) before committing."
        if KEY.search(added):
            return "The staged changes contain what looks like an API key. Remove it before committing."
    return None


def main():
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    reason = decide(event, event.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or ".")
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
