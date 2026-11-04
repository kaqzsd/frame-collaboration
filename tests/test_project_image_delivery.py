import asyncio
import base64
import json
from uuid import uuid4

import pytest

from conftest import admin
from project_worker.executor import RPC_LINE_LIMIT, read_protocol_messages, CodexExecutor
from project_worker.failures import ExecutionFailure, describe_failure, turn_failure
from project_worker.image_delivery import collect_images
from project_worker.isolation import IsolationError
from project_worker.native import NativeWorkspace
from test_project_worker import setup_worker
from test_projects import BASE, action, create

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jS1sAAAAASUVORK5CYII=')


@pytest.mark.asyncio
async def test_large_image_rpc_and_malformed_message_are_observed():
    stream = asyncio.StreamReader(limit=RPC_LINE_LIMIT)
    queue = asyncio.Queue()
    payload = {'method': 'item/completed', 'params': {'item': {'type': 'imageGeneration', 'result': 'A' * (3 * 1024 * 1024)}}}
    stream.feed_data(json.dumps(payload).encode() + b'\n')
    stream.feed_data(b'PRIVATE_INVALID_RESPONSE\n')
    stream.feed_eof()
    await read_protocol_messages(stream, queue)
    assert await queue.get() == payload
    assert await queue.get() == {'_protocol_error': True}
    assert await queue.get() == {'_closed': True}


@pytest.mark.asyncio
async def test_full_protocol_queue_can_be_cancelled_without_hanging():
    stream = asyncio.StreamReader(limit=RPC_LINE_LIMIT)
    queue = asyncio.Queue(maxsize=1)
    stream.feed_data(b'{}\n{}\n'); stream.feed_eof()
    reader = asyncio.create_task(read_protocol_messages(stream, queue))
    await asyncio.sleep(0)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(reader, 1)


def test_image_output_is_saved_and_unrelated_paths_or_links_refused(tmp_path):
    w = NativeWorkspace(tmp_path / 'root', uuid4().hex, uuid4().hex, uuid4().hex)
    files = collect_images(w, [{'result': base64.b64encode(PNG).decode()}])
    assert len(files) == 1 and (w.output / files[0]).read_bytes() == PNG
    assert collect_images(w, [{'result': base64.b64encode(PNG).decode()}]) == files
    outside = tmp_path / 'private.png'; outside.write_bytes(PNG)
    link = w.work / 'link.png'; link.symlink_to(outside)
    for item in ({'savedPath': str(outside)}, {'savedPath': str(link)}, {'result': 'PRIVATE_NON_IMAGE'}, {'fileId': 'opaque-id'}):
        with pytest.raises(ExecutionFailure, match='图片文件'):
            collect_images(w, [item])


def test_errors_do_not_expose_provider_or_path_details():
    error = turn_failure({'codexErrorInfo': 'usageLimitExceeded', 'message': 'Bearer PRIVATE_TOKEN'})
    assert error.code == 'usage_limit'
    report = describe_failure(error, 'execution')
    assert 'PRIVATE' not in json.dumps(report)
    assert describe_failure(IsolationError('/private/SECRET'), 'delivery')['code'] == 'delivery_validation'
    assert describe_failure(TimeoutError('PRIVATE'), 'execution')['code'] == 'response_timeout'


@pytest.mark.asyncio
async def test_failed_task_returns_specific_error_and_preserves_safe_receipt(app, client, tmp_path):
    admin(client); project = create(client); action(client, project, 'submit')
    class QuotaFailure:
        async def run(self, w, snapshot, heartbeat, on_start):
            on_start(0)
            raise turn_failure({'codexErrorInfo': 'usageLimitExceeded', 'additionalDetails': 'SECRET'})
    worker, _ = setup_worker(app, tmp_path, executor=QuotaFailure())
    try:
        assert await worker.once()
        response = client.get(BASE + '/' + project['id']).json()
        assert response['status'] == 'failed'
        body = response['messages'][-1]['body']
        assert '额度不足' in body and 'usage_limit' in body
        receipts = list((worker.root / 'receipts').glob('*.json'))
        record = json.loads(receipts[0].read_text())
        assert record['failure']['code'] == 'usage_limit'
        assert 'SECRET' not in json.dumps(record)
        assert not worker.journal_path.exists()
    finally:
        await worker.api.close()


@pytest.mark.asyncio
async def test_image_notification_before_turn_response_is_delivered(tmp_path, monkeypatch):
    import sys
    w = NativeWorkspace(tmp_path / 'root', uuid4().hex, uuid4().hex, uuid4().hex)
    fake = tmp_path / 'fake-image-server'
    fake.write_text('#!' + sys.executable + '\n' + '''import json,sys
for line in sys.stdin:
 m=json.loads(line)
 if 'id' not in m: continue
 method=m['method'];result={}
 if method=='account/read':result={'account':{'type':'chatgpt'}}
 if method=='model/list':result={'data':[]}
 if method=='thread/start':result={'thread':{'id':'fake-thread','model':'fake-model'}}
 if method=='turn/start':
  result={'turn':{'id':'fake-turn'}}
  print(json.dumps({'method':'item/completed','params':{'item':{'type':'imageGeneration','status':'completed','result':PNG,'padding':'X'*(3*1024*1024)}}}),flush=True)
 print(json.dumps({'id':m['id'],'result':result}),flush=True)
 if method=='turn/start':
  print(json.dumps({'method':'item/completed','params':{'item':{'type':'agentMessage','phase':None,'text':'图片已生成'}}}),flush=True)
  print(json.dumps({'method':'turn/completed','params':{'turn':{'id':'fake-turn','status':'completed'}}}),flush=True)
'''.replace('PNG', repr(base64.b64encode(PNG).decode())))
    fake.chmod(0o700)
    monkeypatch.setattr(w, 'stage_auth', lambda _: (w.codex / 'auth.json').write_text('synthetic'))
    async def heartbeat():pass
    snapshot={'title':'synthetic image','kind':'other','brief':'synthetic','version':0,'input_seq':0,'messages':[]}
    result=await CodexExecutor(tmp_path/'unused',timeout=15,binary=fake).run(w,snapshot,heartbeat,lambda _:None)
    assert result['outcome']=='review'
    assert list(w.output.glob('*.png'))[0].read_bytes()==PNG
    assert not (w.codex/'auth.json').exists()
    assert json.loads((w.control/'run-metrics.json').read_text())['image_generation_completed']==1
