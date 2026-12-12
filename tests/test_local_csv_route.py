"""The local Python route on the real Incident Management Bingo bank. Zero model calls."""

import pathlib

import pytest

from thrift_router.benchmark import example_path, load_spec, run_benchmark
from thrift_router.core import Thrift
from thrift_router.demo_client import DemoClient
from thrift_router.localtools import classroar_csv as cc

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "incident-management-bingo.csv"
RAW = FIXTURE.read_bytes()


def bank():
    return cc.read(RAW)


def test_round_trip_is_byte_for_byte_identical():
    b = bank()
    assert b.bom and b.newline == "\r\n" and not b.final_newline
    assert cc.write(b) == RAW


def test_everything_the_acceptance_check_names_is_kept():
    b = bank()
    again = cc.read(cc.write(b))
    assert again.comments == ["# ClassRoar · Quiz Bingo question bank · classroar.com/quizzes/bingo"]
    assert [r["question"] for r in again.rows] == [r["question"] for r in b.rows]        # question order
    assert [r["correct"] for r in again.rows] == [r["correct"] for r in b.rows]          # answer keys
    assert [r["explanation"] for r in again.rows] == [r["explanation"] for r in b.rows]  # explanations
    multi = [r for r in again.rows if r["type"] == "multi"]
    assert [r["correct"] for r in multi] == ["1,3", "2,4", "1,3"]                         # "1,3" stays one cell
    assert all(r["correct"] == "" for r in again.rows if r["type"] == "order")             # blank cells stay blank
    assert len(again.rows) == 30 and cc.compare(b, again) == []


def test_the_real_bank_passes_every_check():
    assert cc.check(bank()) == []


@pytest.mark.parametrize("n, change, expected", [
    (5, {"answer_2": "Renew the expired certificate"}, "duplicate answers"),
    (11, {"correct": "1"}, "at least two correct answer numbers"),
    (6, {"correct": "1"}, "leaves correct blank"),
    (1, {"correct": "5"}, "has no answer"),
    (3, {"answer_2": "Maybe"}, "True and False"),
    (22, {"answer_1": "eighty-seven"}, "not a number"),
    (11, {"correct": "1,1"}, "listed more than once"),
    (22, {"answer_2": "eighty-seven"}, "not a number"),           # every accepted number is checked
])
def test_problems_are_found_and_named_by_question(n, change, expected):
    b = bank()
    b.rows[n - 1].update(change)
    problems = cc.check(b)
    assert any(p["question"] == n and expected in p["problem"] for p in problems), problems


def test_a_repair_changes_only_its_own_question():
    b = bank()
    b.rows[4]["answer_2"] = b.rows[4]["answer_1"]                      # question 5 now has a duplicate answer
    assert cc.check(b)[0]["question"] == 5
    fixed = cc.row_text(b, 5).replace(f',{b.rows[4]["answer_1"]},{b.rows[4]["answer_1"]},',
                                      f',{b.rows[4]["answer_1"]},Restart each user’s browser,', 1)
    merged, problems = cc.merge_row(b, 5, fixed)
    assert problems == []
    assert merged.rows[:4] == bank().rows[:4] and merged.rows[5:] == bank().rows[5:]   # the other 29 are kept
    assert cc.write(merged) == RAW


def test_a_repair_that_touches_other_questions_is_refused():
    b = bank()
    with pytest.raises(ValueError, match="exactly one CSV row"):
        cc.merge_row(b, 7, cc.row_text(b, 7) + cc.row_text(b, 8).splitlines()[1])


def test_try_once_repair_returns_control_when_the_model_reply_is_not_a_row():
    b = bank()
    b.rows[4]["answer_2"] = b.rows[4]["answer_1"]
    t = Thrift(client=DemoClient(), demo=True)
    result = t.repair(cc.row_text(b, 5), "question 5 has two duplicate answers", model="sonnet")
    with pytest.raises(ValueError):                                     # the demo reply is not a CSV row
        cc.merge_row(b, 5, result.answer)
    from thrift_router import ledger
    assert len([c for c in ledger.read_all() if c.get("kind") == "call"]) == 1     # one request, then you decide


def test_local_route_is_recommended_with_zero_model_calls(tmp_path):
    spec = load_spec(example_path("classroar-bingo"))
    report, _ = run_benchmark(spec, thrift=Thrift(client=DemoClient(), demo=True), out=tmp_path, on_event=lambda m: None)
    local = report["rows"]["local"]
    assert all(r["status"] == "verified" and r["cost_usd"] == 0.0 and r["model_calls"] == 0 for r in local)
    assert report["recommendation"]["strategy"] == "local"



@pytest.mark.parametrize("kind_row", ["text", "number"])
def test_a_question_with_no_accepted_answer_fails(kind_row):
    b = bank()
    n, row = next((i, r) for i, r in enumerate(b.rows, 1) if r["type"] == kind_row)
    for c in cc.ANSWER_COLUMNS:
        row[c] = ""
    assert any(p["question"] == n and "at least one accepted answer" in p["problem"] for p in cc.check(b))
