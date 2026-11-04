from uuid import uuid4

from conftest import admin
from test_projects import BASE, WORKER, action
from test_project_executors import computer, computer_client


def test_reasoning_validates_model_and_worker_capability_and_persists_reply(app, client):
    admin(client)
    machine = computer(client)
    project = client.post(BASE, json={'title': '推理强度测试', 'kind': 'other', 'brief': 'hello', 'executor_id': machine['id']},
                          headers={'Idempotency-Key': uuid4().hex}).json()
    path = BASE + '/' + project['id']
    with computer_client(app, machine) as w:
        assert w.post(WORKER + '/models', json={'models': [
            {'id': 'model-a', 'name': 'A', 'default': True, 'reasoning_efforts': ['low', 'high'], 'default_reasoning_effort': 'low'},
            {'id': 'model-b', 'name': 'B', 'default': False, 'reasoning_efforts': ['low'], 'default_reasoning_effort': 'low'},
        ]}).status_code == 200
        assert client.post(path + '/reasoning', json={'reasoning_effort': 'max'}).status_code == 409
        assert client.post(path + '/reasoning', json={'reasoning_effort': 'high'}).json()['reasoning_effort'] == 'high'
        assert client.get(path).json()['reasoning_effort'] == 'high'
        assert client.post(path + '/model', json={'model': 'model-b'}).json()['reasoning_effort'] is None
        assert client.post(path + '/reasoning', json={'reasoning_effort': 'high'}).status_code == 409
        assert client.post(path + '/reasoning', json={'reasoning_effort': 'low'}).status_code == 200
        action(client, project, 'submit')
        assert w.post(WORKER + '/claim', json={'claim_key': uuid4().hex, 'auth_mode': 'chatgpt', 'features': ['model-selection']}).json()['project'] is None
        claim = uuid4().hex
        response = w.post(WORKER + '/claim', json={'claim_key': claim, 'auth_mode': 'chatgpt', 'features': ['model-selection', 'reasoning-effort']})
        assert response.json()['project']['reasoning_effort'] == 'low'
        assert client.post(path + '/reasoning', json={'reasoning_effort': None}).status_code == 409
        body = {'outcome': 'waiting_input', 'body': '合成回复', 'version': 0, 'model': 'model-b', 'reasoning_effort': 'low'}
        for _ in range(2):
            assert w.post(WORKER + '/' + project['id'] + '/finish', json=body, headers={'X-Project-Claim': claim}).status_code == 200
        assert client.get(path).json()['messages'][-1]['reasoning_effort'] == 'low'


def test_reasoning_catalog_rejects_unadvertised_defaults_and_invalid_values(app, client):
    admin(client)
    with computer_client(app, computer(client)) as w:
        for efforts, default in [(['low'], 'high'), (['low', 'low'], 'low'), (['../bad'], None)]:
            assert w.post(WORKER + '/models', json={'models': [{'id': 'model-a', 'name': 'A',
                'reasoning_efforts': efforts, 'default_reasoning_effort': default}]}).status_code == 400
