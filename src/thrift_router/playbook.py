"""
playbook.py - Thrift playbook (roadmap item 13): your notes and know-how, loaded only when relevant.

A playbook is a plain Markdown folder you can edit in any editor:

  index.md      a short map, one line per note (kept under 200 lines)
  notes/        how-tos, facts and decisions
  people/       who's who
  projects/     one file per project

Before a request, Thrift scores the notes against the request with its own keyword search and
adds only the few best matches (never the whole playbook) to the instructions. Every answer
lists the notes it used. Nothing leaves your computer except as part of that request, and no
outside search or embeddings service is used.

This is separate from Thrift memory (saved conversations).
"""

import json
import math
import re
import urllib.request
from datetime import date
from html.parser import HTMLParser
from pathlib import Path

from . import paths

KINDS = ("notes", "people", "projects")
INDEX_LIMIT = 200
STOP = set("""a an and are as at be but by can do does for from has have how i if in into is it its me my no not of on
or our so that the their them then there these they this to up us was we what when where which who why will with you
your""".split())


def folder(config=None):
    cfg = (config or paths.load_config()).get("playbook") or {}
    return Path(cfg.get("path") or (paths.data_dir() / "playbook")).expanduser()


def enabled(config=None):
    cfg = (config or paths.load_config()).get("playbook") or {}
    return bool(cfg.get("enabled")) and (folder(config) / "index.md").exists()


def init(path=None):
    root = Path(path).expanduser() if path else folder()
    for k in KINDS:
        (root / k).mkdir(parents=True, exist_ok=True)
    index = root / "index.md"
    if not index.exists():
        index.write_text("# Playbook index\n\nOne line per note. Thrift reads this map, then only the notes that "
                         "match a request.\n\n", encoding="utf-8")
    _save_settings(root)
    return root


def _save_settings(root):
    f = paths.user_config_file()
    data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    data["playbook"] = {**(data.get("playbook") or {}), "enabled": True, "path": str(root)}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")


def slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "note"


def add(title, text, kind="notes", tags=(), root=None, source=None):
    """Write a note and add its line to the index. Returns the note's path."""
    if kind not in KINDS:
        raise ValueError(f"Choose one of: {', '.join(KINDS)}")
    root = Path(root) if root else folder()
    if not (root / "index.md").exists():
        raise ValueError("No playbook yet. Create one with: thrift-router playbook init")
    path = root / kind / f"{slug(title)}.md"
    n = 2
    while path.exists():
        path = root / kind / f"{slug(title)}-{n}.md"
        n += 1
    head = ["---", f"title: {json.dumps(title, ensure_ascii=False)}", f"added: {date.today().isoformat()}"]
    if tags:
        head.append(f"tags: [{', '.join(tags)}]")
    if source:
        head.append(f"source: {json.dumps(source, ensure_ascii=False)}")
    path.write_text("\n".join(head + ["---", "", text.strip(), ""]), encoding="utf-8")
    first = next((ln.strip("# ").strip() for ln in text.splitlines() if ln.strip()), "")[:90]
    line = f"- [{title}]({kind}/{path.name})" + (f": {first}" if first and first != title else "") + \
        (f" · {' '.join('#' + t for t in tags)}" if tags else "")
    with (root / "index.md").open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    return path


def _tokens(text):
    return [w for w in re.findall(r"[a-z0-9][a-z0-9_+#.-]*[a-z0-9+#]|[a-z0-9]", text.lower()) if w not in STOP]


def _notes(root):
    for k in KINDS:
        for p in sorted((root / k).glob("*.md")):
            text = p.read_text(encoding="utf-8", errors="ignore")
            title = re.search(r'(?m)^title:\s*"?(.*?)"?\s*$', text)
            yield {"path": p, "rel": f"{k}/{p.name}", "title": title.group(1) if title else p.stem, "text": text}


def rank(query, items, text_of, k=3, min_score=0.5):
    """Own keyword ranking (BM25) over any items. text_of(item) gives the text to search. Best first."""
    items = list(items)
    if not items:
        return []
    docs = [_tokens(text_of(it)) for it in items]
    avg = (sum(map(len, docs)) / len(docs)) or 1
    q = set(_tokens(query))
    scored = []
    for it, d in zip(items, docs):
        score = 0.0
        for term in q:
            tf = d.count(term)
            if not tf:
                continue
            df = sum(1 for x in docs if term in x)
            idf = math.log(1 + (len(docs) - df + 0.5) / (df + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / avg))
        if score >= min_score:
            scored.append((score, it))
    scored.sort(key=lambda x: -x[0])
    return [(round(s, 2), it) for s, it in scored[:k]]


