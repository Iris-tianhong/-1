import csv
import json
from datetime import datetime,timezone
from pathlib import Path
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from app.cleaning import clean_file,normalize
from app.vendor import group1_cleaner
from app.main import app,filters,Change,database_status,spatial
from app.security import login,current
from fastapi.security import HTTPAuthorizationCredentials

@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    monkeypatch.setenv('API_ADMIN_PASSWORD','AdminPassword123!')
    monkeypatch.setenv('API_VIEWER_PASSWORD','ViewerPassword123!')
    monkeypatch.setenv('TOKEN_SECRET','unit-test-only-secret')

def test_cleaning_matches_original_and_preserves_zero(tmp_path):
    source=Path('samples/checkins.txt')
    summary=clean_file(source,tmp_path/'adapted')
    original,_=group1_cleaner.run(source,tmp_path/'original',False,False,False)
    assert (summary['raw_rows'],summary['clean_rows'],summary['removed_rows'])==(6,4,2)
    assert summary['zero_zero_kept']==1
    assert (tmp_path/'adapted/cleaned.tsv').read_bytes()==(tmp_path/'original/cleaned_checkins.txt').read_bytes()
    assert summary['clean_rows']==original['cleaned']['rows']

def test_numeric_time_normalization():
    assert normalize(['000','2010-10-20T07:55:27+08:00','30.0','-97.00','01'])==['0','2010-10-19T23:55:27.000000Z','30','-97','1']
    for lat in ['NaN','Infinity','91','1e-99999999']:
        with pytest.raises(ValueError):normalize(['0','2010-01-01T00:00:00Z',lat,'0','1'])

def test_header_and_optional_zero_policy(tmp_path):
    source=tmp_path/'input.txt'
    source.write_text('user_id\tcheckin_time_utc\tlatitude\tlongitude\tlocation_id\n0\t2010-01-01T00:00:00Z\t0\t0\t1\n',encoding='utf-8')
    result=clean_file(source,tmp_path/'clean',True)
    assert result['raw_rows']==1 and result['clean_rows']==0 and result['removed_rows']==1

def test_cancel_does_not_publish(tmp_path):
    with pytest.raises(InterruptedError):clean_file(Path('samples/checkins.txt'),tmp_path/'cancel',cancel=lambda:True)
    assert not (tmp_path/'cancel/cleaned.tsv').exists()

def test_tokens_reject_forgery_and_bad_password():
    token=login('admin','AdminPassword123!')['access_token']
    assert current(HTTPAuthorizationCredentials(scheme='Bearer',credentials=token))['role']=='admin'
    with pytest.raises(HTTPException):current(HTTPAuthorizationCredentials(scheme='Bearer',credentials=token+'x'))
    with pytest.raises(HTTPException):login('admin','wrong')

def test_token_expiration(monkeypatch):
    monkeypatch.setattr('app.security.time.time',lambda:1000)
    token=login('viewer','ViewerPassword123!')['access_token']
    monkeypatch.setattr('app.security.time.time',lambda:5000)
    with pytest.raises(HTTPException):current(HTTPAuthorizationCredentials(scheme='Bearer',credentials=token))

def test_cors_whitelist():
    with TestClient(app) as c:
        good=c.options('/api/checkins',headers={'Origin':'http://localhost:8000','Access-Control-Request-Method':'GET','Access-Control-Request-Headers':'authorization'})
        assert good.status_code==200 and good.headers['access-control-allow-origin']=='http://localhost:8000'
        bad=c.options('/api/checkins',headers={'Origin':'http://untrusted.invalid','Access-Control-Request-Method':'GET'})
        assert bad.status_code==400 and 'access-control-allow-origin' not in bad.headers

def test_api_authorization_before_database():
    with TestClient(app) as c:
        assert c.get('/').status_code==200
        assert c.get('/api/checkins').status_code==401
        assert c.get('/api/checkins/spatial?bbox=-1,-1,1,1').status_code==401
        token=c.post('/api/login',json={'username':'viewer','password':'ViewerPassword123!'}).json()['access_token']
        headers={'Authorization':'Bearer '+token,'Idempotency-Key':'test'}
        body={'user_id':0,'checkin_time_utc':'2010-01-01T00:00:00Z','latitude':'1','longitude':'2','location_id':1}
        assert c.post('/api/checkins',headers=headers,json=body).status_code==403
        assert c.get('/api/import-tasks',headers=headers).status_code==403
        assert c.get('/api/checkins?include_deleted=true',headers=headers).status_code==403
        assert c.get('/api/checkins/spatial?bbox=-1,-1,1,1&include_deleted=true',headers=headers).status_code==403

