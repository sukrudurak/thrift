"""Keep some allowance for me (6a) and safe resume, with SIMULATED readings. No paid calls."""

import json
import time

import pytest

from thrift_router import Thrift, allowance, paths
from thrift_router.benchmark import example_path, load_spec, run_benchmark
from thrift_router.demo_client import DemoClient

KEEP = {"allowance": {"keep_five_hour_percent": 25, "keep_weekly_percent": 10, "stale_after_minutes": 15}}


class Counting(DemoClient):
    def __init__(self):
        super().__init__()
        self.creates = 0
        create = self.messages.create

        def counted(**kwargs):
            self.creates += 1
            return create(**kwargs)

        self.messages.create = counted


def spec(n=4):
    s = load_spec(example_path("invoices"))
    s["inputs"] = s["inputs"][:n]
    s["strategies"] = ["haiku", "sonnet"]
    s["judge"] = {"enabled": False}
    return s


# ------------------------------------------------------------ the pause rule

def test_off_by_default():
    assert allowance.check(paths.load_config()).enabled is False


def test_pauses_when_remaining_is_at_or_below_what_you_keep():
    now = time.time()
    allowance.simulate(five_hour_used=78, weekly_used=39, resets_in_minutes=40, now=now)
    d = allowance.check(KEEP, now=now + 60)
    assert d.pause
    msg = d.message("Your comparison is paused after 4 of 10 examples. Your results are saved.")
    assert "Five-hour allowance: 22% remaining. Resets at" in msg
    assert "Weekly allowance: 61% remaining." in msg and "(simulated reading)" in msg
    assert "You asked Thrift to keep 25% of your five-hour allowance available." in msg
    assert msg.endswith("Your results are saved.")


def test_runs_when_both_windows_have_room():
    now = time.time()
    allowance.simulate(five_hour_used=40, weekly_used=50, now=now)
    assert allowance.check(KEEP, now=now).pause is False


def test_missing_stale_or_reset_readings_are_unknown_and_pause():
    now = time.time()
    d = allowance.check(KEEP, now=now)
    assert d.pause and d.windows["five_hour"]["state"] == "unknown"
    allowance.simulate(five_hour_used=10, weekly_used=10, now=now - 20 * 60)        # 20 minutes old
    d = allowance.check(KEEP, now=now)
    assert d.pause and "minutes old" in d.windows["five_hour"]["why"]
    allowance.simulate(five_hour_used=10, weekly_used=10, resets_in_minutes=1, now=now)
    d = allowance.check(KEEP, now=now + 120)                                          # window has reset
    assert d.pause and "reset" in d.windows["five_hour"]["why"]


def test_weekly_can_still_block_after_a_five_hour_reset():
    now = time.time()
    allowance.simulate(five_hour_used=5, weekly_used=95, now=now)
    d = allowance.check(KEEP, now=now)
    assert d.pause and "weekly allowance" in " ".join(d.reasons)


def test_keep_saves_to_your_settings_file():
    allowance.keep(five_hour=25, weekly=10)
    assert paths.load_config()["allowance"]["keep_five_hour_percent"] == 25
    with pytest.raises(ValueError):
        allowance.keep(five_hour=150)


# ------------------------------------------------------------ status-line wrapper keeps yours

def test_setup_wraps_an_existing_status_line_and_remove_restores_it(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    mine = {"statusLine": {"type": "command", "command": "echo MY-STATUS", "padding": 1}, "theme": "dark"}
    (claude / "settings.json").write_text(json.dumps(mine))
    plan = allowance.setup()
    assert plan["current_status_line"] == "echo MY-STATUS"
    new = json.loads((claude / "settings.json").read_text())
    assert "allowance_statusline.py" in new["statusLine"]["command"]
    assert new["statusLine"]["padding"] == 1 and new["theme"] == "dark"
    assert (claude / "settings.json.thrift-backup").exists()

    # run the wrapper the way Claude Code would: JSON on stdin
    import subprocess, sys
    event = {"model": {"display_name": "Opus"},
             "rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": time.time() + 3600},
                             "seven_day": {"used_percentage": 41.2, "resets_at": time.time() + 86400}}}
    out = subprocess.run([sys.executable, str(allowance.wrapper_path())], input=json.dumps(event),
                         capture_output=True, text=True, timeout=20)
    assert out.stdout.strip() == "MY-STATUS"                    # your own status line still shows
    saved = allowance.load_readings()
    assert saved["five_hour"]["used_percentage"] == 23.5 and saved["seven_day"]["source"] == "claude-code-statusline"

    assert allowance.remove()
    assert json.loads((claude / "settings.json").read_text()) == mine


