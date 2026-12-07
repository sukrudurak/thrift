"""
mcp_server.py - Thrift as an MCP server.

Claude Desktop, Claude Code and other MCP clients can then send tasks
through Thrift, so each task goes to the cheapest model that can do it.

    pip install "thrift-router[mcp]"
    claude mcp add thrift -- thrift-router --mcp        (Claude Code)

Tools: thrift_ask, thrift_report, thrift_modes
"""

from .core import BudgetExceeded, Thrift
from .files import FileError

INSTRUCTIONS = ("Thrift answers a request with the cheapest Claude model that can do it well "
                "(Haiku sorts, then Sonnet, Opus or Fable). Use thrift_ask for tasks you want done "
                "cheaply, and thrift_report to see what was spent.")


def _make_server():
    try:  # MCP Python SDK 2.x
        from mcp.server.mcpserver import MCPServer
        return MCPServer("thrift", instructions=INSTRUCTIONS)
    except ImportError:
        try:  # MCP Python SDK 1.x
            from mcp.server.fastmcp import FastMCP
            return FastMCP("thrift", instructions=INSTRUCTIONS)
        except ImportError:
            raise SystemExit('The MCP server needs an extra package: pip install "thrift-router[mcp]"')


def build(thrift):
    server = _make_server()

    @server.tool()
    def thrift_ask(prompt: str, mode: str = "", files: list[str] | None = None,
                   session: str = "", save_as: str = "") -> str:
        """Answer a request with the cheapest Claude model that passes Thrift's checks.

        prompt:  the request
        mode:    optional: write, code, debug, review, summarise, plan (or empty for automatic)
        files:   optional absolute paths of files to attach (PDF, Word, images, code, text)
        session: optional name to remember the conversation between calls
        save_as: optional path to save the answer (.md, .txt, .html or .docx)
        """
        try:
            r = thrift.ask(prompt, mode=mode or None, files=files or [], session=session or None,
                           save_as=save_as or None)
        except (BudgetExceeded, FileError, ValueError) as err:
            return f"Thrift could not answer: {err}"
        lines = [r.label, f"Cost: ${r.cost_usd:.4f}"] + r.events
        if r.saved_to:
            lines.append(f"Saved to: {r.saved_to}")
        return "\n".join(lines) + "\n\n" + r.answer

    @server.tool()
    def thrift_report(days: int = 7) -> str:
        """Show which models used the most money and tokens, the savings and the budget."""
        return thrift.report(days)

    @server.tool()
    def thrift_modes() -> str:
        """List Thrift's modes, the step each one starts at and the model ladder."""
        info = thrift.info()
        ladder = "  ->  ".join(f"step {r['step']}: {r['model']} ({r['effort']})" for r in info["ladder"])
        modes = "\n".join(f"- {name}: starts at step {m['start_step']} ({m['task_type']})"
                          for name, m in info["modes"].items())
        return f"Ladder: {ladder}\n\nModes:\n{modes}"

    return server


def run(demo=False, run_code=False):
    overrides = {"run_code": {"enabled": True}} if run_code else None
    build(Thrift(config=overrides, demo=demo)).run()
