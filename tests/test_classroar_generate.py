"""ClassRoar workload B: generated questions, format checks and the blind review sheet. No model calls."""

import csv
import json

import pytest

from thrift_router import review
from thrift_router.benchmark import example_path, load_spec
from thrift_router.checks import check_classroar_mcq, PASSED, FAILED

HEADER = ("type,question,media_type,media,code_language,answer_1,answer_2,answer_3,answer_4,answer_5,answer_6,"
          "correct,explanation,time,difficulty,subject,topic")


def bank(n=3, answers=4, kind="single", correct="2"):
    rows = []
    for i in range(1, n + 1):
        opts = [f"Option {i}{c}" for c in "ABCDEF"[:answers]] + [""] * (6 - answers)
        rows.append(",".join([kind, f"Question {i}?", "none", "", "", *opts, correct, "Because.", "30",
                              "medium", "Computing", ""]))
    return "# ClassRoar · question bank · classroar.com\n" + HEADER + "\n" + "\n".join(rows) + "\n"


@pytest.mark.parametrize("text, ok, why", [
    (bank(), True, "3 single-answer"),
    (bank(n=2), False, "2 question(s), but 3"),
    (bank(answers=3), False, "3 answers, not 4"),
    (bank(kind="multi", correct='"1,2"'), False, "not a single-answer"),
    ("Sure! Here are your questions.", False, "readable"),
])
def test_generated_question_check(text, ok, why):
    status, reason = check_classroar_mcq(text, {"input": {"count": 3}}, {"options": 4})
    assert (status == PASSED) == ok and why in reason


def test_the_example_loads_with_its_passages():
    spec = load_spec(example_path("classroar-generate"))
    assert len(spec["inputs"]) == 6 and {i["level"] for i in spec["inputs"]} == {"normal", "hard"}
    assert spec["critical_checks"] == ["classroar_mcq"] and "baseline" in spec["strategies"]


def run_folder(tmp_path):
    r = {"time": "2026-12-12T07:00:00", "demo": True, "rows": {
        "haiku": [{"input": "p1", "status": "verified", "answer": bank(), "cost_usd": 0.001},
                  {"input": "p2", "status": "failed", "answer": "oops", "cost_usd": 0.001}],
        "sonnet": [{"input": "p1", "status": "verified", "answer": bank(), "cost_usd": 0.01},
                   {"input": "p2", "status": "verified", "answer": bank(), "cost_usd": 0.01}]}}
    (tmp_path / "benchmark.json").write_text(json.dumps(r))
    return tmp_path


def test_review_sheet_is_blind_and_complete(tmp_path):
    folder = run_folder(tmp_path)
    sheet, key, n = review.make_sheet(folder, seed=1)
    assert n == 9                                                   # the failed output isn't reviewed
    text = sheet.read_text()
    assert "haiku" not in text and "sonnet" not in text             # no strategy names on the sheet
    rows = list(csv.DictReader(sheet.open()))
    assert rows[0]["marked_correct"].startswith("Option") and rows[0]["verdict"] == ""
    assert set(json.loads(key.read_text())) == {r["code"] for r in rows}
    with pytest.raises(ValueError, match="already exists"):
        review.make_sheet(folder)


def fill(folder, verdict_for):
    key = json.loads((folder / "review_key.json").read_text())
    rows = list(csv.DictReader((folder / "review.csv").open()))
    for r in rows:
        r["verdict"] = verdict_for(key[r["code"]]["strategy"])
    with (folder / "review.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=review.COLUMNS)
        w.writeheader()
        w.writerows(rows)


def test_score_counts_every_cost_against_questions_accepted_without_editing(tmp_path):
    folder = run_folder(tmp_path)
    review.make_sheet(folder, seed=1)
    fill(folder, lambda s: "accept" if s == "sonnet" else "edit")
    s = review.score(folder)
    assert s["haiku"]["cost_usd"] == 0.002 and s["haiku"]["accept"] == 0
    assert s["haiku"]["cost_per_accepted_question_usd"] is None
    assert s["sonnet"]["accept"] == 6 and s["sonnet"]["cost_per_accepted_question_usd"] == pytest.approx(0.02 / 6, abs=1e-6)
    text = review.score_text(s, demo=True)
    assert "none accepted" in text and "DEMO" in text


def test_unreviewed_questions_mean_no_figure_yet(tmp_path):
    folder = run_folder(tmp_path)
    review.make_sheet(folder, seed=1)
    s = review.score(folder)
    assert s["sonnet"]["not_reviewed"] == 6 and s["sonnet"]["cost_per_accepted_question_usd"] is None


def test_cli(tmp_path, capsys):
    from thrift_router import cli
    folder = run_folder(tmp_path)
    cli.main(["benchmark", "review-sheet", str(folder)])
    assert "9 question(s) to review" in capsys.readouterr().out
    cli.main(["benchmark", "review-score", str(folder)])
    assert "cost per question accepted without editing" in capsys.readouterr().out