def test_wrapper_never_breaks_on_missing_rate_limits(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    claude.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    allowance.setup()
    import subprocess, sys
    out = subprocess.run([sys.executable, str(allowance.wrapper_path())], input="not json",
                         capture_output=True, text=True, timeout=20)
    assert out.returncode == 0 and out.stdout == "Claude"


# ------------------------------------------------------------ benchmark: pause, resume, unknown outcomes

def test_benchmark_pauses_saves_progress_and_resumes_without_repeating_calls(tmp_path):
    out = tmp_path / "run"
    client = Counting()
    t = Thrift(client=client, demo=True, config=KEEP)
    now = time.time()
    allowance.simulate(five_hour_used=10, weekly_used=10, now=now)
    s = spec(4)

    # pause after the first input: readings change mid-run
    calls_before_pause = {}

    def events(message):
        if "1/4 inputs done" in message:
            allowance.simulate(five_hour_used=80, weekly_used=10)
            calls_before_pause["n"] = client.creates

    report, _ = run_benchmark(s, thrift=t, out=out, on_event=events, max_usd=5)
    assert report["paused"] and "Your results are saved" in report["paused"]
    assert client.creates == calls_before_pause["n"] == 2

    # still paused: resume makes no calls
    report, _ = run_benchmark(s, thrift=t, out=out, on_event=lambda m: None, resume=True, max_usd=5)
    assert report["paused"] and client.creates == 2

    # "continue this job now": runs the rest, reuses the done ones
    report, _ = run_benchmark(s, thrift=t, out=out, on_event=lambda m: None, resume=True, continue_now=True, max_usd=5)
    assert not report["paused"] and client.creates == 8
    assert all(len(rows) == 4 for rows in report["rows"].values())

    # once more: everything is done, nothing is repeated
    allowance.simulate(five_hour_used=10, weekly_used=10)
    run_benchmark(s, thrift=t, out=out, on_event=lambda m: None, resume=True, max_usd=5)
    assert client.creates == 8


def test_a_saved_run_is_never_overwritten_by_accident(tmp_path):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)
    run_benchmark(spec(1), thrift=t, out=out, on_event=lambda m: None)
    with pytest.raises(ValueError, match="--resume"):
        run_benchmark(spec(1), thrift=t, out=out, on_event=lambda m: None)
    with pytest.raises(ValueError, match="different benchmark"):
        run_benchmark(spec(2), thrift=t, out=out, on_event=lambda m: None, resume=True)
    run_benchmark(spec(1), thrift=t, out=out, on_event=lambda m: None, fresh=True)
    assert list(out.glob("progress-*.jsonl.old"))


def test_sent_but_unsaved_attempt_is_unknown_and_not_repeated_unless_asked(tmp_path):
    out = tmp_path / "run"
    s = spec(1)
    client = Counting()
    t = Thrift(client=client, demo=True)
    run_benchmark(s, thrift=t, out=out, on_event=lambda m: None)
    lines = (out / "progress.jsonl").read_text().splitlines()
    # simulate a crash: Thrift sent the sonnet request, then stopped before saving its result
    kept = [ln for ln in lines if not (json.loads(ln).get("event") in ("answered", "done")
                                       and json.loads(ln)["strategy"] == "sonnet")]
    (out / "progress.jsonl").write_text("\n".join(kept) + "\n")

    before = client.creates
    report, _ = run_benchmark(s, thrift=t, out=out, on_event=lambda m: None, resume=True)
    assert client.creates == before                                   # nothing repeated
    assert report["unknown_outcomes"] == [f"{s['inputs'][0]['id']} (sonnet)"]
    row = report["rows"]["sonnet"][0]
    assert row["cost_usd"] is None and "may have been charged" in row["problems"]

    report, _ = run_benchmark(s, thrift=t, out=out, on_event=lambda m: None, resume=True, retry_unknown=True)
    assert client.creates == before + 1 and report["unknown_outcomes"] == []


def test_earlier_spend_counts_towards_the_limit_on_resume(tmp_path):
    out = tmp_path / "run"
    t = Thrift(client=DemoClient(), demo=True)
    first, _ = run_benchmark(spec(2), thrift=t, out=out, on_event=lambda m: None)
    again, _ = run_benchmark(spec(2), thrift=t, out=out, on_event=lambda m: None, resume=True)
    assert again["earlier_spend_usd"] > 0
