"""
longctx.py - Long-context mode (roadmap item 14): answer a question about many files.

Three ways to read, and Thrift shows the estimate for each before it spends anything:

  long       send every file in one call: complete, but you pay for every token
  retrieve   send only the parts that best match the question (Thrift's own keyword search)
  fanout     cheap workers read the files in parts at the same time, then one model merges
             their notes into the answer

`auto` picks long when the documents are small, or when reading everything costs little more
than retrieval (reading everything can't miss a part); otherwise it picks retrieval. Force a
choice with mode="long", "retrieve" or "fanout". Model names and context limits come from the
Models API; nothing is hard-coded. Claude models only.
"""

import concurrent.futures
import math
from pathlib import Path

from .accounting import price_usage
from .playbook import _tokens

CHARS_PER_TOKEN = 4
CHUNK_TOKENS = 1500
SMALL_TOKENS = 8000          # below this, reading everything is the obvious choice
LONG_WITHIN = 1.3            # auto: read everything if it costs at most this much more than retrieval
RETRIEVE_K = 6
FANOUT_PART_TOKENS = 30000
OUTPUT_TOKENS = 1500

SYSTEM = ("Answer the question using only the documents given. Name the document for each fact you use. "
          "If the documents don't contain the answer, say so plainly.")


def est(text):
    return max(1, len(text) // CHARS_PER_TOKEN)


def load(paths_):
    """Text files only (binary files are skipped). Returns [(name, text)]."""
    out = []
    for p in paths_:
        p = Path(p)
        items = sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
        for f in items:
            raw = f.read_bytes()
            if b"\x00" in raw[:4096]:
                continue
            out.append((str(f), raw.decode("utf-8", errors="replace")))
    return out


def chunks(files, size=CHUNK_TOKENS):
    out = []
    for name, text in files:
        paras, buf, part = text.split("\n\n"), [], 1
        for para in paras:
            buf.append(para)
            if est("\n\n".join(buf)) >= size:
                out.append((f"{name} (part {part})", "\n\n".join(buf)))
                buf, part = [], part + 1
        if buf and "".join(buf).strip():
            out.append((f"{name} (part {part})" if part > 1 else name, "\n\n".join(buf)))
    return out


def rank(question, parts, k=RETRIEVE_K):
    """BM25 over the parts. Returns the best k, best first."""
    docs = [_tokens(name + " " + text) for name, text in parts]
    if not docs:
        return []
    avg = sum(map(len, docs)) / len(docs)
    q = set(_tokens(question))
    scored = []
    for (name, text), d in zip(parts, docs):
        s = 0.0
        for term in q:
            tf = d.count(term)
            if tf:
                df = sum(1 for x in docs if term in x)
                s += math.log(1 + (len(docs) - df + 0.5) / (df + 0.5)) * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / avg))
        scored.append((s, name, text))
    scored.sort(key=lambda x: -x[0])
    return [(n, t) for s, n, t in scored[:k] if s > 0] or [(n, t) for s, n, t in scored[:1]]


def _cost(t, model, input_tokens, output_tokens=OUTPUT_TOKENS):
    try:
        return price_usage({"input_tokens": input_tokens, "output_tokens": output_tokens}, model, t.prices)["cost"]
    except Exception:
        return None


def _doc_block(parts):
    return "\n\n".join(f'<document name="{n}">\n{text}\n</document>' for n, text in parts)


