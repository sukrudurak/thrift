"""
draft.py - Create a benchmark from an audit finding (roadmap item 8).

Every finding has a stable id (for example F-3a91c2d0) made from what it is and where it is, so
the same finding keeps its id from one audit to the next. `thrift-router benchmark draft ID`
turns a model-choice finding into an editable benchmark folder, offline:

  bench.json      the benchmark, with a "_draft" section that marks each field as
                  observed (read from your code), inferred (Thrift's sensible default) or
                  needs your input
  inputs.jsonl    three placeholder inputs for you to replace with real ones

A draft can't run until its placeholder inputs are replaced, so no money is spent on them.
"""

import hashlib
import json
import re
from pathlib import Path

from .. import paths

PLACEHOLDER = "REPLACE ME"
MODEL_CHOICE = 2  # audit check 2: model choice, the findings a benchmark can settle


def finding_id(f):
    """Stable across runs: the kind of check, the issue and the place (not the wording of the evidence)."""
    key = f"{f.get('check')}|{f.get('issue')}|{f.get('where')}"
    return "F-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]


def with_ids(findings):
    for f in findings:
        f.setdefault("id", finding_id(f))
    return findings


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "benchmark"


def latest_audit(project="."):
    """The newest saved audit for this project (the folder `thrift-router audit` wrote)."""
    from .report import _slug as audit_slug
    folder = paths.data_dir() / "audits" / audit_slug(str(Path(project).resolve()))
    runs = sorted(p for p in folder.glob("*/data.json")) if folder.exists() else []
    return runs[-1] if runs else None


def find(finding, data):
    matches = [f for f in with_ids(data.get("findings", [])) if f["id"].lower().startswith(finding.lower())]
    if not matches:
        raise ValueError(f"No finding {finding} in this audit. The ids are listed in the audit report.")
    if len(matches) > 1:
        raise ValueError(f"{finding} matches {len(matches)} findings; use more of the id.")
    return matches[0]


def build(f):
    """The draft benchmark for one finding. Returns (spec, inputs_lines)."""
    f = {**f, "id": f.get("id") or finding_id(f)}
    if f.get("check") != MODEL_CHOICE:
        raise ValueError(f"'{f['issue']}' is fixed by a code change, not by comparing models, so a benchmark "
                         "won't settle it. Follow its fix and next test instead.")
    fields = {}
    model = re.search(r"\bmodel ([\w.\-:/]+)", f.get("evidence", ""))
    baseline = {"model": model.group(1)} if model else {"model": "REPLACE ME: the model this step uses now"}
    fields["baseline.model"] = "observed" if model else "needs your input"
    checkable = "parsed or validated" in f.get("evidence", "")
    spec = {
        "name": f"{f['issue']} · {f['where']}",
        "instructions": "",
        "system": "",
        "inputs": "inputs.jsonl",
        "baseline": baseline,
        "strategies": ["baseline", "haiku", "sonnet", "thrift"],
        "max_tokens": 1000,
        "checks": ["json"] if checkable else [],
        "required_checks": ["expected"],
        "critical_checks": ["expected"],
        "volume_per_month": None,
        "judge": {"enabled": False, "model": "sonnet"},
    }
    fields.update({
        "name": "inferred",
        "instructions": "needs your input: the instructions this step sends (copy them from your code)",
        "system": "needs your input: the system prompt this step uses, if any",
        "inputs": "needs your input: replace the three placeholders in inputs.jsonl with 5-10 real inputs, "
                  "each with its known right answer in \"expected\"",
        "strategies": "inferred: your current model against cheaper ones and the Thrift route",
        "max_tokens": "inferred: raise it if real answers are longer",
        "checks": ("inferred: your code parses the output, so it must be valid JSON" if checkable
                   else "inferred: add checks your code relies on (json, json_schema, must_include ...)"),
        "required_checks": "inferred: an answer counts only if it matches the known right answer",
        "critical_checks": "inferred: a wrong answer disqualifies a strategy; remove it if some mistakes are fine",
        "volume_per_month": "needs your input: " + (f.get("missing") if f.get("missing") not in (None, "-")
                                                     else "how many times a month this step runs"),
        "judge": "inferred: off, because your inputs have known answers",
    })
    spec["_draft"] = {"finding": f["id"], "where": f["where"], "issue": f["issue"], "fields": fields,
                      "how": "Fill in every field marked 'needs your input', then run: "
                             "thrift-router benchmark --spec bench.json --demo (free) and, when it looks right, "
                             "without --demo (paid, capped by --max-usd)."}
    inputs = [json.dumps({"id": f"example-{i}", "text": f"{PLACEHOLDER}: a real input for this step",
                          "expected": f"{PLACEHOLDER}: its known right answer"}) for i in (1, 2, 3)]
    return spec, inputs


def write(f, out_dir=None):
    f = {**f, "id": f.get("id") or finding_id(f)}
    spec, inputs = build(f)
    folder = Path(out_dir or f"thrift-bench-{_slug(f['issue'])}-{f['id'].lower()}")
    folder.mkdir(parents=True, exist_ok=True)
    bench = folder / "bench.json"
    if bench.exists():
        raise ValueError(f"{bench} already exists; nothing was changed. Choose another --out folder.")
    bench.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    inp = folder / "inputs.jsonl"
    if not inp.exists():
        inp.write_text("\n".join(inputs) + "\n", encoding="utf-8")
    return folder, spec


def still_placeholder(spec):
    """Inputs or fields that still hold placeholders (a draft can't run until they're filled)."""
    left = [i.get("id") for i in spec.get("inputs", [])
            if PLACEHOLDER in json.dumps(i, ensure_ascii=False)]
    baseline = json.dumps(spec.get("baseline") or {})
    return left, PLACEHOLDER in baseline


def to_text(folder, spec):
    d = spec["_draft"]
    lines = [f"📝 Benchmark draft for finding {d['finding']}: {d['issue']}", f"   {d['where']}", "",
             f"   Folder: {folder}", ""]
    marks = {"observed": "👁️ observed", "inferred": "💭 inferred", "needs": "✍️ needs your input"}
    for field, note in d["fields"].items():
        kind = "needs" if note.startswith("needs") else ("observed" if note.startswith("observed") else "inferred")
        lines.append(f"   {marks[kind]:<22} {field}")
    lines += ["", "   " + d["how"], "   Offline: nothing was sent and nothing was spent."]
    return "\n".join(lines)
