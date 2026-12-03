import pytest

from test_reliable_retrieval import environment
from test_resolvedesk import USER, response


@pytest.mark.asyncio
@pytest.mark.parametrize("original,rewritten,expected", [(0.64,0.99,False),(0.93,0.61,True),(None,0.99,False)])
async def test_confidence_uses_only_original_query_scores(environment,monkeypatch,original,rewritten,expected):
    _, kb, _, services = environment
    native = kb.search

    def measured(principal, query, top_k, mode):
        data = native(principal, "VPN", 1, mode)
        value = original if query == "VPN" else rewritten
        data["items"] = [data["items"][0] | {"cosine":value}] if value is not None else []
        return data

    monkeypatch.setattr(kb, "search", measured)
    try:
        result = await services.search(USER, "VPN", 1)
        item, = result["items"]
        assert result["evidence_sufficient"] is expected
        assert item["cosine"] == original
        trace = item["rank_trace"]
        assert trace["fusion_rank"] == 1
        assert [entry["cosine"] for entry in trace["queries"]] == ([original,rewritten] if original is not None else [rewritten])
        assert trace["queries"][-1]["query_index"] == 1
        assert all(entry["native_rank"] == 1 for entry in trace["queries"])
        assert all(entry["channel_ranks"]["bm25"] >= 1 for entry in trace["queries"])
        cached = await services.search(USER, "VPN", 1)
        assert cached["cached"] and cached["items"] == result["items"]
    finally:
        await services.close()


@pytest.mark.asyncio
async def test_partial_model_order_marks_only_explicit_choice(environment):
    _, _, model, services = environment
    async def choose(**kwargs):
        return response('["VPN 网络故障"]' if '检索查询' in kwargs['system'] else '[2]')
    model.messages.create.side_effect = choose
    try:
        result = await services.search(USER, "VPN", 2)
        chosen, retained = [item["rank_trace"] for item in result["items"]]
        assert result["reranked"] and chosen["fusion_rank"] == 3 and chosen["model_choice_rank"] == 1
        assert retained["fusion_rank"] == 1 and "model_choice_rank" not in retained
        for trace in (chosen, retained):
            assert trace["fusion_score"] == pytest.approx(sum(1/(60+obs["native_rank"]) for obs in trace["queries"]))
        lexical = await services.search(USER, "VPN", 2, mode="bm25")
        assert all(set(item["channel_ranks"]) == {"bm25"} for item in lexical["items"])
        assert all(len(item["rank_trace"]["queries"]) == 1 for item in lexical["items"])
    finally:
        await services.close()
