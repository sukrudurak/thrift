"""
allowance.py - Keep some allowance for me (Subscription Saver, roadmap 6a).

You choose how much of your five-hour and weekly Claude allowance to keep for your own
work. Before optional Thrift work (benchmarks, comparisons, batches) sends its next call,
Thrift reads the latest saved usage reading and pauses if either window is at or below
what you asked to keep.

Where readings come from
  Claude Code passes `rate_limits.five_hour` and `rate_limits.seven_day` (percentage used
  and reset time) to its status-line command. These appear only for subscribers and only
  after the first response in a session. `thrift-router allowance setup` adds a small
  wrapper around your status line that saves each reading with the time it was observed,
  and then runs your own status line exactly as before.

What this can and cannot promise
  It is a pause rule for work Thrift controls. Calls already in progress, and activity in
  another terminal, Claude chat or the mobile app, can still change your balance.
  Checking uses zero model calls. If a reading is missing or too old, the window shows
  "unknown" and optional work stays paused.
"""

import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import paths

READINGS_NAME = "allowance_readings.json"
WINDOWS = {"five_hour": "Five-hour allowance", "seven_day": "Weekly allowance"}
KEEP_KEYS = {"five_hour": "keep_five_hour_percent", "seven_day": "keep_weekly_percent"}
DEFAULTS = {"keep_five_hour_percent": None, "keep_weekly_percent": None, "stale_after_minutes": 15}


def settings(config):
    return {**DEFAULTS, **{k: v for k, v in (config.get("allowance") or {}).items() if not k.startswith("_")}}


def keep(five_hour=None, weekly=None, off=False):
    """Save how much of each window to keep, in your own settings file."""
    f = paths.user_config_file()
    data_dir = paths.data_dir()
    user = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    section = user.setdefault("allowance", {})
    if off:
        section["keep_five_hour_percent"] = section["keep_weekly_percent"] = None
    for key, value in (("keep_five_hour_percent", five_hour), ("keep_weekly_percent", weekly)):
        if value is not None:
            if not 0 <= float(value) <= 100:
                raise ValueError("Use a percentage between 0 and 100.")
            section[key] = float(value)
    f.write_text(json.dumps(user, indent=2), encoding="utf-8")
    return section


def enabled(config):
    s = settings(config)
    return s["keep_five_hour_percent"] is not None or s["keep_weekly_percent"] is not None


def readings_path():
    return paths.data_dir() / READINGS_NAME


def load_readings():
    f = readings_path()
    if not f.exists():
        return {}
    try:
        return json.loads(paths.read_text_shared(f))
    except (json.JSONDecodeError, OSError):
        return {}


def save_reading(rate_limits, source="claude-code-statusline", now=None, complete=None):
    """Save the windows found in a status-line `rate_limits` object, each with the time it was seen.
    complete: these are all the windows the account has (as in a real status-line reading)."""
    now = now or time.time()
    data = load_readings()
    complete = source != "simulated" if complete is None else complete
    seen, history = [], data.get("history") or {}
    for window in WINDOWS:
        w = (rate_limits or {}).get(window)
        if isinstance(w, dict) and w.get("used_percentage") is not None:
            data[window] = {"used_percentage": float(w["used_percentage"]),
                            "resets_at": w.get("resets_at"), "observed_at": now, "source": source}
            seen.append(window)
            points = [p for p in history.get(window, []) if p[2] == w.get("resets_at")]
            if not points or now - points[-1][0] >= 60:
                points.append([now, float(w["used_percentage"]), w.get("resets_at")])
            history[window] = points[-300:]
    data["history"] = history
    if complete and seen:
        data["reported"] = {"windows": seen, "observed_at": now}
    paths.atomic_write_text(readings_path(), json.dumps(data, indent=2))
    return data


