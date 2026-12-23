"""Thrift - measure model spending (Claude first, OpenAI optional), test cheaper routes and keep every cost accountable."""

__version__ = "0.29.0b4"

from .accounting import BatchSubmissionUnknown, BudgetExceeded, CannotEnforceBudget  # noqa: E402
from .core import Result, Thrift  # noqa: E402

__all__ = ["Thrift", "Result", "BudgetExceeded", "CannotEnforceBudget", "BatchSubmissionUnknown", "__version__"]
