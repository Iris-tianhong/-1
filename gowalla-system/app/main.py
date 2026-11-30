import base64
import hashlib
import json
import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID,uuid4
import psycopg
from psycopg.types.json import Jsonb
from fastapi import FastAPI,Depends,HTTPException,UploadFile,File,Query,Header,Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse,FileResponse
from pydantic import BaseModel,Field
from .db import connection
from .security import login,current,admin
from .cleaning import normalize

ROOT=Path(os.getenv('RUNTIME_DIR','runtime')).resolve()
app=FastAPI(title='Gowalla 分布式签到数据服务',version='1.0.0')
app.add_middleware(CORSMiddleware,allow_origins=os.getenv('CORS_ORIGINS','http://localhost:8000,http://127.0.0.1:8000').split(','),allow_credentials=False,allow_methods=['GET','POST','PATCH','DELETE'],allow_headers=['Authorization','Content-Type','Idempotency-Key'])

def serial(x):
    result=jsonable_encoder(x,custom_encoder={Decimal:str})
    def safe_ids(value):
        if isinstance(value,list):return [safe_ids(v) for v in value]
        if isinstance(value,dict):return {k:str(v) if k in ['user_id','location_id','next_user'] and v is not None else safe_ids(v) for k,v in value.items()}
        return value
    return safe_ids(result)
def jsoncopy(x):return json.loads(json.dumps(x,default=str))

@app.exception_handler(psycopg.Error)
async def database_error(request:Request,error):
    if isinstance(error,psycopg.errors.UniqueViolation):return JSONResponse(status_code=409,content={'detail':'签到已存在，包括已删除记录'})
    if isinstance(error,psycopg.errors.CheckViolation):return JSONResponse(status_code=422,content={'detail':'数据库约束校验失败'})
    import logging
    logging.getLogger('gowalla').exception('Database request failed')
    return JSONResponse(status_code=503,content={'detail':'数据库服务不可用或请求未完成，请检查节点与日志'})

@app.get('/api/health')
def health():
    with connection() as c:c.execute('SELECT 1')
    return {'status':'ok','database':'coordinator reachable','note':'节点状态请查看管理接口'}

class Login(BaseModel):
    username:str=Field(max_length=50)
    password:str=Field(max_length=200)
@app.post('/api/login')
def sign_in(body:Login):return login(body.username,body.password)

class Checkin(BaseModel):
    user_id:int=Field(ge=0,le=999999999999999999)
    checkin_time_utc:str=Field(max_length=100)
    latitude:str=Field(max_length=100)
    longitude:str=Field(max_length=100)
    location_id:int=Field(ge=0,le=999999999999999999)
    content:str=Field(default='',max_length=2000)

class Change(BaseModel):
    expected_version:int=Field(ge=1)
    checkin_time_utc:str|None=Field(default=None,max_length=100)
    latitude:str|None=Field(default=None,max_length=100)
    longitude:str|None=Field(default=None,max_length=100)
    location_id:int|None=Field(default=None,ge=0,le=999999999999999999)
    content:str|None=Field(default=None,max_length=2000)
    model_config={'extra':'forbid'}

class Version(BaseModel):expected_version:int=Field(ge=1)

def values(body):
    try:return normalize([body.user_id,body.checkin_time_utc,body.latitude,body.longitude,body.location_id])
    except ValueError as e:raise HTTPException(422,str(e))

COLUMNS='user_id,checkin_id,checkin_time_utc,latitude,longitude,location_id,content,source_type,import_task_id,version,created_at,updated_at,deleted_at'
def audit(c,old,new,operation,actor):
    record=new or old
    c.execute('INSERT INTO checkin_changes(user_id,change_id,checkin_id,operation,actor,old_value,new_value) VALUES(%s,%s,%s,%s,%s,%s,%s)',
        (record['user_id'],uuid4(),record['checkin_id'],operation,actor,Jsonb(jsoncopy(old)),Jsonb(jsoncopy(new))))