def simulate(five_hour_used=None, weekly_used=None, resets_in_minutes=60, weekly_resets_in_hours=72, now=None,
             only_these=False):
    """Write simulated readings (for testing the pause rule without a subscription). Clearly labelled."""
    now = now or time.time()
    limits = {}
    if five_hour_used is not None:
        limits["five_hour"] = {"used_percentage": five_hour_used, "resets_at": now + resets_in_minutes * 60}
    if weekly_used is not None:
        limits["seven_day"] = {"used_percentage": weekly_used, "resets_at": now + weekly_resets_in_hours * 3600}
    return save_reading(limits, source="simulated", now=now, complete=only_these)


def clear_readings():
    readings_path().unlink(missing_ok=True)


@dataclass
class Decision:
    pause: bool
    windows: dict = field(default_factory=dict)  # window -> {state, remaining, keep, resets_at, age_minutes, source}
    reasons: list = field(default_factory=list)
    enabled: bool = True

    def message(self, progress=None):
        """The plain message shown to the person, for example when a comparison pauses."""
        lines = []
        for window, info in self.windows.items():
            name = WINDOWS[window]
            if info["state"] == "unknown":
                lines.append(f"{name}: unknown ({info['why']}).")
                continue
            if info["state"] == "not reported":
                lines.append(f"{name}: not reported for your plan, so it doesn't pause anything.")
                continue
            line = f"{name}: {info['remaining']:.0f}% remaining."
            if info.get("resets_at"):
                when = datetime.fromtimestamp(info["resets_at"])
                same_day = when.date() == datetime.now().date()
                line = line[:-1] + f". Resets at {when.strftime('%H:%M') if same_day else when.strftime('%a %d %b, %H:%M')}."
            if info.get("source") == "simulated":
                line += " (simulated reading)"
            lines.append(line)
        lines += self.reasons
        if progress:
            lines.append(progress)
        return "\n".join(lines)


def check(config, now=None, readings=None):
    """Should optional Thrift work pause now? Zero model calls."""
    s = settings(config)
    if not enabled(config):
        return Decision(pause=False, enabled=False)
    now = now or time.time()
    data = load_readings() if readings is None else readings
    stale_after = float(s["stale_after_minutes"]) * 60
    decision = Decision(pause=False)
    for window in WINDOWS:
        keep = s[KEEP_KEYS[window]]
        r = data.get(window)
        info = {"keep": keep}
        reported = data.get("reported") or {}
        fresh = now - float(reported.get("observed_at", 0)) <= stale_after
        if fresh and reported.get("windows") and window not in reported["windows"]:
            # Claude Code's latest reading had other windows but not this one: it isn't part of your plan
            # (Ultra has no five-hour window) or it has just reset. Either way it isn't a limit right now.
            info.update(state="not reported", why="Claude Code doesn't report this window for your plan right now")
            decision.windows[window] = info
            continue
        if not r:
            info.update(state="unknown", why="no reading yet: open Claude Code and send a message")
        elif r.get("resets_at") and now >= float(r["resets_at"]):
            info.update(state="unknown", why="the window has reset since the last reading")
        elif now - float(r.get("observed_at", 0)) > stale_after:
            info.update(state="unknown",
                        why=f"the last reading is {int((now - float(r['observed_at'])) // 60)} minutes old")
        else:
            info.update(state="known", remaining=max(0.0, 100.0 - float(r["used_percentage"])),
                        resets_at=r.get("resets_at"), source=r.get("source"),
                        age_minutes=round((now - float(r["observed_at"])) / 60, 1))
        decision.windows[window] = info
        if keep is None:
            continue  # you didn't ask Thrift to keep anything in this window
        if info["state"] == "unknown":
            decision.pause = True
            decision.reasons.append(f"{WINDOWS[window]} is unknown, so optional work stays paused.")
        elif info["remaining"] <= float(keep):
            decision.pause = True
            label = "five-hour" if window == "five_hour" else "weekly"
            decision.reasons.append(f"You asked Thrift to keep {float(keep):.0f}% of your {label} allowance available.")
    return decision


