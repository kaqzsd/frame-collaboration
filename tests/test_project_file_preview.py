import io,zipfile
from uuid import uuid4
from PIL import Image
from conftest import admin
from test_projects import BASE,WORKER,member,create,action,executor,claim

def test_bundle_private_preview(app,client):
    admin(client);p=create(client);action(client,p,'submit')
    b=io.BytesIO();Image.new('RGB',(12,8),'blue').save(b,'PNG');data=b.getvalue();bundle=io.BytesIO()
    with zipfile.ZipFile(bundle,'w') as z:
        z.writestr('images/test.png',data);z.writestr('note.txt','note')
    r=client.post(BASE+'/'+p['id']+'/files?kind=output',content=bundle.getvalue(),headers={'X-Filename':'%E9%A1%B9%E7%9B%AE%E6%88%90%E6%9E%9C-v1.zip','Idempotency-Key':uuid4().hex})
    assert r.status_code==201,r.text
    url=BASE+'/'+p['id']+'/files/'+r.json()['id']
    r=client.post(BASE+'/'+p['id']+'/delivery',json={'version':0,'outcome':'review','body':'done'});assert r.status_code==200,r.text
    assert {f['name'] for f in client.get(BASE+'/'+p['id']).json()['files']}=={'images/test.png','note.txt'}
    r=client.get(url,params={'member':'images/test.png','preview':True});assert r.content==data and r.headers['content-type']=='image/png'
    r=client.get(url,params={'member':'images/test.png'});assert r.content==data and r.headers['content-disposition'].startswith('attachment')
    assert client.get(url,params={'member':'note.txt','preview':True}).status_code==404
    assert client.get(url,params={'member':'../secret'}).status_code==404
    version=client.get(BASE+'/'+p['id']).json()['version']
    assert client.post(BASE+'/'+p['id']+'/messages',json={'version':version,'body':'continue'},headers={'Idempotency-Key':uuid4().hex}).status_code==200
    with executor(app) as worker:
        claimed=claim(worker)
        assert claimed.status_code==200,claimed.text
        detail=claimed.json()['project']
        assert detail['files'][0]['name']=='项目成果-v1.zip'
        assert 'member' not in detail['files'][0]
    with member(app,client,'preview_other') as other:
        assert other.get(url,params={'member':'images/test.png','preview':True}).status_code==404

def test_reject_bad_members(tmp_path):
    from remote_platform.project_files import entries,image_mime
    import pytest
    p=tmp_path/'bad.zip'
    with zipfile.ZipFile(p,'w') as z:z.writestr('../secret','hidden')
    with pytest.raises(ValueError):entries(p)
    with zipfile.ZipFile(p,'w') as z:
        i=zipfile.ZipInfo('link.png');i.external_attr=0o120777<<16;z.writestr(i,'target')
    with pytest.raises(ValueError):entries(p)
    assert image_mime(b'<svg onload="alert(1)"/>') is None
