import json
from unittest.mock import patch

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from knowledge_fixtures import publish_fixture
from resolvedesk.table_lookup import lookup_table_row
from test_current_mcp import environment
from test_it_execution import expert_context
from test_knowledge_governance import change, knowledge
from test_resolvedesk import FOREIGN, OTHER, SUPPORT, USER, response


def publish(kb):
    rows = [f"| 型号{i} | 10 | 22 | 小时 |\n" for i in range(70)]
    table = "| 型号 | 最短 | 最长 | 单位 |\n|:---|---:|---:|---|\n"
    long = "| 超长 | 3 | 42 | " + "测试" * 450 + " |\n"
    text = ("# 设备手册\n\n参考使用条件。\n\n## 标准维修\n" + table + "".join(rows)
            + "| BX-7 | 2 | 48 | 小时 |\n" + long + "| 双用 | 6 | 12 | 小时 |\n"
            + "## 加急维修\n" + table + "| 双用 | 2 | 4 | 小时 |\n"
            + "\n```text\n" + table + "| 假型号 | 1 | 99 | 小时 |\n```\n")
    publish_fixture(kb, SUPPORT, "repair-matrix", "设备维修手册", text)
    with kb.store.db() as db:
        key = db.execute("SELECT id FROM chunks WHERE document_id=? ORDER BY start LIMIT 1", ("repair-matrix",)).fetchone()[0]
    return text, "C-" + key


def test_exact_row_separate_header_and_cross_chunk_proof(knowledge):
    text, anchor = publish(knowledge)
    data, allowed = lookup_table_row(knowledge, USER, anchor, "超长", "最长")
    assert data["cells"] == [{"column": "最长", "value": "42"}]
    assert len(data["evidence"]["row"]) >= 2
    for kind, expected in (("header", "| 型号 | 最短 | 最长 | 单位 |"), ("row", text.split("| 超长", 1)[1].splitlines()[0])):
        pieces = []
        for span in data["evidence"][kind]:
            item = allowed[span["citation"]]
            pieces.append(item["content"][span["start"]-item["start"]:span["end"]-item["start"]])
        assert "".join(pieces) == (expected if kind == "header" else "| 超长"+expected)
    opts, sources = lookup_table_row(knowledge, USER, anchor, "双用")
    assert opts["status"] == "ambiguous_row" and not sources and len(opts["options"]) == 2
    urgent = opts["options"][1]
    selected, _ = lookup_table_row(knowledge, USER, anchor, "双用", "最长", urgent["section"], urgent["row_start"])
    assert selected["cells"] == [{"column": "最长", "value": "4"}]
    assert lookup_table_row(knowledge, USER, anchor, "BX-7", "价格")[0]["status"] == "unknown_column"
    assert lookup_table_row(knowledge, USER, anchor, "假型号")[0]["status"] == "row_not_found"


def test_access_is_rechecked_after_parsing(knowledge):
    _, anchor = publish(knowledge)
    with pytest.raises(KeyError):
        lookup_table_row(knowledge, FOREIGN, anchor, "BX-7")
    validate = knowledge.validate_citations
    def withdraw(p, citations):
        if len(citations) > 1:
            change(knowledge, action="withdraw", doc="repair-matrix")
        return validate(p, citations)
    with patch.object(knowledge, "validate_citations", side_effect=withdraw), pytest.raises(KeyError):
        lookup_table_row(knowledge, USER, anchor, "BX-7")


def test_private_table_and_duplicate_headings(knowledge):
    publish_fixture(knowledge, SUPPORT, "private-matrix", "私有手册",
                    "| 设备 | 条件 | 条件 |\n|---|---|---|\n| A\\|B | 室内 | 室外 |", visibility="private")
    with knowledge.store.db() as db:
        citation = "C-" + db.execute("SELECT id FROM chunks WHERE document_id=?", ("private-matrix",)).fetchone()[0]
    for p in (USER, OTHER):
        with pytest.raises(KeyError):
            lookup_table_row(knowledge, p, citation, "A|B")
    data, _ = lookup_table_row(knowledge, SUPPORT, citation, "A|B", "条件")
    assert data["status"] == "ambiguous_column"


@pytest.mark.asyncio
async def test_same_answer_in_http_mcp_and_employee_agent_loop(environment):
    store, kb, model, _, app = environment
    _, anchor = publish(kb)
    args = {"citation": anchor, "row_key": "BX-7", "column": "最长"}
    expected, allowed = lookup_table_row(kb, USER, **args)
    assert expected["cells"] == [{"column": "最长", "value": "48"}]
    source = expected["evidence"]["row"][0]["citation"]
    seen = []
    async def generate(**kwargs):
        prompt = kwargs.get("system", "")
        if prompt.startswith("你是企业IT意图分析器"):
            return response('{"fine_intents":["device_policy"],"confidence":0.98,"urgency":1}')
        if "tools" not in kwargs:
            return response("[]")
        if prompt.startswith("你是ResolveDesk只读IT专业节点"):
            last = kwargs["messages"][-1]["content"]
            if isinstance(last, list):
                result = json.loads(last[0]["content"])
                seen.append(result)
                return response(f"最长 {result['cells'][0]['value']} 小时 [{result['evidence']['row'][0]['citation']}]")
            assert "lookup_table_row" in {t["name"] for t in kwargs["tools"]}
            evidence = expert_context(kwargs)["evidence"]
            selected = next(item["citation"] for item in evidence if item["document_id"] == "repair-matrix")
            return response(tool="lookup_table_row", args=dict(args, citation=selected))
        return response(f"最长 48 小时 [{source}]")
    model.messages.create.side_effect = generate
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://localhost",
                                     headers={"Authorization": "Bearer alice"}) as http:
            path = f"/knowledge/citations/{anchor}/table-row"
            assert (await http.get(path, params={"row_key":"BX-7","column":"最长"})).json() == expected
            assert (await http.get(path, params={"row_key":"BX-7"},headers={"Authorization":"Bearer foreign"})).status_code == 404
            async with streamable_http_client("http://localhost/mcp/knowledge/", http_client=http) as (rd,wr,_):
                async with ClientSession(rd,wr) as session:
                    await session.initialize()
                    out = await session.call_tool("lookup_table_row", args)
                    assert not out.isError and json.loads(out.content[0].text) == expected
            run, _ = store.create_run(USER, "设备维修手册中 BX-7 标准维修最长多少小时？", "table-chat")
            await app.state.agent.execute(USER, run["id"])
            final = store.get_run(USER, run["id"])
            assert len(seen) == 1 and seen[0]["cells"] == expected["cells"]
            assert seen[0]["evidence"] == expected["evidence"] and final["status"] == "completed"
            assert source in final["answer"] and "48" in final["answer"] and source in allowed