# ---------------------------------------------------------------- status-line wrapper

WRAPPER = '''#!/usr/bin/env python3
# Thrift status-line reader (made by `thrift-router allowance setup`).
# Saves Claude Code's rate-limit and context readings with the time they were seen, then runs
# your own status line exactly as before. If a session gets long, it adds one dismissable line.
# Remove it with `thrift-router allowance remove`.
import json, os, subprocess, sys, tempfile, time
READINGS = {readings!r}
ORIGINAL = {original!r}
SESSION_SETTINGS = {session_settings!r}
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows consoles: the warning sign must not crash
except Exception:
    pass
raw = sys.stdin.read()
warning = ""
try:
    payload = json.loads(raw) or {{}}
    limits = payload.get("rate_limits") or {{}}
    data = {{}}
    for attempt in range(80):  # Windows: the file may be being replaced for a moment
        try:
            if os.path.exists(READINGS):
                with open(READINGS, encoding="utf-8") as f:
                    data = json.load(f)
            break
        except PermissionError:
            time.sleep(0.025)
    now = time.time()
    seen = []
    history = data.get("history") or {{}}
    for window in ("five_hour", "seven_day"):
        w = limits.get(window)
        if isinstance(w, dict) and w.get("used_percentage") is not None:
            data[window] = {{"used_percentage": float(w["used_percentage"]), "resets_at": w.get("resets_at"),
                            "observed_at": now, "source": "claude-code-statusline"}}
            seen.append(window)
            points = [p for p in history.get(window, []) if p[2] == w.get("resets_at")]  # this period only
            if not points or now - points[-1][0] >= 60:  # at most one point a minute
                points.append([now, float(w["used_percentage"]), w.get("resets_at")])
            history[window] = points[-300:]
    if limits:
        data["history"] = history
        # which windows Claude Code reports for this account (Ultra, for example, may have no five-hour window)
        data["reported"] = {{"windows": seen, "observed_at": now}}
    cw = payload.get("context_window") or {{}}
    sid = payload.get("session_id")
    pct = cw.get("used_percentage")
    if pct is None and cw.get("total_input_tokens") and cw.get("context_window_size"):
        pct = cw["total_input_tokens"] * 100.0 / cw["context_window_size"]
    if sid and pct is not None:
        sessions = data.get("sessions") or {{}}
        sessions[sid] = {{"context_percent": float(pct), "transcript_path": payload.get("transcript_path"),
                         "cwd": payload.get("cwd") or (payload.get("workspace") or {{}}).get("current_dir"),
                         "observed_at": now}}
        data["sessions"] = dict(sorted(sessions.items(), key=lambda kv: -kv[1]["observed_at"])[:20])
        settings = {{}}
        try:
            with open(SESSION_SETTINGS, encoding="utf-8") as f:
                settings = json.load(f)
        except Exception:
            pass
        at = settings.get("warn_context_percent", 70)
        if at and float(pct) >= at and sid not in (settings.get("dismissed") or []):
            warning = ("\\n⚠ Long session: " + str(int(pct)) + "% of context used. Fresh start: thrift-router handover"
                       " · hide: thrift-router session dismiss")
    os.makedirs(os.path.dirname(READINGS), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="readings.", suffix=".tmp", dir=os.path.dirname(READINGS))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    for attempt in range(80):  # Windows: the file may be open in another process for a moment
        try:
            os.replace(tmp, READINGS)
            break
        except PermissionError:
            if attempt == 79:
                os.unlink(tmp)
                raise
            time.sleep(0.025)
except Exception:
    pass  # never break the status line
if ORIGINAL:
    out = subprocess.run(ORIGINAL, shell=True, input=raw, capture_output=True, text=True)
    sys.stdout.write(out.stdout.rstrip("\\n") + warning)
else:
    try:
        model = (json.loads(raw).get("model") or {{}}).get("display_name", "Claude")
    except Exception:
        model = "Claude"
    sys.stdout.write(model + warning)
'''


