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


def save_reading(rate_limits, source="claude-code-statusline", now=None):
    """Save the windows found in a status-line `rate_limits` object, each with the time it was seen."""
    now = now or time.time()
    data = load_readings()
    for window in WINDOWS:
        w = (rate_limits or {}).get(window)
        if isinstance(w, dict) and w.get("used_percentage") is not None:
            data[window] = {"used_percentage": float(w["used_percentage"]),
                            "resets_at": w.get("resets_at"), "observed_at": now, "source": source}
    paths.atomic_write_text(readings_path(), json.dumps(data, indent=2))
    return data


def simulate(five_hour_used=None, weekly_used=None, resets_in_minutes=60, weekly_resets_in_hours=72, now=None):
    """Write simulated readings (for testing the pause rule without a subscription). Clearly labelled."""
    now = now or time.time()
    limits = {}
    if five_hour_used is not None:
        limits["five_hour"] = {"used_percentage": five_hour_used, "resets_at": now + resets_in_minutes * 60}
    if weekly_used is not None:
        limits["seven_day"] = {"used_percentage": weekly_used, "resets_at": now + weekly_resets_in_hours * 3600}
    return save_reading(limits, source="simulated", now=now)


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
    for window in ("five_hour", "seven_day"):
        w = limits.get(window)
        if isinstance(w, dict) and w.get("used_percentage") is not None:
            data[window] = {{"used_percentage": float(w["used_percentage"]), "resets_at": w.get("resets_at"),
                            "observed_at": now, "source": "claude-code-statusline"}}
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
