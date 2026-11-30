import csv
import hashlib
import io
import json
import logging
import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4,uuid5,UUID
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from .db import connection
from .cleaning import clean_file,file_hash

ROOT=Path(os.getenv('RUNTIME_DIR','runtime')).resolve()
CHUNK_SIZE=10000
log=logging.getLogger('gowalla.jobs')
SESSION=None

@contextmanager
def worker_connection():
    if SESSION is None:
        with connection() as c:yield c
    else:
        with SESSION.transaction():
            yield SESSION

def cancelled(ident):
    with worker_connection() as c:return c.execute('SELECT cancel_requested FROM import_tasks WHERE task_id=%s',(ident,)).fetchone()['cancel_requested']
def set_state(ident,state,error=None,**fields):
    allowed={'raw_rows','clean_rows','removed_rows','inserted_rows','duplicate_rows','summary','cleaned_path'}
    assert set(fields)<=allowed
    with worker_connection() as c:
        assignments=['state=%s','error=%s','updated_at=now()']+[k+'=%s' for k in fields]
        c.execute('UPDATE import_tasks SET '+','.join(assignments)+' WHERE task_id=%s',(state,error,*fields.values(),ident))

def clean_task(task):
    ident=task['task_id'];folder=ROOT/'tasks'/str(ident);attempt=str(uuid4())
    set_state(ident,'cleaning')
    if file_hash(folder/'source.tsv')!=task['source_sha256']:raise ValueError('原始文件指纹不一致')
    def progress(raw,kept,removed):set_state(ident,'cleaning',raw_rows=raw,clean_rows=kept,removed_rows=removed)
    summary=clean_file(folder/'source.tsv',folder/attempt,task['drop_zero_zero'],progress,lambda:cancelled(ident))
    set_state(ident,'ready',raw_rows=summary['raw_rows'],clean_rows=summary['clean_rows'],removed_rows=summary['removed_rows'],summary=Jsonb(summary),cleaned_path=attempt)

def chunks(path):
    with path.open(encoding='utf-8',newline='') as f:
        reader=csv.reader(f,delimiter='\t');next(reader)
        chunk=[]
        for row in reader:
            chunk.append(row)
            if len(chunk)==CHUNK_SIZE:yield chunk;chunk=[]
        if chunk:yield chunk

def chunk_digest(rows):return hashlib.sha256(json.dumps(rows,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()

def commit_chunk(ident,number,rows):
    digest=chunk_digest(rows)
    with worker_connection() as c:
        c.execute('SET LOCAL statement_timeout=300000')
        old=c.execute('SELECT * FROM import_receipts WHERE task_id=%s AND chunk_no=%s',(ident,number)).fetchone()
        if old:
            if old['chunk_hash']!=digest:raise ValueError('分块指纹改变，禁止重试')
            return
        c.execute('CREATE TEMP TABLE stage(user_id bigint,checkin_time_utc timestamptz,latitude numeric,longitude numeric,location_id bigint,checkin_id uuid) ON COMMIT DROP')
        with c.cursor().copy('COPY stage FROM STDIN') as copy:
            for index,row in enumerate(rows):copy.write_row((*row,uuid5(UUID(str(ident)),f'{number}:{index}')))
        inserted=c.execute("INSERT INTO checkins(user_id,checkin_time_utc,latitude,longitude,location_id,checkin_id,source_type,import_task_id) SELECT user_id,checkin_time_utc,latitude,longitude,location_id,checkin_id,'file',%s FROM stage ON CONFLICT(user_id,checkin_time_utc,latitude,longitude,location_id) DO NOTHING RETURNING checkin_id",(ident,)).fetchall()
        # No coordinator-local writes in this distributed transaction. 2PC commits data and receipt.
        c.execute('INSERT INTO import_receipts(task_id,chunk_no,chunk_hash,input_rows,inserted_rows,duplicate_rows) VALUES(%s,%s,%s,%s,%s,%s)',(ident,number,digest,len(rows),len(inserted),len(rows)-len(inserted)))

def counts(ident):
    with worker_connection() as c:
        r=c.execute('SELECT coalesce(sum(input_rows),0) AS processed,coalesce(sum(inserted_rows),0) AS inserted,coalesce(sum(duplicate_rows),0) AS duplicates FROM import_receipts WHERE task_id=%s',(ident,)).fetchone()
    return {k:int(v) for k,v in r.items()}

def load_task(task):
    ident=task['task_id'];path=ROOT/'tasks'/str(ident)/task['cleaned_path']/'cleaned.tsv'
    set_state(ident,'loading')
    if file_hash(path)!=task['summary']['cleaned_sha256']:raise ValueError('清洗文件指纹不一致')
    for number,rows in enumerate(chunks(path)):
        if cancelled(ident):raise InterruptedError('入库已取消，已提交数据保留')
        commit_chunk(ident,number,rows)
        n=counts(ident);set_state(ident,'loading',inserted_rows=n['inserted'],duplicate_rows=n['duplicates'])
    n=counts(ident)
    if n['processed']!=task['clean_rows']:raise ValueError('提交凭证数量与清洗结果不一致')
    set_state(ident,'completed',inserted_rows=n['inserted'],duplicate_rows=n['duplicates'])

def run_one(task):
    cleaning=task['state'] in ['clean_queued','cleaning']
    try:
        if cancelled(task['task_id']):raise InterruptedError('任务已取消')
        (clean_task if cleaning else load_task)(task)
    except InterruptedError as e:set_state(task['task_id'],'cancelled',str(e))
    except Exception as e:
        log.exception('Task failed: %s',task['task_id'])
        set_state(task['task_id'],'clean_failed' if cleaning else 'load_failed',str(e)[:1000])

def main():
    global SESSION
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            # Session advisory lock prevents two worker instances from processing simultaneously.
            # No expiring lease lets an old live worker overlap its replacement.
            with psycopg.connect(os.environ['DATABASE_URL'],autocommit=True,connect_timeout=5,row_factory=dict_row,options='-c timezone=UTC -c statement_timeout=300000') as lock:
                if not lock.execute('SELECT pg_try_advisory_lock(71255001) AS acquired').fetchone()['acquired']:time.sleep(3);continue
                SESSION=lock
                while True:
                    lock.execute('SELECT 1')
                    with worker_connection() as c:
                        task=c.execute("SELECT * FROM import_tasks WHERE state IN ('clean_queued','cleaning','load_queued','loading') ORDER BY created_at LIMIT 1").fetchone()
                    if task:run_one(task)
                    else:time.sleep(2)
        except Exception:log.exception('Worker disconnected; reconnecting');time.sleep(5)
        finally:SESSION=None

if __name__=='__main__':main()
