import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from resolvedesk.agent import DeskAgent
from resolvedesk.diagnostic_retrieval import asks_for_live_value, investigate
from resolvedesk.services import DeskServices
from test_diagnostic_retrieval import response, client_with
from test_it_execution import model_for
from test_knowledge_governance import knowledge, change
from test_resolvedesk import USER, SUPPORT


def material(kb, *, ambiguous=False):
    suite=json.loads((Path(__file__).resolve().parents[1]/"evaluation/diagnostic_cross_chunk_v1.json").read_bytes())
    doc=suite["manuals"][0]
    if ambiguous:
        # Deliberately leave two unconditional preparation steps for model selection.
        doc = doc | {"content":doc["content"].replace("复核前后如使用不同设备","开始复核时先登记设备编号")}
    kb.add_many(SUPPORT,[doc])
    change(kb,doc=doc["document_id"])
    return suite["cases"][0]


def decision(data):
    return response(json.dumps(data))


def span_pair(data, anchors):
    parts=[]
    for anchor in anchors:
        parts.append(next({"index":c["index"],"span":s["span"]} for c in data["candidates"]
                          for s in c["spans"] if anchor in s["text"]))
    return {"action":"answer","parts":parts}


@pytest.mark.asyncio
@pytest.mark.parametrize("normal_search", [False, True])
async def test_current_turn_reads_real_window_and_delivers_two_offsets(knowledge, normal_search):
    kb=knowledge
    case=material(kb)
    model=model_for(fine=("vpn_failure",))
    regular=model.messages.create.side_effect
    calls=[]
    async def create(**kwargs):
        if normal_search and kwargs.get("system","").startswith("你是 IT 排障检索决策器"):
            return decision({"action":"answer","index":0,"span":0})
        if not kwargs.get("system","").startswith("你负责从手册中核对一个问题"):
            return await regular(**kwargs)
        data=json.loads(kwargs["messages"][0]["content"])
        calls.append(data)
        anchor=case["anchors"][0 if "标识" in data["问题"] else 1]
        part=next(s for s in data["选项"] if anchor in s["原文"])
        return decision(part["编号"])
    model.messages.create.side_effect=create
    services=DeskServices(kb.store,kb,model,mcp_configs=[])
    # One natural hybrid hit makes an out-of-window citation observable in this integration test.
    async def first(p,query,*args,**kwargs):
        assert p==USER
        return kb.search(p,query,1)
    if not normal_search:
        services.search=first
    agent=DeskAgent(kb.store,kb,model,services)
    try:
        run,_=kb.store.create_run(USER,case["query"],"section-read")
        await agent.execute(USER,run["id"])
        final=kb.store.get_run(USER,run["id"])
        assert final["status"]=="completed" and not calls
        event=next(e for e in kb.store.events(USER,run["id"]) if e["kind"]=="diagnostic_retrieval")["payload"]
        origin = ["use_recalled_section"] if normal_search else ["read_context"]
        assert event["steps"]==origin+["check_two_questions","answer"] and len(event["citations"])==2
        for cid,anchor in zip(event["citations"],case["anchors"],strict=True):
            item=kb.citation(USER,cid)
            span=event["spans"][cid]
            quote=item["content"][span["start"]-item["start"]:span["end"]-item["start"]]
            assert anchor in quote and quote+" ["+cid+"]" in final["answer"]
        assert not kb.store.list_tickets(USER)
    finally:
        await agent.close()


@pytest.mark.asyncio
async def test_withdrawal_before_read_returns_no_original_or_neighbor(knowledge):
    case=material(knowledge)
    initial=knowledge.search(USER,case["query"],1)
    async def withdrawn(cid):
        change(knowledge,action="withdraw",doc=case["documents"][0])
        return knowledge.citation_context(USER,cid)
    result=await investigate(client_with(decision({"action":"read_context","index":0})),
                             case["query"],initial,AsyncMock(),read_context=withdrawn)
    assert result[0]=="awaiting_input" and not result[2] and result[-1]==["read_context","source_changed"]


