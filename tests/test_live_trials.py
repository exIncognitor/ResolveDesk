import pytest

from tools.compare_live_trials import compare


def report(identity, passed, *, engine="one", error=False):
    return {
        "dataset_sha256":"data", "fixture_sha256":{"a":"hash"},
        "result":{"suite_id":"suite","engine_identity":engine,"model_configuration":{"model":"flash"},
                  "sandbox":{"identity":identity},"total":1,"requested_total":1,"judge_enabled":True,
                  "results":[{"test_id":"same","metadata":{"judge_failed":error},"passed":passed,
                              "deterministic_passed":True}]},
    }


def test_at_least_once_and_every_time_have_different_denominators_from_total_trials():
    result = compare([report("r1",True), report("r2",False,error=True), report("r3",True)])
    assert (result["any_passed"],result["all_passed"],result["passed_trials"],result["errors"]) == (1,0,2,1)


def test_replaying_a_report_or_switching_engines_cannot_count_as_repeated_trials():
    with pytest.raises(ValueError,match="Duplicate"):
        compare([report("r1",True),report("r1",True)])
    with pytest.raises(ValueError,match="changed"):
        compare([report("r1",True),report("r2",True,engine="two")])
