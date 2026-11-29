import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from conftest import admin
from remote_platform import sub2api_chat
from remote_platform.direct_replies import DirectReplies, FILE_BYTES
from remote_platform.project_models import Project
from test_project_chat import chat, staged
from test_projects import BASE, TOKEN, WORKER, action, member, upload


MODEL = 'test-direct-chat-model'
KEY = 'test-direct-gateway-credential'


@pytest.fixture(autouse=True)
def gateway_environment(monkeypatch):
    monkeypatch.setenv('PLATFORM_SUB2API_API_KEY', KEY)
    monkeypatch.setenv('PLATFORM_SUB2API_MODEL', MODEL)
    monkeypatch.setenv('PLATFORM_SUB2API_BASE_URL', sub2api_chat.API_ROOT)
    monkeypatch.delenv('PLATFORM_SUB2API_ALLOW_MEMBERS', raising=False)


@pytest.fixture
def gateway(monkeypatch):
    requests, statuses = [], []
    client = httpx.AsyncClient

    def respond(request):
        assert request.method == 'POST' and str(request.url) == sub2api_chat.API_ROOT + '/responses'
        assert request.headers['Authorization'] == 'Bearer ' + KEY
        payload = json.loads(request.content)
        assert payload['model'] == MODEL and payload['stream'] is True and payload['store'] is False
        requests.append(payload['input'])
        status = statuses.pop(0) if statuses else 200
        if status != 200:
            return httpx.Response(status, text='private upstream details: ' + KEY)
        content = [{'type': 'output_text', 'text': f'网站回复 {len(requests)}'}]
        event = {'type': 'response.completed', 'response': {
            'status': 'completed', 'output': [{'type': 'message', 'content': content}],
        }}
        return httpx.Response(200, text='data: ' + json.dumps(event) + '\n\n',
                              headers={'Content-Type': 'text/event-stream'})

    monkeypatch.setattr(sub2api_chat.httpx, 'AsyncClient',
                        lambda **opts: client(transport=httpx.MockTransport(respond), **opts))
    return requests, statuses


def new_project(c, title='网站直连测试'):
    return c.post(BASE, json={'execution_mode': 'sub2api', 'title': title, 'kind': 'other'},
                  headers={'Idempotency-Key': uuid4().hex})


def detail(c, project):
    response = c.get(f"{BASE}/{project['id']}")
    assert response.status_code == 200, response.text
    return response.json()


def test_direct_project_without_computers_is_never_claimed_by_worker(app, client, monkeypatch, gateway):
    admin(client)
    direct = app.state.direct_replies
    with monkeypatch.context() as change:
        change.setattr(direct.settings, 'project_worker_token', '')
        options = client.get(BASE + '/connection-options').json()
        assert options['items'] == [] and options['sub2api'] == {'available': True, 'model': MODEL}
        response = new_project(client)
        assert response.status_code == 201
        p = response.json()
        assert p['execution_mode'] == 'sub2api' and p['selected_model'] == MODEL
        assert detail(client, p)['executor'] is None
        change.setattr(direct, 'respond', AsyncMock())
        assert chat(client, p).status_code == 200
    assert detail(client, p)['status'] == 'queued'
    key = uuid4().hex
    claim = client.post(WORKER + '/claim', headers={'Authorization': 'Bearer ' + TOKEN, 'X-Project-Claim': key},
                        json={'claim_key': key, 'project_ids': [p['id']], 'features': ['model-selection'],
                              'auth_mode': 'chatgpt'})
    assert claim.status_code == 200 and claim.json()['project'] is None
    assert gateway[0] == []


def test_real_chat_history_is_private_and_replay_is_idempotent(client, gateway):
    admin(client)
    first, other = new_project(client).json(), new_project(client, '另一个项目').json()
    key = uuid4().hex
    for _ in range(2):
        assert chat(client, first, body='甲方需求', key=key).status_code == 200
    assert chat(client, first, body='同一键不同内容', key=key).status_code == 409
    assert chat(client, other, body='乙方私有资料').status_code == 200
    assert chat(client, first, body='甲方追问', version=1).status_code == 200
    requests, _ = gateway
    assert [[(m['role'], m['content']) for m in turn] for turn in requests] == [
        [('user', '甲方需求')], [('user', '乙方私有资料')],
        [('user', '甲方需求'), ('assistant', '网站回复 1'), ('user', '甲方追问')],
    ]
    d = detail(client, first)
    assert d['version'] == 2 and d['status'] == 'review'
    assert [(m['body'], m['version'], m['model']) for m in d['messages'] if m['kind'] == 'delivery'] == [
        ('网站回复 1', 1, MODEL), ('网站回复 3', 2, MODEL)]
    assert detail(client, other)['version'] == 1


