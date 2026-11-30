"""Requires a real running Citus cluster; never substitutes SQLite for distributed tests."""
import os
import time
from uuid import uuid4
import pytest
import httpx

pytestmark=pytest.mark.skipif(not os.getenv('GOWALLA_TEST_URL'),reason='Real Citus API not running; set GOWALLA_TEST_URL')

@pytest.fixture
def client():
    with httpx.Client(base_url=os.environ['GOWALLA_TEST_URL'],timeout=120) as c:
        password=os.environ['GOWALLA_TEST_ADMIN_PASSWORD']
        response=c.post('/api/login',json={'username':'admin','password':password});response.raise_for_status()
        c.headers['Authorization']='Bearer '+response.json()['access_token']
        yield c

def test_crud_idempotency_version_delete_restore(client):
    uid=900000000000000000+int(uuid4().hex[:10],16)
    body={'user_id':uid,'checkin_time_utc':'2010-01-01T01:02:03Z','latitude':'30.1234567890123','longitude':'120.12','location_id':999,'content':'姓名 测试 学号 20260001'}
    headers={'Idempotency-Key':str(uuid4())}
    r=client.post('/api/checkins',json=body,headers=headers);assert r.status_code==201,r.text
    original=r.json();path=f"/api/users/{uid}/checkins/{original['checkin_id']}"
    try:
        assert client.post('/api/checkins',json=body,headers=headers).json()==original
        assert client.post('/api/checkins',json={**body,'content':'changed'},headers=headers).status_code==409
        r=client.patch(path,json={'expected_version':1,'content':'修改后的姓名和学号'});assert r.status_code==200,r.text
        assert r.json()['version']==2
        assert client.patch(path,json={'expected_version':1,'content':'旧版本'}).status_code==409
        assert client.patch(path,json={'expected_version':2,'user_id':1}).status_code==422
        assert client.delete(path,params={'expected_version':2}).status_code==200
        assert client.get('/api/checkins',params={'user_id':uid}).json()['items']==[]
        assert client.post(path+'/restore',json={'expected_version':3}).status_code==200
        assert len(client.get('/api/checkins',params={'user_id':uid}).json()['items'])==1
        assert client.get(f'/api/users/{uid}/time-distribution').json()['items'][0]['count']==1
    finally:
        rows=client.get('/api/checkins',params={'user_id':uid,'include_deleted':'true'}).json().get('items',[])
        for row in rows:
            if not row['deleted_at']:row=client.delete(path,params={'expected_version':row['version']}).json()
            client.delete(path.replace('/api/','/api/admin/')+'/permanent',params={'expected_version':row['version']})

def wait_task(c,ident,target):
    deadline=time.time()+120
    while time.time()<deadline:
        r=c.get('/api/import-tasks/'+ident);r.raise_for_status();data=r.json()
        if data['state']==target:return data
        assert data['state'] not in ['clean_failed','load_failed'],data
        time.sleep(.5)
    pytest.fail('Task did not reach '+target)

def test_file_pipeline_and_reimport(client):
    uid=900000000000000000+int(uuid4().hex[:10],16)
    data=f'{uid}\t2010-01-01T00:00:00Z\t1\t2\t3\n'
    ids=[]
    try:
        for n in range(2):
            r=client.post('/api/import-tasks',files={'file':('test.txt',data.encode(),'text/plain')});assert r.status_code==201,r.text
            ident=r.json()['task_id'];ids.append(ident);task=wait_task(client,ident,'ready');assert task['clean_rows']==1
            assert client.post(f'/api/import-tasks/{ident}/load').status_code==200
            done=wait_task(client,ident,'completed')
            assert done['inserted_rows']==(1 if n==0 else 0)
            assert done['duplicate_rows']==(0 if n==0 else 1)
    finally:
        rows=client.get('/api/checkins',params={'user_id':uid}).json().get('items',[])
        for row in rows:
            path=f"/api/users/{uid}/checkins/{row['checkin_id']}"
            deleted=client.delete(path,params={'expected_version':row['version']}).json()
            client.delete(path.replace('/api/','/api/admin/')+'/permanent',params={'expected_version':deleted['version']})
