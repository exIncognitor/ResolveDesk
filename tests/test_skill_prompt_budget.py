import pytest

from core.skill_loader import Skill, SkillManager


def rule(name, body, agents=None):
    return Skill(name, "", body, "fixture", agents=agents or [])


def render(rules, budget, role="technical"):
    manager = SkillManager(".", max_prompt_chars=budget)
    manager._skills = rules
    return manager.prompt_for("模拟请求", role)


@pytest.mark.parametrize("budget", [0, 1, 40])
def test_tiny_budget_does_not_return_partial_policy(budget):
    assert render([rule("维修", "先取得员工确认再送修。")], budget) == ""


def test_whole_rules_and_separators_fit_exactly():
    rules = [rule("A", "开始核对"), rule("B", "核对失败则取消")]
    exact = render(rules, 1000)
    assert exact.endswith("### A\n开始核对\n\n### B\n核对失败则取消")
    assert render(rules, len(exact)) == exact
    assert render(rules, len(exact) - 1) == render(rules[:1], 1000)


def test_skip_large_rule_preserves_a_later_complete_procedure():
    short = rule("B", "收到回执后结束")
    large = rule("A", "先提交。" * 100 + "如果未获批准则取消。")
    expected = render([short], 1000)
    assert render([large, short], len(expected)) == expected


def test_role_specific_rules_require_a_matching_role():
    rules = [rule("专用", "核对支持人员工单", ["technical"]), rule("公共", "记录错误码")]
    assert "专用" in render(rules, 1000, "technical")
    for role in (None, "general"):
        assert "专用" not in render(rules, 1000, role)
        assert "公共" in render(rules, 1000, role)
