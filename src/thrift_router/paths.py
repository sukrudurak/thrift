"""
paths.py - where Thrift keeps your own files, and how settings are loaded.

Your learning log, model list, chat memory and settings live in a folder in
your home directory (~/.thrift-router), so they are kept when you update
Thrift. Set the THRIFT_HOME environment variable to use another folder.
"""

import copy
import json
import os
from importlib import resources
from pathlib import Path

DATA_DIR = Path(os.environ.get("THRIFT_HOME", Path.home() / ".thrift-router"))


def data_dir():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def set_data_dir(path):
    global DATA_DIR
    DATA_DIR = Path(path)


def user_config_file():
    return DATA_DIR / "config.json"


def default_config_text():
    return resources.files("thrift_router").joinpath("config.json").read_text(encoding="utf-8")


def deep_merge(base, extra):
    """Put the values from 'extra' on top of 'base'. Lists are replaced, not joined."""
    result = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(overrides=None):
    """Default settings, then your config.json on top, then any overrides from code."""
    config = json.loads(default_config_text())
    if user_config_file().exists():
        config = deep_merge(config, json.loads(user_config_file().read_text(encoding="utf-8")))
    if overrides:
        config = deep_merge(config, overrides)
    return config


def init_config():
    """Copy the default settings to ~/.thrift-router/config.json so you can edit them."""
    data_dir()
    if user_config_file().exists():
        return f"Your settings file already exists: {user_config_file()}"
    user_config_file().write_text(default_config_text(), encoding="utf-8")
    return f"Settings file created: {user_config_file()}"


def atomic_write_text(path, text):
    """Write a file so a reader (or another writer) never sees half of it: a unique temporary
    file in the same folder, then one atomic replace."""
    import os
    import tempfile
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        windows_retry(lambda: os.replace(tmp, path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def windows_retry(action, tries=80, wait=0.025):
    """On Windows a file that another process has open can't be replaced or read for a moment
    (PermissionError). Try again briefly; elsewhere this never happens."""
    import time
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            if os.name != "nt" or attempt == tries - 1:
                raise
            time.sleep(wait)


def read_text_shared(path):
    """Read a file that other processes replace atomically (see atomic_write_text)."""
    return windows_retry(lambda: Path(path).read_text(encoding="utf-8"))
