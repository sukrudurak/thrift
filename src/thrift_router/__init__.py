"""Thrift - spend tokens wisely. A money-saving Claude model router."""

__version__ = "0.2.0"

from .core import BudgetExceeded, Result, Thrift  # noqa: E402

__all__ = ["Thrift", "Result", "BudgetExceeded", "__version__"]
