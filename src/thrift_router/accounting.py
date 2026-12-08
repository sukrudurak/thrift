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


class UnknownPrice(Exception):
    """No price is configured for this model family."""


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

def price_for(model, prices):
    """
    Return (price dict, label). A price for the exact model id wins, then the
    model's family. Raises UnknownPrice when neither exists.
    """
    exact = (prices.get("models") or {}).get(model.get("id", ""))
    if exact:
        return exact, f"exact price for {model['id']} ({prices.get('_version', 'unversioned')})"
    family = prices.get(model.get("line") or "")
    if family:
        return family, f"{model.get('line')} family price ({prices.get('_version', 'unversioned')})"
    raise UnknownPrice(f"No price is configured for {model.get('id')} (family: {model.get('line')}). "
                       "Add it under prices_usd_per_million_tokens in your settings.")


def cost_from_usage(usage, model, prices, batch=False):
    """Calculated API cost in USD from the token counts the API returned."""
    p, label = price_for(model, prices)
    per_in = p["input"] / 1_000_000
    cost = (usage.get("input_tokens", 0) * per_in
            + usage.get("cache_creation_input_tokens", 0) * per_in * prices.get("cache_write_multiplier", 1.25)
            + usage.get("cache_read_input_tokens", 0) * per_in * p.get("cache_read_multiplier", 0.1)
            + usage.get("output_tokens", 0) * p["output"] / 1_000_000)
    if batch:
        cost *= prices.get("batch_multiplier", 0.5)
    return round(cost, 6), label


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


def cost_upper_bound(client, model, system, messages, max_tokens, prices, batch=False):
    """Returns (amount, explanation). Raises UnknownPrice or CannotEnforceBudget."""
    p, label = price_for(model, prices)
    tokens, how = input_token_bound(client, model["id"], system, messages)
    if tokens is None:
        raise CannotEnforceBudget(
            f"The input size can't be bounded ({how}), so the cost of this call can't be capped.")
    worst_in = max(prices.get("cache_write_multiplier", 1.25), 1.0)
    amount = tokens * p["input"] / 1e6 * worst_in + max_tokens * p["output"] / 1e6
    if batch:
        amount *= prices.get("batch_multiplier", 0.5)
    return round(amount, 6), f"{tokens:,} input tokens ({how}) + up to {max_tokens:,} output tokens, {label}"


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
    def complete(self):
        return all(c.get("cost_usd") is not None for c in self.calls)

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

    def reserve(self, op, amount, basis, allow_over=False):
        """Reserve 'amount' for one call of 'op'. Raises BudgetExceeded. Returns the reservation id."""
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
                               "amount_usd": amount, "basis": basis})
            return res_id

    def settle(self, res_id, status, actual_usd=None):
        """status: 'settled' (real cost known), 'released' (not charged) or 'unknown' (may have been charged)."""
        self.ledger.write({"kind": "settle", "res_id": res_id, "status": status, "actual_usd": actual_usd})


def describe_cost(amount, complete=True):
    """Show money honestly: an unknown amount is never shown as $0."""
    if amount is None:
        return "unknown"
    text = f"${amount:.4f}"
    return text if complete else f"at least {text} (some costs unknown)"


def dumps(obj):
    return json.dumps(obj, default=str)

