"""
compare.py - Phase 2 test before moving a step to a cheaper model.

    thrift-router compare --inputs inputs.jsonl --models opus,sonnet [--system prompt.txt]

Runs the same 5-10 real inputs on the current model and the cheaper one,
then (by default) asks the current model to judge whether each cheaper answer
is as good. Stops on its own before going over --max-usd and explains why.
"""

import json
import re
from pathlib import Path

from .. import discovery, ledger
from ..core import Thrift, short_name
from ..files import file_to_blocks, markdown_to_html

JUDGE_PROMPT = """You compare two answers to the same task. Answer A is from the current model and is the reference.
Decide if answer B is good enough to replace A for this task: correct, complete and in the format needed.
Small wording differences don't matter. Reply with JSON only:
{{"verdict": "PASS" or "FAIL", "reason": "max 20 words"}}

TASK:
{task}

ANSWER A:
{a}

ANSWER B:
{b}"""


def load_inputs(source, prompt=None):
    path = Path(source).expanduser()
    if path.is_dir():
        if not prompt:
            raise ValueError("With a folder, add --prompt to say what to do with each file.")
        return [{"prompt": prompt, "files": [str(f)], "name": f.name} for f in sorted(path.iterdir()) if f.is_file()]
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if path.suffix == ".jsonl":
        return [json.loads(line) for line in lines]
    return [{"prompt": line, "name": line[:40]} for line in lines]


def resolve(thrift, name):
    """'opus' -> newest Opus model; an exact model id is used as it is."""
    models = discovery.get_models(thrift.client, thrift.config["models_cache_hours"],
                                  cache_name="demo_models_cache.json" if thrift.demo else "models_cache.json")
    if name in models:
        return {**models[name], "line": name}
    for line, m in models.items():
        if m["id"] == name:
            return {**m, "line": line}
    line = next((ln for ln in ("haiku", "sonnet", "opus", "fable", "mythos") if ln in name), "sonnet")
    return {"id": name, "display_name": name, "line": line, "effort_supported": False, "effort_levels": []}


def estimate(thrift, inputs, models, system, out_tokens=1000):
    prices = thrift.config["prices_usd_per_million_tokens"]
    total = 0.0
    for item in inputs:
        tokens = (len(item.get("prompt", "")) + len(system)) // 4 + 1500 * len(item.get("files", []))
        for m in models:
            p = prices.get(m["line"]) or prices["sonnet"]
            total += tokens * p["input"] / 1e6 + out_tokens * p["output"] / 1e6
    return total


def run_compare(source, model_names, system="", prompt=None, max_usd=1.0, judge=True,
                demo=False, out=None, effort=None, on_event=print):
    thrift = Thrift(demo=demo)
    inputs = load_inputs(source, prompt)
    models = [resolve(thrift, n.strip()) for n in model_names.split(",") if n.strip()]
    if len(models) < 2:
        raise ValueError("Give at least two models, current first: --models opus,sonnet")
    est = estimate(thrift, inputs, models, system) * (1.5 if judge else 1)
    on_event(f"⚖️ {len(inputs)} input(s) × {len(models)} model(s){' + judging' if judge else ''}: "
             f"estimated ${est:.4f} (limit ${max_usd:.4f})")
    if est > max_usd:
        raise SystemExit(f"Stopped before starting: the estimate (${est:.4f}) is above --max-usd "
                         f"(${max_usd:.4f}). Use fewer inputs or raise --max-usd.")

    spent, rows = 0.0, []
    for i, item in enumerate(inputs, 1):
        if spent >= max_usd:
            on_event(f"🛑 Stopped at input {i}: the ${max_usd:.2f} limit was reached.")
            break
        blocks = []
        for f in item.get("files", []):
            blocks += file_to_blocks(f)
        content = blocks + [{"type": "text", "text": item.get("prompt", "")}]
        row = {"name": item.get("name", f"input {i}"), "prompt": item.get("prompt", "")[:300], "answers": []}
        for m in models:
            rung = {"model": m, "effort": effort or "medium"}
            text, cost, used_effort = thrift._call(rung, 4000, system or "You are a helpful assistant.",
                                                   [{"role": "user", "content": content}], "compare", 0, "compare")
            text = re.sub(r"\n?\s*CONFIDENCE:.*$", "", text).strip()
            spent += cost
            row["answers"].append({"model": short_name(m), "text": text, "cost_usd": cost})
        if item.get("expected"):
            for a in row["answers"]:
                a["has_expected"] = item["expected"].lower() in a["text"].lower()
        if judge:
            ref = row["answers"][0]
            for a in row["answers"][1:]:
                verdict_text, cost, _ = thrift._call({"model": models[0], "effort": "low"}, 300,
                                                     "You only reply with JSON.",
                                                     [{"role": "user", "content": JUDGE_PROMPT.format(
                                                         task=item.get("prompt", "")[:3000], a=ref["text"][:6000],
                                                         b=a["text"][:6000])}], "judge", 0, "compare")
                spent += cost
                try:
                    v = json.loads(re.search(r"\{.*\}", verdict_text, re.DOTALL).group(0))
                except (AttributeError, json.JSONDecodeError):
                    v = {"verdict": "?", "reason": "judge reply unclear"}
                a["verdict"], a["reason"] = v.get("verdict", "?"), v.get("reason", "")
        rows.append(row)
        on_event(f"   {i}/{len(inputs)} done (${spent:.4f} so far)")

    md = _markdown(rows, models, spent, judge)
    folder = Path(out or "thrift-compare")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "compare.md").write_text(md, encoding="utf-8")
    (folder / "compare.html").write_text(markdown_to_html(md, "Thrift model comparison"), encoding="utf-8")
    (folder / "compare.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    ledger.write({"kind": "note", "note": f"compare run on {len(rows)} inputs", "cost_usd": round(spent, 6)})
    return rows, folder, spent


def _markdown(rows, models, spent, judge):
    names = [short_name(m) for m in models]
    L = ["# ⚖️ Model comparison", "", f"Current model: **{names[0]}** · cheaper: **{', '.join(names[1:])}** · "
         f"total test cost ${spent:.4f}", ""]
    for m_i, name in enumerate(names):
        cost = sum(r["answers"][m_i]["cost_usd"] for r in rows if len(r["answers"]) > m_i)
        line = f"- **{name}**: ${cost:.4f} for {len(rows)} input(s)"
        if judge and m_i > 0:
            passed = sum(1 for r in rows if r["answers"][m_i].get("verdict") == "PASS")
            line += f" · judged as good as {names[0]} on **{passed} of {len(rows)}**"
        L.append(line)
    if judge:
        fails = [(r["name"], a["model"], a.get("reason", "")) for r in rows for a in r["answers"][1:]
                 if a.get("verdict") != "PASS"]
        L += ["", "**Recommendation:** " + ("the cheaper model matched on every input. Switching looks safe; "
                                             "keep an eye on the first real runs."
                                             if not fails else
                                             "the cheaper model missed some cases (below). Keep the current model "
                                             "for this step if any of these matter.")]
        L += [f"- ❌ {name} ({model}): {reason}" for name, model, reason in fails]
    for r in rows:
        L += ["", f"## {r['name']}", "", f"> {r['prompt']}", ""]
        for a in r["answers"]:
            tag = f" · {a['verdict']}: {a.get('reason', '')}" if a.get("verdict") else ""
            L += [f"### {a['model']} (${a['cost_usd']:.4f}){tag}", "", a["text"][:2500], ""]
    return "\n".join(L)
