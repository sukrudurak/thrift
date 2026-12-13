"""Opt-in OpenAI Chat Completions transport for text routes."""
import json
import math
import os
import re
import uuid
import urllib.error
import urllib.request
from types import SimpleNamespace


def configure(config, subscription=False):
    ids = config.get("codex_models", ["codex-default"]) if subscription else config.get("openai_models")
    limit = config.get("openai_max_tokens", 4000)
    if type(limit) is not int or limit <= 0:
        raise ValueError("Use a positive integer for openai_max_tokens.")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 3:
        raise ValueError("Set openai_models to one to three model IDs in escalation order.")
    prices = config["prices_usd_per_million_tokens"]
    models = {}
    for mid in ids:
        if not isinstance(mid, str) or mid in models or mid.startswith("claude") or not (
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", mid) or (subscription and mid == "codex-default")):
            raise ValueError("Use distinct OpenAI model IDs (as listed by `thrift-router providers --discover-openai`) "
                             "in openai_models.")
        models[mid] = dict(id=mid, display_name=mid, effort_supported=False,
                           effort_levels=[], max_input_tokens=None)
        if subscription:
            continue
        rate = prices.get("models", {}).get(mid, {})
        if not isinstance(rate, dict):
            raise ValueError("Each tariff must be an object.")
        for key in ("input", "output", "cache_read_multiplier"):
            value = rate.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0 or (
                    value > 1 if key == "cache_read_multiplier" else value == 0):
                raise ValueError(f"Configure a valid {key} tariff for {mid}.")
        tier = rate.get("long_context")
        if tier is not None:
            # OpenAI charges more above a context size (for example 272K input tokens for gpt-5.5)
            above = tier.get("above_input_tokens") if isinstance(tier, dict) else None
            if type(above) is not int or above <= 0:
                raise ValueError(f"Give long_context.above_input_tokens for {mid} as a whole number of tokens.")
            for key in ("input", "output"):
                value = tier.get(key)
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    raise ValueError(f"Configure a valid long_context {key} tariff for {mid}.")
            if "cache_read_multiplier" in tier and not (type(tier["cache_read_multiplier"]) in (int, float)
                                                       and 0 <= tier["cache_read_multiplier"] <= 1):
                raise ValueError(f"Configure a valid long_context cache_read_multiplier for {mid}.")
    efforts = config.get("openai_reasoning_effort") or {}
    if not isinstance(efforts, dict) or any(k not in models or v not in REASONING_EFFORTS for k, v in efforts.items()):
        raise ValueError("openai_reasoning_effort maps configured model IDs to one of: " + ", ".join(REASONING_EFFORTS))
    config["ladder"] = [dict(step=i, line=mid, effort=None, max_tokens=limit)
                        for i, mid in enumerate(ids, 1)]
    for role in ("receptionist", "summariser"):
        config[role] = dict(config[role], line=ids[0], effort=None)
    return models


def _text(content):
    if isinstance(content, str):
        return content
    if any(b["type"] != "text" for b in content):
        raise ValueError("OpenAI routes support text only.")
    return "\n".join(b["text"] for b in content)


REFUSED = {400, 401, 403, 404, 409, 413, 415, 422, 429}
NOT_RUN = {"batch_expired": "expired", "batch_cancelled": "cancelled", "batch_canceled": "cancelled"}
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")  # answers that mean the request was not processed
DEFAULT_TIMEOUT = 600  # seconds: reasoning models can think for minutes; a shorter limit turns paid work into "lost"
BATCH_MAX_REQUESTS, BATCH_MAX_BYTES = 50_000, 200 * 1024 * 1024  # OpenAI's limits for one batch input file


def _why(err):
    """The reason OpenAI gave for an error, as short text. Falls back to nothing when the body can't be read."""
    try:
        detail = json.loads(err.read().decode("utf-8", "replace")).get("error") or {}
        return " ".join(str(detail.get(k)) for k in ("code", "message") if detail.get(k))[:400] or "no reason given"
    except Exception:  # noqa: BLE001 - the reason is a courtesy; the status code decides what happens
        return "no reason given"


class Client:
    def __init__(self, key):
        self.key = key or os.environ.get("OPENAI_API_KEY")
        if not self.key:
            raise ValueError("Set OPENAI_API_KEY for the paid OpenAI backend.")
        self.messages = self
        self.batches = Batches(self)
        self.timeout = DEFAULT_TIMEOUT

    def with_options(self, timeout=None, max_retries=None, **_):
        """A copy with its own time limit (the core passes the caller's limit this way). No retries are made."""
        import copy
        c = copy.copy(self)
        if timeout:
            c.timeout = float(timeout)
        c.messages = c
        c.batches = Batches(c)
        return c

    def delete_file(self, file_id):
        return self.request("files/" + _identifier(file_id), method="DELETE")

    @staticmethod
    def payload(*, model, system, messages, max_tokens, reasoning_effort=None):
        turns = [dict(role="developer", content=_text(system))]
        turns.extend(dict(role=m["role"], content=_text(m["content"])) for m in messages)
        body = dict(model=model, messages=turns, max_completion_tokens=max_tokens, store=False)
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort  # how long a reasoning model thinks (and bills) first
        return body

    def create(self, **params):
        data = self.request("chat/completions", self.payload(**params))
        return self.parse(data, params["model"])

    def models(self):
        """Model IDs from OpenAI's Models endpoint, without the ones that can't answer text chats (embeddings,
        audio, images, moderation...). OpenAI doesn't say which of the rest support Chat Completions."""
        skip = ("embedding", "whisper", "tts", "dall-e", "image", "audio", "realtime", "moderation", "transcribe",
                "sora", "davinci", "babbage", "search")
        return sorted(m["id"] for m in self.request("models")["data"]
                      if isinstance(m.get("id"), str) and not any(s in m["id"] for s in skip))

    def request(self, path, body=None, mime="application/json", lines=False, timeout=None, method=None):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + self.key, "Content-Type": mime}
        for env, header in (("OPENAI_ORG_ID", "OpenAI-Organization"), ("OPENAI_PROJECT_ID", "OpenAI-Project")):
            if os.environ.get(env):
                headers[header] = os.environ[env]  # which organisation or project is billed (optional)
        request = urllib.request.Request("https://api.openai.com/v1/" + path, data=body, headers=headers,
                                         method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout or getattr(self, "timeout", DEFAULT_TIMEOUT)) as response:
                return [json.loads(line) for line in response if line.strip()] if lines else json.load(response)
        except urllib.error.HTTPError as err:
            err.msg = f"{err.msg}: {_why(err)}"  # OpenAI's own reason (no quota, unknown model...), never the key
            if err.code in REFUSED:  # OpenAI refused it: not processed, nothing charged
                err.status_code = err.code
            raise  # 408, 5xx and anything else after sending: the core keeps the outcome unknown

    @staticmethod
    def parse(data, model):
        """A reply in the shape Thrift's core expects. Usage is None when OpenAI's figures can't be trusted (the
        core then records the cost as unknown, never as zero). `finish` says why the answer ended; an answer
        that didn't end normally is kept as `incomplete` so routing can treat it as a failed check."""
        if not isinstance(data, dict):
            raise ValueError("OpenAI's answer was not a JSON object.")
        usage = data.get("usage")
        details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
        valid_details = details is None or isinstance(details, dict)
        details = details if isinstance(details, dict) else {}
        total = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        output = usage.get("completion_tokens") if isinstance(usage, dict) else None
        cached = details.get("cached_tokens", 0)
        # OpenAI's documentation lists cache-write prices for some models but does not name this usage field
        # yet; "cache_write_tokens" is our guess. If OpenAI reports writes under another name they are billed at
        # the plain input price here, so the cost is never under-counted, only possibly over-counted.
        written = details.get("cache_write_tokens", 0)
        counts_ok = (valid_details and all(type(n) is int and n >= 0 for n in (total, output, cached, written))
                     and cached + written <= total)
        try:
            choice = data["choices"][0]
            text = choice["message"].get("content")
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            text, finish = None, "no choices in the answer"
        complete = finish == "stop" and isinstance(text, str) and bool(text.strip())
        incomplete = None if complete else (finish if finish and finish != "stop" else "empty answer")
        rid = data.get("id") if isinstance(data.get("id"), str) else None
        return SimpleNamespace(model=model, complete=complete, incomplete=incomplete, id=rid,
                               content=[SimpleNamespace(type="text", text=text if complete else "")],
                               usage=SimpleNamespace(input_tokens=total - cached - written, output_tokens=output,
                                                     cache_read_input_tokens=cached,
                                                     cache_creation_input_tokens=written) if counts_ok else None)


