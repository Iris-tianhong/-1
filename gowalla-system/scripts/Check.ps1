$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
docker compose ps
$sql=@'
SELECT version();
SELECT extname,extversion FROM pg_extension;
SELECT nodename,nodeport,isactive FROM pg_dist_node;
SELECT count(*) AS total_checkins FROM checkins;
WITH counts AS (SELECT * FROM run_command_on_shards('checkins','SELECT count(*) FROM %s'))
SELECT s.nodename,count(*) AS shards,bool_and(c.success) AS success,
 sum(CASE WHEN c.success THEN c.result::bigint END) AS exact_stored_rows
FROM counts c JOIN citus_shards s USING(shardid)
WHERE s.table_name='checkins'::regclass GROUP BY s.nodename ORDER BY s.nodename;
'@
docker compose exec -T coordinator psql -U postgres -d gowalla -v ON_ERROR_STOP=1 -c $sql
if($LASTEXITCODE -ne 0){throw '数据库检查失败'}
Write-Host '核验success必须全部为true。并发写入时各次计数不是全局一致快照；正式核对前暂停导入和维护。'