def test_spatial_predicates_and_mutation_contract():
    sql,args=filters(0,None,None,None,'170,-10,-170,10')
    assert ' OR ' in sql and args[0]==0 and len(args)==7
    with pytest.raises(HTTPException):filters(None,None,None,None,'nan,0,1,2')
    with pytest.raises(ValueError):Change(expected_version=1,user_id=9)
    with pytest.raises(HTTPException) as e:filters(None,None,datetime(2010,1,1),datetime(2010,1,2,tzinfo=timezone.utc),None)
    assert e.value.status_code==422

def test_deleted_filter_defaults_to_active_records():
    active_sql,_=filters(None,None,None,None,None)
    all_sql,_=filters(None,None,None,None,None,include_deleted=True)
    assert 'deleted_at IS NULL' in active_sql
    assert 'deleted_at IS NULL' not in all_sql

def test_statistics_api_has_no_timezone_override():
    parameters=app.openapi()['paths']['/api/users/{uid}/time-distribution']['get']['parameters']
    assert 'timezone' not in {parameter['name'] for parameter in parameters}

def test_database_status_aggregates_real_placement_rows_and_marks_partial_failure(monkeypatch):
    nodes=[
        {'nodename':'worker1','nodeport':5433,'isactive':True,'noderole':'primary'},
        {'nodename':'worker2','nodeport':5434,'isactive':True,'noderole':'primary'}
    ]
    shards=[{'shardid':1,'shardminvalue':'0','shardmaxvalue':'10'}]

    class Result:
        def __init__(self,rows):self.rows=rows
        def fetchall(self):return self.rows
        def fetchone(self):return self.rows[0]

    class Connection:
        placements=[]
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def execute(self,sql,params=None):
            if 'pg_dist_node' in sql:return Result(nodes)
            if 'pg_dist_shard' in sql:return Result(shards)
            if 'run_command_on_placements' in sql:return Result(self.placements)
            return Result([{'stored':5,'active':4}])

    connection=Connection()
    monkeypatch.setattr('app.main.connection',lambda:connection)
    connection.placements=[
        {'nodename':'worker1','nodeport':5433,'shardid':1,'success':True,'result':'2,2'},
        {'nodename':'worker1','nodeport':5433,'shardid':2,'success':True,'result':'1,1'},
        {'nodename':'worker2','nodeport':5434,'shardid':3,'success':True,'result':'2,1'}
    ]
    status=database_status({'role':'admin'})
    assert status['node_rows_consistent'] is True
    assert [(node['checkins_rows'],node['checkins_active_rows']) for node in status['nodes']]==[(3,3),(2,1)]
    assert [node['checkins_shards'] for node in status['nodes']]==[2,1]

    connection.placements[1]['success']=False
    connection.placements[1]['result']='worker query unavailable'
    status=database_status({'role':'admin'})
    assert status['node_rows_consistent'] is False
    assert status['nodes'][0]['checkins_row_count_status']=='failed'
    assert status['nodes'][0]['checkins_rows'] is None
    assert status['nodes'][0]['checkins_row_count_error']=='worker query unavailable'

def test_spatial_api_uses_bounded_point_samples():
    parameters=app.openapi()['paths']['/api/checkins/spatial']['get']['parameters']
    by_name={parameter['name']:parameter for parameter in parameters}
    assert 'resolution' not in by_name
    assert {'user_id','location_id','filter_bbox','include_deleted'} <= by_name.keys()
    assert by_name['max_points']['schema']['minimum']==1
    assert by_name['max_points']['schema']['maximum']==30000
    assert by_name['max_points']['schema']['default']==16000

def test_spatial_visualization_combines_viewport_and_query_filters(monkeypatch):
    class Result:
        def fetchone(self):return {'count':0,'south':None,'north':None,'west':None,'east':None}

    class Connection:
        sql='';args=[]
        def __enter__(self):return self
        def __exit__(self,*args):return False
        def execute(self,sql,args):
            self.sql=sql;self.args=list(args)
            return Result()

    connection=Connection()
    monkeypatch.setattr('app.main.connection',lambda:connection)
    result=spatial(None,None,'-100,-20,100,20',user_id=12,location_id=55,
                   filter_bbox='170,-10,-170,10',include_deleted=False,max_points=100,
                   user={'role':'viewer'})
    assert result['count']==0
    assert 'user_id=%s' in connection.sql and 'location_id=%s' in connection.sql
    assert ' AND ' in connection.sql and ' OR ' in connection.sql
    assert connection.args==[12,55,-100.0,-20.0,100.0,20.0,170.0,-10.0,10.0,-10.0,-170.0,10.0]

def test_compose_not_exposing_database():
    import yaml
    config=yaml.safe_load(Path('compose.yaml').read_text(encoding='utf-8'))
    for name in ['coordinator','worker1','worker2']:assert 'ports' not in config['services'][name]
    assert len(config['services']['api']['ports'])==1
    assert config['services']['api']['depends_on']['init']['condition']=='service_completed_successfully'
