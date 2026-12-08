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


def finding(issue, where, evidence, fix, saving, score, risk, why, check=None,
            confidence="medium", next_test=None, missing=None, kind="finding"):
    """
    One row of the report.
    score       0-100: how big the potential saving is (used for sorting)
    risk        risk to quality: "none", "low" or "needs a test"
    why         why the audit thinks this matters
    confidence  "high" (seen in the call itself), "medium" (followed to a constant or a
                clear pattern) or "low" (file-level clue, wrapper or variable we can't follow)
    next_test   the next concrete step that would confirm or reject the saving
    missing     runtime data the source code alone can't provide (frequency, spend, duplicates)
    kind        "finding" (a problem seen in the evidence) or "investigate" (a hypothesis worth testing)
    """
    weight = {"high": 1.0, "medium": 0.8, "low": 0.5}.get(confidence, 0.8)
    return {"check": check, "issue": issue, "where": where, "evidence": evidence, "fix": fix,
            "saving": saving, "score": round(score * weight), "risk": risk, "why": why,
            "confidence": confidence, "next_test": next_test or "-", "missing": missing or "-", "kind": kind}
