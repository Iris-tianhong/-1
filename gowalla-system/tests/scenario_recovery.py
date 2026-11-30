"""Explicit destructive-to-test-data-only scenario. Requires local Docker and running project.
Stops/restarts jobs and worker1; run only during a maintenance/test window.
"""
import datetime as dt
import io
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4
import httpx

def compose(*args):
    # `compose start` may start dependencies in newer Compose versions; fault injection
    # must start only the named container, without reviving the deliberately stopped node.
    command=['docker','start',*[f'gowalla-{name}-1' for name in args[1:]]] if args[0]=='start' else ['docker','compose',*args]
    subprocess.run(command,check=True,stdout=subprocess.DEVNULL)

def run():
    env=dict(line.split('=',1) for line in Path('.env').read_text(encoding='utf-8').splitlines() if '=' in line)
    url='http://127.0.0.1:'+env['API_PORT']
    total=100000;first_user=800000000000000000+int(uuid4().hex[:9],16)
    start=dt.datetime(2010,1,1,tzinfo=dt.timezone.utc)
    data=''.join(f"{first_user+i%20}\t{(start+dt.timedelta(seconds=i)).isoformat()}\t30\t120\t{i}\n" for i in range(total)).encode()
    ident=None
    with httpx.Client(base_url=url,timeout=90) as c:
        auth=c.post('/api/login',json={'username':'admin','password':env['API_ADMIN_PASSWORD']});auth.raise_for_status()
        c.headers['Authorization']='Bearer '+auth.json()['access_token']
        def task():
            r=c.get('/api/import-tasks/'+ident);r.raise_for_status();return r.json()
        def wait(states,seconds=180):
            end=time.monotonic()+seconds
            while time.monotonic()<end:
                item=task()
                if item['state'] in states:return item
                time.sleep(.2)
            raise RuntimeError('Task wait timeout: '+str(task()))
        try:
            r=c.post('/api/import-tasks',files={'file':('recovery-test.txt',data,'text/plain')});r.raise_for_status();ident=r.json()['task_id']
            ready=wait(['ready','clean_failed']);assert ready['state']=='ready',ready
            c.post('/api/import-tasks/'+ident+'/load').raise_for_status()
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                before=task()
                if before['inserted_rows']>0:break
                if before['state']=='load_failed':raise RuntimeError(str(before))
                time.sleep(.05)
            assert 0<before['inserted_rows']<total,before
            compose('stop','jobs')
            paused=task();print('Paused after committed rows:',paused['inserted_rows'],flush=True)
            assert paused['inserted_rows']<total,paused
            compose('stop','worker1')
            failed=c.get('/api/checkins',params={'limit':1})
            assert failed.status_code==503,failed.text
            compose('start','jobs')
            failure=wait(['load_failed']);print('Node failure reported:',failure['state'],flush=True)
            compose('start','worker1')
            for _ in range(60):
                state=subprocess.run(['docker','inspect','--format','{{.State.Health.Status}}','gowalla-worker1-1'],capture_output=True,text=True,check=True).stdout.strip()
                if state=='healthy':break
                time.sleep(1)
            assert state=='healthy'
            c.post('/api/import-tasks/'+ident+'/load').raise_for_status()
            complete=wait(['completed','load_failed'],300)
            assert complete['state']=='completed',complete
            assert complete['inserted_rows']==total and complete['duplicate_rows']==0,complete
            query=f"SELECT count(*) FROM checkins WHERE import_task_id='{ident}'::uuid"
            result=subprocess.run(['docker','compose','exec','-T','coordinator','psql','-U','postgres','-d','gowalla','-At','-c',query],capture_output=True,text=True,check=True)
            assert int(result.stdout.strip())==total,result.stdout
            report={'passed':True,'task_id':ident,'test_rows':total,'committed_before_pause':paused['inserted_rows'],'query_during_failure_status':failed.status_code,'failure_state':failure['state'],'final_inserted':complete['inserted_rows'],'final_duplicates':complete['duplicate_rows'],'exact_stored_rows':total}
            Path('artifacts/recovery-scenario.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
            print(json.dumps(report),flush=True)
        finally:
            compose('start','worker1','jobs')
            if ident:
                current=task()
                if current['state'] not in ['completed','cancelled']:
                    c.post('/api/import-tasks/'+ident+'/cancel').raise_for_status()
                    wait(['completed','cancelled'],120)
                # Only this scenario's uploaded task records are removed; receipts/history retained.
                query=f"DELETE FROM checkins WHERE import_task_id='{ident}'::uuid"
                subprocess.run(['docker','compose','exec','-T','coordinator','psql','-U','postgres','-d','gowalla','-v','ON_ERROR_STOP=1','-c',query],check=True,stdout=subprocess.DEVNULL)

if __name__=='__main__':run()
