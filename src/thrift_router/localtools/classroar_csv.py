"""
classroar_csv.py - the local Python route for ClassRoar question-bank CSV files.

A job with explicit rules does not need a model. This module reads a ClassRoar
question template, checks it and writes it back with **zero model calls**:

  - the template comment lines at the top are kept
  - the question order, answer keys and explanations are kept
  - quoted values such as "1,3" stay in one cell
  - blank correct cells (ordering, typed and number questions) stay blank
  - the byte-order mark, line endings and final newline are kept, so an
    unchanged file comes back byte for byte

The checks below are inferred from the template's own columns and a real bank
(Incident Management Bingo). They are not yet confirmed against ClassRoar's
importer, so the final proof is importing the result into the game.
"""

import csv
import io
import re
from dataclasses import dataclass, field

REQUIRED_COLUMNS = ["type", "question", "answer_1", "correct"]
ANSWER_COLUMNS = [f"answer_{i}" for i in range(1, 7)]
TYPES = {"single", "multi", "truefalse", "order", "text", "number"}


@dataclass
class Bank:
    comments: list            # lines before the header, exactly as written (without line endings)
    header: list              # column names in their original order
    rows: list                # one dict per question, in file order
    bom: bool = False
    newline: str = "\n"
    final_newline: bool = True
    problems: list = field(default_factory=list)

    def answers(self, row):
        return [row.get(c, "") for c in ANSWER_COLUMNS if row.get(c, "") != ""]


def read(text_or_bytes):
    """Read a ClassRoar CSV. Accepts bytes (keeps the byte-order mark) or text."""
    raw = text_or_bytes.decode("utf-8") if isinstance(text_or_bytes, bytes) else text_or_bytes
    bom = raw.startswith("﻿")
    if bom:
        raw = raw[1:]
    newline = "\r\n" if "\r\n" in raw else "\n"
    final_newline = raw.endswith(("\n", "\r"))
    lines = raw.split(newline)
    comments = []
    while lines and lines[0].startswith("#"):
        comments.append(lines.pop(0))
    body = newline.join(lines)
    reader = csv.reader(io.StringIO(body, newline=""))
    table = [r for r in reader]
    if not table:
        raise ValueError("The file has no header row.")
    header, data = table[0], [r for r in table[1:] if any(cell != "" for cell in r)]
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ValueError(f"Missing column(s): {', '.join(missing)}. Use the ClassRoar template.")
    rows = []
    for number, values in enumerate(data, 1):
        if len(values) != len(header):
            raise ValueError(f"Question {number} has {len(values)} cells but the header has {len(header)}. "
                             "A comma inside an answer may be missing its quotes.")
        rows.append(dict(zip(header, values)))
    return Bank(comments=comments, header=header, rows=rows, bom=bom, newline=newline, final_newline=final_newline)