def search(query, root=None, k=3, min_score=0.5):
    """Own keyword ranking (BM25): titles count three times. Returns the best notes, best first."""
    root = Path(root) if root else folder()
    found = rank(query, _notes(root), lambda n: (n["title"] + " ") * 3 + n["text"], k, min_score)
    return [dict(n, score=s) for s, n in found]


def context_for(query, config=None, k=None, max_chars=6000):
    """The text added to a request: the index plus the few matching notes. Returns (text, used)."""
    if not enabled(config):
        return "", []
    root = folder(config)
    cfg = (config or paths.load_config()).get("playbook") or {}
    found = search(query, root, k or int(cfg.get("max_notes", 3)))
    if not found:
        return "", []
    index = (root / "index.md").read_text(encoding="utf-8", errors="ignore")
    parts = ["\n\nYour playbook (the user's own notes). Use them only if they help with this request.",
             "Index:\n" + index[:3000]]
    budget = max_chars
    for n in found:
        body = n["text"][:budget]
        budget -= len(body)
        parts.append(f"--- {n['rel']} ---\n{body}")
        if budget <= 0:
            break
    return "\n\n".join(parts), [n["rel"] for n in found]


def index_lines(root=None):
    root = Path(root) if root else folder()
    return len((root / "index.md").read_text(encoding="utf-8").splitlines())


def cost_estimate(root=None, query_notes=3):
    """Tokens per question with the whole playbook loaded vs the index plus a few notes (estimates)."""
    root = Path(root) if root else folder()
    notes = list(_notes(root))
    index = (root / "index.md").read_text(encoding="utf-8", errors="ignore")
    full = (len(index) + sum(len(n["text"]) for n in notes)) // 4
    avg = (sum(len(n["text"]) for n in notes) / len(notes)) if notes else 0
    retrieved = (len(index) + int(avg * min(query_notes, len(notes)))) // 4
    return {"notes": len(notes), "full_tokens": full, "retrieved_tokens": retrieved}


# ---------------------------------------------------------------- ingest: our own page and bookmarks reader

class _ToMarkdown(HTMLParser):
    SKIP = {"script", "style", "nav", "footer", "header", "noscript", "svg", "form", "aside"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self._in_title, self.href = [], 0, "", False, None
        self.links = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in ("h1", "h2", "h3", "h4"):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("p", "div", "section", "article", "br", "tr"):
            self.out.append("\n\n" if tag != "br" else "\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag in ("pre",):
            self.out.append("\n\n```\n")
        elif tag == "a":
            self.href = a.get("href")
            self.links.append((a.get("href"), a.get("add_date")))

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "title":
            self._in_title = False
        elif tag == "pre":
            self.out.append("\n```\n")
        elif tag == "a":
            self.href = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)

    def markdown(self):
        text = re.sub(r"[ \t]+", " ", "".join(self.out))
        text = re.sub(r"\n[ \t]+", "\n", text)
        return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_to_markdown(html):
    p = _ToMarkdown()
    p.feed(html)
    return p.title.strip(), p.markdown()


def bookmarks(html):
    """Links from a browser's exported bookmarks file (Netscape HTML format)."""
    out = []
    for m in re.finditer(r'(?is)<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html):
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if m.group(1).startswith(("http://", "https://")):
            out.append((title or m.group(1), m.group(1)))
    return out


def fetch(url, timeout=20):
    """Fetch a page directly from its site (no other service in between)."""
    if not url.startswith(("http://", "https://")):
        raise ValueError("Only http and https addresses can be ingested.")
    req = urllib.request.Request(url, headers={"User-Agent": "thrift-router playbook"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(3_000_000)
        charset = r.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def ingest(source, kind="notes", tags=(), root=None, fetcher=fetch):
    """Add a page, a local HTML/Markdown/text file or a bookmarks file. Returns the paths written."""
    written = []
    if re.match(r"https?://", source):
        title, md = html_to_markdown(fetcher(source))
        written.append(add(title or source, md[:40000], kind, tags, root, source=source))
        return written
    p = Path(source).expanduser()
    text = p.read_text(encoding="utf-8", errors="ignore")
    if p.suffix.lower() in (".html", ".htm") and "NETSCAPE-Bookmark-file" in text[:300]:
        for title, url in bookmarks(text):
            written.append(add(title, f"Bookmark: {url}", kind, tuple(tags) + ("bookmark",), root, source=url))
        return written
    if p.suffix.lower() in (".html", ".htm"):
        title, md = html_to_markdown(text)
        written.append(add(title or p.stem, md[:40000], kind, tags, root, source=str(p)))
    else:
        written.append(add(p.stem.replace("-", " ").replace("_", " "), text[:40000], kind, tags, root, source=str(p)))
    return written
