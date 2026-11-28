import pytest
from pydantic import ValidationError

from resolvedesk.eval_models import EvalDataset
from resolvedesk.fact_checks import measure_facts


C1 = "C-" + "1"*24
C2 = "C-" + "2"*24
FACT = {"id":"scope","answer_terms":["配置可能不同"],"sources":[{"document_id":"network","excerpt":"浏览器设置与后台配置可能不同"}]}
GOOD = {"citation":C1,"document_id":"network","content":"手册说明：浏览器设置与后台配置可能不同。"}
OTHER = {"citation":C2,"document_id":"network","content":"操作之前核对系统版本。"}


def test_retrieved_chunk_answer_and_citation_are_distinct_measurements():
    [result] = measure_facts([FACT],f"配置可能不同 [{C2}]。\n\n另见手册 [{C1}]。",[GOOD],[OTHER, GOOD])
    assert result["retrieved"] and result["cited"] and result["mentioned"] and not result["grounded"]
    [correct] = measure_facts([FACT],f"后台与浏览器的配置可能不同 [{C2}] [{C1}]",[],[OTHER, GOOD])
    assert correct["grounded"] and not correct["retrieved"]
    proof = correct["cited"][0]
    assert GOOD["content"][proof["start"]:proof["end"]] == FACT["sources"][0]["excerpt"]


def test_invisible_or_same_title_wrong_version_excerpts_cannot_support_an_answer():
    for cited in ([],[OTHER], [GOOD | {"document_id":"obsolete"}]):
        [row] = measure_facts([FACT],f"配置可能不同 [{C1}]",[GOOD],cited)
        assert not row["grounded"]


@pytest.mark.parametrize("turn",[
    {"confirm_before":True}, {"draft_fields":{"resource_id":None}},
    {"draft_absent":True,"draft_fields":{"workflow":"device_repair"}},
    {"facts":[FACT,FACT]}, {"facts":[FACT | {"answer_terms":[" "]}]},
])
def test_invalid_turn_expectations_do_not_start_a_run(turn):
    with pytest.raises(ValidationError):
        EvalDataset.model_validate({"dialog_cases":[{"turns":[{"message":"q",**turn}]}]})


def test_typed_revisions_require_existing_consent_and_an_explicit_same_workflow_edit():
    from resolvedesk.task_contract import update

    prior = {"consent": True, "workflow": "access_request"}
    def revise(previous, message):
        return update(previous, message, "account_access", 2, reset=True)

    assert revise(prior, "改为 docs-support，只读三天。")["workflow"] == "access_request"
    for previous, message in [
        ({}, "改为 docs-support"), (prior, "改成 LT-3001"), (prior, "改成 docs-support 可以吗？"),
        (prior, "如果改为 docs-support 的话"), (prior, "同事说改为 docs-support"),
    ]:
        assert not revise(previous, message)["consent"]


def test_seat_request_names_an_edition_without_inventing_a_version_requirement():
    from resolvedesk.task_contract import update, missing_slots

    task = update({}, "我需要 IntelliJ IDEA Ultimate 商业席位做开发，期限未定。", "software_license", 1)
    assert task["consent"] and task["workflow"] == "license_request"
    assert missing_slots(task, {"software":["IntelliJ IDEA Ultimate"]}) == ["使用天数"]
    for text in ["我需要 IntelliJ IDEA Ultimate 商业席位吗？", "我需要了解商业席位流程", "同事说我需要 IDEA 席位"]:
        assert not update({}, text, "software_license", 1)["consent"]


def test_named_manual_explanation_may_pass_read_only_route():
    from resolvedesk.diagnostic_retrieval import may_probe_route, names_manual

    route = {"intent":"general", "fine_intent":"unknown"}
    for question in ["根据 Python 手册，解释器在哪？", "参考 WinHTTP 原文，浏览器正常能说明后台正常吗？"]:
        assert may_probe_route(route, {}, question)
        assert not may_probe_route(route, {"consent": True}, question)
    assert not may_probe_route(route, {}, "请解释年假的政策")
    assert may_probe_route({"intent":"network_endpoint","fine_intent":"software_install"}, {}, "Python 手册里如何查目录？")
    assert names_manual("根据 WinHTTP 手册怎么查代理？", "Windows WinHTTP代理只读核对")
    assert not names_manual("根据 Windows 手册怎么查代理？", "Windows WinHTTP代理只读核对")


