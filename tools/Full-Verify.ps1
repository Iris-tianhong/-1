#requires -Version 5.1
[CmdletBinding()]
param([string]$PackageDirectory, [string]$DataFile)
$ErrorActionPreference = 'Stop'
$toolsDirectory = $PSScriptRoot
$initialDirectory = Get-Location
$savedEnvironment = @{}
$evidence = $null
$stage = 'environment'
$report = [ordered]@{ time = (Get-Date -Format o); computer = $env:COMPUTERNAME; ok = $false;
    stages = [ordered]@{ environment = 'not_executed'; nodes_before = 'not_executed'; full_import = 'not_executed'; nodes_after_import = 'not_executed'; container_restart = 'not_executed'; persistence = 'not_executed' };
    error = $null; pending = @('Windows computer reboot verification: not executed.', 'Failure injection and backup/restore: not executed; independent instance required.', 'Hotspot test on a physical second device: not executed.') }
function Docker-Result([string[]]$Arguments) {
    $old = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = @(& $script:DockerExe @Arguments 2>&1 | ForEach-Object { $_.ToString() }) -join "`n"
        return [pscustomobject]@{ code = $LASTEXITCODE; text = $output }
    } finally { $ErrorActionPreference = $old }
}
function Docker-Required([string[]]$Arguments) {
    $r = Docker-Result $Arguments
    if ($r.code -ne 0) { throw ('Docker操作失败：' + ($Arguments[0..([Math]::Min(1,$Arguments.Count-1))] -join ' ')) }
    return $r.text
}
function Save-Json($Value,[string]$Name) { $Value | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath (Join-Path $script:evidence $Name) -Encoding UTF8 }
function Nodes([string]$Name) {
    $sql = @'
WITH counts AS (SELECT * FROM run_command_on_shards('checkins','SELECT count(*) FROM %s')),
workers AS (SELECT s.nodename,bool_and(c.success) AS success,
sum(CASE WHEN c.success THEN c.result::bigint END) AS rows
FROM counts c JOIN citus_shards s USING(shardid) WHERE s.table_name='checkins'::regclass GROUP BY s.nodename)
SELECT json_build_object('total',(SELECT count(*) FROM checkins),'workers',(SELECT json_agg(workers ORDER BY nodename) FROM workers));
'@
    $value = (Docker-Required @('compose','exec','-T','coordinator','psql','-U','postgres','-d','gowalla','-At','-v','ON_ERROR_STOP=1','-c',$sql)) | ConvertFrom-Json
    Save-Json $value $Name
    if (@($value.workers).Count -ne 2) { throw '工作节点数量不等于2。' }
    $sum = 0L
    foreach ($worker in $value.workers) {
        if ($worker.success -ne $true -or $null -eq $worker.rows) { throw '工作节点分片计数失败。' }
        $sum += [long]$worker.rows
    }
    if ($sum -ne [long]$value.total) { throw '两节点计数之和与业务总量不符。' }
    return $value
}
try {
    if ($env:OS -ne 'Windows_NT') { throw '请在部署已通过的 Windows 电脑运行。' }
    if (!$PackageDirectory) {
        foreach ($candidate in @('D:\文件\其他\测绘工程案例\offline-release-20261125-final\offline-release-20261125-final','D:\文件\其他\测绘工程案例\offline-release-20261125-final')) {
            if (Test-Path -LiteralPath (Join-Path $candidate 'gowalla-system\artifacts\receiver\receiver-instance.json')) { $PackageDirectory = $candidate; break }
        }
        if (!$PackageDirectory) { $PackageDirectory = Read-Host '请粘贴之前部署成功的完整离线包外层目录' }
    }
    $PackageDirectory = (Resolve-Path -LiteralPath ($PackageDirectory.Trim().Trim('"'))).Path
    $projectDirectory = Join-Path $PackageDirectory 'gowalla-system'
    $markerPath = Join-Path $projectDirectory 'artifacts\receiver\receiver-instance.json'
    if (!(Test-Path -LiteralPath $markerPath)) { throw '没有找到此前部署工具生成的实例标记，停止以避免操作未知业务库。' }
    $marker = Get-Content -LiteralPath $markerPath -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($marker.project_directory -ne $projectDirectory -or $marker.project -ne 'gowalla') { throw '部署实例路径或项目名不匹配。' }
    $port = [int]$marker.port
    $evidence = Join-Path $projectDirectory ('artifacts\receiver\full-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    New-Item -ItemType Directory -Path $evidence | Out-Null
    $report.package_directory = $PackageDirectory
    $report.runtime_directory = $marker.runtime_directory
    Set-Location -LiteralPath $projectDirectory
    $cli = Get-Command docker.exe -ErrorAction SilentlyContinue
    if ($cli) { $DockerExe = $cli.Source }
    else {
        foreach ($candidate in @("$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin\docker.exe",'D:\文件\其他\测绘工程案例\software\DockerDesktop\resources\bin\docker.exe',"$env:ProgramFiles\Docker\Docker\resources\bin\docker.exe")) {
            if (Test-Path -LiteralPath $candidate) { $DockerExe = $candidate; break }
        }
    }
    if (!$DockerExe) { throw '找不到已有 Docker CLI，请打开 Docker Desktop 后重试。' }
    if ($env:DOCKER_HOST -and $env:DOCKER_HOST -notlike 'npipe://*') { throw 'DOCKER_HOST 指向非本机引擎。' }
    $context = (Docker-Required @('context','show')).Trim()
    $endpoints = (Docker-Required @('context','inspect',$context,'--format','{{json .Endpoints}}')) | ConvertFrom-Json
    if (!$env:DOCKER_HOST -and $endpoints.docker.Host -notlike 'npipe://*') { throw 'Docker 上下文指向非本机引擎。' }
    foreach ($key in @('PATH','COMPOSE_PROJECT_NAME','COMPOSE_FILE','COMPOSE_PROFILES','COMPOSE_ENV_FILES','DB_PASSWORD','APP_DB_PASSWORD','TOKEN_SECRET','API_ADMIN_PASSWORD','API_VIEWER_PASSWORD','BIND_ADDRESS','API_PORT','CORS_ORIGINS','RUNTIME_DIR','MAX_UPLOAD_BYTES','DB_SHARED_BUFFERS','DB_MAX_WAL_SIZE')) {
        $savedEnvironment[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
        if ($key -ne 'PATH') { [Environment]::SetEnvironmentVariable($key,$null,'Process') }
    }
    $env:PATH = (Split-Path -Parent $DockerExe) + ';' + $env:PATH
    $env:COMPOSE_PROJECT_NAME = 'gowalla'
    $engine = (Docker-Required @('info','--format','{{.OSType}}/{{.Architecture}}')).Trim()
    if ($engine -notin @('linux/x86_64','linux/amd64')) { throw '引擎不是Linux/amd64。' }
    $report.engine = $engine
    $report.docker_path = $DockerExe
    foreach ($service in @('coordinator','worker1','worker2','api','jobs')) {
        $id = (Docker-Required @('compose','ps','-q',$service)).Trim()
        if (!$id) { throw ('服务未运行：' + $service) }
        $labels = (Docker-Required @('inspect','--format','{{json .Config.Labels}}',$id)) | ConvertFrom-Json
        if ($labels.'com.docker.compose.project.working_dir'.Replace('/','\').TrimEnd('\') -ne $projectDirectory.TrimEnd('\')) { throw '容器不属于此前确认的项目目录。' }
    }
    $report.stages.environment = 'passed'

    if (!$DataFile) {
        Add-Type -AssemblyName System.Windows.Forms
        $dialog = New-Object System.Windows.Forms.OpenFileDialog
        $dialog.Title = '选择老师提供的签到数据：.txt.gz 或已解压的 .txt'
        $dialog.Filter = 'Gowalla data (*.gz;*.txt)|*.gz;*.txt|All files (*.*)|*.*'
        $dialog.CheckFileExists = $true
        if ($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { throw '未选择数据文件，本次全量验收尚未开始。' }
        $DataFile = $dialog.FileName
        $dialog.Dispose()
    }
    $DataFile = (Resolve-Path -LiteralPath ($DataFile.Trim().Trim('"'))).Path
    $report.source_file = $DataFile
    Write-Host ('已选择：' + $DataFile)

    $stage = 'nodes_before'
    $before = Nodes 'nodes-before.json'
    $report.stages.nodes_before = 'passed'
    $stage = 'full_import'
    $runId = [guid]::NewGuid().ToString('N')
    $containerDirectory = '/runtime/receiver-full/' + $runId
    $containerScript = $containerDirectory + '/full_data_acceptance.py'
    $containerInput = $containerDirectory + '/teacher-input.dat'
    $report.container_run_directory = $containerDirectory
    Docker-Required @('compose','exec','-T','api','python','-c',("from pathlib import Path; Path('" + $containerDirectory + "').mkdir(parents=True, exist_ok=False)")) | Out-Null
    Write-Host '正在复制老师数据到本机运行目录。随后将自动解压、校验、首次导入和完整重复导入；数据和任务均保留。'
    Docker-Required @('compose','cp',$DataFile,('api:' + $containerInput)) | Out-Null
    Docker-Required @('compose','cp',(Join-Path $toolsDirectory 'full_data_acceptance.py'),('api:' + $containerScript)) | Out-Null
    $old = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $DockerExe compose exec -T api python $containerScript run $containerInput | Tee-Object -FilePath (Join-Path $evidence 'full-progress.txt')
        $fullExit = $LASTEXITCODE
    } finally { $ErrorActionPreference = $old }
    Docker-Required @('compose','cp',('api:' + $containerDirectory + '/full-result.json'),(Join-Path $evidence 'full-result.json')) | Out-Null
    $full = Get-Content -LiteralPath (Join-Path $evidence 'full-result.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    if ($fullExit -ne 0 -or !$full.ok) { throw ('全量验收停止：' + $full.failure + '。已提交数据与任务保留，未自动重试。') }
    $report.stages.full_import = 'passed'

    $stage = 'nodes_after_import'
    $afterImport = Nodes 'nodes-after-import.json'
    if ([long]$afterImport.total -ne [long]$full.snapshot_after_reimport.database.checkins.stored) { throw '导入后API业务计数与物理节点计数不一致。' }
    $report.total_after_import = $afterImport.total
    $report.stages.nodes_after_import = 'passed'

    $stage = 'container_restart'
    Write-Host '全量与重复导入已通过。现在停止并启动本项目容器，验证数据持久化；此操作不会重启Windows。'
    & (Join-Path $projectDirectory 'scripts\Stop.ps1') | Out-String | Set-Content -LiteralPath (Join-Path $evidence 'container-stop.txt') -Encoding UTF8
    & (Join-Path $projectDirectory 'scripts\Start.ps1') -Offline | Out-String | Set-Content -LiteralPath (Join-Path $evidence 'container-start.txt') -Encoding UTF8
    $deadline = (Get-Date).AddMinutes(4)
    $ready = $false
    do {
        try { $health = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $port + '/api/health') -TimeoutSec 5; $ready = $health.status -eq 'ok' } catch { $ready = $false }
        if (!$ready) { Start-Sleep -Seconds 2 }
    } while (!$ready -and (Get-Date) -lt $deadline)
    if (!$ready) { throw '容器启动后API未及时恢复，请保留数据并发回证据包。' }
    $gatewayReady = $false
    do {
        try {
            $gatewayHealth = Invoke-RestMethod -Uri 'http://127.0.0.1:8080/health' -TimeoutSec 5
            $gatewayReady = $gatewayHealth.status -eq 'ok'
        } catch { $gatewayReady = $false }
        if (!$gatewayReady) { Start-Sleep -Seconds 2 }
    } while (!$gatewayReady -and (Get-Date) -lt $deadline)
    if (!$gatewayReady) { throw '容器重启后 8080 网关未就绪。' }
    $report.stages.container_restart = 'passed'

    $stage = 'persistence'
    $snapshot = (Docker-Required @('compose','exec','-T','api','python',$containerScript,'snapshot')) | ConvertFrom-Json
    Save-Json $snapshot 'snapshot-after-restart.json'
    $beforeSnapshot = $full.snapshot_after_reimport
    if ($snapshot.sample_fingerprint -ne $beforeSnapshot.sample_fingerprint -or $snapshot.sample_rows -ne $beforeSnapshot.sample_rows -or $snapshot.database.checkins.stored -ne $beforeSnapshot.database.checkins.stored -or $snapshot.database.checkins.active -ne $beforeSnapshot.database.checkins.active) { throw '容器重启前后的记录计数或样本指纹不一致。' }
    $afterRestart = Nodes 'nodes-after-restart.json'
    if ($afterRestart.total -ne $afterImport.total) { throw '容器重启前后节点计数不一致。' }
    $report.stages.persistence = 'passed'
    $report.ok = $true
    Write-Host '全量导入、重复导入、两节点计数和容器重启持久化验收已通过。' -ForegroundColor Green
} catch {
    $report.stages[$stage] = 'failed'
    $report.error = $_.Exception.Message
    Write-Host ('已停止：' + $report.error) -ForegroundColor Yellow
    Write-Host '本轮没有删除或覆盖已有签到记录、密码配置或数据卷。请保留任务和数据，发回本轮证据包。'
} finally {
    if ($evidence) {
        Save-Json $report 'result.json'
        $lines = @('# 接收端全量数据验收报告', '', ('时间：' + $report.time), ('电脑：' + $report.computer), ('实际数据文件：' + $report.source_file), ('项目目录：' + $projectDirectory), ('Docker CLI：' + $report.docker_path), '', '| 阶段 | 结果 |', '|---|---|')
        foreach ($s in $report.stages.GetEnumerator()) { $lines += ('| ' + $s.Key + ' | ' + $s.Value + ' |') }
        $lines += @('', ('本轮全部通过：' + $report.ok), ('导入后业务总量：' + $report.total_after_import))
        if ($full) {
            $lines += @('', '| 导入任务 | 原始 | 清洗保留 | 剔除 | 新增 | 数据库重复 |', '|---|---:|---:|---:|---:|---:|')
            foreach ($task in $full.tasks) { $lines += ('| ' + $task.task_id + ' | ' + $task.raw_rows + ' | ' + $task.clean_rows + ' | ' + $task.removed_rows + ' | ' + $task.inserted_rows + ' | ' + $task.duplicate_rows + ' |') }
        }
        if ($report.error) { $lines += ('停止原因：' + $report.error) }
        $lines += @('', '本轮保留全量业务数据、源文件及任务。完整清洗和入库结果由接收电脑实际执行取得。', '容器停止/启动持久化不等于Windows整机重启验证，也不等于故障恢复或多主机高可用。', '', '## 尚未执行', '')
        foreach ($p in $report.pending) { $lines += ('- ' + $p) }
        $lines | Set-Content -LiteralPath (Join-Path $evidence '接收端全量数据验收报告.md') -Encoding UTF8
        try { Compress-Archive -LiteralPath $evidence -DestinationPath ($evidence + '.zip') -ErrorAction Stop; Write-Host ('请发回本轮证据包：' + $evidence + '.zip') -ForegroundColor Cyan }
        catch { Write-Host ('证据目录：' + $evidence) }
    }
    foreach ($key in $savedEnvironment.Keys) { [Environment]::SetEnvironmentVariable($key,$savedEnvironment[$key],'Process') }
    Set-Location -LiteralPath $initialDirectory.Path
}
if (!$report.ok) { exit 1 }
