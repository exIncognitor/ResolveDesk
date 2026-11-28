"""Literal task cancellation takes precedence over a wrong inferred domain."""
import pytest

from resolvedesk.agent import DeskAgent
from resolvedesk.entity_state import EntityState
from resolvedesk.services import DeskServices
from resolvedesk.task_contract import is_cancellation
from resolvedesk.store import Conflict, Store
from test_it_execution import model_for
from test_it_workflows import USER, ACCESS
from test_iteration4_contracts import environment


def test_elliptical_cancellation_requires_a_workflow_and_explicit_instruction():
    for phrase in ('我还不确定，先取消。', '期限目前没定，麻烦帮我撤销吧', '先取消'):
        assert is_cancellation(phrase, pending_workflow='access_request')
        assert not is_cancellation(phrase)
    for phrase in ('你觉得要先取消吗？', '先取消？', '如果还没定，先取消', '我还不确定，先不要取消。',
                   '同事跟我说，先取消。', '先取消，算了别取消'):
        assert not is_cancellation(phrase, pending_workflow='access_request')


def test_explicit_command_after_withdrawal_is_bound_to_the_current_workflow():
    assert is_cancellation('我决定不修了，请取消这份维修申请。', pending_workflow='device_repair')
    assert is_cancellation('我改变主意了；麻烦撤销当前的草稿。', pending_workflow='license_request')
    for message in ('我决定不修了，请取消权限申请。','我决定不修了，请取消这份草稿？',
                    '同事说不修了，请取消维修申请。','取消这份草稿，不对，别取消。'):
        assert not is_cancellation(message, pending_workflow='device_repair')


@pytest.mark.asyncio
async def test_withdrawal_revokes_the_unsubmitted_approval(environment):
    store,kb = environment
    message = "请准备仓库权限申请"
    run,_ = store.create_run(USER,message,"withdraw-start")
    store.claim(USER,run["id"])
    EntityState(store).merge(USER,run["id"],message,"account_access")
    store.prepare(USER,run["id"],ACCESS,[])
    original = store.get_run(USER,run["id"])
    store.reply(USER,run["id"],"我决定不申请了，请撤销这份草稿。","withdraw-reply")
    model = model_for(fine=("access_request",))
    agent = DeskAgent(store,kb,model,DeskServices(store,kb,model,mcp_configs=[]))
    try:
        await agent.execute(USER,run["id"])
        current = store.get_run(USER,run["id"])
        assert current["status"] == "completed" and not current["draft"] and not current.get("approval")
        with store.db() as db:
            record = db.execute("SELECT draft,approval,expires FROM runs WHERE id=?", (run["id"],)).fetchone()
            assert tuple(record) == (None,None,None)
        with pytest.raises(Conflict):
            store.confirm(USER,run["id"],original["approval"])
        assert not store.list_tickets(USER)
    finally:
        await agent.close()


def test_cancel_current_request_does_not_depend_on_router_domain(tmp_path):
    store=Store(tmp_path/'cancel-domain.sqlite3');entities=EntityState(store)
    run,_=store.create_run(USER,'申请IDEA Ultimate商业席位，期限未定','domain-start')
    store.claim(USER,run['id'])
    state=entities.merge(USER,run['id'],'申请IDEA Ultimate商业席位，期限未定','software_license')
    assert state['task']['consent']
    store.finish(USER,run['id'],'awaiting_input','请补充天数')
    store.reply(USER,run['id'],'请取消这份申请','domain-cancel')
    state=entities.merge(USER,run['id'],'请取消这份申请','account_access')
    assert state['cancelled'] and not state['task']['consent']
    assert state['entities']=={} and state['domain']=='general'
    store.close()
