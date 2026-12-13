"""
accounting.py - one budget policy for every paid call.

How a paid call is made safely:
  1. Work out a defensible upper bound for its cost: the exact input size
     (from the free token-counting endpoint, or a byte count for plain text)
     priced as a cache write, plus the full permitted output (max_tokens).
  2. Reserve that amount in the ledger. This happens under a file lock, so
     two requests (threads, the web server, the CLI or other processes using
     the same data folder) can never both spend the same remaining allowance.
  3. Make the call. Afterwards replace the reservation with the real cost
     calculated from the returned usage.
  4. If the response is lost (timeout, dropped connection), the provider may
     still have charged. The reservation then stays counted and the cost is
     recorded as unknown, never as $0.

If a strict limit cannot be enforced (unknown price, unknown input size),
Thrift explains why and stops before spending.
"""

import contextlib
import json
import math
import threading
import uuid
from dataclasses import dataclass, field

from . import paths

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None


class BudgetExceeded(Exception):
    """The daily, monthly or operation limit would be exceeded by this call."""


class CannotEnforceBudget(Exception):
    """A strict limit is set, but the cost of the next call can't be bounded."""


class BatchSubmissionUnknown(Exception):
    """A batch may have been accepted, but no batch id came back. Its reservation stays held."""


class UnknownPrice(Exception):
    """No price is configured for this model family."""


class SettlementConflict(Exception):
    """A reservation was already settled differently. The first final answer stands; nothing is changed."""


FINAL = ("settled", "released", "bounded", "reconciled")  # settlement states that never change afterwards


def _money(value):
    """A dollar amount we can record: a finite number of zero or more."""
    return (not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
            and value >= 0)


# ---------------------------------------------------------------- file lock

_thread_lock = threading.RLock()
_held = threading.local()


@contextlib.contextmanager
def locked():
    """Exclusive lock on the data folder's ledger, across threads and processes."""
    if getattr(_held, "depth", 0):
        _held.depth += 1
        try:
            yield
        finally:
            _held.depth -= 1
        return
    with _thread_lock:
        path = paths.data_dir() / "ledger.lock"
        with open(path, "a+") as fh:
            if fcntl:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            elif msvcrt:
                fh.seek(0)
                while True:
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                        break
                    except OSError:
                        continue
            _held.depth = 1
            try:
                yield
            finally:
                _held.depth = 0
                if fcntl:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                elif msvcrt:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


# ---------------------------------------------------------------- prices
#
# Three kinds of rate, kept apart on purpose:
#   exact     a tariff configured for this exact model id     -> reserving and reporting
#   ceiling   an explicitly configured conservative maximum    -> reserving only (never reported as spend)
#   estimate  the price of the model's family                  -> reporting and non-strict reserving only
# A strict budget never accepts a family estimate: a newly discovered model may have a different tariff.

import fnmatch


def _version(prices):
    return prices.get("_version", "unversioned")


def _tier(rate, input_tokens):
    """Use the long-context tariff when the prompt is above its threshold."""
    tier = rate.get("long_context")
    if tier and input_tokens > tier.get("above_input_tokens", float("inf")):
        return {**rate, **{k: v for k, v in tier.items() if k != "above_input_tokens"}}, " (long-context tier)"
    return rate, ""


def exact_rate(model, prices, input_tokens=0):
    rate = (prices.get("models") or {}).get(model.get("id", ""))
    if not rate:
        return None
    rate, tier = _tier(rate, input_tokens)
    return rate, f"exact tariff for {model['id']}{tier} (prices {_version(prices)})"


def ceiling_rate(model, prices, input_tokens=0):
    for c in prices.get("ceilings") or []:
        pattern = c.get("match", "")
        if fnmatch.fnmatch(model.get("id", ""), pattern) or (c.get("line") and c["line"] == model.get("line")):
            rate, tier = _tier(c, input_tokens)
            return rate, f"configured ceiling '{pattern or c.get('line')}'{tier} (an upper bound, not the real tariff)"
    return None


def estimate_rate(model, prices, input_tokens=0):
    family = prices.get(model.get("line") or "")
    if not isinstance(family, dict) or "input" not in family:
        return None
    rate, tier = _tier(family, input_tokens)
    return rate, f"{model.get('line')} family estimate{tier} (prices {_version(prices)}; not a tariff for {model.get('id')})"


