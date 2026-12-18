"""brief.py - Thrift Task Brief (capability 2).

Turns a rough request into a short, structured brief: Goal, Context, Non-goals, Constraints, Done when, a
proof command, the decisions the AI may take on its own, and blocker rules. Zero model calls: every part
comes from the request and from the project's own files, and nothing is made up. A part that can't be
filled is listed as an assumption, so the work can continue without a round of questions.

To keep it token-efficient the brief never repeats what the AI already loads (CLAUDE.md and AGENTS.md
rules): it points at those files instead. Idea from astra-task-brief (MIT, see NOTICE).
"""

import re
from pathlib import Path

from . import common, route

ASK_WORDS = re.compile(r"^\s*(please|could you|can you|would you|i want you to|i need you to|i'd like you to)\s+",
                       re.I)
CONSTRAINT = re.compile(r"\b(don't|do not|never|without|must not|only|keep|must|leave .* (alone|unchanged)|"
                        r"no new|avoid)\b", re.I)
NON_GOAL = re.compile(r"\b(not (needed|required|in scope)|out of scope|no need to|skip|later)\b", re.I)
DONE = re.compile(r"\b(should|must|so that|until|when .* (works|passes)|pass(es)?|returns?|shows?|at least|"
                  r"at most|under|below|within|faster|smaller|no (errors|failures))\b", re.I)
VAGUE = re.compile(r"\b(etc\.?|and so on|some|maybe|probably|somehow|stuff|things|nice|better|properly|"
                   r"good enough)\b", re.I)
AMBIGUOUS_NUMBER = re.compile(r"\b\d{1,3},\d{3}\b|\b\d+\.\d{3}\b")


def _sentences(text):
    parts = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    return [p.strip(" -*•\t") for p in parts if p.strip(" -*•\t")]


def related_files(project, request, limit=6):
    """Files the request names, then files whose path shares the request's words (a cheap, local match)."""
    root = Path(project)
    files = common.project_files(root, common.TEXT_EXT)
    named = []
    for token in set(re.findall(r"[\w./-]+\.\w{1,5}\b", request)):
        hit = [f for f in files if f == token or f.endswith("/" + token)]
        named += hit[:2]
    words = {w for w in re.findall(r"[a-z][a-z0-9_]{3,}", request.lower())} - {
        "this", "that", "with", "from", "into", "have", "should", "must", "when", "make", "need", "please", "file",
        "files", "test", "tests", "code", "work", "change", "add", "fix"}
    scored, skip = [], set(instruction_files(root))
    for f in files:
        name = f.lower()
        score = sum(2 if w in Path(name).stem else 1 for w in words if w in name)
        score += 1 if score and Path(f).suffix not in (".md", ".txt", ".json") else 0
        if score and f not in named and f not in skip:
            scored.append((score, f))
    scored.sort(key=lambda x: (-x[0], len(x[1])))
    return named + [f for _, f in scored[: max(0, limit - len(named))]]


def instruction_files(project):
    from . import instructions
    root = Path(project)
    return [str(p.relative_to(root)) for p in instructions.find(root) if p.is_relative_to(root)]