def batch_prices(prices, mid):
    rate = prices["models"][mid].get("batch")
    if not isinstance(rate, dict):
        raise ValueError("OpenAI batches need explicit batch tariffs for " + mid)
    table = {"models": {mid: rate}, "_version": prices["_version"], "batch_multiplier": 1}
    configure({"openai_models": [mid], "prices_usd_per_million_tokens": table,
               "receptionist": {}, "summariser": {}})
    return table


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Invalid OpenAI identifier.")
    return value


class Batches:
    """One submission only. The core ledger holds uncertain submissions."""
    def __init__(self, client):
        self.client = client

    def create(self, requests):
        endpoint = "/v1/chat/completions"
        rows = [dict(custom_id=r["custom_id"], method="POST", url=endpoint,
                     body=self.client.payload(**r["params"])) for r in requests]
        if len(rows) > BATCH_MAX_REQUESTS:
            raise ValueError(f"OpenAI accepts at most {BATCH_MAX_REQUESTS:,} requests in one batch. Nothing was sent.")
        boundary = uuid.uuid4().hex
        payload = (f'--{boundary}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nbatch\r\n'
                   f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="batch.jsonl"\r\n'
                   'Content-Type: application/jsonl\r\n\r\n' +
                   "".join(json.dumps(r) + "\n" for r in rows) + f"\r\n--{boundary}--\r\n")
        data = payload.encode()
        if len(data) > BATCH_MAX_BYTES:
            raise ValueError("OpenAI accepts batch files of at most 200 MB. Split the batch. Nothing was sent.")
        upload = self.client.request("files", data, "multipart/form-data; boundary=" + boundary)
        result = self.client.request("batches", dict(input_file_id=upload["id"], endpoint=endpoint,
                                                     completion_window="24h"))
        return SimpleNamespace(id=_identifier(result["id"]), input_file_id=upload.get("id"))

    FINAL = ("completed", "failed", "expired", "cancelled")

    def retrieve(self, batch_id):
        data = self.client.request("batches/" + _identifier(batch_id))
        ended = data["status"] in self.FINAL
        return SimpleNamespace(processing_status="ended" if ended else data["status"], data=data,
                               final_status=data["status"] if ended else None)

    def results(self, batch_id):
        data = self.retrieve(batch_id).data
        for field in ("output_file_id", "error_file_id"):
            if not data.get(field):
                continue
            path = "files/" + _identifier(data[field]) + "/content"
            for row in self.client.request(path, lines=True):
                response = row.get("response") or {}
                body = response.get("body") or {}
                if response.get("status_code") == 200:
                    result = SimpleNamespace(type="succeeded", message=self.client.parse(body, body["model"]))
                elif response.get("status_code") in REFUSED and body.get("error") and not body.get("usage"):
                    result = SimpleNamespace(type="errored")
                elif (row.get("response") is None and isinstance(row.get("error"), dict)
                      and NOT_RUN.get(row["error"].get("code")) == data.get("status")):
                    # OpenAI lists a request it never executed with no response at all and a batch-level code
                    # ("could not be executed before the completion window expired"). Only that exact shape, on
                    # a batch that really ended that way, counts as not run; anything else stays ambiguous.
                    result = SimpleNamespace(type="errored")
                else:
                    raise ValueError("Ambiguous OpenAI batch result. Reservation remains held.")
                yield SimpleNamespace(custom_id=row["custom_id"], result=result)
