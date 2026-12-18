"""wiki.py - Thrift Wiki (capability 9): project knowledge that a new session can pick up.

The wiki lives in the project (docs/wiki by default), in plain Markdown, so every AI and every person
reads the same thing and it is committed with the code:

  index.md          one line per page
  log.md            append-only: "## [2026-12-18] decision | Cache moves to SQLite"
  decisions.md      decisions with date and reason       features.md   finished features
  gotchas.md        what broke and the fix               tasks.md      outstanding tasks (- [ ] / - [x])
  howto.md          how to run, test and release         dependencies.md  why each dependency is there
  architecture.md   a one-page map, written from the code by Thrift

It sits beside Thrift's other memories without repeating them: the playbook holds your personal notes,
Thrift memory holds chat history, and the wiki holds one project's knowledge. Retrieval reuses the
playbook's own keyword search, section by section, within a token budget, so a task gets the two or three
sections it needs, never the whole history. Text that reads like instructions to a model is flagged and
left out; secrets are refused. Zero model calls. Idea from astra-wiki and Karpathy's LLM Wiki (NOTICE).
"""

import re
from datetime import date
from pathlib import Path

from .. import paths, playbook
from . import common, spec

KINDS = {"decision": "decisions.md", "gotcha": "gotchas.md", "howto": "howto.md", "feature": "features.md",
         "task": "tasks.md", "dependency": "dependencies.md", "lesson": "lessons.md"}
TITLES = {"decisions.md": "Decisions", "gotchas.md": "Gotchas", "howto.md": "How to", "features.md": "Features",
          "tasks.md": "Outstanding tasks", "dependencies.md": "Dependencies", "lessons.md": "Lessons",
          "architecture.md": "Architecture"}
SUMMARY = {"decisions.md": "decisions with the date and the reason", "gotchas.md": "what broke and the fix",
           "howto.md": "how to run, test and release", "features.md": "finished features",
           "tasks.md": "outstanding tasks", "dependencies.md": "why each dependency is there",
           "lessons.md": "prevention rules from retrospectives", "architecture.md": "the project on one page"}


def folder(project):
    return Path(project) / common.settings()["wiki_dir"]


def exists(project):
    return (folder(project) / "index.md").exists()


def init(project="."):
    """Create the wiki with an index, a log and pages Thrift can write from the code itself."""
    common.require("wiki")
    root = common.project_root(project)
    d = folder(root)
    d.mkdir(parents=True, exist_ok=True)
    created = []
    if not (d / "log.md").exists():
        paths.atomic_write_text(d / "log.md", "# Log\n\nAppend-only. Newest at the bottom.\n")
        created.append("log.md")
    created += refresh_architecture(root)
    test = common.detect_test_command(root)
    if test and not (d / "howto.md").exists():
        paths.atomic_write_text(d / "howto.md", f"# How to\n\n## [{date.today()}] Run the tests\n\n"
                                                 f"`{' '.join(test)}`\n")
        created.append("howto.md")
    _write_index(root)
    log(root, "setup", "Wiki created")
    common.audit(root, "wiki", "init", pages=created)
    return created


def refresh_architecture(root):
    arch = spec.architecture(root)
    by_size = sorted(arch["modules"].items(), key=lambda x: -x[1]["lines"])[:15]
    used = sorted(arch["importers"].items(), key=lambda x: -len(x[1]))[:8]
    text = ["# Architecture", "", "Written by Thrift from the code. Refresh it with: thrift-router work wiki "
            "--refresh", "", f"- Languages: " + ", ".join(f"{k} ({v} files)" for k, v in arch["languages"].items()),
            f"- Tests: {len(arch['tests'])} files" + (f"; run with `{' '.join(arch['test_command'])}`"
                                                       if arch["test_command"] else ""),
            *[f"- Entry point: {e}" for e in arch["entry_points"]], "", "## Largest modules",
            *[f"- `{f}` ({m['lines']} lines)" for f, m in by_size], "", "## Most used modules",
            *[f"- `{f}`: imported by {len(v)}" for f, v in used]]
    f = folder(root) / "architecture.md"
    new = "\n".join(text) + "\n"
    if f.exists() and f.read_text(encoding="utf-8") == new:
        return []
    paths.atomic_write_text(f, new)
    return ["architecture.md"]


