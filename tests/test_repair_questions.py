import json
from pathlib import Path

import pytest

from resolvedesk.agent import DeskAgent
from resolvedesk.business import BusinessService
from resolvedesk.repair_questions import CHOICE, NEED_ID, classify
from resolvedesk.retrieval import HybridKnowledge
from resolvedesk.services import DeskServices
from resolvedesk.store import Principal, Store
from test_it_execution import model_for
from test_it_workflows import REPAIR, USER, SUPPORT, submit, action
from test_knowledge_governance import change, metadata

ROOT=Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("message,mode",json.loads((ROOT/"evaluation/repair_questions_v1.json").read_bytes())["cases"])
def test_read_selector(message,mode):
    question=classify(message)
    assert (question.mode if question else None)==mode


@pytest.fixture
def desk(tmp_path):
    store=Store(tmp_path/"repairs.sqlite3")
    business=BusinessService(store)
    business.seed_demo()
    kb=HybridKnowledge(store)
    kb.add(SUPPORT,"devices","设备维修制度",(ROOT/"knowledge/devices.md").read_text(encoding="utf8"),
           metadata=metadata(material_type="simulated_policy",domains=["device_service"]))
    change(kb,doc="devices")
    # Even a model that consistently selects the historical wrong intent must
    # deliver the server-selected source and respect the same principal.
    model=model_for(fine=("ticket_status",))
    agent=DeskAgent(store,kb,model,DeskServices(store,kb,model,mcp_configs=[]))
    try:yield agent
    finally:store.close()


async def ask(agent,message,run_id=None,p=USER):
    store=agent.store
    if run_id:
        store.reply(p,run_id,message)
    else:
        run,_=store.create_run(p,message,"start-"+message)
        run_id=run["id"]
    await agent.execute(p,run_id)
    return store.get_run(p,run_id)


def snapshot(agent):
    with agent.store.db() as db:
        return {t:[tuple(r) for r in db.execute("SELECT * FROM "+t+" ORDER BY 1")]
                for t in ("tickets","service_cases","service_audit","service_actions","desk_assets")}


@pytest.mark.asyncio
@pytest.mark.parametrize("choice,source",[("我想知道这两个状态的区别。","meaning"),("查我这张单的实际进度。","progress"),
                                         ("解释规则","meaning"),("查进度","progress")])
async def test_choice_resumes_with_correct_source(desk,choice,source):
    ticket=submit(desk.store,REPAIR)
    before=snapshot(desk)
    run=await ask(desk,"我那张维修单算结束了吗？")
    assert run["status"]=="awaiting_input" and run["answer"]==CHOICE
    run=await ask(desk,choice,run["id"])
    assert run["status"]=="completed"
    if source=="meaning":
        assert "待验收" in run["answer"] and "[C-" in run["answer"] and ticket["id"] not in run["answer"]
    else:
        assert ticket["id"] in run["answer"] and "submitted" in run["answer"]
    assert not run["draft"] and snapshot(desk)==before


@pytest.mark.asyncio
async def test_actual_status_advances_only_after_acceptance(desk):
    ticket=submit(desk.store,REPAIR)
    business=desk.business
    case=business.get(USER,ticket["id"])
    for verb in ("triage","assign","start","resolve"):
        case=action(business,SUPPORT,case,verb,assignee=SUPPORT.user if verb=="assign" else "")
    before=snapshot(desk)
    run=await ask(desk,"设备维修完成进入resolved，等于已经closed了吗？")
    assert run["status"]=="completed" and "验收通过后才进入 closed" in run["answer"] and "[C-" in run["answer"]
    read=await ask(desk,"查询维修单 "+ticket["id"]+" 的实际进度")
    assert "resolved" in read["answer"] and "closed" not in read["answer"]
    assert snapshot(desk)==before
    action(business,USER,case,"accept")
    reread=await ask(desk,"现在到哪一步了？",read["id"])
    assert "closed" in reread["answer"] and ticket["id"] in reread["answer"]


