"""
slimmer.py - Setup Slimmer (roadmap item 3).

An offline inventory of what Claude Code loads for a project (CLAUDE.md files, MCP servers,
skills, agents and slash commands), set against what your recent sessions actually used.

  configured           it is set up and may add context to every request
  used                 a recent session called it
  no use observed      not seen in the sampled sessions: limited evidence, not proof

It recommends **one reversible change at a time** and never changes anything itself. It does not
claim a percentage saving from file sizes. A live before-and-after measurement is a separate,
optional step (`thrift-router audit` makes a few tiny capped `claude -p` calls, which use allowance or credit).
"""

from pathlib import Path

from . import setup
from .scan import list_files
from .xray import read_sessions

UNDO = {
    "mcp": ("In Claude Code, type /mcp, choose '{name}' and disable it for this project.",
            "Turn it back on the same way in /mcp."),
    "skill-user": ("Move the folder {path} into ~/.claude/skills-off/ (create that folder first).",
                   "Move the folder back into ~/.claude/skills/."),
    "skill-project": ("Move the folder {path} into .claude/skills-off/ in this project.",
                      "Move it back into .claude/skills/."),
    "plugin": ("Type /plugin in Claude Code and disable the plugin '{plugin}'. This turns off everything in "
               "that plugin, not only '{name}'.", "Enable the plugin again in /plugin."),
    "file": ("Move {path} into a '-off' folder next to it (for example agents-off/).",
             "Move the file back."),
}


def _used(sessions, key, name):
    return sum(1 for s in sessions if s[key].get(name))


def slim(project, days=14, sessions=None):
    project = Path(project).resolve()
    files = list_files(project)
    inv = setup.inventory(project, files)
    sessions = read_sessions(project, days) if sessions is None else sessions
    n = len(sessions)
    rows = []
    for md in inv["claude_md"]:
        rows.append({"kind": "CLAUDE.md", "name": Path(md["path"]).name, "where": md["path"],
                     "tokens": md["tokens"], "status": "always loaded", "used_in": None, "reversible": None})
    for srv in inv["mcp_servers"]:
        used = _used(sessions, "mcp_servers", srv["name"])
        rows.append({"kind": "MCP server", "name": srv["name"], "where": f"{srv['scope']} · {srv['where']}",
                     "tokens": None, "status": _status(used, n), "used_in": used, "reversible": ("mcp", srv)})
    for it in inv["items"]:
        key = {"skill": "skills", "agent": "agents", "command": "commands"}[it["kind"]]
        used = _used(sessions, key, it["name"])
        if it["source"].startswith("plugin "):
            how = ("plugin", {**it, "plugin": it["source"][7:]})
        elif it["kind"] == "skill":
            how = ("skill-user" if it["source"] == "user" else "skill-project", {**it, "path": str(Path(it["path"]).parent)})
        else:
            how = ("file", it)
        rows.append({"kind": it["kind"], "name": it["name"], "where": it["source"], "tokens": it["tokens"],
                     "status": _status(used, n), "used_in": used, "reversible": how})
    return {"project": str(project), "sessions_sampled": n, "days": days, "rows": rows,
            "recommendation": recommend(rows, n), "claude_md_findings": [f for f in inv["findings"]
                                                                         if "CLAUDE.md" in f["issue"]]}


def _status(used, n):
    if n == 0:
        return "can't tell (no sessions)"
    return f"used in {used} of {n} session(s)" if used else f"no use observed in {n} session(s)"


def recommend(rows, n):
    """One reversible change: the unused item most likely to add context to every request."""
    if n == 0:
        return {"change": None, "why": "No Claude Code sessions were found for this project, so there is no evidence "
                                      "about what you use. Nothing is recommended yet."}
    unused = [r for r in rows if r["reversible"] and r["used_in"] == 0]
    if not unused:
        return {"change": None, "why": f"Everything configured was used in the {n} sampled session(s)."}
    # MCP servers first: each one adds all of its tool definitions to every request; then by size
    unused.sort(key=lambda r: (r["kind"] != "MCP server", -(r["tokens"] or 0)))
    pick = unused[0]
    how, item = pick["reversible"]
    do, undo = UNDO[how]
    fill = {"name": pick["name"], "path": item.get("path", item.get("where", "")), "plugin": item.get("plugin", "")}
    size = ("Its tool definitions are sent with every request (their size isn't in the files: the optional live "
            "measurement can show it)." if pick["kind"] == "MCP server"
            else f"Its name and description add about {pick['tokens']} tokens to every request (estimate).")
    return {"change": f"{pick['kind']} '{pick['name']}'", "do": do.format(**fill), "undo": undo.format(**fill),
            "why": f"No use observed in the {n} sampled session(s). {size}",
            "uncertainty": "Limited evidence: you may use it in sessions that weren't sampled, or in other projects. "
                           "Try one change, work normally for a few days, then run this again."}


def to_text(r):
    lines = [f"🪶 Setup Slimmer · {Path(r['project']).name} · {r['sessions_sampled']} session(s) in the last {r['days']} days",
             "   Offline check: no model calls, nothing is changed.", ""]
    if not r["rows"]:
        lines.append("Nothing extra is configured for this project. 🎉")
        return "\n".join(lines)
    lines.append(f"   {'What':<34} {'Kind':<11} {'Loaded at start':<18} Status")
    for row in sorted(r["rows"], key=lambda x: (x["used_in"] != 0, -(x["tokens"] or 0))):
        size = f"~{row['tokens']} tokens" if row["tokens"] is not None else "tool definitions"
        lines.append(f"   {row['name'][:34]:<34} {row['kind']:<11} {size:<18} {row['status']}")
    lines.append("")
    rec = r["recommendation"]
    if rec["change"]:
        lines += [f"👉 One change to try: {rec['change']}", f"   Do:   {rec['do']}", f"   Undo: {rec['undo']}",
                  f"   Why:  {rec['why']}", f"   ❔ {rec['uncertainty']}"]
    else:
        lines.append(f"✅ {rec['why']}")
    for f in r["claude_md_findings"]:
        lines += ["", f"📄 {f['issue']}: {f['evidence']}", f"   👉 {f['fix']}"]
    lines += ["", "Token sizes are estimates (about 4 characters per token). For a measured before-and-after, run "
                  "`thrift-router audit`: it makes 4 tiny capped `claude -p` calls, which use a little allowance or "
                  "API credit (add --no-measure to skip them)."]
    return "\n".join(lines)
