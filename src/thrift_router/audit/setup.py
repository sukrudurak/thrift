"""
setup.py - what Claude Code loads before you type anything.

Reads (never changes): CLAUDE.md files and their @imports, auto memory,
settings, skills, agents, commands, plugins and MCP server configs.
Token counts here are estimates (about 4 characters per token); the
claude -p measurement in measure.py gives the real total.
"""

import json
import os
import re
from pathlib import Path

from . import est_tokens, finding

GENERIC_WORDS = {"skill", "skills", "use", "when", "user", "the", "and", "for", "with", "this", "that",
                 "file", "files", "make", "create", "build", "page", "code", "anthropic", "claude",
                 "helper", "tools", "tool", "server", "plugin", "agent", "agents", "guide", "docs"}


def claude_home():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _json(path):
    try:
        return json.loads(_read(path) or "{}")
    except json.JSONDecodeError:
        return {}


def _frontmatter(text):
    match = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    data = {}
    if match:
        for line in match.group(1).splitlines():
            if ":" in line and not line.startswith(" "):
                key, _, value = line.partition(":")
                data[key.strip()] = value.strip().strip('"').strip("'")
    return data


# ------------------------------------------------------------------ CLAUDE.md

def claude_md_files(project):
    """CLAUDE.md files loaded at start: the user's, every folder from home down to the project, and imports."""
    project = Path(project).resolve()
    found = []
    candidates = [claude_home() / "CLAUDE.md"]
    folders = [p for p in reversed(project.parents) if str(p).startswith(str(Path.home()))] + [project]
    for folder in folders:
        candidates += [folder / "CLAUDE.md", folder / ".claude" / "CLAUDE.md", folder / "CLAUDE.local.md"]
    seen = set()

    def add(path, via=None, depth=0):
        path = Path(path).expanduser()
        if not path.is_file() or path.resolve() in seen or depth > 4:
            return
        seen.add(path.resolve())
        text = _read(path)
        found.append({"path": str(path), "tokens": est_tokens(text), "text": text, "imported_by": via})
        for ref in re.findall(r"(?m)(?:^|\s)@([~./\w-][\w./~-]*\.\w+)", text):
            add((path.parent / ref) if not ref.startswith("~") else Path(ref).expanduser(), str(path), depth + 1)

    for c in candidates:
        add(c)
    # auto memory (newer Claude Code versions keep MEMORY.md per project)
    for d in project_transcript_dirs(project):
        add(d / "memory" / "MEMORY.md")
    return found


def project_transcript_dirs(project):
    """Folders in ~/.claude/projects that belong to this project (matched by the recorded cwd)."""
    root = claude_home() / "projects"
    if not root.is_dir():
        return []
    project = str(Path(project).resolve())
    encoded = re.sub(r"[^A-Za-z0-9]", "-", project)
    matches = [d for d in root.iterdir() if d.is_dir() and d.name == encoded]
    if matches:
        return matches
    for d in root.iterdir():
        for f in list(d.glob("*.jsonl"))[:3]:
            head = _read(f)[:20000]
            if f'"cwd":"{project}"' in head.replace(" ", "") or f'"cwd": "{project}"' in head:
                matches.append(d)
                break
    return matches


def _sections(text):
    """Split markdown into (heading, tokens) pairs."""
    parts = re.split(r"(?m)^(#{1,3} .*)$", text)
    sections, heading = [], "(top)"
    for part in parts:
        if re.match(r"^#{1,3} ", part):
            heading = part.strip("# ").strip()
        elif part.strip():
            sections.append((heading, est_tokens(part)))
    return sections


