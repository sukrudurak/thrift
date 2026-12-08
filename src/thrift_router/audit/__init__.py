"""
thrift_router.audit - find where Claude tokens and money are wasted.

    thrift-router audit [PROJECT_FOLDER]

Phase 1 (this package) only reads and measures. It changes no files and no
settings in your project. Every decision it makes on its own is explained in
the report, under "Why the audit did it this way".
"""


def est_tokens(text):
    """Rough token count: about 4 characters per token for English text and code."""
    return max(0, round(len(text) / 4))


def finding(issue, where, evidence, fix, saving, score, risk, why, check=None):
    """
    One row of the report.
    score  0-100: how big the expected saving is (used for sorting)
    risk   "none", "low" or "needs a test"
    why    why the audit thinks this is a problem
    """
    return {"check": check, "issue": issue, "where": where, "evidence": evidence, "fix": fix,
            "saving": saving, "score": score, "risk": risk, "why": why}
