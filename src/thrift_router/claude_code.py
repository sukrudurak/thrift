"""
claude_code.py - the Claude Code backend (roadmap item 5).

Runs Thrift's calls through `claude -p` on your Pro or Max subscription, so you need no API key.
It looks like the Anthropic client to the rest of Thrift, so routing, checks, benchmarks, Try once
and saved rules work the same way.

What changes on a subscription
  - Calls use your subscription allowance, not money. Thrift records each call's tokens and the
    API-equivalent cost Claude Code reports, labelled "not charged".
  - The money budget becomes a **token cap** (subscription.max_tokens_per_day in your settings).
  - Models are chosen by family ("haiku", "sonnet", "opus"): Claude Code picks the newest model in
    that family, and Thrift records the exact model id from each reply. No model ids are hard-coded.
  - Every call is one `claude -p` run with no tools, no MCP servers, no slash commands and no saved
    session, so it does one thing: answer the prompt. Whether Claude Code makes extra calls inside
    that run can't be seen from outside, so Try once promises one Thrift-started attempt here.
  - Files (PDFs, images) and batches are not supported on this backend yet.

For your own development work, not for serving a public app.
"""

import json
import shutil
import subprocess
from types import SimpleNamespace as NS

FAMILIES = ("haiku", "sonnet", "opus")  # Claude Code resolves each to the newest model in that family


class ClaudeCodeError(RuntimeError):
    pass


def _text(content):
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if block.get("type") == "text":
            parts.append(block.get("text", ""))
        else:
            raise ClaudeCodeError("Files and images can't be sent through the Claude Code backend yet. "
                                  "Send the text instead, or use an API key for this request.")
    return "\n".join(parts)


def _system_text(system):
    if isinstance(system, list):
        return "\n".join(b.get("text", "") for b in system if isinstance(b, dict))
    return system or ""


def prompt_from(messages):
    """One prompt for `claude -p`: earlier turns become a short transcript before the last message."""
    if len(messages) == 1:
        return _text(messages[0]["content"])
    lines = ["Earlier in this conversation:"]
    for m in messages[:-1]:
        who = "User" if m["role"] == "user" else "Assistant"
        lines.append(f"{who}: {_text(m['content'])}")
    lines += ["", "Now reply to this message:", _text(messages[-1]["content"])]
    return "\n".join(lines)


class _Models:
    def list(self, limit=100):
        return [{"id": f, "display_name": f"{f.title()} (newest, via Claude Code)", "line": f,
                 "created_at": "", "capabilities": {"effort": {"supported": True}}} for f in FAMILIES]


class _Messages:
    def __init__(self, runner):
        self._run = runner

    def create(self, model, max_tokens, system, messages, **kwargs):
        effort = ((kwargs.get("extra_body") or {}).get("output_config") or {}).get("effort")
        return self._run(model, _system_text(system), prompt_from(messages), effort)


class ClaudeCodeClient:
    """Looks like anthropic.Anthropic() for the parts Thrift uses."""

    backend = "claude-code"

    def __init__(self, cli=None, timeout=300, runner=None):
        self.cli = cli or shutil.which("claude")
        if not self.cli and runner is None:
            raise ClaudeCodeError("Claude Code (the `claude` command) was not found. Install it and sign in with "
                                  "your Pro or Max plan, then try again.")
        self.timeout = timeout
        self.models = _Models()
        self.messages = _Messages(runner or self._run)
        self.calls = 0

    def with_options(self, **_):
        return self  # each call is already one `claude -p` run with no automatic retries by Thrift

    def command(self, model, system, effort):
        cmd = [self.cli, "-p", "--output-format", "json", "--model", model, "--tools", "",
               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands",
               "--no-session-persistence"]
        if system:
            cmd += ["--system-prompt", system]
        if effort:
            cmd += ["--effort", effort]
        return cmd

    def _run(self, model, system, prompt, effort):
        self.calls += 1
        try:
            done = subprocess.run(self.command(model, system, effort), input=prompt, capture_output=True,
                                  text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as err:
            raise TimeoutError(f"claude -p did not answer within {self.timeout} seconds") from err
        return parse(done.stdout, done.stderr, done.returncode, model)


def parse(stdout, stderr="", returncode=0, asked_model=""):
    """Turn `claude -p --output-format json` output into an Anthropic-style response."""
    data = None
    for line in reversed((stdout or "").strip().splitlines()):
        if line.strip().startswith("{"):
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if data is None:
        msg = ((stderr or stdout or "").strip().splitlines() or [f"exit code {returncode}"])[-1]
        err = ClaudeCodeError(f"claude -p failed: {msg[:300]}")
        err.status_code = 400  # nothing came back, so nothing was used
        raise err
    if data.get("is_error"):
        err = ClaudeCodeError(f"claude -p reported an error: {str(data.get('result'))[:300]}")
        err.status_code = 400
        raise err
    u = data.get("usage") or {}
    usage = NS(input_tokens=u.get("input_tokens", 0) or 0, output_tokens=u.get("output_tokens", 0) or 0,
               cache_creation_input_tokens=u.get("cache_creation_input_tokens", 0) or 0,
               cache_read_input_tokens=u.get("cache_read_input_tokens", 0) or 0)
    model_ids = list((data.get("modelUsage") or {}).keys())
    return NS(content=[NS(type="text", text=str(data.get("result", "")))], usage=usage,
              model=model_ids[0] if model_ids else asked_model, model_ids=model_ids,
              api_equivalent_usd=data.get("total_cost_usd"))