def _write_index(root):
    d = folder(root)
    pages = sorted(p.name for p in d.glob("*.md") if p.name not in ("index.md", "log.md"))
    lines = ["# Wiki index", "", "Read this first, then only the pages you need.", ""]
    lines += [f"- [{TITLES.get(p, p[:-3])}]({p}): {SUMMARY.get(p, '')}".rstrip(": ") for p in pages]
    lines.append("- [Log](log.md): what changed, newest at the bottom")
    paths.atomic_write_text(d / "index.md", "\n".join(lines) + "\n")


def log(root, kind, title):
    f = folder(root) / "log.md"
    with f.open("a", encoding="utf-8") as h:
        h.write(f"\n## [{date.today()}] {kind} | {title.strip()}\n")


class Refused(ValueError):
    pass


def check_text(text):
    """Secrets are refused; text that reads like instructions to a model is refused too (keep it factual)."""
    if common.find_secrets(text):
        raise Refused("This looks like it contains a secret (a key, token or password). Nothing was saved.")
    hits = common.injection_hits(text)
    if hits:
        raise Refused(f"Line {hits[0]['line']} reads like an instruction to an AI ('{hits[0]['text'][:60]}'). "
                      "Write it as a fact instead. Nothing was saved.")


def record(project, kind, title, text="", files=()):
    """Add a dated entry to the page for its kind, update the index and the log."""
    common.require("wiki")
    if kind not in KINDS:
        raise ValueError(f"Kind must be one of: {', '.join(KINDS)}")
    root = common.project_root(project)
    if not exists(root):
        init(root)
    check_text(f"{title}\n{text}")
    page = folder(root) / KINDS[kind]
    head = f"# {TITLES[KINDS[kind]]}\n" if not page.exists() else ""
    body = [f"\n## [{date.today()}] {title.strip()}", ""]
    if kind == "task":
        body = [f"- [ ] {title.strip()}" + (f": {text.strip()}" if text.strip() else "")]
    elif text.strip():
        body.append(text.strip())
    if files and kind != "task":
        body.append("\nFiles: " + ", ".join(f"`{f}`" for f in files))
    old = page.read_text(encoding="utf-8") if page.exists() else ""
    paths.atomic_write_text(page, old + head + "\n".join(body) + "\n")
    _write_index(root)
    log(root, kind, title)
    common.audit(root, "wiki", "record", kind=kind, title=title)
    return page


def complete_task(project, text):
    """Tick off an outstanding task that contains `text`. Returns the line, or None."""
    root = common.project_root(project)
    page = folder(root) / "tasks.md"
    if not page.exists():
        return None
    lines = page.read_text(encoding="utf-8").splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("- [ ]") and text.lower() in ln.lower():
            lines[i] = "- [x]" + ln[5:] + f" (done {date.today()})"
            paths.atomic_write_text(page, "\n".join(lines) + "\n")
            log(root, "task", f"done: {ln[6:80]}")
            return lines[i]
    return None


def sections(project):
    """Every page split into its sections: {page, title, text, date, files}."""
    root = Path(project)
    out = []
    for page in sorted(folder(root).glob("*.md")):
        if page.name in ("index.md", "log.md"):
            continue
        text = page.read_text(encoding="utf-8", errors="replace")
        parts = re.split(r"(?m)^(?=## )", text)
        for part in parts:
            if not part.strip() or (part.startswith("# ") and "\n## " not in part and len(parts) > 1
                                    and not part.strip().splitlines()[1:]):
                continue
            first = part.strip().splitlines()[0].lstrip("# ").strip()
            m = re.match(r"\[(\d{4}-\d{2}-\d{2})\]\s*(.*)", first)
            files = re.findall(r"`([\w./-]+\.\w{1,6})`", part)
            out.append({"page": page.name, "title": m.group(2) if m else first, "date": m.group(1) if m else None,
                        "text": part.strip(), "files": files})
    return out