def plan(t, files, question, model="sonnet", worker="haiku"):
    """Estimates for each way of reading, and the one auto would pick. No model calls."""
    main = t._chosen_rung(model)["model"]
    cheap = t._chosen_rung(worker if worker in t.models else model)["model"]
    total = sum(est(text) for _, text in files) + est(question)
    picked = rank(question, chunks(files))
    retrieved = sum(est(text) for _, text in picked) + est(question)
    parts = max(1, math.ceil(total / FANOUT_PART_TOKENS))
    limit = main.get("max_input_tokens")
    p = {
        "long": {"input_tokens": total, "cost_usd": _cost(t, main, total), "calls": 1},
        "retrieve": {"input_tokens": retrieved, "cost_usd": _cost(t, main, retrieved), "calls": 1,
                     "parts": [n for n, _ in picked]},
        "fanout": {"input_tokens": total + parts * 400, "calls": parts + 1,
                   "cost_usd": _sum(_cost(t, cheap, total + parts * 400, parts * 600), _cost(t, main, parts * 600))},
        "context_limit": limit,
        "models": {"main": main["id"], "worker": cheap["id"]},
    }
    long_c, ret_c = p["long"]["cost_usd"], p["retrieve"]["cost_usd"]
    if limit and total > limit:
        choice, why = "fanout", f"the documents (~{total:,} tokens) are larger than the model's limit ({limit:,})"
    elif total <= SMALL_TOKENS:
        choice, why = "long", f"the documents are small (~{total:,} tokens), so reading everything costs little"
    elif long_c is not None and ret_c and long_c <= ret_c * LONG_WITHIN:
        choice, why = "long", "reading everything costs little more than retrieval and can't miss a part"
    else:
        choice, why = "retrieve", (f"retrieval sends ~{retrieved:,} of ~{total:,} tokens"
                                   + (f" (${ret_c:.4f} vs ${long_c:.4f})" if long_c is not None and ret_c is not None else ""))
    p["choice"], p["why"] = choice, why
    return p


def _sum(*xs):
    return None if any(x is None for x in xs) else round(sum(xs), 6)


def label(p, used):
    def one(m):
        c = p[m]["cost_usd"]
        return f"{m} ~{p[m]['input_tokens']:,} tokens" + (f" ~${c:.4f}" if c is not None else "")
    return f"📚 {used} ({p['why']}) · estimates: " + " · ".join(one(m) for m in ("long", "retrieve", "fanout"))


def run(t, files, question, mode="auto", model="sonnet", worker="haiku", max_usd=1.0, on_event=None):
    """Answer the question. Every call is reserved against max_usd first."""
    say = on_event or (lambda m: None)
    p = plan(t, files, question, model, worker)
    used = p["choice"] if mode == "auto" else mode
    if used not in ("long", "retrieve", "fanout"):
        raise ValueError("mode must be auto, long, retrieve or fanout")
    say(label(p, used))
    op = t._start_op("read", cap_usd=max_usd, mode=used)
    main = t._chosen_rung(model)
    ask = lambda rung, parts, q=question, role="answer": t._call(   # noqa: E731
        op, rung, OUTPUT_TOKENS, SYSTEM, [{"role": "user", "content": _doc_block(parts) + f"\n\nQuestion: {q}"}],
        role, rung.get("step", 1), "read")[0]
    sources = []
    if used == "long":
        try:
            answer = ask(main, files)
            sources = [n for n, _ in files]
        except Exception as err:
            if "too long" not in str(err).lower() and "too large" not in str(err).lower():
                raise
            say("The documents were too long for one call, so Thrift fell back to retrieval.")
            used = "retrieve"
            from . import ledger
            ledger.write({"kind": "op", "op_id": op.op_id, "op_kind": "read", "mode": used, "fallback": "too long"})
    if used == "retrieve":
        picked = rank(question, chunks(files))
        answer, sources = ask(main, picked), [n for n, _ in picked]
    if used == "fanout":
        cheap = t._chosen_rung(worker if worker in t.models else model)
        groups, cur, size = [], [], 0
        for part in chunks(files):
            if cur and size + est(part[1]) > FANOUT_PART_TOKENS:
                groups.append(cur)
                cur, size = [], 0
            cur.append(part)
            size += est(part[1])
        if cur:
            groups.append(cur)
        note_q = (f"Write short notes on everything in these documents that helps answer: {question}\n"
                  "Say 'nothing relevant' if nothing helps.")
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(groups))) as pool:
            notes = list(pool.map(lambda g: ask(cheap, g, note_q, "worker"), groups))
        merged = [(f"notes from part {i}", n) for i, n in enumerate(notes, 1)]
        answer = ask(main, merged, question, "merge")
        sources = [n for g in groups for n, _ in g]
    return {"answer": answer, "mode": used, "plan": p, "label": label(p, used), "sources": sources,
            "cost_usd": op.cost_known, "cost_complete": op.complete, "calls": len(op.calls)}
