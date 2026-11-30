#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$PackageDirectory,
    [string]$RuntimeDirectory = 'D:\文件\其他\测绘工程案例\runtime',
    [ValidateRange(1024,65535)][int]$Port = 8000
)
$ErrorActionPreference = 'Stop'
$toolDirectory = $PSScriptRoot
$originalDirectory = Get-Location
$savedEnvironment = @{}
$evidence = $null
$result = [ordered]@{ time = (Get-Date -Format o); computer = $env:COMPUTERNAME; project = 'gowalla';
    package_directory = $null; runtime_directory = $RuntimeDirectory; port = $Port; ok = $false;
    stages = [ordered]@{ script_encoding = 'not_executed'; environment = 'not_executed'; conflicts = 'not_executed'; images = 'not_executed'; configuration = 'not_executed'; startup = 'not_executed'; nodes_before = 'not_executed'; functional_tests = 'not_executed'; nodes_after = 'not_executed' };
    pending = @('Full-data import and reimport: awaiting the local source file path.', 'Restart persistence test.', 'Failure injection and backup/restore in an independent instance.', 'Hotspot test with a real second device.');
    error = $null }
function Docker-Result([string[]]$Arguments) {
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $text = @(& $script:DockerExe @Arguments 2>&1 | ForEach-Object { $_.ToString() }) -join "`n"
        $code = $LASTEXITCODE
        return [pscustomobject]@{ code = $code; text = $text }
    } finally { $ErrorActionPreference = $oldPreference }
}
function Require-Docker([string[]]$Arguments) {
    $answer = Docker-Result $Arguments
    if ($answer.code -ne 0) { throw ('Docker command failed: ' + ($Arguments[0..([Math]::Min(1,$Arguments.Count-1))] -join ' ')) }
    return $answer.text
}
function Save-Json($Data, [string]$Name) {
    $Data | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath (Join-Path $script:evidence $Name) -Encoding UTF8
}
function Stage([string]$Name) {
    $script:currentStage = $Name
    Write-Host ("`n=== " + $Name + ' ===') -ForegroundColor Cyan
}
function Node-Counts([string]$Filename) {
    $sql = @'
WITH counts AS (
 SELECT * FROM run_command_on_shards('checkins','SELECT count(*) FROM %s')
), per_worker AS (
 SELECT s.nodename, bool_and(c.success) AS success,
 sum(CASE WHEN c.success THEN c.result::bigint END) AS rows
 FROM counts c JOIN citus_shards s USING(shardid)
 WHERE s.table_name='checkins'::regclass GROUP BY s.nodename
)
SELECT json_build_object('total',(SELECT count(*) FROM checkins),
 'workers',(SELECT json_agg(per_worker ORDER BY nodename) FROM per_worker));
'@
    $output = Require-Docker @('compose','exec','-T','coordinator','psql','-U','postgres','-d','gowalla','-At','-v','ON_ERROR_STOP=1','-c',$sql)
    $counts = $output | ConvertFrom-Json
    Save-Json $counts $Filename
    if (@($counts.workers).Count -ne 2) { throw 'Expected exactly two worker nodes.' }
    $sum = 0L
    foreach ($worker in $counts.workers) {
        if ($worker.success -ne $true -or $null -eq $worker.rows) { throw 'A worker shard count failed.' }
        $sum += [long]$worker.rows
    }
    if ($sum -ne [long]$counts.total) { throw 'Worker row totals do not match the business total.' }
    return $counts
}
try {
    if ($env:OS -ne 'Windows_NT') { throw '请在接收端 Windows 电脑运行此脚本。' }
    if (!$PackageDirectory) {
        $candidates = @('D:\文件\其他\测绘工程案例\offline-release-20261125-final', 'D:\文件\其他\测绘工程案例\offline-release-20261125-final\offline-release-20261125-final')
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath (Join-Path $candidate 'images.tar')) { $PackageDirectory = $candidate; break }
        }
        if (!$PackageDirectory) { $PackageDirectory = Read-Host '请粘贴含 images.tar 和 gowalla-system 的离线包文件夹路径' }
    }
    $PackageDirectory = $PackageDirectory.Trim().Trim('"')
    $PackageDirectory = (Resolve-Path -LiteralPath $PackageDirectory).Path
    $projectDirectory = Join-Path $PackageDirectory 'gowalla-system'
    foreach ($required in @('images.tar','images.sha256.json','image-manifest.json','gowalla-system\compose.yaml','gowalla-system\scripts\Receiver-Preflight.ps1','gowalla-system\scripts\Import-Offline.ps1','gowalla-system\scripts\Configure.ps1','gowalla-system\scripts\Start.ps1','gowalla-system\scripts\Check.ps1')) {
        if (!(Test-Path -LiteralPath (Join-Path $PackageDirectory $required))) { throw ('离线包缺少文件：' + $required + '。请选择完整解压后的外层文件夹。') }
    }
    $result.package_directory = $PackageDirectory
    $evidenceRoot = Join-Path $projectDirectory 'artifacts\receiver'
    $evidence = Join-Path $evidenceRoot ('run-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    New-Item -ItemType Directory -Path $evidence -Force | Out-Null
    Set-Location -LiteralPath $projectDirectory

    Stage 'script_encoding'
    # Windows PowerShell 5.1 reads BOM-less source using the active ANSI codepage.
    # Preserve source bytes and add ONLY the UTF-8 BOM, with a per-file backup.
    $strictUtf8 = [System.Text.UTF8Encoding]::new($false,$true)
    $encodingChanges = @()
    $backupDirectory = Join-Path $evidenceRoot ('script-encoding-backups-' + (Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
    foreach ($scriptFile in Get-ChildItem -LiteralPath (Join-Path $projectDirectory 'scripts') -Filter '*.ps1' -File) {
        $bytes = [IO.File]::ReadAllBytes($scriptFile.FullName)
        $hasUtf8Bom = $bytes.Length -ge 3 -and $bytes[0] -eq 239 -and $bytes[1] -eq 187 -and $bytes[2] -eq 191
        $hasUtf16Bom = $bytes.Length -ge 2 -and (($bytes[0] -eq 255 -and $bytes[1] -eq 254) -or ($bytes[0] -eq 254 -and $bytes[1] -eq 255))
        if ($hasUtf8Bom -or $hasUtf16Bom) { continue }
        try { $null = $strictUtf8.GetString($bytes) }
        catch { throw ('脚本不是有效UTF-8，已保留原件，请发回核对：' + $scriptFile.Name) }
        New-Item -ItemType Directory -Path $backupDirectory -Force | Out-Null
        [IO.File]::WriteAllBytes((Join-Path $backupDirectory ($scriptFile.Name + '.original')), $bytes)
        $beforeHash = (Get-FileHash -LiteralPath $scriptFile.FullName -Algorithm SHA256).Hash
        $fixedBytes = New-Object byte[] ($bytes.Length + 3)
        $fixedBytes[0] = 239; $fixedBytes[1] = 187; $fixedBytes[2] = 191
        [Array]::Copy($bytes,0,$fixedBytes,3,$bytes.Length)
        [IO.File]::WriteAllBytes($scriptFile.FullName,$fixedBytes)
        $encodingChanges += @{ script = $scriptFile.Name; change = 'Added UTF-8 BOM; original bytes otherwise unchanged'; sha256_before = $beforeHash; sha256_after = (Get-FileHash -LiteralPath $scriptFile.FullName -Algorithm SHA256).Hash }
    }
    Save-Json @{ changed_scripts = $encodingChanges; backup_directory = $backupDirectory } 'script-encoding.json'
    foreach ($scriptFile in Get-ChildItem -LiteralPath (Join-Path $projectDirectory 'scripts') -Filter '*.ps1' -File) {
        $parseTokens = $null
        $parseErrors = $null
        $null = [System.Management.Automation.Language.Parser]::ParseFile($scriptFile.FullName,[ref]$parseTokens,[ref]$parseErrors)
        if (@($parseErrors).Count -gt 0) { throw ('脚本仍有语法错误，原文件及备份已保留：' + $scriptFile.Name) }
    }
    Write-Host ('已检查脚本编码，修复 ' + $encodingChanges.Count + ' 个文件；原件已备份。')
    $result.stages.script_encoding = 'passed'

    Stage 'environment'
    # Restrict CLI discovery to PATH, registered installations and approved locations.
    $cli = Get-Command docker.exe -ErrorAction SilentlyContinue
    if ($cli) { $DockerExe = $cli.Source }
    else {
        $roots = @('D:\文件\其他\测绘工程案例\software\DockerDesktop', "$env:ProgramFiles\Docker\Docker", "$env:LOCALAPPDATA\Programs\DockerDesktop")
        $registrations = @(Get-ItemProperty -Path @('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*','HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*') -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like '*Docker Desktop*' })
        foreach ($registration in $registrations) { if ($registration.InstallLocation) { $roots += $registration.InstallLocation } }
        foreach ($root in $roots) {
            $candidate = Join-Path $root 'resources\bin\docker.exe'
            if (Test-Path -LiteralPath $candidate) { $DockerExe = $candidate; break }
        }
    }
    if (!$DockerExe) { throw '没有找到 Docker CLI。请确认 Docker Desktop 已安装。' }
    if ($env:DOCKER_HOST -and $env:DOCKER_HOST -notlike 'npipe://*') { throw '当前 DOCKER_HOST 指向非本机管道，停止以避免操作远端引擎。' }
    $contextName = (Require-Docker @('context','show')).Trim()
    $contextEndpoints = (Require-Docker @('context','inspect',$contextName,'--format','{{json .Endpoints}}')) | ConvertFrom-Json
    if (!$env:DOCKER_HOST -and $contextEndpoints.docker.Host -notlike 'npipe://*') { throw '当前 Docker 上下文指向非本机引擎，请切换到本机 Docker Desktop。' }
    $result.docker_context = $contextName
    $engine = Require-Docker @('info','--format','{{.OSType}}/{{.Architecture}}')
    if ($engine.Trim() -notin @('linux/x86_64','linux/amd64')) { throw '本离线包要求 Linux/amd64 引擎，请在 Docker Desktop 中检查容器模式。' }
    $result.docker_path = $DockerExe
    $result.engine = $engine.Trim()
    $result.compose_version = Require-Docker @('compose','version','--short')
    $result.docker_version = Require-Docker @('version','--format','Client={{.Client.Version}} Server={{.Server.Version}}')
    $result.windows = Get-CimInstance Win32_OperatingSystem | Select-Object Caption,OSArchitecture,BuildNumber
    # Child scripts find the existing CLI without changing the machine PATH.
    $keys = @('PATH','COMPOSE_PROJECT_NAME','COMPOSE_FILE','COMPOSE_PROFILES','COMPOSE_ENV_FILES','DB_PASSWORD','APP_DB_PASSWORD','TOKEN_SECRET','API_ADMIN_PASSWORD','API_VIEWER_PASSWORD','BIND_ADDRESS','API_PORT','CORS_ORIGINS','RUNTIME_DIR','MAX_UPLOAD_BYTES','DB_SHARED_BUFFERS','DB_MAX_WAL_SIZE')
    foreach ($key in $keys) {
        $savedEnvironment[$key] = [Environment]::GetEnvironmentVariable($key,'Process')
        if ($key -ne 'PATH') { [Environment]::SetEnvironmentVariable($key,$null,'Process') }
    }
    $env:PATH = (Split-Path -Parent $DockerExe) + ';' + $env:PATH
    $env:COMPOSE_PROJECT_NAME = 'gowalla'
    & (Join-Path $projectDirectory 'scripts\Receiver-Preflight.ps1') -Port $Port 6>&1 | Out-String | Set-Content -LiteralPath (Join-Path $evidence 'preflight.txt') -Encoding UTF8
    $result.stages.environment = 'passed'

    Stage 'conflicts'
    $markerPath = Join-Path $evidenceRoot 'receiver-instance.json'
    $owned = $false
    if (Test-Path -LiteralPath $markerPath) {
        $marker = Get-Content -LiteralPath $markerPath -Encoding UTF8 -Raw | ConvertFrom-Json
        $owned = $marker.project_directory -eq $projectDirectory -and $marker.runtime_directory -eq $RuntimeDirectory -and $marker.port -eq $Port -and $marker.project -eq 'gowalla'
        if (!$owned) { throw '已有接收端实例标记与本次路径或端口不符，请保留原配置后人工核对。' }
    }
    $containerIdsText = Require-Docker @('ps','-aq','--filter','name=gowalla')
    $containerIds = @($containerIdsText -split '\r?\n' | Where-Object { $_.Trim() })
    $volumesText = Require-Docker @('volume','ls','--format','{{.Name}}','--filter','name=gowalla')
    $volumes = @($volumesText -split '\r?\n' | Where-Object { $_.Trim() })
    Save-Json @{ containers = $containerIds; volumes = $volumes } 'existing-resources.json'
    $envPath = Join-Path $projectDirectory '.env'
    if (!$owned -and ($containerIds.Count -gt 0 -or $volumes.Count -gt 0 -or (Test-Path -LiteralPath $envPath))) {
        throw '发现已有 gowalla 容器、卷或 .env，停止以避免接管现有实例。请把本轮 result.json 发回核对，不要删除配置和卷。'
    }
    foreach ($id in $containerIds) {
        $labels = (Require-Docker @('inspect','--format','{{json .Config.Labels}}',$id)) | ConvertFrom-Json
        $label = $labels.'com.docker.compose.project.working_dir'
        if (!$label -or $label.Trim().Replace('/','\').TrimEnd('\') -ne $projectDirectory.TrimEnd('\')) { throw '发现其他目录的 gowalla 容器，停止以避免接管。' }
    }
    foreach ($volume in $volumes) { if ($volume -notin @('gowalla_coordinator-data','gowalla_worker1-data','gowalla_worker2-data')) { throw '发现未知 gowalla 数据卷，请先核对实例。' } }
    $listeners = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($listeners.Count) {
        if (!$owned) { throw ('端口 ' + $Port + ' 已占用。未修改或停止现有程序。') }
        $apiId = Require-Docker @('compose','ps','-q','api')
        if (!$apiId.Trim()) { throw '端口已占用且无法确认属于本接收端 API。' }
        $bindings = (Require-Docker @('inspect','--format','{{json .NetworkSettings.Ports}}',$apiId.Trim())) | ConvertFrom-Json
        $matching = @($bindings.'8000/tcp' | Where-Object { $_.HostPort -eq [string]$Port -and $_.HostIp -eq '127.0.0.1' })
        if (!$matching.Count) { throw '端口占用与本接收端回环绑定不匹配。' }
    }
    if ($Port -eq 8080) { throw '8000 后端使用的端口不能与 8080 网关端口相同。' }
    if (@(Get-NetTCPConnection -LocalPort 8080 -State Listen -ErrorAction SilentlyContinue).Count) {
        if (!$owned) { throw '端口 8080 已占用，未停止现有程序。' }
        $gatewayId = (Require-Docker @('compose','ps','-q','gateway')).Trim()
        if (!$gatewayId) { throw '端口 8080 已占用且无法确认属于本项目网关。' }
        $gatewayBindings = (Require-Docker @('inspect','--format','{{json .NetworkSettings.Ports}}',$gatewayId)) | ConvertFrom-Json
        $matching = @($gatewayBindings.'8080/tcp' | Where-Object { $_.HostPort -eq '8080' -and $_.HostIp -eq '127.0.0.1' })
        if (!$matching.Count) { throw '8080 端口占用与本项目网关回环绑定不匹配。' }
    }
    $result.stages.conflicts = 'passed'

    Stage 'images'
    $manifest = Get-Content -LiteralPath (Join-Path $PackageDirectory 'image-manifest.json') -Encoding UTF8 -Raw | ConvertFrom-Json
    if (@($manifest).Count -ne 2) { throw '镜像清单应包含两份镜像。' }
    foreach ($image in $manifest) {
        if ($image.Os -ne 'linux' -or $image.Architecture -ne 'amd64') { throw '镜像架构不匹配。' }
        $tag = @($image.RepoTags)[0]
        if ($tag -notin @('gowalla-db:1.0.0','gowalla-app:1.0.0')) { throw '镜像标签不匹配。' }
        $prior = Docker-Result @('image','inspect','--format','{{.Id}}',$tag)
        if ($prior.code -eq 0 -and $prior.text.Trim() -ne $image.Id) { throw ('已存在不同版本的镜像标签 ' + $tag + '，停止以避免覆盖。') }
    }
    # Original script verifies images.tar SHA256 before loading. No build or pull.
    & (Join-Path $projectDirectory 'scripts\Import-Offline.ps1') -PackageDirectory $PackageDirectory | Out-String | Set-Content -LiteralPath (Join-Path $evidence 'image-load.txt') -Encoding UTF8
    $images = @()
    foreach ($image in $manifest) {
        $tag = @($image.RepoTags)[0]
        $actual = (Require-Docker @('image','inspect','--format','{{.Id}}',$tag)).Trim()
        if ($actual -ne $image.Id) { throw '加载后镜像 ID 与交付清单不一致。' }
        $images += @{ tag = $tag; id = $actual; architecture = 'linux/amd64' }
    }
    Save-Json $images 'loaded-images.json'
    $result.stages.images = 'passed'

    Stage 'configuration'
    if (!(Test-Path -LiteralPath $envPath)) {
        Write-Host '请按提示设置 admin 和 viewer 密码：不同，至少12位。密码输入不显示；不要把密码或 .env 发给他人。'
        & (Join-Path $projectDirectory 'scripts\Configure.ps1') -RuntimeDirectory $RuntimeDirectory -Port $Port
    }
    $publicSettings = @{}
    foreach ($line in Get-Content -LiteralPath $envPath -Encoding UTF8) {
        if ($line -match '^(RUNTIME_DIR|API_PORT|BIND_ADDRESS)=(.*)$') { $publicSettings[$Matches[1]] = $Matches[2] }
    }
    if ($publicSettings.API_PORT -ne [string]$Port -or $publicSettings.BIND_ADDRESS -ne '127.0.0.1' -or $publicSettings.RUNTIME_DIR.Replace('/','\').TrimEnd('\') -ne $RuntimeDirectory.TrimEnd('\')) { throw '现有配置的运行目录、端口或绑定地址不符合本次预期；配置已保留。' }
    Require-Docker @('compose','config','--quiet') | Out-Null
    $instance = @{ project = 'gowalla'; project_directory = $projectDirectory; runtime_directory = $RuntimeDirectory; port = $Port; created = (Get-Date -Format o) }
    $instance | ConvertTo-Json | Set-Content -LiteralPath $markerPath -Encoding UTF8
    $result.stages.configuration = 'passed'

    Stage 'startup'
    & (Join-Path $projectDirectory 'scripts\Start.ps1') -Offline | Out-String | Set-Content -LiteralPath (Join-Path $evidence 'startup.txt') -Encoding UTF8
    $deadline = (Get-Date).AddMinutes(4)
    $ready = $false
    do {
        try { $health = Invoke-RestMethod -Uri ('http://127.0.0.1:' + $Port + '/api/health') -TimeoutSec 5; $ready = $health.status -eq 'ok' } catch { $ready = $false }
        if (!$ready) { Start-Sleep -Seconds 2 }
    } while (!$ready -and (Get-Date) -lt $deadline)
    if (!$ready) { throw 'API未在4分钟内就绪。保留了容器和卷，请查看 Docker Desktop 状态及本轮报告。' }
    $serviceStates = @()
    foreach ($service in @('coordinator','worker1','worker2','init','api','jobs','gateway')) {
        $id = (Require-Docker @('compose','ps','-a','-q',$service)).Trim()
        if (!$id) { throw ('缺少服务：' + $service) }
        do {
            $state = (Require-Docker @('inspect','--format','{{json .State}}',$id)) | ConvertFrom-Json
            if ($service -eq 'init') { $serviceReady = $state.Status -eq 'exited' -and $state.ExitCode -eq 0 }
            else { $serviceReady = $state.Status -eq 'running' -and (!$state.Health -or $state.Health.Status -eq 'healthy') }
            if (!$serviceReady) { Start-Sleep -Seconds 2 }
        } while (!$serviceReady -and (Get-Date) -lt $deadline)
        if (!$serviceReady) { throw ('服务未在期限内就绪：' + $service) }
        $serviceStates += @{ service = $service; status = $state.Status; exit_code = $state.ExitCode; health = $state.Health.Status }
    }
    Save-Json $serviceStates 'services.json'
    $gatewayHealth = Invoke-RestMethod -Uri 'http://127.0.0.1:8080/health' -TimeoutSec 10
    if ($gatewayHealth.status -ne 'ok') { throw '8080 网关无法连接 8000 后端。' }
    $gatewayProbe = 'http://127.0.0.1:8080/api/search?start=2010-10-01T00%3A00%3A00Z&end=2010-11-01T00%3A00%3A00Z&min_lat=-90&min_lon=-180&max_lat=90&max_lon=180&limit=1'
    $search = Invoke-RestMethod -Uri $gatewayProbe -TimeoutSec 30
    if ($null -eq $search.total_returned -or $search.total_returned -ne @($search.items).Count -or $search.total_returned -gt 1) {
        throw '8080 网关查询结果格式不符合约定。'
    }
    Save-Json @{ health = $gatewayHealth.status; total_returned = $search.total_returned } 'gateway-check.json'
    $result.stages.startup = 'passed'

    Stage 'nodes_before'
    & (Join-Path $projectDirectory 'scripts\Check.ps1') | Out-String | Set-Content -LiteralPath (Join-Path $evidence 'database-check-before.txt') -Encoding UTF8
    $before = Node-Counts 'node-counts-before.json'
    $result.stages.nodes_before = 'passed'

    Stage 'functional_tests'
    Write-Host '正在验证登录、权限、查询、增删改恢复、小样本清洗入库及重复导入。通常需要1至3分钟。'
    $oldPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $testOutput = Get-Content -LiteralPath (Join-Path $toolDirectory 'receiver_acceptance.py') -Encoding UTF8 -Raw | & $DockerExe compose exec -T api python -
        $testExit = $LASTEXITCODE
    } finally { $ErrorActionPreference = $oldPreference }
    $testText = $testOutput -join "`n"
    $testText | Set-Content -LiteralPath (Join-Path $evidence 'functional-tests.json') -Encoding UTF8
    $tests = $testText | ConvertFrom-Json
    $result.functional_checks_passed = @($tests.checks | Where-Object { $_.status -eq 'passed' }).Count
    $result.test_cleanup = $tests.cleanup
    if ($testExit -ne 0 -or !$tests.ok) { throw '功能测试未全部通过。仅清理本轮自建测试记录，故障数据和任务已保留，请发回证据包核对。' }
    $result.stages.functional_tests = 'passed'

    Stage 'nodes_after'
    $after = Node-Counts 'node-counts-after.json'
    if ($before.total -ne $after.total) { throw '测试清理前后业务总量不一致，请保留数据核对。' }
    $result.stages.nodes_after = 'passed'
    $result.ok = $true
    Write-Host '本机离线部署及小样本功能验收已通过。' -ForegroundColor Green
} catch {
    if ($currentStage) { $result.stages[$currentStage] = 'failed' }
    $result.error = $_.Exception.Message
    Write-Host ('已停止：' + $result.error) -ForegroundColor Yellow
    if ($currentStage -eq 'environment') { Write-Host '若 Docker 引擎未就绪，请打开 Docker Desktop，等 Engine running 后重试。' }
    Write-Host '已保留容器、卷及已有配置。请发回本轮证据包定位失败阶段。'
} finally {
    if ($evidence) {
        Save-Json $result 'result.json'
        $lines = @('# 接收端部署测试报告', '', ('时间：' + $result.time), ('电脑：' + $result.computer), ('项目目录：' + $projectDirectory), ('运行目录：' + $RuntimeDirectory), ('Docker CLI路径：' + $result.docker_path), ('Docker版本：' + $result.docker_version), ('Compose版本：' + $result.compose_version), ('引擎：' + $result.engine), ('入口：http://127.0.0.1:' + $Port + '/'), '', '本报告由接收电脑实际运行生成，未采用发送方通过记录。', '', '| 阶段 | 结果 |', '|---|---|')
        foreach ($item in $result.stages.GetEnumerator()) { $lines += ('| ' + $item.Key + ' | ' + $item.Value + ' |') }
        $lines += @('', ('本轮部署及功能验收通过：' + $result.ok), ('功能检查通过数：' + $result.functional_checks_passed), ('测试记录清理：' + $result.test_cleanup))
        if ($result.error) { $lines += ('停止原因：' + $result.error) }
        $lines += @('', '## 尚未验证', '')
        foreach ($pending in $result.pending) { $lines += ('- ' + $pending) }
        $lines += @('', '## 运行与边界', '', '启动：在项目目录运行 scripts\Start.ps1 -Offline。停止：scripts\Stop.ps1。', '禁止删除现有数据卷；未修改防火墙，服务只绑定127.0.0.1。', '业务测试仅清理本轮自建记录，保留审计、导入任务和运行文件。', '单机容器分布式部署不等同于多主机高可用。', '报告和证据包不包含 .env、登录密码及令牌。')
        $lines | Set-Content -LiteralPath (Join-Path $evidence '接收端部署测试报告.md') -Encoding UTF8
        try {
            Compress-Archive -LiteralPath $evidence -DestinationPath ($evidence + '.zip') -ErrorAction Stop
            Write-Host ('请发回本轮证据包：' + $evidence + '.zip') -ForegroundColor Cyan
        } catch { Write-Host ('证据目录：' + $evidence) }
    }
    foreach ($key in $savedEnvironment.Keys) { [Environment]::SetEnvironmentVariable($key,$savedEnvironment[$key],'Process') }
    Set-Location -LiteralPath $originalDirectory.Path
}
if (!$result.ok) { exit 1 }
