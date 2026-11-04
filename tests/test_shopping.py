from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import admin, guest
from remote_platform.models import LoginSession
from remote_platform.pangdonglai_catalog import PRODUCTS, SOURCES
from test_accounts import invite, register


def member(app, administrator, username):
    code = invite(administrator)['code']
    c = TestClient(app)
    guest(c)
    response = register(c, code, username)
    assert response.status_code == 201
    c.headers['x-csrf-token'] = response.json()['csrf']
    return c


def payload():
    return {'items': [{'product_id': 'pdl-001', 'quantity': 2, 'note': '小包装'}],
            'contact': '测试微信', 'delivery': 'pickup', 'address': '', 'note': '', 'acknowledged': True}


def submit(c, data=None, key=None):
    return c.post('/api/v1/shopping/requests', json=data or payload(),
                  headers={'Idempotency-Key': key or str(uuid4())})


def test_catalog_requires_membership_and_contains_traceable_candidates(app, client):
    assert client.get('/api/v1/shopping/catalog').status_code == 401
    guest(client)
    assert client.get('/api/v1/shopping/catalog').status_code == 403
    assert client.get('/api/v1/shopping/requests').status_code == 403
    assert submit(client).status_code == 403
    admin(client)
    with member(app, client, 'buyer_one') as buyer:
        data = buyer.get('/api/v1/shopping/catalog').json()
        assert len(data['products']) == len({p['id'] for p in PRODUCTS}) == 100
        assert len({p['name'] for p in PRODUCTS}) == 100
        assert all(p['source_ids'] and all(s in SOURCES for s in p['source_ids']) for p in PRODUCTS)
        assert all(p['price'] is None for p in PRODUCTS)
        assert '不是销量前100名' in data['notice']
        assert buyer.get('/api/v1/shopping/catalog').headers['cache-control'] == 'no-store'


def test_request_idempotency_privacy_and_status_transitions(app, client):
    admin(client)
    with member(app, client, 'buyer_one') as buyer, member(app, client, 'buyer_two') as other:
        key = str(uuid4())
        response = submit(buyer, key=key)
        assert response.status_code == 201
        row = response.json()
        assert row['items'][0]['name'] == 'DL坚果燕麦脆'
        assert submit(buyer, key=key).json()['id'] == row['id']
        changed = payload()
        changed['items'][0]['quantity'] = 3
        assert submit(buyer, changed, key).status_code == 409
        assert len(buyer.get('/api/v1/shopping/requests').json()['items']) == 1
        assert other.get('/api/v1/shopping/requests').json()['items'] == []
        assert other.get('/api/v1/shopping/requests?all=true').status_code == 403
        path = f"/api/v1/shopping/requests/{row['id']}"
        assert other.patch(path, json={'status': 'cancelled'}).status_code == 404
        assert buyer.patch(path, json={'status': 'confirmed'}).status_code == 403
        rows = client.get('/api/v1/shopping/requests?all=true').json()['items']
        assert rows[0]['member_name'] == 'buyer_one'
        assert client.patch(path, json={'status': 'completed'}).status_code == 409
        assert client.patch(path, json={'status': 'confirmed'}).status_code == 200
        assert buyer.patch(path, json={'status': 'cancelled'}).status_code == 403
        assert client.patch(path, json={'status': 'completed'}).status_code == 200
        assert client.patch(path, json={'status': 'confirmed'}).status_code == 409
        second = submit(buyer).json()
        assert buyer.patch(f"/api/v1/shopping/requests/{second['id']}", json={'status': 'cancelled'}).status_code == 200
        # Independent from the video-generation job queue.
        assert buyer.get('/api/v1/jobs').json()['items'] == []
        buyer.headers['x-csrf-token'] = 'wrong'
        assert submit(buyer).status_code == 403
        with app.state.db.write() as s:
            for session in s.scalars(select(LoginSession)):
                session.expires_at = 0
        assert buyer.get('/api/v1/shopping/catalog').status_code == 401


def test_reject_invalid_items_and_delivery(app, client):
    admin(client)
    cases = []
    for value in [0, -1, 100, 1.5, True, '2']:
        data = payload()
        data['items'][0]['quantity'] = value
        cases.append(data)
    for value in [[], [{'product_id': 'invented', 'quantity': 1}], payload()['items'] * 2]:
        data = payload()
        data['items'] = value
        cases.append(data)
    for key, value in [('contact', '  '), ('acknowledged', False), ('delivery', 'shipping')]:
        data = payload()
        data[key] = value
        cases.append(data)
    for data in cases:
        assert submit(client, data).status_code == 422, data
    data = payload()
    data['items'][0]['name'] = '伪造商品'
    assert submit(client, data).status_code == 422
    assert client.post('/api/v1/shopping/requests', json=payload()).status_code == 400
    data = payload()
    data.update(delivery='shipping', address='上海市 测试收货地址')
    assert submit(client, data).status_code == 201


def test_alcohol_requires_adult_confirmation(client):
    admin(client)
    data = payload()
    data['items'][0]['product_id'] = next(p['id'] for p in PRODUCTS if p['adult_only'])
    assert submit(client, data).status_code == 422
    data['adult_confirmed'] = True
    assert submit(client, data).status_code == 201


def test_status_filter_and_pagination_keep_member_isolation(app, client):
    admin(client)
    with member(app, client, 'buyer_one') as buyer, member(app, client, 'buyer_two') as other:
        first = submit(buyer).json()
        assert client.patch(f"/api/v1/shopping/requests/{first['id']}", json={'status': 'confirmed'}).status_code == 200
        for _ in range(51):
            assert submit(other).status_code == 201
        result = client.get('/api/v1/shopping/requests?all=true&status=pending').json()
        assert len(result['items']) == 50 and result['next_offset'] == 50
        following = client.get('/api/v1/shopping/requests?all=true&status=pending&offset=50').json()
        assert len(following['items']) == 1 and following['next_offset'] is None
        assert len({r['id'] for r in result['items'] + following['items']}) == 51
        filtered = client.get('/api/v1/shopping/requests?all=true&status=confirmed').json()
        assert [r['id'] for r in filtered['items']] == [first['id']]
        assert buyer.get('/api/v1/shopping/requests?status=pending').json()['items'] == []
        assert other.get('/api/v1/shopping/requests?status=confirmed').json()['items'] == []
        assert other.get('/api/v1/shopping/requests?all=true&status=pending').status_code == 403
        assert client.get('/api/v1/shopping/requests?status=unknown').status_code == 422
        assert client.get('/api/v1/shopping/requests?offset=-1').status_code == 422
