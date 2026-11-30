"""Administrator local acceptance helper. Does not contain credentials or fixed dataset counts."""
import json
import sys
import time
import datetime as dt
from pathlib import Path
import httpx

if __name__=='__main__':
    env=dict(line.split('=',1) for line in Path('.env').read_text(encoding='utf-8').splitlines() if '=' in line)
    resume=sys.argv[1]=='--resume'
    expected=int(sys.argv[3] if resume else sys.argv[2]) if len(sys.argv)>(3 if resume else 2) else None
    with httpx.Client(base_url='http://127.0.0.1:'+env['API_PORT'],timeout=1200) as c:
        auth=c.post('/api/login',json={'username':'admin','password':env['API_ADMIN_PASSWORD']});auth.raise_for_status()
        c.headers['Authorization']='Bearer '+auth.json()['access_token']
        if resume:ident=sys.argv[2]
        else:
            source=Path(sys.argv[1])
            with source.open('rb') as f:r=c.post('/api/import-tasks',files={'file':(source.name,f,'text/plain')})
            r.raise_for_status();ident=r.json()['task_id']
        print('TASK',ident,flush=True)
        Path('artifacts/full-import-task.txt').write_text(ident,encoding='utf-8')
        started=time.monotonic();load_started=resume
        while True:
            auth=c.post('/api/login',json={'username':'admin','password':env['API_ADMIN_PASSWORD']});auth.raise_for_status()
            c.headers['Authorization']='Bearer '+auth.json()['access_token']
            result=c.get('/api/import-tasks/'+ident);result.raise_for_status();task=result.json()
            print(json.dumps({k:task.get(k) for k in ['state','raw_rows','clean_rows','removed_rows','inserted_rows','duplicate_rows','counts_verified','error']},ensure_ascii=False),flush=True)
            if task['state']=='ready' and not load_started:
                if expected is not None:assert task['clean_rows']==expected,task
                c.post('/api/import-tasks/'+ident+'/load').raise_for_status();load_started=True
            elif task['state']=='completed':
                if expected is not None:assert task['inserted_rows']+task['duplicate_rows']==expected,task
                task['acceptance_elapsed_seconds']=round((dt.datetime.now(dt.timezone.utc)-dt.datetime.fromisoformat(task['created_at'])).total_seconds(),2)
                Path('artifacts/full-import-verification.json').write_text(json.dumps(task,ensure_ascii=False,indent=2),encoding='utf-8')
                break
            elif task['state'] in ['clean_failed','load_failed','cancelled']:raise RuntimeError(str(task))
            if time.monotonic()-started>7200:raise RuntimeError('Acceptance deadline exceeded')
            time.sleep(10)
