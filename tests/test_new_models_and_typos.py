"""A model launch must not stop Thrift, and a mistyped command must never reach a paid model."""

import json

import pytest

from thrift_router import cli, demo_client, discovery, modelday, paths
from thrift_router.core import Thrift


@pytest.fixture
def launch(monkeypatch):
    """Pretend Anthropic released a Sonnet that this Thrift has no price for."""
    monkeypatch.setattr(demo_client, "FAKE_MODELS",
                        [("claude-sonnet-99", "Claude Sonnet 99", "sonnet", "2099-01-01")] + demo_client.FAKE_MODELS)
    return demo_client.DemoClient()


def _priced(line):
    return next(m[0] for m in demo_client.FAKE_MODELS if m[2] == line and m[0] != "claude-sonnet-99")


def test_a_new_model_without_a_price_does_not_stop_a_strict_budget(launch):
    t = Thrift(client=launch)
    assert t.models["sonnet"]["id"] == _priced("sonnet")
    assert t.ask("What is a CSV file?").cost_usd > 0
    note = " ".join(t.notices)
    assert "Claude Sonnet 99 is out" in note and "no price" in note


def test_a_price_or_a_ceiling_switches_to_the_new_model_at_once(launch):
    price = {"input": 3, "output": 15}
    for prices in ({"models": {"claude-sonnet-99": price}}, {"ceilings": [{"match": "claude-sonnet-*", **price}]}):
        t = Thrift(client=launch, config={"prices_usd_per_million_tokens": prices})
        assert t.models["sonnet"]["id"] == "claude-sonnet-99"
        assert not any("no price" in n for n in t.notices)


def test_without_a_strict_budget_the_newest_model_is_used_as_before(launch):
    t = Thrift(client=launch, config={"budget": {"strict": False}})
    assert t.models["sonnet"]["id"] == "claude-sonnet-99"


def test_a_family_with_no_priced_model_still_explains_what_is_missing():
    catalogue = {"opus": [{"id": "claude-opus-99"}, {"id": "claude-opus-98"}]}
    models, skipped = discovery.choose(catalogue, lambda m: False)
    assert models["opus"]["id"] == "claude-opus-99" and not skipped


def test_model_day_reports_a_new_model_even_without_a_price(launch):
    modelday.check(Thrift(client=demo_client.DemoClient(), config={"budget": {"strict": False}}))
    state = json.loads((paths.data_dir() / modelday.FILE).read_text(encoding="utf-8"))
    state["known_ids"].remove("claude-sonnet-99")
    (paths.data_dir() / modelday.FILE).write_text(json.dumps(state), encoding="utf-8")
    assert [m["id"] for m in modelday.check(Thrift(client=launch))["new"]] == ["claude-sonnet-99"]


def test_a_model_list_saved_by_an_older_thrift_is_fetched_again():
    import time
    (paths.data_dir() / "models_cache.json").write_text(json.dumps({"saved_at": time.time(), "models": {}}))
    assert discovery.get_catalogue(demo_client.DemoClient())["sonnet"]


@pytest.mark.parametrize("typed, meant", [
    (["benchmrk"], "benchmark"), (["bench"], "benchmark"), (["adit"], "audit"), (["memry", "list"], "memory"), (["reprot"], None),
    (["report"], "--report"), (["dashboard"], "--web"), (["What is a CSV file?"], None), (["hello"], None),
    (["/debug", "my loop"], None), (["explain", "what", "a", "loop", "is"], None)])
def test_what_a_mistyped_command_probably_meant(typed, meant):
    assert cli._meant_command(typed) == meant


def test_every_command_is_known_to_the_typo_check():
    import inspect
    import re
    handled = set(re.findall(r'argv\[0\] == "([a-z-]+)"', inspect.getsource(cli._dispatch)))
    assert handled == set(cli.COMMANDS)


def test_a_mistyped_command_sends_nothing(monkeypatch):
    def never(*a, **k):
        raise AssertionError("a mistyped command must not start a paid client")
    monkeypatch.setattr(cli, "Thrift", never)
    with pytest.raises(SystemExit) as stop:
        cli.main(["benchmrk"])
    assert "Did you mean: thrift-router benchmark" in str(stop.value) and "Nothing was sent" in str(stop.value)


def test_a_word_after_two_dashes_is_still_a_question(capsys):
    cli.main(["--demo", "--", "report"])
    assert "Answer" in capsys.readouterr().out
