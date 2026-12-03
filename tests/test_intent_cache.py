from types import SimpleNamespace

import pytest

from resolvedesk import intent
from resolvedesk.services import DeskServices
from resolvedesk.store import Principal
from test_it_execution import environment, model_for
from test_resolvedesk import USER
from test_resolvedesk import client_with, response


@pytest.mark.asyncio
async def test_recovered_model_replaces_short_lived_fallback(monkeypatch):
    now = [0.]
    monkeypatch.setattr(intent, "time", SimpleNamespace(monotonic=lambda: now[0]))
    client = client_with(TimeoutError("controlled failure"),
                         response('{"fine_intents":["account_unlock"],"confidence":0.96}'))
    router = intent.ITIntentRecognizer(client)
    for moment, label in ((0, "unknown"), (1, "unknown"), (3, "account_unlock"), (5, "account_unlock")):
        now[0] = moment
        assert (await router.recognize("上次的操作又卡住了")).fine_intent == label
    assert client.messages.create.await_count == 2


@pytest.mark.asyncio
async def test_live_router_scopes_results_by_actor_role_and_profile(environment):
    store, kb = environment
    attempts = []
    client = model_for(calls=attempts)
    services = DeskServices(store, kb, client, mcp_configs=[])
    message = "VPN 提示连接失败"
    users = [USER, USER, Principal(USER.tenant, "another"), Principal("other", USER.user),
             Principal(USER.tenant, USER.user, "support"), USER]
    try:
        for i, actor in enumerate(users):
            client.profile_revision = ("model-profile", 1 if i < 5 else 2)
            run, _ = store.create_run(actor, message, f"intent-cache-{i}")
            result = await services.route(actor, run["id"], message, [], {})
            assert result["fine_intent"] == "vpn_failure"
        assert attempts == ["intent"] * 5
    finally:
        await services.close()


@pytest.mark.asyncio
async def test_fused_result_expires_when_vector_cooldown_ends(monkeypatch):
    now = [0.]
    monkeypatch.setattr(intent, "time", SimpleNamespace(monotonic=lambda: now[0]))
    class Encoder:
        identity = "fixture"
        def embed(self, texts, query=False):
            if now[0] < 30:
                raise ConnectionError("offline fixture")
            return [[1., 0.] for _ in texts]
    attempts = []
    router = intent.ITIntentRecognizer(model_for(calls=attempts), Encoder())
    for moment, available in ((0, False), (2, False), (30, True), (31, True)):
        now[0] = moment
        result = await router.recognize("VPN")
        assert result.source_scores["embedding"]["available"] is available
    assert router.vector_attempts == 2 and attempts == ["intent", "intent"]