def claude_settings_path():
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude")) / "settings.json"


def wrapper_path():
    return paths.data_dir() / "allowance_statusline.py"


def session_settings_path():
    return paths.data_dir() / "session_warning.json"


def _wrapper_text(original):
    return WRAPPER.format(readings=str(readings_path()), original=original or "",
                          session_settings=str(session_settings_path()))


def refresh_wrapper():
    """Rewrite an installed wrapper with this version's code (your original status line is kept)."""
    saved = paths.data_dir() / "allowance_statusline_original.json"
    if not wrapper_path().exists():
        return False
    original = ((json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}).get("statusLine") or {})
    command = original.get("command") if original.get("type", "command") == "command" else None
    paths.atomic_write_text(wrapper_path(), _wrapper_text(command))
    return True


def setup_plan():
    """What `allowance setup` would change. Nothing is written."""
    f = claude_settings_path()
    current = {}
    if f.exists():
        current = json.loads(f.read_text(encoding="utf-8") or "{}")
    status = current.get("statusLine") or {}
    original = status.get("command") if status.get("type", "command") == "command" else None
    already = bool(original and str(wrapper_path()) in original)
    return {"settings_file": str(f), "current_status_line": original, "already_installed": already,
            "wrapper": str(wrapper_path())}


def setup():
    """Wrap the existing status line (never replace it). Returns the plan that was applied."""
    plan = setup_plan()
    if plan["already_installed"]:
        refresh_wrapper()  # an older Thrift may have written it: bring it up to date
        return plan
    f = Path(plan["settings_file"])
    current = json.loads(f.read_text(encoding="utf-8") or "{}") if f.exists() else {}
    original = plan["current_status_line"]
    w = wrapper_path()
    w.parent.mkdir(parents=True, exist_ok=True)
    w.write_text(_wrapper_text(original), encoding="utf-8")
    (paths.data_dir() / "allowance_statusline_original.json").write_text(
        json.dumps({"statusLine": current.get("statusLine")}, indent=2), encoding="utf-8")
    new = dict(current.get("statusLine") or {})
    new.update({"type": "command", "command": f'"{sys.executable}" "{w}"'})
    current["statusLine"] = new
    f.parent.mkdir(parents=True, exist_ok=True)
    if f.exists():
        (f.parent / "settings.json.thrift-backup").write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    f.write_text(json.dumps(current, indent=2), encoding="utf-8")
    return plan


def remove():
    """Put the original status line back."""
    saved = paths.data_dir() / "allowance_statusline_original.json"
    f = claude_settings_path()
    if not saved.exists() or not f.exists():
        return False
    current = json.loads(f.read_text(encoding="utf-8") or "{}")
    original = json.loads(saved.read_text(encoding="utf-8")).get("statusLine")
    if original:
        current["statusLine"] = original
    else:
        current.pop("statusLine", None)
    f.write_text(json.dumps(current, indent=2), encoding="utf-8")
    saved.unlink()
    wrapper_path().unlink(missing_ok=True)
    return True


# ---------------------------------------------------------------- 6d. allowance forecast

MIN_POINTS = 3
MIN_SPAN = {"five_hour": 10 * 60, "seven_day": 60 * 60}      # seconds of readings needed before forecasting
RECENT = {"five_hour": 60 * 60, "seven_day": 12 * 3600}       # the pace is taken from this recent stretch