def build(request, project=".", proof=None, extra_context=None):
    """The brief as a dict and as Markdown. `extra_context` is a list of (label, text) from the wiki."""
    common.require("brief")
    root = common.project_root(project)
    req = (request or "").strip()
    if not req:
        raise ValueError("The request is empty.")
    sentences = _sentences(req)
    goal = ASK_WORDS.sub("", sentences[0]).rstrip(".") + "."
    goal = goal[0].upper() + goal[1:]
    if len(sentences) > 1 and len(goal) < 60 and not CONSTRAINT.search(sentences[1]) and not DONE.search(sentences[1]):
        goal = goal[:-1] + ": " + sentences[1].rstrip(".") + "."
    constraints = [s for s in sentences[1:] if CONSTRAINT.search(s) and not NON_GOAL.search(s)]
    non_goals = [s for s in sentences if NON_GOAL.search(s)]
    done = [s for s in sentences[1:] if DONE.search(s) and s not in constraints]
    errors = [ln.strip() for ln in req.splitlines() if re.search(r"(Error|Exception|Traceback|FAILED|failed:)", ln)]
    links = re.findall(r"https?://\S+", req)
    files = related_files(root, req)
    loaded = instruction_files(root)
    proof_cmd = proof or common.detect_test_command(root)
    proof_text = " ".join(proof_cmd) if isinstance(proof_cmd, list) else proof_cmd
    a = route.analyse(req, files)
    assumptions = []
    for m in AMBIGUOUS_NUMBER.findall(req):
        assumptions.append(f"'{m}' is read as a whole number with a thousands separator; say if it is a decimal.")
    if VAGUE.search(req):
        words = sorted({w.lower() for w in VAGUE.findall(req) if isinstance(w, str)})
        assumptions.append(f"Vague words ({', '.join(words)}): read in the narrowest sensible way.")
    if not done:
        done = ["It works as asked: " + goal[0].lower() + goal[1:]]
        assumptions.append("No measurable finish line was given, so 'done' is the goal plus the proof command.")
    if proof_text:
        done.append(f"`{proof_text}` passes, with no new failures.")
    else:
        assumptions.append("No test command was found: verification will be by reading the change and running it.")
    code, head = common.git(["rev-parse", "HEAD"], root)
    brief = {"id": "b-" + common.fingerprint(req, common.now())[:10], "created": common.now(), "request": req,
             "base": head.strip() if code == 0 else None,
             "goal": goal, "context": {"files": files, "errors": errors[:6], "links": links[:6],
                                       "loaded_instructions": loaded,
                                       "knowledge": [label for label, _ in (extra_context or [])]},
             "non_goals": non_goals, "constraints": constraints, "done_when": done, "proof": proof_text,
             "may_decide": ["names, small helper functions and file layout inside the files above",
                            "how to test it, as long as the proof command passes"],
             "assumptions": assumptions, "analysis": a}
    # a one-line fix gets a one-line-sized brief: the full template would cost more than it saves
    brief["markdown"] = compact(brief) if a["tier"] == "simple" and not extra_context else to_markdown(brief, extra_context)
    brief["tokens"] = common.tokens(brief["markdown"])
    d = common.state_dir(root) / "briefs"
    common.write_json(d / f"{brief['id']}.json", brief)
    common.audit(root, "brief", "built", id=brief["id"], tokens=brief["tokens"], tier=a["tier"])
    return brief


def compact(b):
    lines = [b["goal"]]
    lines += [f"Keep: {c}" for c in b["constraints"][:3]]
    if b["proof"]:
        lines.append(f"Done when `{b['proof']}` passes.")
    lines.append("Change only what this needs; say which files changed.")
    return "\n".join(lines)


def to_markdown(b, extra_context=None):
    lines = ["Goal:", b["goal"], "", "Context:"]
    if b["context"]["files"]:
        lines.append("- Files: " + ", ".join(b["context"]["files"]))
    lines += [f"- Error: {e[:200]}" for e in b["context"]["errors"]]
    lines += [f"- Link: {u}" for u in b["context"]["links"]]
    if b["context"]["loaded_instructions"]:
        lines.append("- Project rules: follow " + ", ".join(b["context"]["loaded_instructions"])
                     + " (already loaded; not repeated here)")
    for label, text in extra_context or []:
        lines.append(common.as_data(f"project knowledge: {label}", text.strip()))
    if b["non_goals"]:
        lines += ["", "Non-goals:"] + [f"- {s}" for s in b["non_goals"]]
    lines += ["", "Constraints:"]
    lines += [f"- {s}" for s in b["constraints"]]
    lines += ["- Scope: only what this brief describes; no unrelated refactors, renames or new dependencies.",
              "- You may decide: " + "; ".join(b["may_decide"]) + "."]
    lines += ["", "Done when:"] + [f"- {s}" for s in b["done_when"]]
    if b["proof"]:
        lines += ["", f"Proof command: `{b['proof']}`"]
    if b["assumptions"]:
        lines += ["", "Assumptions (no need to ask):"] + [f"- {s}" for s in b["assumptions"]]
    lines += ["", "If blocked:", "- Change the approach within this scope and continue.",
              "- If only part is blocked, finish the rest and report the blocked part with its reason.",
              "- Do not deliver a different result from the one asked for without saying so.",
              "", "Report: what changed (files), the proof command's result, and anything not done."]
    return "\n".join(lines)


def load(project, brief_id):
    b = common.read_json(common.state_dir(common.project_root(project)) / "briefs" / f"{brief_id}.json")
    if not b:
        raise ValueError(f"No brief {brief_id}.")
    return b
