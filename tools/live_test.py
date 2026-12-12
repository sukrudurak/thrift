"""
Thrift live test (roadmap item 17). Run it on your own computer with your own API key.

    pip install -U thrift-router
    set ANTHROPIC_API_KEY=sk-ant-...          (Windows Command Prompt)
    $env:ANTHROPIC_API_KEY="sk-ant-..."       (Windows PowerShell)
    python live_test.py

Everything uses a fresh data folder (./thrift-live-test) with a strict $1.00 limit for the
whole test: Thrift refuses any call whose upper bound could go past it. Nothing here touches
your normal Thrift settings or history. At the end you get thrift-live-test/live-test-report.md:
send that file back (it holds numbers only: no key, no prompts from your own work).
"""

import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

CAP_USD = 1.00
HOME = Path("thrift-live-test").resolve()
os.environ["THRIFT_HOME"] = str(HOME)
HOME.mkdir(exist_ok=True)

from thrift_router import Thrift, __version__, ledger  # noqa: E402
from thrift_router.accounting import exact_rate  # noqa: E402
from thrift_router.benchmark import example_path, load_spec, run_benchmark  # noqa: E402

LIMITS = {"budget": {"strict": True, "daily_usd": CAP_USD, "monthly_usd": CAP_USD, "fable_calls_per_day": 0},
          "modes": {"british": {"start_step": 1, "task_type": "writing", "checks": ["british_spelling"],
                                "required_checks": ["british_spelling"],
                                "instructions": "Write in British English."}}}
report = {"started": datetime.now().isoformat(timespec="seconds"), "thrift_version": __version__,
          "cap_usd": CAP_USD, "steps": {}}


def step(name):
    def wrap(fn):
        print(f"\n=== {name} ===")
        started = time.monotonic()
        try:
            result = fn()
            report["steps"][name] = {"ok": True, **(result or {})}
            print("   ✅ ok")
        except Exception as err:  # keep going: every step is reported
            report["steps"][name] = {"ok": False, "error": f"{type(err).__name__}: {err}",
                                     "trace": traceback.format_exc()[-1500:]}
            print(f"   ❌ {type(err).__name__}: {err}")
        report["steps"][name]["seconds"] = round(time.monotonic() - started, 1)
        return fn
    return wrap


def spent():
    return round(sum(e.get("cost_usd") or 0 for e in ledger.read_all() if e.get("kind") == "call"), 6)


DRY_RUN = os.environ.get("THRIFT_LIVE_TEST_DRY_RUN") == "1"   # for checking this script itself: demo client, no key
if not DRY_RUN and not os.environ.get("ANTHROPIC_API_KEY"):
    sys.exit("Set ANTHROPIC_API_KEY first (see the top of this file).")

t = Thrift(config=LIMITS, demo=True) if DRY_RUN else Thrift(config=LIMITS, refresh_models=True)
report["dry_run"] = DRY_RUN


@step("1. Models found and exact tariffs")
def models():
    out = {}
    for line, m in t.models.items():
        out[line] = {"id": m["id"], "exact_tariff": exact_rate(m, t.prices) is not None,
                     "effort_levels": m.get("effort_levels")}
        print(f"   {line:<7} {m['id']:<28} exact tariff: {'yes' if out[line]['exact_tariff'] else 'NO'}")
    return {"models": out, "pricing_version": t.prices.get("_version")}


@step("2. Free token counting")
def counting():
    model = t.models.get("haiku") or next(iter(t.models.values()))
    r = t.client.messages.count_tokens(model=model["id"], system="You are concise.", messages=[{"role": "user", "content": "Hello, Thrift."}])
    print(f"   count_tokens works: {r.input_tokens} input tokens")
    return {"input_tokens": r.input_tokens, "model": model["id"]}