@pytest.mark.asyncio
async def test_model_can_request_window_without_two_explicit_clauses(knowledge):
    case=material(knowledge)
    query="Windows 11 青禾同步的恢复观察流程是什么？"
    initial=knowledge.search(USER,query,1)
    read=AsyncMock(return_value=knowledge.citation_context(USER,initial["items"][0]["citation"]))
    model=client_with()
    async def create(**kwargs):
        data=json.loads(kwargs["messages"][0]["content"])
        if "can_read_context" in data["candidates"][0]:
            return decision({"action":"read_context","index":0})
        return decision(span_pair(data,case["anchors"]))
    model.messages.create.side_effect=create
    result=await investigate(model,query,initial,AsyncMock(),read_context=read)
    assert result[-1]==["read_context","answer"] and len(result[2])==2


@pytest.mark.asyncio
async def test_one_supported_facet_does_not_mark_whole_request_completed(knowledge):
    case=material(knowledge,ambiguous=True)
    initial=knowledge.search(USER,case["query"],1)
    read=AsyncMock(return_value=knowledge.citation_context(USER,initial["items"][0]["citation"]))
    model=client_with(decision(0))
    result=await investigate(model,case["query"],initial,AsyncMock(),read_context=read)
    assert read.await_count==1 and model.messages.create.await_count==1
    assert result[0]=="awaiting_input" and len(result[2])==1 and result[-1][-1]=="partial"
    assert case["anchors"][1] in result[1] and case["anchors"][0] not in result[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("second_supported", [True, False])
async def test_already_recalled_both_chunks_needs_no_context_read(knowledge, second_supported):
    case=material(knowledge,ambiguous=True)
    initial=knowledge.search(USER,case["query"],5)
    assert len(initial["items"])==2
    model=client_with()
    async def choose(**kwargs):
        data=json.loads(kwargs["messages"][0]["content"])
        if "candidates" in data:
            return decision({"action":"answer","index":0,"span":0})
        first = "标识" in data["问题"]
        if not second_supported:
            return decision(0)
        anchor = case["anchors"][0 if first else 1]
        return decision(next(s["编号"] for s in data["选项"] if anchor in s["原文"]))
    model.messages.create.side_effect=choose
    read=AsyncMock()
    result=await investigate(model,case["query"],initial,AsyncMock(),read_context=read)
    assert result[-1][:2] == ["use_recalled_section","check_two_questions"]
    assert result[-1][-1] == ("answer" if second_supported else "partial")
    assert len(result[2]) == (2 if second_supported else 1)
    assert model.messages.create.await_count == 1
    read.assert_not_awaited()


@pytest.mark.asyncio
async def test_complete_joint_answer_preserves_both_quotes_without_extra_model_calls(knowledge):
    case = material(knowledge)
    initial = knowledge.search(USER, case["query"], 5)
    model = client_with(decision(1))
    read = AsyncMock()
    result = await investigate(model, case["query"], initial, AsyncMock(), read_context=read)
    assert result[-1][-1] == "answer" and len(result[2]) == 2
    assert [x["facet_bindings"][0]["index"] for x in result[2]] == [0,1]
    model.messages.create.assert_not_awaited()
    read.assert_not_awaited()


@pytest.mark.asyncio
async def test_repair_cannot_present_same_quote_as_two_independent_facts(knowledge):
    material(knowledge)
    query = "Windows 11 青禾同步客户端结束观察的条件是什么，何时可以结束观察？"
    result = await investigate(client_with(),query,knowledge.search(USER,query,5),AsyncMock())
    assert result[0] == "awaiting_input" and len(result[2]) == 1
    assert result[-1][-2:] == ["facet_1_shared_unverified_span","partial"]


@pytest.mark.asyncio
async def test_unrelated_product_with_same_procedure_does_not_inherit_answer(knowledge):
    material(knowledge)
    query = "Windows 11 陌生网关开始前抄写什么，何时结束观察？"
    result = await investigate(client_with(decision({"action":"abstain"})),query,knowledge.search(USER,query,5),AsyncMock())
    assert result[0] == "awaiting_input" and not result[2]


@pytest.mark.parametrize("query,expected",[
    ("这台电脑现在实际的代理地址是多少？",True),
    ("怎样查看这台电脑现在实际的代理地址是多少？",False),
    ("这台电脑的恢复条件是什么？",False),
    ("这台设备默认应该填写哪个端口？",False),
])
def test_manual_cannot_read_live_values_but_can_explain_procedures(query,expected):
    assert asks_for_live_value(query) is expected


@pytest.mark.asyncio
async def test_dual_platform_manual_offers_only_applicable_original_offsets(knowledge):
    from test_knowledge_governance import metadata
    kb = knowledge
    content = "# 会议室采集端\nLinux 采集端完成双人确认后结束观察。\nWindows 11 在屏幕状态一致后结束观察。"
    kb.add(SUPPORT, "mixed-manual", "会议室采集端", content, metadata=metadata(applicability=["Windows 11", "Linux"]))
    change(kb, doc="mixed-manual")
    query = "Windows 11 会议室采集端如何结束观察？"
    initial = kb.search(USER, query, 5)
    model = client_with()
    async def choose(**kwargs):
        data = json.loads(kwargs["messages"][0]["content"])
        texts = [s["text"] for c in data["candidates"] for s in c["spans"]]
        assert texts == ["Windows 11 在屏幕状态一致后结束观察。"]
        return decision({"action":"answer","index":0,"span":0})
    model.messages.create.side_effect = choose
    status, answer, selected, _ = await investigate(model, query, initial, AsyncMock())
    assert status == "completed" and "Linux" not in answer
    span = selected[0]["diagnostic_span"]
    assert content[span["start"]:span["end"]] + " [" + selected[0]["citation"] + "]" == answer


@pytest.mark.parametrize("last",[
    {"action":"read_context","index":0},
    {"action":"search","terms":"再查一次"},
    {"action":"answer","parts":[{"index":0,"span":0},{"index":0,"span":0}]},
    {"action":"answer","parts":[{"index":0,"span":0},{"index":4,"span":0}]},
])
@pytest.mark.asyncio
async def test_window_shares_action_budget_and_rejects_partial_or_duplicate_pairs(knowledge,last):
    case=material(knowledge)
    initial=knowledge.search(USER,case["query"],1)
    read=AsyncMock(return_value=knowledge.citation_context(USER,initial["items"][0]["citation"]))
    search=AsyncMock()
    result=await investigate(client_with(decision({"action":"read_context","index":0}),decision(last)),
                             case["query"],initial,search,read_context=read,plan_compound=False)
    assert result[0]=="awaiting_input" and result[2]==[] and result[-1][-1]=="invalid_decision"
    read.assert_awaited_once()
    search.assert_not_awaited()

@pytest.mark.asyncio
async def test_unmentioned_field_does_not_borrow_a_different_initial_value(knowledge):
    material(knowledge)
    query = "Windows 11 青禾同步客户端应该抄录哪个端口，何时可以结束观察？"
    result = await investigate(client_with(),query,knowledge.search(USER,query,5),AsyncMock())
    assert result[0] == "awaiting_input" and "批次指纹" not in result[1]
    assert "连续三个周期" in result[1] and result[-1][-1] == "partial"

@pytest.mark.asyncio
async def test_extra_questions_cannot_silently_disappear():
    result = await investigate(client_with(),"记录什么，何时结束，如何交接？",{},AsyncMock())
    assert result[0] == "awaiting_input" and result[-1] == ["facet_limit"]

def test_shared_text_never_eliminates_the_only_applicable_instruction():
    from resolvedesk.diagnostic_retrieval import evidence_choices, shared_excerpts
    from resolvedesk.retrieval import BM25Index
    common = "检查开始前请记下设备放置位置。"
    target = "星河采集开始前请抄录队列序列号。"
    anchor = {"document_id":"one","content":common+"\n"+target}
    shared = shared_excerpts(anchor,[anchor,{"document_id":"two","content":common}])
    entries = [{"text":common},{"text":target}]
    ranked, _ = evidence_choices("开始前要记下什么",entries,BM25Index([common,target]),shared)
    assert ranked == [1]
    ranked, _ = evidence_choices("开始前要记下什么",entries[:1],BM25Index([common]),shared)
    assert ranked == [0]

def test_conditional_note_requires_matching_environment_for_initial_record():
    from resolvedesk.diagnostic_retrieval import evidence_choices
    from resolvedesk.retrieval import BM25Index
    text = "开始前若使用备用终端，请记下交付地点。"
    entries, index = [{"text":text}], BM25Index([text])
    assert evidence_choices("开始前记下什么",entries,index,set(),"开始前记下什么")[0] == []
    assert evidence_choices("开始前记下什么",entries,index,set(),"使用备用终端，开始前记下什么")[0] == [0]