@pytest.mark.asyncio
async def test_multiple_cases_choose_id_and_acl_denials(desk):
    first=submit(desk.store,REPAIR)
    action(desk.business,USER,desk.business.get(USER,first["id"]),"cancel")
    second=submit(desk.store,REPAIR,key="another")
    before=snapshot(desk)
    pending=await ask(desk,"我的维修单目前进度如何？")
    assert pending["status"]=="awaiting_input" and all(t["id"] in pending["answer"] for t in (first,second))
    read=await ask(desk,first["id"],pending["id"])
    assert read["status"]=="completed" and "cancelled" in read["answer"] and second["id"] not in read["answer"]
    for actor in (Principal("other","support","support"),Principal("other",USER.user),Principal("demo","stranger")):
        denied=await ask(desk,"查维修单 "+first["id"]+" 进度",p=actor)
        assert denied["status"]=="awaiting_input" and NEED_ID in denied["answer"] and first["id"] not in denied["answer"]
    allowed=await ask(desk,"查维修单 "+first["id"]+" 进度",p=SUPPORT)
    assert allowed["status"]=="completed" and "cancelled" in allowed["answer"]
    personal=await ask(desk,"查我的维修单 "+first["id"]+" 进度",p=SUPPORT)
    assert personal["status"]=="awaiting_input" and first["id"] not in personal["answer"]
    assert snapshot(desk)==before


@pytest.mark.asyncio
async def test_withdrawn_policy_cannot_answer_from_code(desk):
    change(desk.knowledge,"withdraw",doc="devices")
    run=await ask(desk,"设备维修完成进入resolved，等于已经closed了吗？")
    assert run["status"]=="awaiting_input" and "已发布" in run["answer"] and "[C-" not in run["answer"]


@pytest.mark.asyncio
async def test_confirmation_context_can_disambiguate_progress(desk):
    ticket=submit(desk.store,REPAIR)
    with desk.store.db() as db:
        run_id=db.execute("SELECT id FROM runs WHERE ticket_id=?",(ticket["id"],)).fetchone()[0]
    actual=await ask(desk,"我那张维修单算结束了吗？",run_id)
    assert actual["status"]=="completed" and "submitted" in actual["answer"] and ticket["id"] in actual["answer"]
    meaning=await ask(desk,"这张维修单上的 resolved 和 closed 有什么区别？",run_id)
    assert meaning["status"]=="completed" and "[C-" in meaning["answer"] and ticket["id"] not in meaning["answer"]


@pytest.mark.asyncio
async def test_lookup_does_not_substitute_an_owned_case_for_unreadable_or_malformed_number(desk):
    own=submit(desk.store,REPAIR)
    for message in ("帮我查维修单 RD-000000000000 的进度","查维修单 RD-12 的进度","查同事维修单的进度"):
        result=await ask(desk,message)
        assert result["status"]=="awaiting_input" and own["id"] not in result["answer"]


@pytest.mark.asyncio
async def test_clarifying_does_not_clear_an_unsubmitted_draft(desk):
    run,_=desk.store.create_run(USER,"合成维修申请","draft-read-only")
    desk.store.claim(USER,run["id"])
    desk.store.prepare(USER,run["id"],REPAIR,[])
    before=desk.store.get_run(USER,run["id"])["draft"]
    read=await ask(desk,"我那张维修单算结束了吗？",run["id"])
    assert read["status"]=="awaiting_input" and read["answer"]==CHOICE and read["draft"]==before
    selected=await ask(desk,"不用查进度，我想知道这两个状态的区别。",run["id"])
    assert "[C-" in selected["answer"] and selected["draft"]==before and not desk.store.list_tickets(USER)


def test_two_different_sources_requested_in_one_turn():
    q=classify("我那张维修单到哪一步了，resolved 又是什么意思？")
    assert q and q.mode=="clarify"


@pytest.mark.parametrize("text",["我的维修单处理完了吗？","那张报修单现在是什么情况？"])
def test_personal_completion_question_reads_progress(text):
    assert classify(text).mode=="progress"


@pytest.mark.asyncio
async def test_rule_lookup_cannot_use_another_tenants_published_policy(desk):
    outsider=Principal("another",USER.user)
    run=await ask(desk,"报修单上 resolved 是什么意思？",p=outsider)
    assert run["status"]=="awaiting_input" and "[C-" not in run["answer"]