def write(bank):
    """Write the bank back in the same style it was read in. Returns bytes."""
    out = io.StringIO(newline="")
    for line in bank.comments:
        out.write(line + bank.newline)
    writer = csv.writer(out, lineterminator=bank.newline, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(bank.header)
    for row in bank.rows:
        writer.writerow([row.get(c, "") for c in bank.header])
    text = out.getvalue()
    if not bank.final_newline and text.endswith(bank.newline):
        text = text[: -len(bank.newline)]
    return (("﻿" if bank.bom else "") + text).encode("utf-8")


def _indexes(value):
    return [int(x) for x in re.split(r"\s*,\s*", value.strip()) if x.strip()] if value.strip() else []


def check(bank):
    """Find problems question by question. Returns a list of {question, row, problem}."""
    problems = []

    def add(n, row, text):
        problems.append({"question": n, "type": row.get("type"), "problem": text})

    for n, row in enumerate(bank.rows, 1):
        kind = row.get("type", "").strip()
        answers = bank.answers(row)
        correct = row.get("correct", "").strip()
        if kind not in TYPES:
            add(n, row, f"unknown question type '{kind}'")
            continue
        if not row.get("question", "").strip():
            add(n, row, "the question text is empty")
        filled = [row.get(c, "") for c in ANSWER_COLUMNS]
        last = max((i for i, a in enumerate(filled) if a != ""), default=-1)
        if any(a == "" for a in filled[: last + 1]):
            add(n, row, "there is a gap between answers (answers must fill answer_1, answer_2 … in order)")
        lowered = [a.strip().lower() for a in answers]
        dupes = sorted({a for a in lowered if lowered.count(a) > 1})
        if dupes:
            add(n, row, f"duplicate answers: {', '.join(dupes)}")
        try:
            keys = _indexes(correct)
        except ValueError:
            add(n, row, f"the correct cell '{correct}' is not answer numbers")
            continue
        repeated = sorted({k for k in keys if keys.count(k) > 1})
        if repeated:
            add(n, row, f"correct answer number {repeated[0]} is listed more than once")
        keys = sorted(set(keys))  # a key like "1,1" names one answer, not two
        out_of_range = [k for k in keys if not 1 <= k <= len(answers)]
        if out_of_range:
            add(n, row, f"correct answer number {out_of_range[0]} has no answer")
        if kind == "single" and len(keys) != 1:
            add(n, row, "a single-answer question needs exactly one correct answer number")
        if kind == "single" and len(answers) < 2:
            add(n, row, "a single-answer question needs at least two answers")
        if kind == "multi" and len(keys) < 2:
            add(n, row, "a multi-answer question needs at least two correct answer numbers, in quotes, e.g. \"1,3\"")
        if kind == "truefalse" and ([a.lower() for a in answers] != ["true", "false"] or len(keys) != 1):
            add(n, row, "a true/false question needs the answers True and False and one correct number")
        if kind == "order" and (correct or len(answers) < 2):
            add(n, row, "an ordering question lists the steps in the right order and leaves correct blank")
        if kind in ("text", "number") and correct:
            add(n, row, f"a {kind} question keeps its accepted answers in the answer columns and leaves correct blank")
        if kind in ("text", "number") and not any(a.strip() for a in answers):
            add(n, row, f"a {kind} question needs at least one accepted answer")
        if kind == "number":
            for a in answers:
                if a.strip() and not re.fullmatch(r"-?\d+(\.\d+)?", a.strip()):
                    add(n, row, f"the number answer '{a}' is not a number")
    bank.problems = problems
    return problems


def compare(before, after):
    """Field-by-field differences between two banks (comments, header and every cell)."""
    diffs = []
    if before.comments != after.comments:
        diffs.append("template comment lines changed")
    if before.header != after.header:
        diffs.append("columns changed")
    if len(before.rows) != len(after.rows):
        diffs.append(f"question count changed: {len(before.rows)} → {len(after.rows)}")
    for n, (a, b) in enumerate(zip(before.rows, after.rows), 1):
        for col in before.header:
            if a.get(col, "") != b.get(col, ""):
                diffs.append(f"question {n}, {col}: {a.get(col, '')!r} → {b.get(col, '')!r}")
    return diffs


def row_text(bank, n):
    """One question as a single CSV line (with the header), for a targeted repair."""
    out = io.StringIO(newline="")
    w = csv.writer(out, lineterminator="\n")
    w.writerow(bank.header)
    w.writerow([bank.rows[n - 1].get(c, "") for c in bank.header])
    return out.getvalue()


def merge_row(bank, n, fixed_csv):
    """
    Put a repaired question back in place (locally) and check the whole bank again.
    Only question n may change: every other question is kept exactly.
    Returns (new bank, problems in the whole bank).
    """
    text = fixed_csv.strip()
    text = re.sub(r"^```\w*\n|\n```$", "", text).strip()  # a model may wrap it in a code fence
    lines = list(csv.reader(io.StringIO(text, newline="")))
    lines = [ln for ln in lines if ln and ln != bank.header]
    if len(lines) != 1 or len(lines[0]) != len(bank.header):
        raise ValueError("The repair must be exactly one CSV row with the same columns.")
    new_rows = [dict(r) for r in bank.rows]
    new_rows[n - 1] = dict(zip(bank.header, lines[0]))
    merged = Bank(comments=list(bank.comments), header=list(bank.header), rows=new_rows, bom=bank.bom,
                  newline=bank.newline, final_newline=bank.final_newline)
    changed = {d.split(",")[0] for d in compare(bank, merged)}
    if changed - {f"question {n}"}:
        raise ValueError("The repair changed something outside the question being repaired.")
    return merged, check(merged)


# ---------------------------------------------------------------- benchmark helpers

def from_records(records, header, comments=(), newline="\r\n", bom=True):
    """Approved questions that already have separate fields → a ClassRoar CSV (bytes). No model."""
    rows = [{c: "" if r.get(c) is None else str(r.get(c)) for c in header} for r in records]
    return write(Bank(comments=list(comments), header=list(header), rows=rows, bom=bom, newline=newline,
                      final_newline=False))


def local_convert(item):
    """The local Python route for the benchmark: returns the CSV and zero cost."""
    data = item["records"]
    csv_bytes = from_records(data["questions"], data["header"], data.get("comments", []))
    return {"text": csv_bytes.decode("utf-8"), "cost_usd": 0.0, "model": None}


def strip_fence(text):
    t = text.strip().lstrip("﻿")
    m = re.search(r"```(?:csv)?\n(.*?)```", t, re.DOTALL)
    return m.group(1) if m else t


def check_answer(text, reference=None):
    """Benchmark check: the answer is a valid ClassRoar CSV and, when given, keeps every field of the reference."""
    try:
        bank = read(strip_fence(text))
    except (ValueError, csv.Error) as err:
        return False, f"not a readable ClassRoar CSV: {err}"
    problems = check(bank)
    if problems:
        first = problems[0]
        return False, f"{len(problems)} problem(s), first: question {first['question']}: {first['problem']}"
    if reference is not None:
        diffs = compare(read(reference), bank)
        if diffs:
            return False, f"{len(diffs)} difference(s) from the approved questions, first: {diffs[0]}"
    return True, f"{len(bank.rows)} questions valid and preserved"


def check_generated(text, count=None, options=4):
    """Benchmark check for generated questions: a valid ClassRoar CSV with the asked number of
    single-answer questions, each with `options` distinct answers and one correct number.
    Whether the questions are good is for a person to judge (see the blind review sheet)."""
    try:
        bank = read(strip_fence(text))
    except (ValueError, csv.Error) as err:
        return False, f"not a readable ClassRoar CSV: {err}"
    problems = check(bank)
    if problems:
        first = problems[0]
        return False, f"{len(problems)} problem(s), first: question {first['question']}: {first['problem']}"
    if count is not None and len(bank.rows) != int(count):
        return False, f"{len(bank.rows)} question(s), but {count} were asked for"
    for n, row in enumerate(bank.rows, 1):
        if row.get("type") != "single":
            return False, f"question {n} is '{row.get('type')}', not a single-answer question"
        if len(bank.answers(row)) != options:
            return False, f"question {n} has {len(bank.answers(row))} answers, not {options}"
    return True, f"{len(bank.rows)} single-answer questions, {options} answers each"
