"""
discovery.py - finds the newest Haiku, Sonnet, Opus and Fable models by itself.

The Claude API has a Models list. Each model says which family ("line") it
belongs to, whether it is still active and which effort levels it supports.
So when Anthropic releases a new model, this file finds it automatically.
Nobody needs to edit any model names.
"""

import json
import time
from . import paths
EFFORT_ORDER = ["low", "medium", "high", "xhigh", "max"]


def _as_dict(model):
    """Turn a model object from the SDK into a plain dictionary."""
    if isinstance(model, dict):
        return model
    for method in ("to_dict", "model_dump"):
        if hasattr(model, method):
            return getattr(model, method)()
    return dict(vars(model))


def _guess_line(model_id):
    """Backup only: used if the API did not send a 'line' value."""
    for line in ("haiku", "sonnet", "opus", "fable", "mythos"):
        if line in model_id:
            return line
    return None


def fetch_newest_models(client):
    """Ask the API for all models and keep the newest active one in each family."""
    newest = {}
    for raw in client.models.list(limit=100):
        m = _as_dict(raw)
        if m.get("lifecycle", "active") != "active":
            continue  # skip deprecated and retired models
        line = m.get("line") or _guess_line(m["id"])
        if not line:
            continue
        created = str(m.get("created_at", ""))
        if line not in newest or created > newest[line]["created_at"]:
            effort = (m.get("capabilities") or {}).get("effort") or {}
            newest[line] = {
                "id": m["id"],
                "display_name": m.get("display_name") or m["id"],
                "created_at": created,
                # the context limit, when the Models API reports one (never hard-coded)
                "max_input_tokens": m.get("max_input_tokens") or (m.get("capabilities") or {}).get("max_input_tokens"),
                "effort_supported": bool(effort.get("supported", True)),
                "effort_levels": [lvl for lvl in EFFORT_ORDER
                                  if (effort.get(lvl) or {}).get("supported", True)],
            }
    return newest


def get_models(client, cache_hours=24, force_refresh=False, cache_name="models_cache.json"):
    """Use the saved list if it is fresh, otherwise ask the API again."""
    cache_file = paths.data_dir() / cache_name
    if cache_file.exists() and not force_refresh:
        try:
            saved = json.loads(paths.read_text_shared(cache_file))
            if time.time() - saved["saved_at"] < cache_hours * 3600:
                return saved["models"]
        except (OSError, ValueError, KeyError, TypeError):
            pass  # unreadable cache: ask the API again
    models = fetch_newest_models(client)
    paths.atomic_write_text(cache_file, json.dumps({"saved_at": time.time(), "models": models}, indent=2))
    return models


def pick_effort(model_info, wanted):
    """
    Return the effort level to send. If the model does not support the level
    we want, use the closest lower level. If it has no effort setting at all,
    return None and the request is sent without it.
    """
    if not model_info.get("effort_supported"):
        return None
    levels = model_info.get("effort_levels") or EFFORT_ORDER
    if wanted in levels:
        return wanted
    lower = [lvl for lvl in EFFORT_ORDER[:EFFORT_ORDER.index(wanted)] if lvl in levels]
    return lower[-1] if lower else levels[0]