def forecast(config=None, now=None, readings=None):
    """When each window would run out (or reach what you keep) at your recent pace. An estimate:
    it only sees the pace so far, and use on other Claude surfaces counts too. Zero model calls."""
    s = settings(config or paths.load_config())
    now = now or time.time()
    data = load_readings() if readings is None else readings
    stale_after = float(s["stale_after_minutes"]) * 60
    reported = data.get("reported") or {}
    out = {}
    for window in WINDOWS:
        r = data.get(window)
        keep = s[KEEP_KEYS[window]]
        fresh_report = now - float(reported.get("observed_at", 0)) <= stale_after
        if fresh_report and reported.get("windows") and window not in reported["windows"]:
            out[window] = {"state": "not reported", "why": "Claude Code doesn't report this window for your plan"}
            continue
        if not r:
            out[window] = {"state": "insufficient data", "why": "no readings yet"}
            continue
        if r.get("resets_at") and now >= float(r["resets_at"]):
            out[window] = {"state": "insufficient data", "why": "the window has reset since the last reading"}
            continue
        if now - float(r.get("observed_at", 0)) > stale_after:
            out[window] = {"state": "insufficient data",
                           "why": f"the last reading is {int((now - float(r['observed_at'])) // 60)} minutes old"}
            continue
        points = [p for p in (data.get("history") or {}).get(window, [])
                  if p[2] == r.get("resets_at") and p[0] >= now - RECENT[window]]
        used = float(r["used_percentage"])
        info = {"used": used, "keep": keep, "resets_at": r.get("resets_at"), "source": r.get("source"),
                "points": len(points)}
        if len(points) < MIN_POINTS or points[-1][0] - points[0][0] < MIN_SPAN[window]:
            info.update(state="insufficient data", why="not enough readings yet to see your pace")
            out[window] = info
            continue
        rate = _slope(points)  # percentage points per second
        info["pace_per_hour"] = round(rate * 3600, 2)
        if rate <= 0:
            info.update(state="steady", why="no increase in your recent readings")
            out[window] = info
            continue
        for label, limit in (("runs_out_at", 100.0), ("reaches_keep_at", 100.0 - float(keep) if keep else None)):
            if limit is not None:
                info[label] = now + max(0.0, limit - used) / rate if used < limit else now
        resets = float(r["resets_at"]) if r.get("resets_at") else None
        info["state"] = "runs out before reset" if resets and info["runs_out_at"] < resets else "lasts until reset"
        out[window] = info
    return out


def _slope(points):
    """Least-squares slope of used% over time."""
    n = len(points)
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0


def _when(ts):
    t = datetime.fromtimestamp(ts)
    return t.strftime("%H:%M") if t.date() == datetime.now().date() else t.strftime("%a %d %b, %H:%M")


def forecast_text(f):
    lines = ["🔮 Allowance forecast (an estimate at your recent pace; use in chat, desktop and other terminals "
             "counts too)"]
    for window, info in f.items():
        name = WINDOWS[window]
        if info["state"] == "not reported":
            lines.append(f"   {name}: not reported for your plan.")
            continue
        if info["state"] == "insufficient data":
            used = f" {info['used']:.0f}% used." if "used" in info else ""
            lines.append(f"   {name}:{used} Insufficient data ({info['why']}).")
            continue
        sim = " (simulated readings)" if info.get("source") == "simulated" else ""
        head = f"   {name}: {info['used']:.0f}% used, about {info['pace_per_hour']:g} points an hour{sim}."
        if info["state"] == "steady":
            lines.append(f"   {name}: {info['used']:.0f}% used, no increase recently{sim}.")
            continue
        lines.append(head)
        reset = f" Resets {_when(info['resets_at'])}." if info.get("resets_at") else ""
        if info["state"] == "runs out before reset":
            lines.append(f"      At this pace it runs out around {_when(info['runs_out_at'])}.{reset}")
        else:
            lines.append(f"      At this pace it lasts until it resets.{reset}")
        if info.get("reaches_keep_at") and info.get("resets_at") and info["reaches_keep_at"] < float(info["resets_at"]):
            lines.append(f"      It reaches the {info['keep']:.0f}% you keep around {_when(info['reaches_keep_at'])}; "
                         "optional Thrift work pauses then.")
    return "\n".join(lines)
