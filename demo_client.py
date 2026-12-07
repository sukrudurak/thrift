"""
demo_client.py - a pretend Claude API for practice and for lessons.

It behaves like the real client (same method names, same answer shape)
but it costs nothing and needs no API key. Students can see the whole
routing process: sorting, checks, retries and moving up the ladder.
The answers are fake. Only the routing is real.
"""

import json
import re
from types import SimpleNamespace as NS

FAKE_MODELS = [
    # The newest models come first, like the real Models list
    ("claude-fable-5-2", "Claude Fable 5.2", "fable", "2026-11-20"),
    ("claude-opus-5-5", "Claude Opus 5.5", "opus", "2026-10-30"),
    ("claude-sonnet-5-5", "Claude Sonnet 5.5", "sonnet", "2026-10-30"),
    ("claude-haiku-5-5", "Claude Haiku 5.5", "haiku", "2026-10-30"),
    ("claude-sonnet-5", "Claude Sonnet 5", "sonnet", "2026-05-01"),
]

ALL_LEVELS = {lvl: {"supported": True} for lvl in ("low", "medium", "high", "xhigh", "max")}


class _Models:
    def list(self, limit=100):
        return [{"id": i, "display_name": n, "line": line, "created_at": d + "T00:00:00Z",
                 "lifecycle": "active", "capabilities": {"effort": {"supported": True, **ALL_LEVELS}}}
                for i, n, line, d in FAKE_MODELS]


def _receptionist(request):
    r = request.lower()
    if any(w in r for w in ("review", "decide", "architecture", "which is better")):
        return {"step": 3, "task_type": "review", "reason": "short expert judgement"}
    if any(w in r for w in ("many files", "plan", "whole project", "handbook")):
        return {"step": 2, "task_type": "planning", "reason": "big connected task"}
    if "bug" in r or "error" in r:
        return {"step": 1, "task_type": "debugging", "reason": "looks like a small fix"}
    if "worksheet" in r:
        return {"step": 1, "task_type": "worksheet", "reason": "clear everyday task"}
    if "mark" in r:
        return {"step": 1, "task_type": "marking", "reason": "mark scheme task"}
    return {"step": 1, "task_type": "question", "reason": "simple question"}


def _worker(model, prompt):
    hard = "hard" in prompt.lower() or "bug" in prompt.lower()
    retry = "previous answer had these problems" in prompt.lower()
    if model.startswith("claude-sonnet"):
        if "worksheet" in prompt.lower() and not retry:
            # A deliberate style mistake, so the free checks have something to catch
            return ("## Colours worksheet\nName your favorite color, and draw it.\n"
                    "1. ____________\nCONFIDENCE: 9/10")
        if hard:
            return "I think the problem may be the loop.\nCONFIDENCE: 5/10"
        return "## Answer\nHere is a clear answer in British English.\n1. ____________\nCONFIDENCE: 9/10"
    if model.startswith("claude-opus"):
        return ("The bug is an off-by-one error in the loop.\n```python\nfor i in range(len(items)):\n"
                "    print(items[i])\n```\nCONFIDENCE: 9/10")
    return "Expert view: the plan is sound. The biggest risk is the database design.\nCONFIDENCE: 9/10"


class _Messages:
    def create(self, model, max_tokens, system, messages, **_):
        prompt = messages[-1]["content"]
        if "receptionist" in prompt:
            request = prompt.split("Request:\n", 1)[-1]
            text = json.dumps(_receptionist(request))
            out = 30
        else:
            text = _worker(model, prompt)
            out = len(text.split()) * 12
        words = len(re.findall(r"\S+", prompt)) + len(system[0]["text"].split())
        usage = NS(input_tokens=int(words * 1.3), output_tokens=out,
                   cache_creation_input_tokens=0, cache_read_input_tokens=0)
        return NS(content=[NS(type="text", text=text)], usage=usage)


class DemoClient:
    def __init__(self):
        self.models = _Models()
        self.messages = _Messages()