@pytest.mark.asyncio
async def test_inspecting_a_draft_refreshes_confirmation_and_reads_the_submitted_case(tmp_path):
    from unittest.mock import AsyncMock
    from resolvedesk.agent import DeskAgent
    from resolvedesk.retrieval import HybridKnowledge
    from resolvedesk.services import DeskServices
    from resolvedesk.store import Conflict, Store
    from test_it_execution import model_for
    from test_it_workflows import USER, ACCESS

    store = Store(tmp_path/"review.sqlite3")
    kb = HybridKnowledge(store)
    model = model_for()
    services = DeskServices(store,kb,model,mcp_configs=[])
    services.route = AsyncMock(side_effect=AssertionError("Exact state reads should bypass model routing"))
    agent = DeskAgent(store,kb,model,services)
    try:
        run,_ = store.create_run(USER,"准备申请","review-start")
        rid = run["id"]
        store.claim(USER,rid)
        store.prepare(USER,rid,ACCESS,[])
        original = store.get_run(USER,rid)["approval"]
        store.reply(USER,rid,"请核对现在的草稿内容。","review-draft")
        await agent.execute(USER,rid)
        current = store.get_run(USER,rid)
        assert current["status"] == "awaiting_confirmation" and current["draft"] == ACCESS
        assert current["approval"] != original and not store.list_tickets(USER)
        with pytest.raises(Conflict):
            store.confirm(USER,rid,original)
        ticket = store.confirm(USER,rid,current["approval"])
        store.reply(USER,rid,"不要再次提交，我只想知道刚才申请现在处于哪一步。","review-case")
        await agent.execute(USER,rid)
        result = store.get_run(USER,rid)
        assert result["status"] == "completed" and ticket["id"] in result["answer"]
        assert "待审批" in result["answer"] and len(store.list_tickets(USER)) == 1
        store.reply(USER,rid,"我已点了确认，目前已经开通了吗？","review-confirmed")
        await agent.execute(USER,rid)
        assert "pending_approval" in store.get_run(USER,rid)["answer"]
        services.route.assert_not_awaited()
    finally:
        await agent.close()
        store.close()


def test_status_question_does_not_accept_actions_or_another_ticket():
    from resolvedesk.task_contract import CASE_PROGRESS

    assert CASE_PROGRESS.fullmatch("我刚点击提交按钮，现在审批通过了吗？")
    for text in ("我点了确认，取消", "我已点了确认，怎样开通？", "工单 RD-000000000001 是什么状态？"):
        assert not CASE_PROGRESS.fullmatch(text)


@pytest.mark.asyncio
async def test_two_facts_in_one_paragraph_bind_distinct_sentences_and_keep_the_qualifier():
    import json
    from resolvedesk.diagnostic_retrieval import select_facets
    from test_agent_section_read import decision
    from test_resolvedesk import client_with

    paragraph = "使用甲命令检查代理配置。浏览器连通无法单独证明后台连通。修改配置须经管理员授权。"
    row = {"document_id":"manual","citation":C1,"content":paragraph,"title":"代理工具","start":41,
           "publication":{"metadata":{"material_type":"technical_reference"}}}
    facets = ["什么命令检查代理配置","浏览器连通说明什么"]
    model = client_with()
    async def choose(**request):
        payload = json.loads(request["messages"][0]["content"])
        term = "甲命令" if payload["问题"] == facets[0] else "无法单独证明"
        return decision(next(c["编号"] for c in payload["选项"] if term in c["原文"]))
    model.messages.create.side_effect = choose
    status,answer,items,_ = await select_facets(model,"，".join(facets),facets,row,[row],[],set())
    assert status == "completed" and answer.count(paragraph) == 1
    bindings = items[0]["facet_bindings"]
    assert [paragraph[b["start"]-41:b["end"]-41] for b in bindings] == [
        "使用甲命令检查代理配置。","浏览器连通无法单独证明后台连通。"]
