"""
demo_client.py - a pretend Claude API for practice, demos and tests.

It behaves like the real client (same method names, same answer shape)
but it costs nothing and needs no API key. You can watch the whole routing
process: sorting, checks, retries, moving up, memory and batches.
The answers are fake. Only the routing is real.
"""

import json
import re
import uuid
from types import SimpleNamespace as NS

from . import paths

FAKE_MODELS = [
    # newest first, like the real Models list
    ("claude-fable-5-2", "Claude Fable 5.2", "fable", "2026-11-20"),
    ("claude-opus-5-5", "Claude Opus 5.5", "opus", "2026-10-30"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5", "sonnet", "2026-10-30"),
    ("claude-haiku-5-5", "Claude Haiku 5.5", "haiku", "2026-10-30"),
    ("claude-sonnet-5", "Claude Sonnet 5", "sonnet", "2026-05-01"),
]
ALL_LEVELS = {lvl: {"supported": True} for lvl in ("low", "medium", "high", "xhigh", "max")}


def _text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", f"[{b.get('type')}]") for b in content)


class _Models:
    def list(self, limit=100):
        return [{"id": i, "display_name": n, "line": line, "created_at": d + "T00:00:00Z",
                 "lifecycle": "active", "capabilities": {"effort": {"supported": True, **ALL_LEVELS}}}
                for i, n, line, d in FAKE_MODELS]


def _sort(request):
    r = request.lower()
    if "follow-up" in r and "previous task type was" in r:
        previous = re.search(r"previous task type was (\w+)", r).group(1)
        return {"step": 1, "task_type": previous, "reason": "follow-up, same task"}
    r = r.split("request:\n", 1)[-1]
    if any(w in r for w in ("review", "decide", "architecture", "which is better")):
        return {"step": 3, "task_type": "review", "reason": "short expert judgement"}
    if any(w in r for w in ("many files", "plan", "whole project", "migration")):
        return {"step": 2, "task_type": "planning", "reason": "big connected task"}
    if "bug" in r or "error" in r:
        return {"step": 1, "task_type": "debugging", "reason": "looks like a small fix"}
    if "code" in r or "script" in r or "function" in r:
        return {"step": 1, "task_type": "coding", "reason": "single script"}
    if "summar" in r or "attached" in r:
        return {"step": 1, "task_type": "summary", "reason": "summary of a file"}
    return {"step": 1, "task_type": "question", "reason": "simple question"}


MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
SYMBOLS = {"£": "GBP", "€": "EUR", "$": "USD"}


def _invoice(model, prompt):
    """Pretend invoice extraction. Haiku makes the classic mistakes; bigger models don't. SIMULATED."""
    weak = "haiku" in model
    number = re.search(r"Invoice (?:number|no\.?)\s*[:#]?\s*([A-Z0-9-]+)", prompt, re.I)
    date_raw = re.search(r"^Date:\s*(.+)$", prompt, re.M)
    date = date_raw.group(1).strip() if date_raw else None
    if date and not weak:
        m = re.match(r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", date) or None
        d = re.match(r"(\d{2})/(\d{2})/(\d{4})", date)
        if m and m.group(2).lower() in MONTHS:
            date = f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
        elif d:
            date = f"{d.group(3)}-{d.group(2)}-{d.group(1)}"
    pattern = r"total[^:\n]*:\s*([^\n]+)" if weak else r"Total due:\s*([^\n]+)"
    total_raw = re.search(pattern, prompt, re.I)
    total, currency = None, None
    if total_raw:
        raw = total_raw.group(1)
        amount = re.search(r"[\d,]+\.?\d*", raw)
        total = float(amount.group(0).replace(",", "")) if amount else None
        code = re.search(r"\b(GBP|EUR|USD)\b", raw)
        symbol = next((s for s in SYMBOLS if s in raw), None)
        currency = code.group(1) if code else (symbol if weak else SYMBOLS.get(symbol))
    return json.dumps({"invoice_number": number.group(1) if number else None, "date": date,
                       "total": total, "currency": currency})


def _questions(model, prompt):
    """Pretend question writing for the ClassRoar example. SIMULATED: Haiku sometimes writes only two
    questions on the hard passages; bigger models follow the format."""
    import csv as _csv
    import io as _io
    passage = prompt.split("Passage:", 1)[-1].strip()
    words = [w.strip(".,:;()'\"") for w in passage.split() if len(w) > 6][:12] or ["computing"]
    hard = any(k in passage.lower() for k in ("mutable", "boundary value", "semantic html"))
    n = 2 if ("haiku" in model and hard) else 3
    out = _io.StringIO()
    w = _csv.writer(out, lineterminator="\n")
    w.writerow(["type", "question", "media_type", "media", "code_language"] + [f"answer_{i}" for i in range(1, 7)]
               + ["correct", "explanation", "time", "difficulty", "subject", "topic"])
    for i in range(n):
        term = words[i % len(words)]
        w.writerow(["single", f"Which statement about '{term}' matches the passage?", "none", "", "",
                    f"It is described in the passage ({term})", "It is never mentioned", "It is the opposite",
                    "It only applies to images", "", "", "1", f"The passage explains {term}.", "30", "medium",
                    "Computing", ""])
    return "# ClassRoar · question bank · classroar.com\n" + out.getvalue()


def _answer(model, prompt):
    if "INVOICE" in prompt:
        return _invoice(model, prompt)
    if "multiple-choice questions" in prompt and "ClassRoar" in prompt:
        return _questions(model, prompt)
    p = prompt.lower()
    retry = "previous answer had these problems" in p
    if model.startswith("claude-sonnet"):
        if "colour" in p and not retry:
            return "Pick your favorite color, and paint it.\nCONFIDENCE: 9/10"
        if "hard" in p or "bug" in p:
            return "I think the problem may be the loop.\nCONFIDENCE: 5/10"
        if "function" in p or "script" in p or "code" in p:
            return ("Here is the function:\n```python\ndef add(a, b):\n    return a + b\n\nprint(add(2, 3))\n```"
                    "\nCONFIDENCE: 9/10")
        if "attached" in p:
            return "## Summary\nThe attached file explains the main idea in three parts.\nCONFIDENCE: 9/10"
        return "## Answer\nHere is a clear and complete answer.\n- First point\n- **Second** point\nCONFIDENCE: 9/10"
    if model.startswith("claude-opus"):
        return ("The bug is an off-by-one error in the loop.\n```python\nitems = [1, 2, 3]\n"
                "for i in range(len(items)):\n    print(items[i])\n```\nCONFIDENCE: 9/10")
    return "Expert view: the plan is sound. The biggest risk is the database design.\nCONFIDENCE: 9/10"


def _input_tokens(system, messages):
    system_text = system[0]["text"] if isinstance(system, list) else system
    words = sum(len(_text_of(m["content"]).split()) for m in messages) + len(str(system_text).split())
    return int(words * 1.3)


def _respond(model, system, messages, max_tokens=4000):
    prompt = _text_of(messages[-1]["content"])
    if "receptionist" in prompt:
        text, out = json.dumps(_sort(prompt)), 30
    elif "You are grading one answer" in prompt:
        text, out = json.dumps({"verdict": "PASS", "reason": "simulated judge"}), 20
    elif "You compare two answers" in prompt:
        hard = "hard" in prompt.lower()
        text, out = json.dumps({"verdict": "FAIL" if hard else "PASS",
                                "reason": "misses the cause of the bug" if hard else "same meaning"}), 25
    elif "summarise this conversation" in prompt.lower():
        text, out = "The user asked for help and got answers about their topic.", 40
    else:
        text = _answer(model, prompt)
        out = len(text.split()) * 12
    usage = NS(input_tokens=_input_tokens(system, messages), output_tokens=min(out, max_tokens),
               cache_creation_input_tokens=0, cache_read_input_tokens=0)
    return NS(content=[NS(type="text", text=text)], usage=usage, model=model)


class _Batches:
    """Pretend batches are saved to a file, so they work across separate commands."""

    def _file(self, batch_id):
        folder = paths.data_dir() / "demo_batches"
        folder.mkdir(exist_ok=True)
        return folder / f"{batch_id}.json"

    def _load(self, batch_id):
        f = self._file(batch_id)
        return json.loads(f.read_text()) if f.exists() else []

    def create(self, requests):
        batch_id = "msgbatch_demo" + uuid.uuid4().hex[:12]
        self._file(batch_id).write_text(json.dumps(requests))
        return NS(id=batch_id)

    def retrieve(self, batch_id):
        n = len(self._load(batch_id))
        return NS(id=batch_id, processing_status="ended",
                  request_counts=NS(processing=0, succeeded=n, errored=0, canceled=0, expired=0))

    def results(self, batch_id):
        for req in self._load(batch_id):
            p = req["params"]
            message = _respond(p["model"], p["system"], p["messages"], p["max_tokens"])
            yield NS(custom_id=req["custom_id"], result=NS(type="succeeded", message=message))


class _Messages:
    def __init__(self):
        self.batches = _Batches()

    def create(self, model, max_tokens, system, messages, **_):
        return _respond(model, system, messages, max_tokens)

    def count_tokens(self, model, system, messages, **_):
        """Like the real free endpoint: the exact input size, without generating anything."""
        return NS(input_tokens=_input_tokens(system, messages))


class DemoClient:
    def __init__(self):
        self.models = _Models()
        self.messages = _Messages()
        self.options = {}

    def with_options(self, **options):
        """Like the real client: returns a client with changed options (here: remembers them)."""
        self.options.update(options)
        return self