def _missing_price(model):
    return (f"No exact price is configured for model {model.get('id')}. A strict budget needs its exact tariff, or "
            "an explicit conservative ceiling. Add it to your settings under prices_usd_per_million_tokens, "
            f'for example "models": {{"{model.get("id")}": {{"input": ..., "output": ...}}}} '
            'or "ceilings": [{"match": "claude-*", "input": ..., "output": ...}].')


def reservation_rate(model, prices, strict, input_tokens=0):
    """Rate used to reserve money before a call. Returns (rate, label, kind). Raises UnknownPrice."""
    for kind, finder in (("exact", exact_rate), ("ceiling", ceiling_rate)):
        found = finder(model, prices, input_tokens)
        if found:
            return found[0], found[1], kind
    if strict:
        raise UnknownPrice(_missing_price(model))
    found = estimate_rate(model, prices, input_tokens)
    if found:
        return found[0], found[1], "estimate"
    raise UnknownPrice(_missing_price(model))


def _priced(usage, rate, prices, batch):
    per_in = rate["input"] / 1_000_000
    cost = (usage.get("input_tokens", 0) * per_in
            + usage.get("cache_creation_input_tokens", 0) * per_in * prices.get("cache_write_multiplier", 1.25)
            + usage.get("cache_read_input_tokens", 0) * per_in * rate.get("cache_read_multiplier", 0.1)
            + usage.get("output_tokens", 0) * rate["output"] / 1_000_000)
    return round(cost * (prices.get("batch_multiplier", 0.5) if batch else 1), 6)


