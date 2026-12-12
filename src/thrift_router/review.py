"""
review.py - Blind human review for generated questions (roadmap item 7, workload B).

Checks can confirm a question's format and answer key, but only a person can say whether it is
right and fair. So the main metric is **cost per question accepted without editing**:

  1. `thrift-router benchmark review-sheet RUN_FOLDER` writes review.csv: every question that
     passed the format checks, shuffled, with a code instead of the strategy that wrote it.
     The key (code -> strategy) goes in a separate file, review_key.json, so the reviewer
     can't tell which model wrote what.
  2. You fill the verdict column: accept (usable as it is), edit (usable after changes) or
     reject.
  3. `thrift-router benchmark review-score RUN_FOLDER` joins the verdicts with the key and the
     benchmark's costs. Every strategy's whole cost counts, including attempts whose output
     failed the checks, divided by the questions accepted without editing.

Offline: no model calls.
"""

import csv
import io
import json
import random
from pathlib import Path

from .localtools import classroar_csv as cc

VERDICTS = ("accept", "edit", "reject")
COLUMNS = ["code", "passage", "question", "answer_1", "answer_2", "answer_3", "answer_4", "marked_correct",
           "explanation", "verdict", "notes"]


def _report(folder):
    f = Path(folder) / "benchmark.json"
    if not f.exists():
        raise ValueError(f"No benchmark.json in {folder}. Run the benchmark first (its --out folder).")
    return json.loads(f.read_text(encoding="utf-8"))


def make_sheet(folder, seed=None):
    """Write review.csv and review_key.json. Returns (sheet, key, number of questions)."""
    folder = Path(folder)
    r = _report(folder)
    items, key = [], {}
    for strategy, rows in r["rows"].items():
        for row in rows:
            if row.get("status") not in ("verified", "accepted_by_judge"):
                continue  # failed the format checks: it costs money but gives no usable question
            try:
                bank = cc.read(cc.strip_fence(row.get("answer", "")))
            except Exception:
                continue
            for q in bank.rows:
                answers = bank.answers(q)
                items.append((strategy, row["input"], q, answers))
    rng = random.Random(seed if seed is not None else r.get("time"))
    rng.shuffle(items)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(COLUMNS)
    for n, (strategy, input_id, q, answers) in enumerate(items, 1):
        code = f"Q{n:03d}"
        key[code] = {"strategy": strategy, "input": input_id}
        try:
            marked = ", ".join(answers[int(i) - 1] for i in str(q.get("correct", "")).split(",") if i.strip())
        except (ValueError, IndexError):
            marked = q.get("correct", "")
        w.writerow([code, input_id, q.get("question", ""), *(answers + [""] * 4)[:4], marked,
                    q.get("explanation", ""), "", ""])
    sheet = folder / "review.csv"
    key_file = folder / "review_key.json"
    if sheet.exists():
        raise ValueError(f"{sheet} already exists; delete it first if you want a new sheet (it may hold verdicts).")
    sheet.write_text(out.getvalue(), encoding="utf-8")
    key_file.write_text(json.dumps(key, indent=2), encoding="utf-8")
    return sheet, key_file, len(items)


def score(folder):
    """Cost per question accepted without editing, per strategy."""
    folder = Path(folder)
    r = _report(folder)
    key = json.loads((folder / "review_key.json").read_text(encoding="utf-8"))
    verdicts = {}
    with (folder / "review.csv").open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            v = (row.get("verdict") or "").strip().lower()
            verdicts[row["code"]] = v if v in VERDICTS else None
    out = {}
    for strategy, rows in r["rows"].items():
        known = [x["cost_usd"] for x in rows if x.get("cost_usd") is not None]
        codes = [c for c, k in key.items() if k["strategy"] == strategy]
        counts = {v: sum(1 for c in codes if verdicts.get(c) == v) for v in VERDICTS}
        missing = sum(1 for c in codes if verdicts.get(c) is None)
        cost = round(sum(known), 6)
        complete = len(known) == len(rows)
        out[strategy] = {"questions": len(codes), **counts, "not_reviewed": missing, "cost_usd": cost,
                         "cost_complete": complete,
                         "cost_per_accepted_question_usd": (round(cost / counts["accept"], 6)
                                                            if counts["accept"] and complete and not missing else None)}
    return out


def score_text(s, demo=False):
    lines = ["🧑‍🏫 Blind review: cost per question accepted without editing"
             + ("  [DEMO: simulated answers]" if demo else ""), ""]
    for strategy, v in s.items():
        per = (f"${v['cost_per_accepted_question_usd']:.4f}" if v["cost_per_accepted_question_usd"] is not None
               else ("not reviewed yet" if v["not_reviewed"] else "none accepted" if not v["accept"]
                     else "unknown cost"))
        lines.append(f"   {strategy:<10} {v['accept']:>2} accepted · {v['edit']:>2} need edits · {v['reject']:>2} rejected"
                     f" of {v['questions']}  ·  ${v['cost_usd']:.4f} spent  ·  {per} per accepted question")
    lines += ["", "   Every strategy's whole cost counts, including outputs that failed the format checks."]
    if any(v["not_reviewed"] for v in s.values()):
        lines.append("   Some questions have no verdict yet: fill the verdict column with accept, edit or reject.")
    return "\n".join(lines)
