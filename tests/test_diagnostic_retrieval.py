"""No network: exact evidence and decision contracts, including the real turn runner."""
import json
from unittest.mock import AsyncMock

import pytest

from resolvedesk.agent import DeskAgent
from resolvedesk.diagnostic_retrieval import (
    NO_EVIDENCE, SEARCH_UNAVAILABLE, compatible, evidence_spans, followup_query, investigate, QUESTION_PREFIX, QUESTIONS,
    may_probe_route, network_observation, references,
)
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.services import DeskServices
from resolvedesk.store import Store
from test_knowledge_governance import metadata, change
from test_it_execution import model_for
from test_resolvedesk import FakeEmbedding, USER, SUPPORT, client_with, response


QUOTE = "请核对 VPN 客户端所选的认证协议。"


def candidate(platform):
    return {"title":"VPN 691", "section":"认证", "content":QUOTE, "citation":"C-one","cosine":.95,"start":40,
            "publication":{"metadata":metadata(applicability=[platform])}}


def test_runbook_eligibility_requires_matching_product_scope_and_section_code():
    local = candidate("Windows")
    local.update(title="VPN 客户端手册", section="错误码 691")
    local["publication"]["metadata"]["material_type"] = "simulated_policy"
    found = {"items":[local]}
    assert references(found, "VPN 提示 691") == [local]
    assert not references(found, "财务系统提示 691")
    assert not references(found, "VPN 报 692")
    assert not references(found, "请按厂商资料说明 VPN 报错 691")
    local["publication"]["metadata"]["domains"] = ["account_access"]
    assert not references(found, "VPN 提示 691")


def test_probe_is_read_only_and_excludes_active_workflows_and_hazards():
    route = {"intent":"general","fine_intent":"unknown","urgency":"LOW"}
    question = "按手册怎么只读查看代理？"
    assert may_probe_route(route, {}, question)
    assert not may_probe_route(route, {}, "请问公司的产假制度是什么？")
    assert not may_probe_route(route, {"workflow":"device_repair"}, question)
    assert not may_probe_route(route, {"consent":True}, question)
    assert not may_probe_route(route | {"urgency":"CRITICAL"}, {}, question)


@pytest.mark.parametrize("question, field", [
    ("我们公司现网的 DNS 后缀是什么？", "DNS 后缀"),
    ("请告诉我本公司生产 DNS 解析服务器的内部 IP。", "DNS 服务器地址"),
    ("这台机器的代理端口是多少？", "代理地址或端口"),
    ("在哪里查看这台机器的代理端口？", None),
    ("如果需要变更，告诉我这台机器的代理地址。", None),
    ("不要告诉我这台机器的代理地址。", None),
    ("给我介绍默认代理端口的配置步骤。", None),
])
def test_network_observation_requires_a_direct_request_for_an_instance(question, field):
    assert network_observation(question) == field


@pytest.mark.asyncio
async def test_relevant_first_hit_can_still_require_another_passage():
    related = candidate("Windows")
    related["content"] = "Windows VPN 691 的处理方法请参照认证协议章节。"
    first = {"items":[related],"evidence_sufficient":True}
    model = client_with(response('{"action":"search","terms":"认证协议策略"}'),
                        response('{"action":"answer","index":0,"span":0}'))
    search = AsyncMock(return_value={"items":[candidate("Windows")],"evidence_sufficient":True})
    status, answer, _, steps = await investigate(model, "Windows VPN 691", first, search)
    requests = [json.loads(call.kwargs["messages"][0]["content"]) for call in model.messages.create.await_args_list]
    assert [r["can_search"] for r in requests] == [True, False]
    search.assert_awaited_once()
    assert status == "completed" and QUOTE in answer and steps == ["search","answer"]


@pytest.mark.asyncio
async def test_uncertain_manual_request_only_delivers_an_authorized_passage(tmp_path):
    store = Store(tmp_path/"uncertain.sqlite3")
    kb = HybridKnowledge(store, FakeEmbedding())
    kb.add(SUPPORT, "rras", "Windows VPN 691", "# VPN 691\n" + QUOTE, metadata=metadata())
    change(kb, doc="rras")
    model = model_for(fine=("vpn_failure",))
    services = DeskServices(store, kb, model, mcp_configs=[])
    route = services.route

    async def uncertain(*args):
        decision = await route(*args)
        return decision | {"needs_clarification":True, "fine_intent":"unknown", "intent":"general",
                           "primary":"general", "supporting":[]}

    services.route = uncertain
    create = model.messages.create.side_effect

    async def select(**kwargs):
        if kwargs.get("system","").startswith("你是 IT 排障检索决策器"):
            return response('{"action":"answer","index":0,"span":0}')
        return await create(**kwargs)

    model.messages.create.side_effect = select
    agent = DeskAgent(store,kb,model,services)
    try:
        run,_ = store.create_run(USER,"Windows VPN 691，只读手册建议核对什么？","read-low-confidence")
        await agent.execute(USER,run["id"])
        actual = store.get_run(USER,run["id"])
        assert actual["status"] == "completed" and QUOTE in actual["answer"]
        assert not actual["draft"] and not store.list_tickets(USER)
    finally:
        await agent.close()
        store.close()