def price_usage(usage, model, prices, batch=False):
    """
    Cost of one call from its returned usage. Returns a dictionary:
      cost      exact or estimated cost (None if only a ceiling is configured)
      kind      "exact", "estimate" or "unknown"
      source    a label for reports
      ceiling   the same usage priced at a configured ceiling (an upper bound), if any
    """
    tokens_in = sum(usage.get(k, 0) for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    out = {"cost": None, "kind": "unknown", "source": "unknown: no exact tariff or family estimate", "ceiling": None}
    c = ceiling_rate(model, prices, tokens_in)
    if c:
        out["ceiling"] = _priced(usage, c[0], prices, batch)
    for kind, finder in (("exact", exact_rate), ("estimate", estimate_rate)):
        found = finder(model, prices, tokens_in)
        if found:
            out.update(cost=_priced(usage, found[0], prices, batch), kind=kind,
                       source=("calculated: " if kind == "exact" else "estimate: ") + found[1])
            return out
    if out["ceiling"] is not None:
        out["source"] = f"unknown: only a ceiling is configured, so the real cost is at most ${out['ceiling']:.6f}"
    return out


def price_for(model, prices):
    """Kept for code written against v0.4.1: exact tariff, else family estimate. Raises UnknownPrice."""
    found = exact_rate(model, prices) or estimate_rate(model, prices)
    if not found:
        raise UnknownPrice(_missing_price(model))
    return found


def cost_from_usage(usage, model, prices, batch=False):
    """Kept for code written against v0.4.1. Returns (cost, label); raises UnknownPrice if no cost is known."""
    priced = price_usage(usage, model, prices, batch)
    if priced["cost"] is None:
        raise UnknownPrice(priced["source"])
    return priced["cost"], priced["source"]


# ---------------------------------------------------------------- upper bounds

def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return content or []


def byte_bound(system, messages):
    """
    A safe upper bound on input tokens for plain text: a token is never
    shorter than one byte. Returns None when attachments make this impossible.
    """
    total = len(str(system).encode("utf-8"))
    for m in messages:
        for b in _blocks(m.get("content")):
            if b.get("type") == "text":
                total += len(b.get("text", "").encode("utf-8"))
            else:
                return None
    return total + 64 * (len(messages) + 1)  # message framing


def input_token_bound(client, model_id, system, messages):
    """Exact count from the free count_tokens endpoint when available, else the byte bound."""
    counter = getattr(getattr(client, "messages", None), "count_tokens", None)
    if counter:
        try:
            result = counter(model=model_id, system=system, messages=messages)
            return int(getattr(result, "input_tokens", None) or result["input_tokens"]), "counted by the API"
        except Exception:
            pass
    bound = byte_bound(system, messages)
    if bound is None:
        return None, "attachments without token counting"
    return bound, "byte-count upper bound"


def cost_upper_bound(client, model, system, messages, max_tokens, prices, batch=False, strict=True):
    """
    The most one call could cost. Returns (amount, explanation, rate kind).
    Raises UnknownPrice (no rate a strict budget can rely on) or CannotEnforceBudget (input size unknown).
    """
    tokens, how = input_token_bound(client, model["id"], system, messages)
    if tokens is None:
        raise CannotEnforceBudget(
            f"The input size can't be bounded ({how}), so the cost of this call can't be capped.")
    rate, label, kind = reservation_rate(model, prices, strict, tokens)
    worst_in = max(prices.get("cache_write_multiplier", 1.25), 1.0)
    amount = tokens * rate["input"] / 1e6 * worst_in + max_tokens * rate["output"] / 1e6
    if batch:
        amount *= prices.get("batch_multiplier", 0.5)
    return round(amount, 6), f"{tokens:,} input tokens ({how}) + up to {max_tokens:,} output tokens, {label}", kind


# ---------------------------------------------------------------- operations

@dataclass
class Operation:
    """One user-level action (a request, a batch, a comparison) and all its paid calls."""
    kind: str
    op_id: str = field(default_factory=lambda: new_id("op"))
    cap_usd: float = None
    calls: list = field(default_factory=list)

    def add(self, call):
        self.calls.append(call)

    @property
    def cost_known(self):
        return round(sum(c["cost_usd"] for c in self.calls if c.get("cost_usd") is not None), 6)

    @property
    def cost_or_none(self):
        """Known cost, or None when no call of this operation has a known cost (never a misleading $0)."""
        known = [c["cost_usd"] for c in self.calls if c.get("cost_usd") is not None]
        return round(sum(known), 6) if known else None

    @property
    def complete(self):
        return all(c.get("cost_usd") is not None for c in self.calls)

    def usage_unknown(self):
        """True when any call's usage couldn't be measured: totals would look smaller than they were."""
        return any(c.get("usage_unknown") or c.get("outcome") in ("lost", "no_usage", "invalid_response")
                   for c in self.calls)

    def tokens(self):
        keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
        return {k: sum(c.get(k, 0) or 0 for c in self.calls) for k in keys}

    def by_role(self):
        out = {}
        for c in self.calls:
            r = out.setdefault(c.get("role", "?"), {"calls": 0, "cost_usd": 0.0, "unknown": 0})
            r["calls"] += 1
            if c.get("cost_usd") is None:
                r["unknown"] += 1
            else:
                r["cost_usd"] = round(r["cost_usd"] + c["cost_usd"], 6)
        return out


# ---------------------------------------------------------------- budget

class Budget:
    """Reservations against the daily, monthly and per-operation limits."""

    def __init__(self, config, ledger):
        self.cfg = config.get("budget", {})
        self.ledger = ledger

    @property
    def strict(self):
        return self.cfg.get("strict", True)

    def has_limits(self):
        return bool(self.cfg.get("daily_usd") or self.cfg.get("monthly_usd"))

    def reserve(self, op, amount, basis, allow_over=False, labels=None):
        """Reserve 'amount' for one call of 'op'. Raises BudgetExceeded. Returns the reservation id."""
        if not _money(amount):
            raise CannotEnforceBudget(f"The most this call could cost was worked out as {amount!r}, which isn't a "
                                      "usable amount, so it can't be reserved. Nothing was sent.")
        with locked():
            if not allow_over:
                spend = self.ledger.spend_summary()
                for label, limit, used in (("Today's", self.cfg.get("daily_usd"), spend["today"]),
                                           ("This month's", self.cfg.get("monthly_usd"), spend["month"])):
                    if limit and used + amount > limit + 1e-12:
                        raise BudgetExceeded(
                            f"{label} budget is ${limit:.2f}. ${used:.4f} is already spent or reserved, and the "
                            f"next call could cost up to ${amount:.4f} ({basis}). Stopped before spending.")
            if op.cap_usd is not None:
                committed = self.ledger.op_committed(op.op_id)
                if committed + amount > op.cap_usd + 1e-12:
                    raise BudgetExceeded(
                        f"This {op.kind} is limited to ${op.cap_usd:.4f}. ${committed:.4f} is spent or reserved, "
                        f"and the next call could cost up to ${amount:.4f}. Stopped before spending.")
            res_id = new_id("res")
            self.ledger.write({"kind": "reserve", "res_id": res_id, "op_id": op.op_id, "op_kind": op.kind,
                               "amount_usd": amount, "basis": basis, **(labels or {})})
            return res_id

    def settle(self, res_id, status, actual_usd=None, evidence=None):
        """status: 'settled' (real cost known), 'released' (confirmed not charged), 'bounded' (an upper bound)
        or 'unknown' (may have been charged: the reservation stays counted until it is reconciled).

        Idempotent: settling the same reservation again the same way does nothing. A different answer after a
        final one is refused (SettlementConflict) and the first stands. 'unknown' can only become final through
        reconcile(), or here with `evidence`: a reason with proof behind it (for example every batch item now
        carries its own recorded cost, or you confirmed the batch was never accepted). The evidence is recorded."""
        if status not in FINAL + ("unknown",) or status == "reconciled":
            raise ValueError(f"Unknown settlement status {status!r}.")
        if status in ("settled", "bounded") and not _money(actual_usd):
            # a cost we can't trust is never recorded as a cost: the reservation stays counted instead
            status, actual_usd = "unknown", None
        if status == "released":
            actual_usd = 0.0
        with locked():
            last = self.ledger.latest_settle(res_id)
            if last is not None:
                if last.get("status") == status and last.get("actual_usd") == actual_usd:
                    return last  # the same answer again: nothing to do
                if last.get("status") == "unknown" and status in FINAL and evidence:
                    return self.ledger.write({"kind": "settle", "res_id": res_id, "status": status,
                                              "actual_usd": actual_usd, "evidence": str(evidence), "was": "unknown"})
                if last.get("status") in FINAL or status == "unknown":
                    raise SettlementConflict(f"Reservation {res_id} is already {last.get('status')}"
                                             f"; it can't now be {status}. Nothing was changed.")
                raise SettlementConflict(f"Reservation {res_id}'s outcome is unknown. Use reconcile() with a "
                                         "reliable figure to settle it. Nothing was changed.")
            return self.ledger.write({"kind": "settle", "res_id": res_id, "status": status, "actual_usd": actual_usd})

    def reconcile(self, res_id, actual_usd, source):
        """Settle a reservation whose outcome was unknown (or interrupted) once a reliable figure is known, for
        example from the provider's usage page. Recorded with its source. Only possible once."""
        if not _money(actual_usd):
            raise ValueError("The reconciled amount must be a finite number of dollars, zero or more.")
        if not str(source or "").strip():
            raise ValueError("Say where the figure comes from (for example the provider's usage page).")
        with locked():
            reserve = next((e for e in self.ledger._raw() if e.get("kind") == "reserve" and e.get("res_id") == res_id),
                           None)
            if reserve is None:
                raise ValueError(f"No reservation {res_id} in this ledger.")
            last = self.ledger.latest_settle(res_id)
            if (last is not None and last.get("status") == "reconciled"
                    and last.get("actual_usd") == round(float(actual_usd), 6)
                    and last.get("source") == str(source).strip()):
                return last
            if last is not None and last.get("status") != "unknown":
                raise SettlementConflict(f"Reservation {res_id} is already {last.get('status')}; only an unknown "
                                         "outcome can be reconciled. Nothing was changed.")
            return self.ledger.write({"kind": "settle", "res_id": res_id, "status": "reconciled",
                                      "actual_usd": round(float(actual_usd), 6), "source": str(source).strip(),
                                      "was": last.get("status") if last else "in flight"})


USAGE_FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def trusted_usage(raw):
    """Token counts we can bill from, or None. Input and output must be whole numbers of zero or more; the cache
    counts may be absent (0) but, when present, must be valid too. Missing or malformed usage is never zero."""
    if raw is None:
        return None
    out = {}
    for k in USAGE_FIELDS:
        v = raw.get(k) if isinstance(raw, dict) else getattr(raw, k, None)
        if v is None and k.startswith("cache_"):
            v = 0
        if isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return None
        out[k] = v
    return out


def describe_cost(amount, complete=True):
    """Show money honestly: an unknown amount is never shown as $0."""
    if amount is None:
        return "unknown"
    text = f"${amount:.4f}"
    return text if complete else f"at least {text} (some costs unknown)"


def dumps(obj):
    return json.dumps(obj, default=str)

