import pytest

from resolvedesk.memory import ScopedMemory, extractive
from resolvedesk.store import encode
from test_memory_maintenance import conversation, store
from test_resolvedesk import USER


@pytest.mark.parametrize("append_turn", [False, True])
@pytest.mark.asyncio
async def test_persisted_summary_reaches_foreground_when_it_fits(store, append_turn):
    memory = ScopedMemory(store, None, None)
    run_id = conversation(store, turns=4)
    summary = "原始背景。" * 200 + "关键约束：保留诊断日志。"
    with store.db(True) as db:
        upto = db.execute("SELECT seq FROM messages WHERE run_id=? ORDER BY seq LIMIT 1 OFFSET 1",
                          (run_id,)).fetchone()[0]
        db.execute("INSERT INTO memory_summary VALUES(?,?,?,?,?)", (run_id, USER.tenant, USER.user, upto, summary))
    if append_turn:
        store.reply(USER, run_id, "补充：已重启")
    context = await memory.context(USER, run_id)
    assert context["summary"].startswith(summary)
    assert context["summary_pending"] is append_turn
    assert len(context["summary"]) <= 1800
    if append_turn:
        assert context["working_messages"][-1]["content"] == "补充：已重启"
        assert context["summary"].splitlines()[-1].startswith("user#")


def test_extractive_allocates_remaining_space_after_most_recent_gap():
    rows = [{"role": "user", "seq": n, "content": "新" * 140} for n in range(12)]
    result = extractive("旧" * 1800, rows)
    assert len(result) == 1800
    assert result.startswith("旧") and result.endswith("user#11: " + "新" * 140)
    assert extractive("", []) == ""


@pytest.mark.asyncio
async def test_long_legacy_profile_projects_bounded_context_without_changing_stored_value(store):
    memory = ScopedMemory(store, None, None)
    run_id = conversation(store)
    detail = "此前设备情况。" * 1600
    with store.db(True) as db:
        db.execute("INSERT INTO memory_profile VALUES(?,?,?,?)", (USER.tenant, USER.user, "old_notes", detail))
        db.execute("INSERT INTO memory_profile VALUES(?,?,?,?)", (USER.tenant, USER.user, "os", "Windows 11"))
    context = await memory.context(USER, run_id)
    assert len(encode(context).encode()) <= 16000
    assert context["profile"] == {"os": "Windows 11"} and context["working_messages"]
    assert memory.inspect(USER)["profile"]["old_notes"] == detail
