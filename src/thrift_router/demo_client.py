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


def _answer(model, prompt):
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


def _respond(model, system, messages):
    prompt = _text_of(messages[-1]["content"])
    system_text = system[0]["text"] if isinstance(system, list) else system
    if "receptionist" in prompt:
        text, out = json.dumps(_sort(prompt)), 30
    elif "You compare two answers" in prompt:
        hard = "hard" in prompt.lower()
        text, out = json.dumps({"verdict": "FAIL" if hard else "PASS",
                                "reason": "misses the cause of the bug" if hard else "same meaning"}), 25
    elif "summarise this conversation" in prompt.lower():
        text, out = "The user asked for help and got answers about their topic.", 40
    else:
        text = _answer(model, prompt)
        out = len(text.split()) * 12
    words = sum(len(_text_of(m["content"]).split()) for m in messages) + len(system_text.split())
    usage = NS(input_tokens=int(words * 1.3), output_tokens=out,
               cache_creation_input_tokens=0, cache_read_input_tokens=0)
    return NS(content=[NS(type="text", text=text)], usage=usage)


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
            message = _respond(p["model"], p["system"], p["messages"])
            yield NS(custom_id=req["custom_id"], result=NS(type="succeeded", message=message))


class _Messages:
    def __init__(self):
        self.batches = _Batches()

    def create(self, model, max_tokens, system, messages, **_):
        return _respond(model, system, messages)


class DemoClient:
    def __init__(self):
        self.models = _Models()
        self.messages = _Messages()