@step("3. Try once makes exactly one request")
def try_once():
    before = len([e for e in ledger.read_all() if e.get("kind") == "call"])
    r = t.ask("Write one short line about colour for a classroom poster.", mode="british", try_once=True,
              max_usd=0.15)
    calls = len([e for e in ledger.read_all() if e.get("kind") == "call"]) - before
    print(f"   {r.label}\n   calls: {calls} · cost: {r.cost_usd} · status: {r.status}")
    return {"calls": calls, "cost_usd": r.cost_usd, "status": r.status, "model": r.model_id,
            "next_steps": r.next_steps, "tokens": r.tokens}


@step("4. Bingo benchmark: local Python vs Haiku vs Sonnet")
def bingo():
    spec = load_spec(example_path("classroar-bingo"))
    rep, folder = run_benchmark(spec, thrift=t, max_usd=0.60, out=HOME / "bingo-benchmark", fresh=True,
                                on_event=lambda m: print("   " + m))
    rows = {s: {"accepted": v["accepted"], "attempted": v["attempted"], "cost_per_accepted_usd": v["cost_per_accepted_usd"]}
            for s, v in rep["comparison"].items()}
    problems = {s: [r.get("problems") for r in rs if r.get("problems")] for s, rs in rep["rows"].items()}
    return {"comparison": rows, "recommended": rep["recommendation"]["strategy"],
            "why": rep["recommendation"]["why"], "problems": problems, "stopped": rep.get("stopped"),
            "spent_by_strategy": {s: v["total_cost_usd"] for s, v in rep["strategies"].items()}}


@step("5. Safe resume repeats nothing")
def resume():
    before = len([e for e in ledger.read_all() if e.get("kind") == "call"])
    spec = load_spec(example_path("classroar-bingo"))
    run_benchmark(spec, thrift=t, max_usd=0.60, out=HOME / "bingo-benchmark", resume=True, on_event=lambda m: None)
    calls = len([e for e in ledger.read_all() if e.get("kind") == "call"]) - before
    print(f"   calls made on resume: {calls} (should be 0)")
    return {"calls_on_resume": calls}


@step("6. Batch (half price): submit and collect one tiny request")
def batch():
    batch_id = t.batch_submit(["Reply with the single word: ready"], step=1)
    print(f"   submitted {batch_id}; waiting up to 15 minutes")
    deadline = time.time() + 15 * 60
    while time.time() < deadline:
        status = t.batch_status(batch_id)
        if status.get("status") == "ended":
            rows = t.batch_collect(batch_id, out_dir=str(HOME / "batch"))
            return {"batch_id": batch_id, "collected": len(rows), "minutes": round((time.time() - (deadline - 900)) / 60, 1)}
        time.sleep(1 if DRY_RUN else 30)
    print(f"   still running: collect later with  thrift-router --batch-results {batch_id}")
    return {"batch_id": batch_id, "collected": 0, "note": "not finished within 15 minutes"}


report["thrift_spend_usd"] = spent()
report["finished"] = datetime.now().isoformat(timespec="seconds")
report["check_in_console"] = ("Compare thrift_spend_usd with the usage shown for this API key in the Claude Console "
                              "for today. They should match closely (Thrift prices tokens with its configured tariffs).")
(HOME / "live-test-report.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
lines = [f"# Thrift live test · {report['started']}", "", f"Thrift {__version__} · cap ${CAP_USD:.2f} · "
         f"Thrift-calculated spend **${report['thrift_spend_usd']:.4f}**", ""]
for name, r in report["steps"].items():
    lines.append(f"## {'✅' if r['ok'] else '❌'} {name}")
    lines.append("```json")
    lines.append(json.dumps({k: v for k, v in r.items() if k != "trace"}, indent=2, default=str))
    lines.append("```")
lines += ["", report["check_in_console"]]
(HOME / "live-test-report.md").write_text("\n".join(lines), encoding="utf-8")
print(f"\n💷 Thrift-calculated spend: ${report['thrift_spend_usd']:.4f} (cap ${CAP_USD:.2f})")
print(f"📄 Report: {HOME / 'live-test-report.md'}  (send this file back)")
