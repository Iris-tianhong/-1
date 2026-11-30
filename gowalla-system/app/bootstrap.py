import os
from pathlib import Path
import psycopg
from psycopg import sql

def main():
    url=os.environ['DATABASE_URL']
    for host in ['worker1','worker2','coordinator']:
        with psycopg.connect(url,host=host) as c:
            if host!='coordinator':c.execute('SET LOCAL citus.enable_ddl_propagation=off')
            c.execute('CREATE EXTENSION IF NOT EXISTS postgis')
            if not c.execute("SELECT 1 FROM pg_roles WHERE rolname='gowalla_app'").fetchone():
                c.execute(sql.SQL('CREATE ROLE gowalla_app LOGIN PASSWORD {}').format(sql.Literal(os.environ['APP_DB_PASSWORD'])))
    with psycopg.connect(url) as c:
        c.execute("SELECT citus_set_coordinator_host('coordinator',5432)")
        for host in ['worker1','worker2']:
            if not c.execute('SELECT 1 FROM pg_dist_node WHERE nodename=%s AND nodeport=5432',(host,)).fetchone():
                c.execute('SELECT citus_add_node(%s,5432)',(host,))
        c.execute('SET citus.shard_count=16')
        # schema.sql contains only individual DDL/SELECT statements, no function bodies.
        # Citus forwards DDL query strings; send one statement per execute call.
        for statement in Path('db/schema.sql').read_text(encoding='utf-8').split(';'):
            if statement.strip():c.execute(statement,prepare=False)
        c.execute('GRANT USAGE ON SCHEMA public TO gowalla_app')
        c.execute('GRANT SELECT,INSERT,UPDATE,DELETE ON checkins,checkin_changes,request_dedup,import_receipts,import_tasks TO gowalla_app')
    # Explicit worker grants also cover physical shard tables on the initial deployment.
    for host in ['worker1','worker2']:
        with psycopg.connect(url,host=host) as c:
            c.execute('SET LOCAL citus.enable_ddl_propagation=off')
            c.execute('GRANT USAGE ON SCHEMA public TO gowalla_app')
            tables=c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename ~ '^(checkins|checkin_changes|request_dedup|import_receipts)_[0-9]+$'").fetchall()
            for (name,) in tables:
                c.execute(sql.SQL('GRANT SELECT,INSERT,UPDATE,DELETE ON {} TO gowalla_app').format(sql.Identifier('public',name)))
    print('Schema initialized. Runtime app role is not superuser.')

if __name__=='__main__':main()
