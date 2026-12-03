import pytest

from resolvedesk.memory import ScopedMemory, extractive, safe_text
from resolvedesk.store import encode
from test_memory_maintenance import conversation, drain, store
from test_resolvedesk import USER, client_with, response


def candidate(field, value, seq=1, category="environment"):
    return {"category": category, "field": field, "value": value, "source_seq": seq, "quote": value}


@pytest.mark.parametrize(("text", "field", "value"), [
    ("同事用 VS Code，我自己用其他编辑器", "ide", "VS Code"),
    ("客户用 Python，我自己写其他语言", "language", "Python"),
    ("同事的本机运行时是 Node.js 20", "runtime", "Node.js 20"),
    ("同事说，我使用 VS Code", "ide", "VS Code"),
    ("我本次临时用 PyCharm", "ide", "PyCharm"),
    ("我在远程服务器上用 Node.js 20", "runtime", "Node.js 20"),
    ("如果需要调试，我使用 PyCharm", "ide", "PyCharm"),
    ("我考虑从 PyCharm 切换到 VS Code", "ide", "VS Code"),
    ("我使用 IDE PyCharm 吗？", "ide", "PyCharm"),
])
def test_rule_and_model_reject_nonpersonal_or_nondurable_environment(store, text, field, value):
    memory = ScopedMemory(store, None, None)
    rows = [{"role": "user", "seq": 1, "content": text}]
    assert memory._explicit_facts(rows) == []
    assert memory._validated_facts([candidate(field, value)], rows) == []
    assert memory._validated_facts([candidate("preference", value, category="preference")], rows) == []


def test_rule_and_model_recover_the_same_user_source_and_polarity(store):
    memory = ScopedMemory(store, None, None)
    rows = [{"role": "user", "seq": 1, "content": "我不使用 PyCharm，而是用 VS Code。我的编程语言是 Go。我的运行时是 Node.js 20。"},
            {"role": "assistant", "seq": 2, "content": "我使用 Eclipse。"}]
    proposals = [candidate("ide", "PyCharm"), candidate("ide", "VS Code"), candidate("language", "Go"),
                 candidate("runtime", "Node.js 20"), candidate("ide", "Eclipse", seq=2),
                 candidate("runtime", "Go"), candidate("ide", "PyCharm", category="preference")]
    explicit = memory._explicit_facts(rows)
    assert memory._validated_facts(proposals, rows) == explicit
    assert [(f["field"], f["value"], f["operation"]) for f in explicit] == [
        ("ide", "PyCharm", "revoke"), ("ide", "VS Code", "set"), ("language", "Go", "set"), ("runtime", "Node.js 20", "set")]
    assert explicit[0]["quote"] == "我不使用 PyCharm"


@pytest.mark.parametrize(("text", "expected"), [
    ("更正：我实际用的是 PyCharm", [("ide", "PyCharm", "set")]),
    ("我的编辑器不是 PyCharm，而是 VS Code", [("ide", "PyCharm", "revoke"), ("ide", "VS Code", "set")]),
    ("我现在的 IDE 是 VS Code", [("ide", "VS Code", "set")]),
    ("I use VS Code. I use Python.", [("ide", "VS Code", "set"), ("language", "Python", "set")]),
])
def test_editor_claims_bind_across_common_correction_forms(store, text, expected):
    facts = ScopedMemory(store, None, None)._explicit_facts([{"role": "user", "seq": 1, "content": text}])
    assert [(fact["field"], fact["value"], fact["operation"]) for fact in facts] == expected