def retrieve(project, query, max_tokens=None, k=4):
    """The few sections that match the query, within a token budget, as (label, text) pairs."""
    if not common.settings()["enabled"].get("wiki"):
        return [], {"skipped": "wiki switched off"}
    root = common.project_root(project)
    if not exists(root):
        return [], {"skipped": "no wiki"}
    budget = max_tokens or int(common.settings()["context_tokens"])
    secs = sections(root)
    found = playbook.rank(query, secs, lambda s: (s["title"] + " ") * 3 + s["text"], k=k * 2, min_score=0.3)
    out, used, flagged, stale = [], 0, [], set(x["title"] for x in lint(root)["outdated"])
    seen_text = set()
    for score, s in found:
        if common.injection_hits(s["text"]):
            flagged.append(f"{s['page']}: {s['title']}")
            continue
        key = common.fingerprint(re.sub(r"\s+", " ", s["text"].lower()))
        if key in seen_text:  # the same text on two pages is sent once
            continue
        t = common.tokens(s["text"])
        if used + t > budget:
            continue
        seen_text.add(key)
        note = " (may be outdated)" if s["title"] in stale else ""
        out.append((f"{s['page']} › {s['title']}{note}", s["text"]))
        used += t
        if len(out) >= k:
            break
    full = sum(common.tokens(s["text"]) for s in secs)
    return out, {"sections": len(secs), "used_tokens": used, "full_tokens": full, "flagged": flagged}


def lint(project):
    """Stale or broken knowledge: missing files, files changed after the entry, orphan and missing pages."""
    root = common.project_root(project)
    d = folder(root)
    res = {"missing_files": [], "outdated": [], "orphans": [], "broken_links": [], "duplicates": []}
    if not exists(root):
        return res
    index = (d / "index.md").read_text(encoding="utf-8")
    linked = set(re.findall(r"\]\(([\w.-]+\.md)\)", index))
    for page in d.glob("*.md"):
        if page.name not in ("index.md",) and page.name not in linked:
            res["orphans"].append(page.name)
    res["broken_links"] = sorted(p for p in linked if not (d / p).exists())
    titles = {}
    for s in sections(root):
        titles.setdefault((s["page"], s["title"].lower()), 0)
        titles[(s["page"], s["title"].lower())] += 1
        for f in s["files"]:
            if "/" in f and not (root / f).exists():
                res["missing_files"].append({"page": s["page"], "title": s["title"], "file": f})
            elif s["date"] and (root / f).exists():
                code, out = common.git(["log", "-1", "--format=%cs", "--", f], root)
                if code == 0 and out.strip() and out.strip() > s["date"]:
                    res["outdated"].append({"page": s["page"], "title": s["title"], "file": f,
                                            "entry": s["date"], "file_changed": out.strip()})
    res["duplicates"] = [f"{p}: {t}" for (p, t), n in titles.items() if n > 1]
    return res


def handover(project, max_tokens=800):
    """A short summary for a new AI session: open tasks, recent decisions and gotchas, the last checks."""
    from . import queue, verify
    root = common.project_root(project)
    L = [f"# Handover for {root.name}", ""]
    secs = sections(root) if exists(root) else []
    open_tasks = []
    if (folder(root) / "tasks.md").exists():
        open_tasks = [ln[6:] for ln in (folder(root) / "tasks.md").read_text(encoding="utf-8").splitlines()
                      if ln.startswith("- [ ]")]
    q = queue.Queue(root).summary()
    if q["counts"]:
        L.append("Queue: " + ", ".join(f"{n} {k}" for k, n in q["counts"].items()))
    for t in q["open"][:5]:
        L.append(f"- [{t['status']}] {t['title']}")
    if open_tasks:
        L += ["", "Open tasks:"] + [f"- {t}" for t in open_tasks[:8]]
    for page, label in (("decisions.md", "Recent decisions"), ("gotchas.md", "Gotchas"),
                        ("features.md", "Recently finished")):
        items = [s for s in secs if s["page"] == page and s["date"]][-4:]
        if items:
            L += ["", f"{label}:"] + [f"- [{s['date']}] {s['title']}" for s in items]
    v = verify.latest(root, 1)
    if v and v[0]:
        L += ["", f"Last verification: {v[0]['status']} ({v[0]['at'][:16]}): {v[0]['why']}"]
    L += ["", "Read docs/wiki/index.md for more; ask Thrift for a section with: thrift-router work wiki --find TEXT"]
    text = "\n".join(L)
    while common.tokens(text) > max_tokens and len(L) > 4:
        L.pop(-3)
        text = "\n".join(L)
    return text
