"""
paths.py - where Thrift keeps your own files.

Your learning log, model list and personal settings live in a folder in
your home directory (~/.thrift-router), so they are kept when you update
Thrift. Set the THRIFT_HOME environment variable to use another folder.
"""

import json
import os
from importlib import resources
from pathlib import Path

DATA_DIR = Path(os.environ.get("THRIFT_HOME", Path.home() / ".thrift-router"))
USER_CONFIG = DATA_DIR / "config.json"


def default_config_text():
    return resources.files("thrift_router").joinpath("config.json").read_text(encoding="utf-8")


def load_config():
    """Use your own config.json if you made one, otherwise the default."""
    if USER_CONFIG.exists():
        return json.loads(USER_CONFIG.read_text(encoding="utf-8"))
    return json.loads(default_config_text())


def init_config():
    """Copy the default settings to ~/.thrift-router/config.json so you can edit them."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if USER_CONFIG.exists():
        return f"Your settings file already exists: {USER_CONFIG}"
    USER_CONFIG.write_text(default_config_text(), encoding="utf-8")
    return f"Settings file created: {USER_CONFIG}"