@app.post('/api/checkins',status_code=201)
def create(body:Checkin,user=Depends(admin),key:str=Header(alias='Idempotency-Key',min_length=1,max_length=200)):
    vals=values(body);digest=hashlib.sha256(json.dumps([*vals,body.content],ensure_ascii=False).encode()).hexdigest()
    with connection() as c:
        # A reserved receipt row serializes concurrent identical requests on the user's shard.
        ident=uuid4()
        reserved=c.execute('INSERT INTO request_dedup(user_id,request_key,request_hash,checkin_id,response) VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING request_key',
                           (body.user_id,key,digest,ident,Jsonb({}))).fetchone()
        if not reserved:
            prior=c.execute('SELECT * FROM request_dedup WHERE user_id=%s AND request_key=%s',(body.user_id,key)).fetchone()
            if prior['request_hash']!=digest:raise HTTPException(409,'幂等键已用于不同请求')
            return prior['response']
        row=c.execute(f'INSERT INTO checkins(user_id,checkin_time_utc,latitude,longitude,location_id,checkin_id,content,source_type) VALUES(%s,%s,%s,%s,%s,%s,%s,\'manual\') RETURNING {COLUMNS}',(*vals,ident,body.content)).fetchone()
        audit(c,None,row,'create',user['sub'])
        result=serial(row)
        c.execute('UPDATE request_dedup SET response=%s WHERE user_id=%s AND request_key=%s',(Jsonb(result),body.user_id,key))
    return result

def lock_record(c,uid,ident,version):
    row=c.execute(f'SELECT {COLUMNS} FROM checkins WHERE user_id=%s AND checkin_id=%s FOR UPDATE',(uid,ident)).fetchone()
    if not row:raise HTTPException(404,'记录不存在')
    if row['version']!=version:raise HTTPException(409,'记录已变化，请刷新后重试')
    if row['import_task_id']:
        task=c.execute('SELECT state FROM import_tasks WHERE task_id=%s',(row['import_task_id'],)).fetchone()
        if task and task['state'] not in ['completed','cancelled']:raise HTTPException(409,'导入任务尚未结束，暂不能维护该记录')
    return row

@app.patch('/api/users/{uid}/checkins/{ident}')
def update(uid:int,ident:UUID,body:Change,user=Depends(admin)):
    with connection() as c:
        old=lock_record(c,uid,ident,body.expected_version)
        if old['deleted_at']:raise HTTPException(409,'请先恢复已删除记录')
        data={**old,**{k:v for k,v in body.model_dump().items() if k!='expected_version' and v is not None}}
        if isinstance(data['checkin_time_utc'],datetime):data['checkin_time_utc']=data['checkin_time_utc'].isoformat()
        valid=Checkin(**{k:str(v) if k in ['latitude','longitude'] else v for k,v in data.items() if k in Checkin.model_fields})
        vals=values(valid)
        new=c.execute(f'UPDATE checkins SET checkin_time_utc=%s,latitude=%s,longitude=%s,location_id=%s,content=%s,version=version+1,updated_at=now() WHERE user_id=%s AND checkin_id=%s RETURNING {COLUMNS}',(*vals[1:],valid.content,uid,ident)).fetchone()
        audit(c,old,new,'update',user['sub'])
    return serial(new)

def change_deleted(uid,ident,version,user,restore=False,purge=False):
    with connection() as c:
        old=lock_record(c,uid,ident,version)
        if purge:
            if not old['deleted_at']:raise HTTPException(409,'永久删除前必须先逻辑删除')
            c.execute('DELETE FROM checkins WHERE user_id=%s AND checkin_id=%s',(uid,ident));new=None
        else:
            if bool(old['deleted_at'])!=restore:raise HTTPException(409,'记录删除状态与操作不匹配')
            new=c.execute(f'UPDATE checkins SET deleted_at=%s,version=version+1,updated_at=now() WHERE user_id=%s AND checkin_id=%s RETURNING {COLUMNS}',(None if restore else datetime.now().astimezone(),uid,ident)).fetchone()
        audit(c,old,new,'purge' if purge else 'restore' if restore else 'delete',user['sub'])
    return serial(new) if new else {'purged':True}
@app.delete('/api/users/{uid}/checkins/{ident}')
def remove(uid:int,ident:UUID,expected_version:int=Query(ge=1),user=Depends(admin)):return change_deleted(uid,ident,expected_version,user)
@app.post('/api/users/{uid}/checkins/{ident}/restore')
def restore(uid:int,ident:UUID,body:Version,user=Depends(admin)):return change_deleted(uid,ident,body.expected_version,user,restore=True)
@app.delete('/api/admin/users/{uid}/checkins/{ident}/permanent')
def purge(uid:int,ident:UUID,expected_version:int=Query(ge=1),user=Depends(admin)):return change_deleted(uid,ident,expected_version,user,purge=True)