def check_claude_md(files, project):
    findings = []
    for f in files:
        if f["tokens"] > 1500:
            top = sorted(_sections(f["text"]), key=lambda s: -s[1])[:3]
            biggest = ", ".join(f'"{h}" ~{t}' for h, t in top)
            findings.append(finding(
                "Long CLAUDE.md", f["path"], f"~{f['tokens']:,} tokens; biggest sections: {biggest}",
                "Move rarely needed sections into separate files that Claude reads only when needed, or into a skill.",
                f"~{f['tokens'] - 1000:,} tokens on every request", min(60, f["tokens"] // 100), "low",
                "CLAUDE.md is sent with every message of every session, so each extra token is paid again and again.",
                check=1))
    # repeated lines across or inside files
    lines = {}
    for f in files:
        for line in f["text"].splitlines():
            clean = line.strip(" -*#\t").strip()
            if len(clean) >= 40:
                lines.setdefault(clean.lower(), []).append(f["path"])
    repeated = {k: v for k, v in lines.items() if len(v) > 1}
    if repeated:
        example = next(iter(repeated))
        tokens = sum(est_tokens(k) * (len(v) - 1) for k, v in repeated.items())
        findings.append(finding(
            "Repeated instructions in CLAUDE.md files", ", ".join(sorted({p for v in repeated.values() for p in v}))[:200],
            f"{len(repeated)} line(s) appear more than once, e.g. \"{example[:70]}...\"",
            "Keep each instruction in one place (usually ~/.claude/CLAUDE.md for personal rules).",
            f"~{tokens:,} tokens per request", min(30, 5 + tokens // 20), "none",
            "The same rule sent twice costs twice and adds nothing.", check=1))
    # stale paths
    project = Path(project)
    for f in files:
        if not f["path"].startswith(str(project.resolve())):
            continue
        refs = set(re.findall(r"`((?:\.{0,2}/)?[\w.-]+/[\w./-]+\.\w{1,5})`", f["text"]))
        missing = [r for r in refs if not (project / r).exists() and not (Path(f["path"]).parent / r).exists()]
        if missing:
            findings.append(finding(
                "Possibly stale CLAUDE.md content", f["path"],
                f"mentions {len(missing)} path(s) that don't exist: {', '.join(sorted(missing)[:5])}",
                "Update or remove the sections about files that no longer exist.",
                "small, but avoids wrong guidance", 8, "none",
                "Instructions about missing files are paid for on every request and can mislead Claude.", check=1))
    return findings


# ------------------------------------------------------------------ settings, plugins, skills, MCP

def load_settings(project):
    project = Path(project)
    sources = {"user": claude_home() / "settings.json",
               "project": project / ".claude" / "settings.json",
               "local": project / ".claude" / "settings.local.json"}
    merged = {}
    for name, path in sources.items():
        data = _json(path)
        if data:
            merged[name] = data
    return merged


def enabled_plugins(settings):
    enabled = {}
    for data in settings.values():
        enabled.update(data.get("enabledPlugins", {}) or {})
    installed = _json(claude_home() / "plugins" / "installed_plugins.json").get("plugins", {})
    plugins = []
    for name, on in enabled.items():
        if not on:
            continue
        entries = installed.get(name) or []
        entry = entries[0] if isinstance(entries, list) and entries else (entries if isinstance(entries, dict) else {})
        plugins.append({"name": name, "path": entry.get("installPath")})
    return plugins


def skills_agents_commands(project, plugins):
    project = Path(project)
    places = [("user", claude_home()), ("project", project / ".claude")]
    places += [(f"plugin {p['name']}", Path(p["path"])) for p in plugins if p.get("path")]
    items = []
    for source, base in places:
        for kind, pattern in (("skill", "skills/*/SKILL.md"), ("agent", "agents/*.md"), ("command", "commands/*.md")):
            for f in sorted(base.glob(pattern)) if base.is_dir() else []:
                meta = _frontmatter(_read(f))
                name = meta.get("name") or (f.parent.name if kind == "skill" else f.stem)
                desc = meta.get("description", "")
                items.append({"kind": kind, "name": name, "source": source, "path": str(f),
                              "description": desc, "tokens": est_tokens(name + " " + desc) + 8})
    return items


def mcp_servers(project, plugins):
    project = Path(project).resolve()
    servers = []
    claude_json = _json(Path.home() / ".claude.json")
    for name in (claude_json.get("mcpServers") or {}):
        servers.append({"name": name, "scope": "user", "where": str(Path.home() / ".claude.json")})
    proj = (claude_json.get("projects") or {}).get(str(project), {})
    for name in (proj.get("mcpServers") or {}):
        servers.append({"name": name, "scope": "local", "where": f"~/.claude.json → projects → {project}"})
    for name in (_json(project / ".mcp.json").get("mcpServers") or {}):
        servers.append({"name": name, "scope": "project", "where": str(project / ".mcp.json")})
    for p in plugins:
        if p.get("path"):
            for name in (_json(Path(p["path"]) / ".mcp.json").get("mcpServers") or {}):
                servers.append({"name": name, "scope": f"plugin {p['name']}", "where": p["path"]})
    return servers


def _keywords(text):
    return {w for w in re.findall(r"[a-z][a-z0-9]{3,}", text.lower()) if w not in GENERIC_WORDS}


def relevance(item_name, item_desc, project_words):
    """True if the skill or server seems related to the project (simple word overlap)."""
    name_words = _keywords(item_name.replace("-", " ").replace("_", " ").replace(":", " "))
    return bool(name_words & project_words) or len(_keywords(item_desc) & project_words) >= 3


def check_extensions(items, servers, project_words):
    findings = []
    skills = [i for i in items if i["kind"] == "skill"]
    unrelated = [i for i in skills if not relevance(i["name"], i["description"], project_words)]
    if unrelated:
        tokens = sum(i["tokens"] for i in unrelated)
        names = ", ".join(i["name"] for i in sorted(unrelated, key=lambda i: -i["tokens"])[:8])
        findings.append(finding(
            "Skills that seem unrelated to this project", f"{len(unrelated)} of {len(skills)} skills",
            f"~{tokens:,} tokens of skill descriptions load every session; e.g. {names}",
            "Suggestion only: turn off plugins or move personal skills you don't use in this project. "
            "The audit never removes anything itself.",
            f"~{tokens:,} tokens per request", min(40, tokens // 150), "low",
            "Every skill's name and description is part of the system prompt, even when it's never used. "
            "Relatedness is guessed from word overlap with your project, so check the list yourself.",
            check=11))
    unrelated_mcp = [s for s in servers if not relevance(s["name"], "", project_words)]
    if len(servers) >= 3 or unrelated_mcp:
        findings.append(finding(
            "MCP servers always on", ", ".join(f"{s['name']} ({s['scope']})" for s in servers)[:240],
            f"{len(servers)} server(s) configured; {len(unrelated_mcp)} look unrelated to this project. "
            "Each one adds all of its tool definitions to every request (see the measured overhead).",
            "Suggestion only: keep project-specific servers in .mcp.json and disable the rest for this project.",
            "often 1,000-10,000+ tokens per server per request", min(50, 10 * len(unrelated_mcp) + 5), "low",
            "MCP tool definitions are sent with every request, so unused servers cost tokens all the time.",
            check=11))
    return findings


def project_words(project, file_list):
    """Words that describe the project: languages, dependencies and folder names."""
    project = Path(project)
    words = set()
    for f in file_list:
        words.add(f.suffix.lstrip(".").lower())
        words.update(_keywords(" ".join(f.relative_to(project).parts[:-1])))
    pkg = _json(project / "package.json")
    for key in ("dependencies", "devDependencies"):
        words.update(_keywords(" ".join(pkg.get(key, {}) or {})))
    for name in ("requirements.txt", "pyproject.toml", "composer.json", "Gemfile", "go.mod", "Cargo.toml"):
        words.update(_keywords(_read(project / name)))
    ext_names = {"py": "python", "js": "javascript", "ts": "typescript", "php": "php", "cs": "csharp unity",
                 "rb": "ruby", "go": "golang", "rs": "rust", "html": "html web", "css": "css web",
                 "sql": "sql database", "ipynb": "jupyter python"}
    for ext, extra in ext_names.items():
        if ext in words:
            words.update(extra.split())
    return words


def inventory(project, file_list):
    """Everything Claude Code loads for this project, with estimated tokens and findings."""
    md = claude_md_files(project)
    settings = load_settings(project)
    plugins = enabled_plugins(settings)
    items = skills_agents_commands(project, plugins)
    servers = mcp_servers(project, plugins)
    words = project_words(project, file_list)
    from .claudemd import check_layers
    findings = check_claude_md(md, project) + check_layers(md, project) + check_extensions(items, servers, words)
    model = next((s.get("model") for s in settings.values() if s.get("model")), None)
    rows = [{"what": f"CLAUDE.md: {Path(f['path']).name} ({f['path']})", "tokens": f["tokens"]} for f in md]
    for kind in ("skill", "agent", "command"):
        group = [i for i in items if i["kind"] == kind]
        if group:
            rows.append({"what": f"{len(group)} {kind}(s) - names and descriptions", "tokens": sum(i["tokens"] for i in group)})
    if servers:
        rows.append({"what": f"{len(servers)} MCP server(s): tool definitions", "tokens": None})
    rows.sort(key=lambda r: -(r["tokens"] or 0))
    return {"claude_md": [{k: v for k, v in f.items() if k != "text"} for f in md],
            "settings_sources": list(settings), "default_model_setting": model,
            "plugins": [p["name"] for p in plugins], "items": items, "mcp_servers": servers,
            "ranked": rows, "findings": findings}