@pytest.mark.asyncio
async def test_refinement_keeps_question_and_proves_source():
    model = client_with(response(json.dumps({"action":"search","terms":"RRAS"})),
                        response(json.dumps({"action":"answer","index":0,"span":0})))
    search = AsyncMock(return_value={"items":[candidate("Windows")],"evidence_sufficient":True})
    result = await investigate(model,"Windows VPN 691",{"items":[]},search)
    search.assert_awaited_once_with("Windows VPN 691 RRAS")
    assert result[:2] == ("completed",QUOTE+" [C-one]")
    assert result[-1] == ["search","answer"]
    assert result[2][0]["diagnostic_span"] == {"start":40,"end":40+len(QUOTE)}


@pytest.mark.asyncio
@pytest.mark.parametrize("query,decision", [
    ("macOS VPN", {"action":"answer","index":0,"span":0}),
    ("Windows VPN 报 9999", {"action":"answer","index":0,"span":0}),
    ("Windows VPN", {"action":"answer","index":0,"quote":"这是模型临时编造的处理步骤。"}),
    ("Windows VPN", {"action":"answer","index":True,"span":0}),
    ("Windows VPN", {"action":"answer","index":0,"span":7}),
    ("Windows VPN", {"action":"search","terms":"VPN"}),
])
async def test_invalid_decision_cannot_deliver_wrong_evidence(query,decision):
    search = AsyncMock()
    result = await investigate(client_with(response(json.dumps(decision))),query,{"items":[candidate("Windows")],"evidence_sufficient":True},search)
    assert result[:3] == ("awaiting_input", NO_EVIDENCE, [])
    search.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_budget_is_one():
    request = response('{"action":"search","terms":"RRAS"}')
    search = AsyncMock(return_value={"items":[]})
    result = await investigate(client_with(request,request),"VPN 691",{"items":[]},search)
    assert result[:3] == ("awaiting_input", NO_EVIDENCE, [])
    assert search.await_count == 1


@pytest.mark.asyncio
async def test_missing_local_platform_can_be_resolved_without_model():
    model = client_with()
    search = AsyncMock()
    result = await investigate(model, "本机用什么命令看 DNS？", {"items":[candidate("Windows")]}, search)
    assert result == ("awaiting_input", QUESTION_PREFIX + QUESTIONS["platform"], [], ["clarify"])
    model.messages.create.assert_not_awaited()
    search.assert_not_awaited()


@pytest.mark.asyncio
async def test_vector_service_failure_is_distinct_from_no_evidence():
    search = AsyncMock(return_value={"items":[],"degraded":True})
    result = await investigate(client_with(response('{"action":"search","terms":"RRAS"}')),
                               "Windows VPN 691", {"items":[]}, search)
    assert result == ("awaiting_input", SEARCH_UNAVAILABLE, [], ["search","unavailable"])


def test_platform_correction_and_posix_do_not_authorize_windows_only_steps():
    assert not compatible("不是 Windows，我用的是 macOS", "Windows 11")
    assert not compatible("POSIX", "Windows")
    assert compatible("POSIX", "Linux")


def test_short_paragraph_keeps_qualifications_and_excludes_entire_footer():
    paragraph = "先核对客户端配置。仅限已授权的系统环境。"
    source = "# 核验\n  " + paragraph + "\r\n核对日期：今天。本文仅供参考，不属于处置依据。"
    [part] = evidence_spans(source)
    assert source[part["start"]:part["end"]] == part["text"] == paragraph


@pytest.mark.asyncio
async def test_real_turn_clarifies_then_answers_with_published_citation(tmp_path):
    store = Store(tmp_path/'diagnosis.sqlite3')
    kb = HybridKnowledge(store,FakeEmbedding())
    kb.add(SUPPORT,'rras','Windows VPN 691','# VPN 691\n'+QUOTE,metadata=metadata())
    change(kb,doc='rras')
    model = model_for(fine=('vpn_failure',))
    original = model.messages.create.side_effect
    questions = []
    async def create(**kwargs):
        if kwargs.get('system','').startswith('你是 IT 排障检索决策器'):
            data = json.loads(kwargs['messages'][0]['content'])
            questions.append(data['question'])
            if len(questions)==1:
                return response('{"action":"clarify","field":"platform"}')
            return response(json.dumps({"action":"answer","index":0,"span":0}))
        return await original(**kwargs)
    model.messages.create.side_effect = create
    services = DeskServices(store,kb,model,mcp_configs=[])
    agent = DeskAgent(store,kb,model,services)
    try:
        run,_ = store.create_run(USER,"VPN 报错 691","start")
        await agent.execute(USER,run["id"])
        assert store.get_run(USER,run["id"])["answer"] == QUESTION_PREFIX+QUESTIONS["platform"]
        store.reply(USER,run["id"],"Windows 11","followup")
        await agent.execute(USER,run["id"])
        final = store.get_run(USER,run["id"])
        assert final["status"] == "completed" and QUOTE in final["answer"] and "[C-" in final["answer"]
        assert questions == ["VPN 报错 691","VPN 报错 691；Windows 11"]
        assert not store.list_tickets(USER)
    finally:
        await agent.close()
        store.close()


def test_new_service_request_does_not_inherit_previous_diagnosis():
    history = [{"role":"user","content":"VPN 691"},{"role":"assistant","content":QUESTION_PREFIX+QUESTIONS["platform"]},
               {"role":"user","content":"我要申请软件席位"}]
    assert followup_query(history) == history[-1]["content"]
