"""Reproducible token measurements for Thrift Work (no model calls, no network, no API key).

Run from the repository root:   python tools/work_token_benchmark.py [--out docs/evidence/work-token-benchmark.json]

What is MEASURED here: the size of the text each approach would put in front of a model, counted the same
way for every approach (characters, and Thrift's estimate of four characters per token), and the number of
paid receptionist calls in a simulated run. What is NOT measured: tokens a model spends thinking and
writing, and whether answers are as good. Those need live runs and are reported as not measured.

Corpus: this repository's own documents (ROADMAP.md, STABILISATION_REPORT.md, docs/decisions.md, docs/guide.md)
turned into a temporary wiki, its own CLAUDE.md files, and a fixed "messy" instruction file. Results are the
same on every machine for the same commit.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

MESSY = (ROOT / "tests" / "test_work_planning.py").read_text(encoding="utf-8").split('MESSY = """')[1].split('"""')[0]
QUERIES = ["Why does Nexus stop instead of repeating a call whose outcome is unknown?",
           "How is a batch with expired rows collected?",
           "What does the Codex sign-in check do?",
           "How does Subscription Saver decide to pause?",
           "Which checks make a release ready?",
           "How are reservations settled after a lost response?"]
REQUESTS = ["Fix the typo in README.md",
            "Add a --json option to the rules report so scripts can read it. Do not change the text output.",
            "Refactor the ledger across modules for concurrency and migrate existing files",
            "Rename the variable total to subtotal in report.py",
            "Write a test for the allowance forecast",
            "Find the root cause of the intermittent race condition in batch collection and prove the fix"]


def chars_tokens(text):
    return {"chars": len(text), "tokens_est": max(1, len(text) // 4) if text else 0}


def build_wiki(tmp):
    from thrift_router.work import wiki
    subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
    wiki.init(tmp)
    corpus = ""
    for doc in ("ROADMAP.md", "STABILISATION_REPORT.md", "docs/decisions.md", "docs/guide.md"):
        text = (ROOT / doc).read_text(encoding="utf-8")
        corpus += text
        for part in re.split(r"(?m)^(?=## )", text):
            title = part.strip().splitlines()[0].lstrip("# ").strip()[:70] if part.strip() else ""
            if title and len(part) > 80:
                body = "\n".join(part.strip().splitlines()[1:])[:6000]
                try:
                    wiki.record(tmp, "howto", f"{Path(doc).stem}: {title}", body)
                except wiki.Refused:  # a section that quotes an attack example is left out, as it would be in use
                    pass
    return corpus


def main(out=None):
    from thrift_router import Thrift, paths
    from thrift_router.work import brief, common, instructions, route, wiki
    results = {"commit": subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                                        text=True).stdout.strip(), "measured": {}, "not_measured": [
        "tokens a model spends reasoning and writing (needs live runs)",
        "answer quality with and without the extra context (needs a benchmark with checks)",
        "Claude Code's own system prompt and tool definitions (outside Thrift's control)"]}
    home = Path(tempfile.mkdtemp())
    paths.set_data_dir(home)

    # 1. instruction files loaded on every request
    tmp = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
    (tmp / "CLAUDE.md").write_text(MESSY, encoding="utf-8")
    messy = instructions.plan(tmp)
    own = instructions.plan(ROOT)
    results["measured"]["instructions"] = {
        "messy_sample": {"before": messy["before_tokens"], "after": messy["after_tokens"],
                         "saved_per_request": messy["saved_tokens"]},
        "thrift_repo": {"before": own["before_tokens"], "after": own["after_tokens"],
                        "saved_per_request": own["saved_tokens"]}}

    # 2. project knowledge: whole documents pasted vs the wiki's matching sections
    wtmp = Path(tempfile.mkdtemp())
    corpus = build_wiki(wtmp)
    full_wiki = sum(common.tokens(s["text"]) for s in wiki.sections(wtmp))
    per_query = []
    for q in QUERIES:
        found, info = wiki.retrieve(wtmp, q, max_tokens=1500)
        per_query.append({"query": q, "sections": len(found), "tokens": info["used_tokens"]})
    avg = sum(p["tokens"] for p in per_query) / len(per_query)
    results["measured"]["knowledge"] = {"documents_pasted_whole": chars_tokens(corpus)["tokens_est"],
                                        "whole_wiki": full_wiki, "retrieved_average": round(avg),
                                        "retrieval_budget": 1500, "per_query": per_query}

    # 3. the brief: what it adds to a request, and the rules it does not repeat
    btmp = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q"], cwd=btmp, check=True)
    shutil.copy(ROOT / "CLAUDE.md", btmp / "CLAUDE.md")
    rules = common.tokens((ROOT / "CLAUDE.md").read_text(encoding="utf-8"))
    rows = []
    for r in REQUESTS:
        b = brief.build(r, btmp)
        rows.append({"request": r, "request_tokens": b["analysis"]["input_tokens"], "brief_tokens": b["tokens"],
                     "tier": b["analysis"]["tier"]})
    results["measured"]["brief"] = {"rows": rows, "rules_not_repeated_tokens": rules,
                                    "average_overhead": round(sum(x["brief_tokens"] - x["request_tokens"] for x in rows) / len(rows))}

    from thrift_router.work import spec
    sp = spec.build(REQUESTS[2], btmp)
    results["measured"]["spec"] = {"request": REQUESTS[2], "spec_tokens": sp["tokens"],
                                   "added_to_the_executor_prompt": common.tokens("\n".join(st["what"] for st in sp["stages"]))}

    # 4. the paid receptionist call: simulated run, calls counted
    def receptionist_calls(cfg):
        from thrift_router import ledger

        def rec():
            return [e for e in ledger.read_all() if e.get("kind") == "call" and e.get("role") == "receptionist"]
        before = rec()
        t = Thrift(demo=True, config=cfg)
        for r in REQUESTS:
            t.ask(r)
        new = rec()[len(before):]
        return len(new), sum((e.get("input_tokens") or 0) + (e.get("output_tokens") or 0) for e in new)
    off_calls, off_tokens = receptionist_calls({})
    on_calls, on_tokens = receptionist_calls({"work": {"route_in_ask": True}})
    results["measured"]["router_in_ask"] = {"requests": len(REQUESTS), "receptionist_calls_off": off_calls,
                                            "receptionist_calls_on": on_calls,
                                            "receptionist_tokens_off_simulated": off_tokens,
                                            "receptionist_tokens_on_simulated": on_tokens,
                                            "decisions": [route.analyse(r)["tier"] + (" (local)" if route.ask_route(
                                                r, [], {"work": {"route_in_ask": True}}) else " (receptionist)")
                                                          for r in REQUESTS]}

    # 5. the three set-ups compared on the same task, prompt side only
    k = results["measured"]["knowledge"]
    ins = results["measured"]["instructions"]["thrift_repo"]
    b0 = rows[1]
    standard = ins["before"] + k["documents_pasted_whole"] + b0["request_tokens"] + rules
    existing = ins["before"] + b0["request_tokens"]
    new = ins["after"] + k["retrieved_average"] + b0["brief_tokens"]
    results["measured"]["comparison"] = {
        "task": b0["request"],
        "standard": {"tokens": standard, "what": "instruction files + project documents pasted whole + request + "
                                                  "rules repeated in the prompt"},
        "existing_thrift": {"tokens": existing, "what": "instruction files + request (no project knowledge, no brief)"},
        "thrift_with_work": {"tokens": new, "what": "optimised instruction files + matching wiki sections + brief"},
        "note": "prompt side only, one request; the existing set-up sends less because it sends no project "
                "knowledge at all: the new set-up adds knowledge at about "
                f"{round(100 * k['retrieved_average'] / max(1, k['documents_pasted_whole']), 1)}% of the cost of "
                "pasting the documents"}
    shutil.rmtree(home, ignore_errors=True)
    if out:
        Path(out).write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(json.dumps(results, indent=2))
    return results


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--out")
    main(a.parse_args().out)
