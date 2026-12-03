"""The specialist can use three dependent reads and still produce its answer."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.agent_orchestrator import AgentCallError, Request, TechnicalAgent
from agents.tools import AgentToolSpec
from core.model_client import ProviderContextLimitError
from resolvedesk.store import encode
from test_resolvedesk import response


def tool_use(name, key, **args):
    reply = response(tool=name, args=args)
    reply.content[0]["id"] = key
    return reply


def consultation(final, *, revalidate_sources=None):
    reads = {
        "mcp_find_manual": ("query", "E-824", {"manual": "controller-r4"}),
        "mcp_find_section": ("manual", "controller-r4", {"section": "校准完成码"}),
        "mcp_read_section": ("section", "校准完成码", {"documented_value": "READY-7"}),
    }
    applied = []
    async def record(req, args, *, name):
        field, required, result = reads[name]
        assert args == {field: required}
        applied.append(name)
        return result

    guarded_write = AsyncMock()
    tools = {
        name: AgentToolSpec(
            name, "读取受控知识", {"type":"object","required":[field],
                                  "properties":{field:{"type":"string"}}},
            lambda req,args,name=name:record(req,args,name=name),
        )
        for name,(field,_,_) in reads.items()
    }
    tools["change_controller"] = AgentToolSpec(
        "change_controller", "变更模拟状态", {"type":"object"}, guarded_write, retry_safe=False,
    )
    sent = []

    async def create(**kwargs):
        sent.append(kwargs)
        if len(sent) == 1:
            return tool_use("mcp_find_manual","manual",query="E-824")
        result = kwargs["messages"][-1]["content"][0]
        payload = json.loads(result["content"])
        if len(sent) == 2:
            assert result["tool_use_id"] == "manual"
            return tool_use("mcp_find_section","section",manual=payload["manual"])
        if len(sent) == 3:
            assert result["tool_use_id"] == "section"
            return tool_use("mcp_read_section","value",section=payload["section"])
        assert len(sent) == 4 and result["tool_use_id"] == "value"
        history = kwargs["messages"][-6:]
        assert [turn["role"] for turn in history] == ["assistant","user"]*3
        assert [turn["content"][0]["tool_use_id"] for turn in history[1::2]] == ["manual","section","value"]
        assert kwargs["tool_choice"] == {"type":"none"}
        if isinstance(final, Exception):
            raise final
        return final(payload)

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    specialist = TechnicalAgent(client,"offline")
    specialist.get_tools = lambda: tools
    req = Request("E-824 校准结束时的状态码是什么？","offline","one-turn",
                  context=encode({"memory":{"relevant_history":["可压缩的旧记录"*220]}}),
                  executing_role="technical", before_unsafe_tool=AsyncMock(),
                  revalidate_sources=revalidate_sources)
    return specialist, req, sent, applied, guarded_write


@pytest.mark.asyncio
async def test_three_dependent_reads_can_finish_with_current_evidence():
    revalidate = AsyncMock()
    specialist, req, sent, applied, write = consultation(
        lambda payload: response("手册给出的完成码为 "+payload["documented_value"]+"。"),
        revalidate_sources=revalidate,
    )
    result = await specialist._call_llm(req)
    assert result.status == "success" and "READY-7" in result.content
    assert result.tools_used == applied == ["mcp_find_manual","mcp_find_section","mcp_read_section"]
    assert len(sent) == 4 and all("tool_choice" not in request for request in sent[:3])
    assert all(request["tools"] == sent[-1]["tools"] for request in sent)
    assert revalidate.await_count == 5  # Four sends, plus returning the final evidence.
    write.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("next_tool",["mcp_find_manual","change_controller"])
async def test_final_tool_proposals_are_rejected_without_dispatch(next_tool):
    specialist, req, sent, applied, write = consultation(
        lambda payload: tool_use(next_tool,"fourth-attempt",query="E-824"),
    )
    with pytest.raises(AgentCallError,match="收尾"):
        await specialist._call_llm(req)
    assert len(sent) == 4 and len(applied) == len(req.tool_attempts) == 3
    req.before_unsafe_tool.assert_not_awaited()
    write.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error",[TimeoutError(),ProviderContextLimitError()])
async def test_final_provider_error_keeps_prior_traces_and_has_no_further_attempt(error):
    specialist, req, sent, applied, write = consultation(error)
    with pytest.raises(AgentCallError) as failure:
        await specialist._call_llm(req)
    assert len(sent) == 4 and len(applied) == len(failure.value.tool_traces) == 3
    assert failure.value.__cause__ is error
    write.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoked_source_blocks_the_closing_request():
    revalidate = AsyncMock(side_effect=[None,None,None,RuntimeError("source authorization changed")])
    specialist, req, sent, applied, write = consultation(lambda payload: response("unexpected"),
                                                         revalidate_sources=revalidate)
    with pytest.raises(AgentCallError,match="authorization changed"):
        await specialist._call_llm(req)
    assert len(sent) == len(applied) == 3
    assert revalidate.await_count == 4
    write.assert_not_awaited()