def filters(uid,lid,start,end,bbox,include_deleted=False):
    clauses=[] if include_deleted else ['deleted_at IS NULL'];args=[]
    for name,v in [('user_id',uid),('location_id',lid)]:
        if v is not None:clauses.append(name+'=%s');args.append(v)
    if start is not None:clauses.append('checkin_time_utc>=%s');args.append(start)
    if end is not None:clauses.append('checkin_time_utc<%s');args.append(end)
    for stamp in [start,end]:
        if stamp and stamp.tzinfo is None:raise HTTPException(422,'查询时间必须包含时区')
    if start and end and start>=end:raise HTTPException(422,'开始时间必须早于结束时间')
    if bbox:
        try:a,b,d,e=[float(x) for x in bbox.split(',')]
        except ValueError:raise HTTPException(422,'bbox格式为最小经度,最小纬度,最大经度,最大纬度')
        if not (-180<=a<=180 and -180<=d<=180 and -90<=b<=e<=90):raise HTTPException(422,'空间范围非法')
        if a<=d:
            clauses.append('ST_Covers(ST_MakeEnvelope(%s,%s,%s,%s,4326),geom)');args += [a,b,d,e]
        else:
            clauses.append('(ST_Covers(ST_MakeEnvelope(%s,%s,180,%s,4326),geom) OR ST_Covers(ST_MakeEnvelope(-180,%s,%s,%s,4326),geom))');args += [a,b,e,b,d,e]
    return ' AND '.join(clauses) or 'TRUE',args

@app.get('/api/checkins')
def query(user_id:int|None=None,location_id:int|None=None,start:datetime|None=None,end:datetime|None=None,bbox:str|None=None,
          limit:int=Query(default=100,ge=1,le=2000),cursor:str|None=None,include_deleted:bool=False,user=Depends(current)):
    if include_deleted and user['role']!='admin':raise HTTPException(403,'需要管理权限')
    where,args=filters(user_id,location_id,start,end,bbox,include_deleted)
    if cursor:
        try:
            stamp,uid,ident=json.loads(base64.urlsafe_b64decode(cursor.encode()))
            datetime.fromisoformat(stamp);uid=int(uid);UUID(ident)
        except (ValueError,TypeError):raise HTTPException(422,'分页游标无效')
        where+=' AND (checkin_time_utc,user_id,checkin_id)>(%s,%s,%s)';args += [stamp,uid,ident]
    with connection() as c:
        rows=c.execute(f'SELECT {COLUMNS} FROM checkins WHERE {where} ORDER BY checkin_time_utc,user_id,checkin_id LIMIT %s',(*args,limit+1)).fetchall()
    more=len(rows)>limit;rows=rows[:limit];next_cursor=None
    if more:
        r=rows[-1];next_cursor=base64.urlsafe_b64encode(json.dumps([r['checkin_time_utc'].isoformat(),r['user_id'],str(r['checkin_id'])]).encode()).decode()
    return {'items':serial(rows),'next_cursor':next_cursor,'has_more':more,'map_note':'地图最多2000点；如有下一页请缩小范围或分页，未静默返回全量'}