@pytest.mark.asyncio
async def test_environment_corrections_revoke_by_value_and_ignore_out_of_order_writes(store):
    memory = ScopedMemory(store, None, None)
    first = conversation(store, message="我使用 PyCharm。我的编程语言是 Python。我的运行时是 JDK 17。")
    await memory.remember(USER, first)
    await drain(memory)
    assert memory.inspect(USER)["profile"] == {"ide": "PyCharm", "language": "Python", "runtime": "JDK 17"}

    correction = conversation(store, message="我从 PyCharm 改用 Visual Studio Code。更正，我的语言是 Go。我的运行时从 JDK 17 换成 JDK 21。")
    changed = await memory.context(USER, correction)
    assert changed["profile"] == {"ide": "Visual Studio Code", "language": "Go", "runtime": "JDK 21"}
    assert set(changed["current_environment"]["source_seqs"]) == {"ide", "language", "runtime"}
    await drain(memory)
    assert memory.inspect(USER)["profile"] == changed["profile"]

    irrelevant = conversation(store, message="我不用 PyCharm。临时我用 Vim。我不用 JDK 17。")
    await memory.remember(USER, irrelevant)
    await drain(memory)
    assert memory.inspect(USER)["profile"] == changed["profile"]

    revoke = conversation(store, message="我不再使用 VSCode。请忘掉我以前使用 Go 的记录。我停用运行时 JDK。")
    assert (await memory.context(USER, revoke))["profile"] == {}
    await drain(memory)
    with store.db(True) as db:
        older = [dict(r) for r in db.execute("SELECT seq,role,content FROM messages WHERE run_id=?", (correction,))]
        memory._merge_facts(db, {"tenant": USER.tenant, "owner": USER.user}, correction, memory._explicit_facts(older))
    assert memory.inspect(USER)["profile"] == {}
    reassert = conversation(store, message="我现在重新使用 VS Code。")
    await memory.remember(USER, reassert)
    await drain(memory)
    assert memory.inspect(USER)["profile"] == {"ide": "VS Code"}


@pytest.mark.asyncio
async def test_legacy_rows_validate_original_source_and_keep_unrelated_profile(store):
    memory = ScopedMemory(store, None, None)
    valid_prior = conversation(store, message="我的编辑器是 Vim。")
    earlier = conversation(store, message="同事用 VS Code，我自己用其他编辑器。")
    later = conversation(store, message="我的编程语言是 Python。")
    with store.db(True) as db:
        bad = db.execute("SELECT MIN(seq) FROM messages WHERE run_id=?", (earlier,)).fetchone()[0]
        good = db.execute("SELECT MIN(seq) FROM messages WHERE run_id=?", (later,)).fetchone()[0]
        db.execute("INSERT INTO memory_facts VALUES(?,?,?,?,?,?,?,?)", (USER.tenant, USER.user, "environment", "ide", "VS Code", earlier, bad, "VS Code"))
        db.execute("INSERT INTO memory_facts VALUES(?,?,?,?,?,?,?,?)", (USER.tenant, USER.user, "environment", "language", "Python", later, good, "Python"))
        db.execute("INSERT INTO memory_facts VALUES(?,?,?,?,?,?,?,?)", (USER.tenant, USER.user, "preference", "preference", "VS Code", earlier, bad, "VS Code"))
        db.execute("INSERT INTO memory_profile VALUES(?,?,?,?)", (USER.tenant, USER.user, "old_notes", "原有记录"))
        db.execute("INSERT INTO memory_profile VALUES(?,?,?,?)", (USER.tenant, USER.user, "runtime", "Node.js 18"))
    assert memory.inspect(USER)["profile"] == {"old_notes": "原有记录", "language": "Python", "runtime": "Node.js 18"}
    await memory.remember(USER, valid_prior)
    await drain(memory)
    assert memory.inspect(USER)["profile"]["ide"] == "Vim"
    revoke = conversation(store, message="我不用 Node.js 18。")
    await memory.remember(USER, revoke)
    await drain(memory)
    assert memory.inspect(USER)["profile"] == {"old_notes": "原有记录", "language": "Python", "ide": "Vim"}


FIRST = "排查背景" * 45 + "错误码 AUTH-812。约束为不得清理审计日志。已尝试重启客户端。"


def assert_early_evidence(summary, seq):
    source_lines = [line for line in summary.splitlines() if line.startswith(f"user#{seq}: ")]
    for detail in ("AUTH-812", "不得清理审计日志", "已尝试重启客户端"):
        assert any(detail in line for line in source_lines)