def test_member_access_and_gateway_failure_can_retry_without_duplicate(app, client, monkeypatch, gateway):
    admin(client)
    requests, statuses = gateway
    settings = app.state.direct_replies.settings
    assert settings.sub2api_allow_members is False
    with member(app, client) as a, member(app, client, 'second_creator') as b:
        assert a.get(BASE + '/connection-options').json()['sub2api'] == {'available': False, 'model': None}
        assert new_project(a).status_code == 403
        monkeypatch.setattr(settings, 'sub2api_allow_members', True)
        p = new_project(a).json()
        assert chat(b, p).status_code == 404
        statuses.append(503)
        assert chat(a, p, body='请回应').status_code == 200
        failed = detail(a, p)
        assert failed['status'] == 'failed' and failed['version'] == 0
        assert KEY not in str(failed) and 'private upstream details' not in str(failed)
        assert not [m for m in failed['messages'] if m['kind'] == 'delivery']
        monkeypatch.setattr(settings, 'sub2api_allow_members', False)
        assert action(a, p, 'retry').status_code == 403
        assert chat(a, p).status_code == 403 and len(requests) == 1
        monkeypatch.setattr(settings, 'sub2api_allow_members', True)
        assert action(a, p, 'retry').status_code == 200
        d = detail(a, p)
        assert d['version'] == 1 and d['status'] == 'review'
        assert requests == [[{'role': 'user', 'content': '请回应'}]] * 2
        assert sum(m['kind'] == 'delivery' for m in d['messages']) == 1


def test_attachments_enter_context_only_after_send_and_invalid_files_are_removed(app, client, gateway):
    admin(client)
    p = new_project(client).json()
    for name, blob, status in [('image.png', b'image', 400), ('bad.txt', b'\xff', 400),
                               ('binary.txt', b'\x00', 400), ('large.txt', b'a' * (FILE_BYTES + 1), 413)]:
        assert upload(client, p, name=name, content=blob).status_code == status
    assert not list((app.state.direct_replies.settings.data_dir / 'project-files').iterdir())
    attachment = staged(client, p, content='附件中的约定'.encode('utf-8-sig')).json()
    assert not detail(client, p)['files']
    assert chat(client, p, body='先问一句').status_code == 200
    assert '附件中的约定' not in str(gateway[0][0])
    assert chat(client, p, body='请阅读', files=[attachment['id']], version=1).status_code == 200
    turn = gateway[0][-1]
    assert turn[-1]['role'] == 'user' and '请阅读' in turn[-1]['content']
    assert 'reference.txt' in turn[-1]['content'] and '附件中的约定' in turn[-1]['content']
    assert len(detail(client, p)['files']) == 1


def test_cancel_and_restart_fence_late_results_and_recover_queued_work(app, client, monkeypatch, gateway):
    admin(client)
    direct = app.state.direct_replies
    cancelled, interrupted, queued = (new_project(client, name).json() for name in ['取消', '中断', '待处理'])
    with monkeypatch.context() as change:
        change.setattr(direct, 'respond', AsyncMock())
        for p in (cancelled, interrupted, queued):
            assert chat(client, p, body=p['title']).status_code == 200
    cancelled_run = direct._reserve(cancelled['id'])
    assert action(client, cancelled, 'cancel').json()['cancel_requested']
    direct._finish(cancelled['id'], cancelled_run, reply='迟到旧回复')
    assert detail(client, cancelled)['status'] == 'cancelled' and chat(client, cancelled).status_code == 409
    interrupted_run = direct._reserve(interrupted['id'])
    with app.state.db.write() as s:
        s.get(Project, interrupted['id']).lease_until = 0
    fresh = DirectReplies(app.state.db, direct.settings)
    client.portal.call(fresh.recover)
    client.portal.call(fresh.recover)
    direct._finish(interrupted['id'], interrupted_run, reply='迟到旧回复')
    stopped = detail(client, interrupted)
    assert stopped['status'] == 'failed' and stopped['version'] == 0
    assert '迟到旧回复' not in str(stopped) and '迟到旧回复' not in str(detail(client, cancelled))
    assert detail(client, queued)['status'] == 'review' and detail(client, queued)['version'] == 1
    assert gateway[0] == [[{'role': 'user', 'content': '待处理'}]]


def test_followup_arriving_during_reply_is_processed_once_in_conversation_order(app, client, monkeypatch, gateway):
    admin(client)
    p = new_project(client).json()
    direct = app.state.direct_replies
    with monkeypatch.context() as change:
        change.setattr(direct, 'respond', AsyncMock())
        assert chat(client, p, body='第一问').status_code == 200
        first = direct._reserve(p['id'])
        assert first and direct._reserve(p['id']) is None
        assert chat(client, p, body='追加的问题').status_code == 200
        assert direct._messages(p['id'], first[1])[-1] == {'role': 'user', 'content': '第一问'}
        assert direct._finish(p['id'], first, reply='第一问的答复')
    client.portal.call(direct.respond, p['id'])
    client.portal.call(direct.respond, p['id'])
    assert detail(client, p)['version'] == 2
    assert gateway[0] == [[{'role': 'user', 'content': '第一问'},
                           {'role': 'assistant', 'content': '第一问的答复'},
                           {'role': 'user', 'content': '追加的问题'}]]


def test_paused_site_resumes_direct_request_once(client, gateway):
    admin(client)
    p = new_project(client).json()
    assert client.post(BASE + '/scheduler', json={'paused': True}).is_success
    assert chat(client, p).is_success
    assert detail(client, p)['status'] == 'queued' and not gateway[0]
    assert client.post(BASE + '/scheduler', json={'paused': False}).is_success
    assert detail(client, p)['status'] == 'review' and len(gateway[0]) == 1
