import pytest

from resolvedesk.environment_memory import personal_os
from resolvedesk.quality import citation_evidence


def test_live_flash_runner_does_not_reuse_another_providers_key(monkeypatch):
    from tools import evaluate_flash_service as service

    monkeypatch.setattr(service, 'dotenv_values', lambda _: {
        'ANTHROPIC_API_KEY': 'test-only', 'ANTHROPIC_BASE_URL': 'https://example.org',
    })
    with pytest.raises(ValueError, match='DEEPSEEK_API_KEY'):
        service.flash()


def test_citations_are_resolved_for_the_current_actor_only():
    valid, hidden = 'C-' + 'a' * 24, 'C-' + 'b' * 24
    actor = object()

    class Knowledge:
        def validate_citations(self, principal, ids):
            assert principal is actor and ids == [valid, hidden]
            return {valid: dict(document_id='vpn', section='错误码', content='测试摘录')}

    ids, excerpts = citation_evidence(Knowledge(), actor, f'[{valid}] [{hidden}] [{valid}]')
    assert ids == [valid, hidden]
    assert excerpts == [dict(citation=valid, document_id='vpn', section='错误码', content='测试摘录')]


@pytest.mark.parametrize('text', [
    '假如我重装了，现在这台是 Ubuntu 24。',
    '同事说错了，我这台其实跑的是 Ubuntu 24。',
    '我准备又用回 macOS 14。',
    '同事问我现在又用回 macOS 14 了吗？',
])
def test_indirect_os_mentions_do_not_update_employee_profile(text):
    assert personal_os(text, 21) is None


@pytest.mark.parametrize('text, expected', [
    ('说错了，我这台其实跑的是 Ubuntu 24。', 'Ubuntu 24'),
    ('昨天重装了，现在这台是 Ubuntu 24。', 'Ubuntu 24'),
    ('我现在又用回 macOS 14。', 'macOS 14'),
])
def test_os_corrections_keep_verbatim_evidence(text, expected):
    fact = personal_os(text, 22)
    assert fact['value'] == expected and fact['operation'] == 'set'
    assert fact['quote'] in text and fact['source_seq'] == 22