def test_bounded_extractive_replay_improves_over_tail_only_selection():
    rows = [{"role": "user", "seq": 1, "content": FIRST}]
    rows.extend({"role": "user", "seq": n, "content": "后来补充" * 35} for n in range(2, 34))
    baseline_additions = "\n".join(f"{row['role']}#{row['seq']}: {safe_text(row['content'], 140)}" for row in rows)
    baseline = baseline_additions[-950:]
    assert all(detail not in baseline for detail in ("AUTH-812", "不得清理审计日志", "已尝试重启客户端"))
    summary = extractive("", rows)
    assert_early_evidence(summary, 1)
    assert summary.splitlines()[-1].startswith("user#33:")
    shrunk = extractive(summary, (), limit=500)
    assert len(shrunk) <= 500
    assert_early_evidence(shrunk, 1)


@pytest.mark.asyncio
async def test_pending_gap_and_model_timeout_preserve_bounded_early_witnesses(store):
    run = conversation(store, turns=24, message=FIRST)
    with store.db() as db:
        source_seq = db.execute("SELECT MIN(seq) FROM messages WHERE run_id=?", (run,)).fetchone()[0]
    model = client_with()
    model.messages.create.side_effect = TimeoutError("synthetic offline failure")
    memory = ScopedMemory(store, None, model)
    pending = await memory.context(USER, run)
    assert pending["summary_pending"]
    assert_early_evidence(pending["summary"], source_seq)
    model.messages.create.assert_not_called()
    await drain(memory)
    complete = await memory.context(USER, run)
    assert complete["summary_upto"] > source_seq
    assert not complete["summary_pending"]
    assert_early_evidence(complete["summary"], source_seq)
    assert len(complete["summary"]) <= 1800 and len(encode(complete).encode()) <= 16000
    with store.db() as db:
        durable_summary = db.execute("SELECT content FROM memory_summary WHERE run_id=?", (run,)).fetchone()[0]
        errors = db.execute("SELECT error FROM memory_runs WHERE run_id=?", (run,)).fetchone()[0]
    assert_early_evidence(durable_summary, source_seq)
    assert "TimeoutError" in errors


@pytest.mark.asyncio
async def test_successful_model_summary_carries_early_witnesses_to_next_degraded_batch(store):
    model = client_with(response(encode({"summary": "模型摘要给出 VPN 现状。\nuser#0: 错误码 FAKE-111", "facts": []})))
    memory = ScopedMemory(store, None, model)
    run = conversation(store, turns=5, message=FIRST)
    with store.db() as db:
        seq = db.execute("SELECT MIN(seq) FROM messages WHERE run_id=?", (run,)).fetchone()[0]
    await memory.remember(USER, run)
    await drain(memory)
    with store.db() as db:
        prior = db.execute("SELECT content FROM memory_summary WHERE run_id=?", (run,)).fetchone()[0]
    assert prior.startswith("模型摘要给出 VPN 现状。")
    assert_early_evidence(prior, seq)
    assert not any(line.startswith("user#0:") for line in prior.splitlines())
    store.reply(USER, run, "补充：VPN 还是没有恢复")
    store.claim(USER, run)
    store.finish(USER, run, "completed", "确认仍待处理")
    model.messages.create.side_effect = TimeoutError("synthetic offline failure")
    await memory.remember(USER, run)
    await drain(memory)
    result = await memory.context(USER, run)
    assert_early_evidence(result["summary"], seq)
    assert "模型摘要给出 VPN 现状。" in result["summary"]


@pytest.mark.asyncio
async def test_pending_head_sample_follows_saved_summary_cursor_in_long_case(store):
    memory = ScopedMemory(store, None, None)
    run = conversation(store, message="VPN 待处理。")
    for _ in range(21):
        store.reply(USER, run, "等待处理。")
        store.claim(USER, run)
        store.finish(USER, run, "completed", "收到。")
    await memory.remember(USER, run)
    await drain(memory)
    with store.db() as db:
        upto = db.execute("SELECT upto FROM memory_summary WHERE run_id=?", (run,)).fetchone()[0]
    for text in (FIRST, *(["继续收集信息。"] * 20)):
        store.reply(USER, run, text)
        store.claim(USER, run)
        store.finish(USER, run, "completed", "等待其他信息。")
    with store.db() as db:
        source = db.execute("SELECT seq FROM messages WHERE run_id=? AND content=?", (run,FIRST)).fetchone()[0]
    assert source > upto > 32
    pending = await memory.context(USER, run)
    assert_early_evidence(pending["summary"], source)