@app.get('/api/checkins/spatial')
def spatial(start:datetime|None=None,end:datetime|None=None,bbox:str=Query(...),
        user_id:int|None=None,location_id:int|None=None,filter_bbox:str|None=None,
        include_deleted:bool=False,max_points:int=Query(default=16000,ge=1,le=30000),user=Depends(current)):
    if include_deleted and user['role']!='admin':raise HTTPException(403,'需要管理权限')
    where,args=filters(user_id,location_id,start,end,bbox,include_deleted)
    if filter_bbox:
        query_area,query_args=filters(None,None,None,None,filter_bbox,include_deleted=True)
        where=f'({where}) AND ({query_area})';args.extend(query_args)
    with connection() as c:
        summary=c.execute(f'''
          SELECT count(*) AS count,min(latitude) AS south,max(latitude) AS north,
                 min(longitude) AS west,max(longitude) AS east
          FROM checkins WHERE {where}
        ''',args).fetchone()
        stride=max(1,(summary['count']+max_points-1)//max_points)
        rows=[]
        if summary['count']:
            rows=c.execute(f'''
              SELECT user_id,checkin_id,checkin_time_utc,latitude,longitude,location_id
              FROM checkins WHERE {where}
                AND hashtextextended(user_id::text || ':' || checkin_id::text,0) %% %s = 0
              ORDER BY hashtextextended(user_id::text || ':' || checkin_id::text,17)
              LIMIT %s
            ''',(*args,stride,max_points)).fetchall()
    extent=None
    if summary['count']:
        extent={'west':float(summary['west']),'south':float(summary['south']),
                'east':float(summary['east']),'north':float(summary['north'])}
    return {'count':summary['count'],'points':serial(rows),'sample_modulus':stride,
            'sampled_count':len(rows),'extent':extent}

@app.get('/api/locations/{lid}/users')
def location_users(lid:int,start:datetime|None=None,end:datetime|None=None,after_user:int=-1,limit:int=Query(100,ge=1,le=1000),user=Depends(current)):
    where,args=filters(None,lid,start,end,None)
    with connection() as c:rows=c.execute(f'SELECT user_id,count(*) AS checkins FROM checkins WHERE {where} AND user_id>%s GROUP BY user_id ORDER BY user_id LIMIT %s',(*args,after_user,limit+1)).fetchall()
    more=len(rows)>limit;rows=rows[:limit]
    return serial({'items':rows,'has_more':more,'next_user':rows[-1]['user_id'] if more else None})

@app.get('/api/users/{uid}/time-distribution')
def distribution(uid:int,granularity:str='day',start:datetime|None=None,end:datetime|None=None,user=Depends(current)):
    expressions={'hour':"EXTRACT(hour FROM checkin_time_utc AT TIME ZONE 'UTC')::int::text",'weekday':"EXTRACT(isodow FROM checkin_time_utc AT TIME ZONE 'UTC')::int::text",'day':"to_char(checkin_time_utc AT TIME ZONE 'UTC','YYYY-MM-DD')"}
    if granularity not in expressions:raise HTTPException(422,'粒度支持day/hour/weekday')
    where,args=filters(uid,None,start,end,None)
    with connection() as c:rows=c.execute(f'SELECT {expressions[granularity]} AS bucket,count(*) AS count FROM checkins WHERE {where} GROUP BY 1 ORDER BY 1', args).fetchall()
    if granularity!='day':rows.sort(key=lambda r:int(r['bucket']))
    return {'timezone':'UTC','granularity':granularity,'items':rows}

@app.post('/api/import-tasks',status_code=201)
def upload(file:UploadFile=File(),drop_zero_zero:bool=False,user=Depends(admin)):
    ident=uuid4();folder=ROOT/'tasks'/str(ident);folder.mkdir(parents=True)
    size=0;digest=hashlib.sha256();maximum=int(os.getenv('MAX_UPLOAD_BYTES',2147483648))
    try:
        with (folder/'source.tsv').open('wb') as f:
            while block:=file.file.read(1024*1024):
                size+=len(block)
                if size>maximum:raise HTTPException(413,'上传文件超过配置上限')
                digest.update(block);f.write(block)
        if size==0:raise HTTPException(422,'文件为空')
        with connection() as c:
            c.execute("INSERT INTO import_tasks(task_id,filename,source_sha256,source_bytes,state,drop_zero_zero) VALUES(%s,%s,%s,%s,'clean_queued',%s)",
                      (ident,Path(file.filename or 'upload.txt').name[:200],digest.hexdigest(),size,drop_zero_zero))
    except Exception:
        (folder/'source.tsv').unlink(missing_ok=True)
        raise
    return {'task_id':str(ident),'state':'clean_queued'}

def task_get(c,ident):
    row=c.execute('SELECT * FROM import_tasks WHERE task_id=%s',(ident,)).fetchone()
    if not row:raise HTTPException(404,'任务不存在')
    return row
@app.get('/api/import-tasks')
def tasks(user=Depends(admin)):
    with connection() as c:rows=c.execute('SELECT * FROM import_tasks ORDER BY created_at DESC LIMIT 50').fetchall()
    return serial(rows)
@app.get('/api/import-tasks/{ident}')
def task(ident:UUID,user=Depends(admin)):
    with connection() as c:
        row=task_get(c,ident)
    try:
        with connection() as c:
            receipts=c.execute('SELECT coalesce(sum(inserted_rows),0) AS inserted,coalesce(sum(duplicate_rows),0) AS duplicates FROM import_receipts WHERE task_id=%s',(ident,)).fetchone()
        row['inserted_rows']=int(receipts['inserted']);row['duplicate_rows']=int(receipts['duplicates'])
        row['pending_rows']=max(0,row['clean_rows']-row['inserted_rows']-row['duplicate_rows'])
        row['counts_verified']=True
    except psycopg.Error:
        # Task state is coordinator-local. Do not hide it when a receipt shard is down,
        # but never present the cached counters as an authoritative distributed total.
        row['counts_verified']=False;row['pending_rows']=None
        row['counts_warning']='提交凭证节点不可用，数量为上次摘要；恢复后重新核验'
    return serial(row)

@app.post('/api/import-tasks/{ident}/{operation}')
def task_action(ident:UUID,operation:str,user=Depends(admin)):
    with connection() as c:
        row=c.execute('SELECT * FROM import_tasks WHERE task_id=%s FOR UPDATE',(ident,)).fetchone()
        if not row:raise HTTPException(404,'任务不存在')
        if operation=='load':
            if row['state'] not in ['ready','load_failed']:raise HTTPException(409,'当前状态不能入库')
            c.execute("UPDATE import_tasks SET state='load_queued',error=NULL,cancel_requested=false,updated_at=now() WHERE task_id=%s",(ident,))
        elif operation=='retry-clean':
            if row['state']!='clean_failed':raise HTTPException(409,'当前状态不能重新清洗')
            c.execute("UPDATE import_tasks SET state='clean_queued',error=NULL,cancel_requested=false WHERE task_id=%s",(ident,))
        elif operation=='cancel':
            if row['state'] in ['completed','cancelled']:raise HTTPException(409,'任务已结束')
            if row['state'] in ['cleaning','loading']:c.execute('UPDATE import_tasks SET cancel_requested=true WHERE task_id=%s',(ident,))
            else:c.execute("UPDATE import_tasks SET state='cancelled',cancel_requested=true WHERE task_id=%s",(ident,))
        else:raise HTTPException(404,'操作不存在')
    return {'accepted':True}

@app.get('/api/import-tasks/{ident}/artifacts/{kind}')
def artifact(ident:UUID,kind:str,user=Depends(admin)):
    with connection() as c:row=task_get(c,ident)
    if row['state'] not in ['ready','load_queued','loading','load_failed','completed','cancelled'] or not row['cleaned_path']:raise HTTPException(409,'清洗结果尚不可用')
    folder=ROOT/'tasks'/str(ident)/row['cleaned_path']
    name={'cleaned':'cleaned.tsv','anomalies':'anomalies.csv'}.get(kind)
    if not name:raise HTTPException(404,'文件类型不存在')
    return FileResponse(folder/name,filename=name)

@app.get('/api/admin/database-status')
def database_status(user=Depends(admin)):
    with connection() as c:
        nodes=c.execute("SELECT nodename,nodeport,isactive,noderole FROM pg_dist_node WHERE groupid<>0 ORDER BY nodename").fetchall()
        # Reading both nodes verifies more than the coordinator-only health probe.
        total=c.execute('SELECT count(*) AS stored,count(*) FILTER(WHERE deleted_at IS NULL) AS active FROM checkins').fetchone()
        shards=c.execute("SELECT shardid,shardminvalue,shardmaxvalue FROM pg_dist_shard WHERE logicalrelid='checkins'::regclass ORDER BY shardid").fetchall()
        placements=c.execute("""
          SELECT nodename,nodeport,shardid,success,result
          FROM run_command_on_placements(
            'checkins'::regclass,
            'SELECT count(*)::text || '','' || count(*) FILTER(WHERE deleted_at IS NULL)::text FROM %%s',
            true
          )
        """,()).fetchall()
    node_counts={(node['nodename'],node['nodeport']):{
        'checkins_rows':0,'checkins_active_rows':0,'checkins_shards':0,
        'checkins_row_count_status':'ok','checkins_row_count_error':None
    } for node in nodes}
    for placement in placements:
        counts=node_counts.get((placement['nodename'],placement['nodeport']))
        if counts is None:
            continue
        counts['checkins_shards']+=1
        if not placement['success']:
            counts['checkins_row_count_status']='failed'
            counts['checkins_row_count_error']=str(placement['result'])[:200]
            continue
        try:
            stored,active=(int(value) for value in str(placement['result']).split(','))
        except (TypeError,ValueError):
            counts['checkins_row_count_status']='failed'
            counts['checkins_row_count_error']='分片返回的行数格式无效'
            continue
        counts['checkins_rows']+=stored
        counts['checkins_active_rows']+=active
    failed=any(item['checkins_row_count_status']=='failed' for item in node_counts.values())
    for item in node_counts.values():
        if item['checkins_shards']==0:
            item['checkins_row_count_status']='empty'
        if item['checkins_row_count_status']=='failed':
            item['checkins_rows']=None
            item['checkins_active_rows']=None
    node_total=sum(item['checkins_rows'] or 0 for item in node_counts.values())
    consistent=not failed and node_total==int(total['stored'])
    result_nodes=[]
    for node in nodes:
        result_nodes.append({**node,**node_counts[(node['nodename'],node['nodeport'])]})
    return serial({
        'nodes':result_nodes,'checkins':total,'shards':shards,
        'node_rows_consistent':consistent,
        'note':'节点行数来自每个 checkins 分片在实际 placement 上的精确 COUNT；查询失败会单独标记，不将部分分片结果冒充节点总数'
    })

WEB=Path(__file__).resolve().parent.parent/'web'
@app.get('/')
def homepage():return FileResponse(WEB/'index.html')
