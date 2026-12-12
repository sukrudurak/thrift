"""Allowance forecast (6d) and plans without a five-hour window (Ultra). Zero model calls."""

import json
import subprocess
import sys
import time

from thrift_router import allowance, paths

KEEP_BOTH = {"allowance": {"keep_five_hour_percent": 25, "keep_weekly_percent": 10, "stale_after_minutes": 15}}
H = 3600


def readings(now, points, window="seven_day", resets_in=48 * H, reported=("seven_day",)):
    resets = now + resets_in
    hist = [[now - ago, used, resets] for ago, used in points]
    last = hist[-1]
    return {window: {"used_percentage": last[1], "resets_at": resets, "observed_at": last[0],
                     "source": "claude-code-statusline"},
            "history": {window: hist}, "reported": {"windows": list(reported), "observed_at": last[0]}}


def test_ultra_without_a_five_hour_window_is_not_paused_by_it():
    now = time.time()
    allowance.simulate(weekly_used=30, now=now, only_these=True)
    d = allowance.check(KEEP_BOTH, now=now + 30)
    assert not d.pause and d.windows["five_hour"]["state"] == "not reported"
    assert "not reported for your plan" in d.message()


def test_a_missing_window_still_pauses_when_nothing_says_the_plan_lacks_it():
    now = time.time()
    allowance.simulate(weekly_used=30, now=now)                      # not marked as the whole plan
    assert allowance.check(KEEP_BOTH, now=now + 30).pause


def test_the_weekly_limit_still_pauses_on_ultra():
    now = time.time()
    allowance.simulate(weekly_used=95, now=now, only_these=True)
    d = allowance.check(KEEP_BOTH, now=now + 30)
    assert d.pause and "weekly" in d.message()


def test_forecast_runs_out_before_reset():
    now = time.time()
    r = readings(now, [(6 * H, 40), (4 * H, 50), (2 * H, 60), (60, 70)])   # about 5 points an hour
    f = allowance.forecast(KEEP_BOTH, now=now, readings=r)["seven_day"]
    assert f["state"] == "runs out before reset" and 4.5 < f["pace_per_hour"] < 5.5
    assert 5 * H < f["runs_out_at"] - now < 7 * H
    text = allowance.forecast_text({"seven_day": f})
    assert "runs out around" in text and "estimate" in allowance.forecast_text({})


def test_forecast_lasts_until_reset_and_shows_when_it_reaches_what_you_keep():
    now = time.time()
    r = readings(now, [(10 * H, 20), (5 * H, 25), (60, 30)], resets_in=40 * H)
    f = allowance.forecast(KEEP_BOTH, now=now, readings=r)["seven_day"]
    assert f["state"] == "lasts until reset" and "reaches_keep_at" in f


def test_forecast_says_insufficient_data_instead_of_guessing():
    now = time.time()
    few = readings(now, [(30 * 60, 40), (60, 41)])
    assert allowance.forecast(KEEP_BOTH, now=now, readings=few)["seven_day"]["state"] == "insufficient data"
    stale = readings(now - 2 * H, [(6 * H, 40), (4 * H, 50), (2 * H, 60)])
    assert "minutes old" in allowance.forecast(KEEP_BOTH, now=now, readings=stale)["seven_day"]["why"]
    assert allowance.forecast(KEEP_BOTH, now=now, readings={})["seven_day"]["state"] == "insufficient data"


def test_forecast_marks_the_five_hour_window_as_not_reported_on_ultra():
    now = time.time()
    r = readings(now, [(6 * H, 40), (4 * H, 50), (60, 70)])
    assert allowance.forecast(KEEP_BOTH, now=now, readings=r)["five_hour"]["state"] == "not reported"


def test_wrapper_records_reported_windows_and_history():
    w = paths.data_dir() / "w.py"
    w.write_text(allowance._wrapper_text(""), encoding="utf-8")
    resets = int(time.time()) + 48 * H
    raw = json.dumps({"model": {"display_name": "Opus"},
                      "rate_limits": {"seven_day": {"used_percentage": 33, "resets_at": resets}}})
    subprocess.run([sys.executable, str(w)], input=raw, capture_output=True, text=True, encoding="utf-8")
    data = allowance.load_readings()
    assert data["reported"]["windows"] == ["seven_day"]
    assert data["history"]["seven_day"][0][1:] == [33.0, resets]
    assert not allowance.check(KEEP_BOTH).pause                       # Ultra: weekly fine, no five-hour window


def test_cli_forecast(capsys):
    from thrift_router import cli
    cli.main(["allowance", "simulate", "--weekly-used", "40", "--only-these"])
    capsys.readouterr()
    cli.main(["allowance", "forecast"])
    out = capsys.readouterr().out
    assert "Allowance forecast" in out and "Five-hour" in out and "not reported" in out
