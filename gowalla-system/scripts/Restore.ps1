param([Parameter(Mandatory)][string]$BackupDirectory,[Parameter(Mandatory)][string]$RuntimeDirectory,[string]$ProjectName='gowalla',[int]$Port=0)
$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
if($ProjectName -notmatch '^[a-z0-9][a-z0-9_-]*$'){throw '项目名无效'}
if($Port -ne 0 -and ($Port -lt 1024 -or $Port -gt 65535)){throw '端口无效'}
$backupAbsolute=(Resolve-Path -LiteralPath $BackupDirectory).Path
$runtimeAbsolute=[IO.Path]::GetFullPath($RuntimeDirectory)
if(Test-Path -LiteralPath '.env'){throw '仅允许在无.env的新项目目录恢复，防止覆盖当前系统'}
if(Test-Path -LiteralPath $runtimeAbsolute){throw '恢复目标运行目录必须不存在'}
foreach($name in @('coordinator-data','worker1-data','worker2-data')){
 docker volume inspect "${ProjectName}_$name" 2>$null | Out-Null
 if($LASTEXITCODE -eq 0){throw "目标卷${ProjectName}_$name已存在；请选择新项目名，不得覆盖现有系统"}
 if(-not(Test-Path -LiteralPath (Join-Path $backupAbsolute "$name.tar.gz"))){throw "缺少$name备份"}
}
foreach($name in @('coordinator-data','worker1-data','worker2-data')){
 docker volume create "${ProjectName}_$name" | Out-Null
 docker run --rm --user 0 --entrypoint python --mount "type=volume,src=${ProjectName}_$name,dst=/restore" --mount "type=bind,src=$backupAbsolute,dst=/backup,readonly" gowalla-app:1.0.0 -c "import tarfile,os; t=tarfile.open('/backup/$name.tar.gz'); members=t.getmembers(); assert all(m.name=='data' or m.name.startswith('data/') for m in members); owner=t.getmember('data'); t.extractall('/restore/tmp',filter='data'); p='/restore/tmp/data'; [os.chown(os.path.join(root,n),owner.uid,owner.gid,follow_symlinks=False) for root,dirs,files in os.walk(p) for n in dirs+files]; [os.rename(p+'/'+n,'/restore/'+n) for n in os.listdir(p)]; os.rmdir(p); os.rmdir('/restore/tmp'); os.chown('/restore',owner.uid,owner.gid); os.chmod('/restore',owner.mode)"
 if($LASTEXITCODE -ne 0){throw "恢复$name失败，停止操作并保留现场"}
}
Copy-Item -LiteralPath (Join-Path $backupAbsolute 'runtime') -Destination $runtimeAbsolute -Recurse
$lines=Get-Content -LiteralPath (Join-Path $backupAbsolute '.env') | Where-Object {$_ -notmatch '^(RUNTIME_DIR|BIND_ADDRESS|CORS_ORIGINS|COMPOSE_PROJECT_NAME)='}
if($Port -eq 0){$Port=[int](($lines | Where-Object {$_ -match '^API_PORT='}) -replace '^API_PORT=','')}
$lines=@($lines | Where-Object {$_ -notmatch '^API_PORT='})
$lines+=@("COMPOSE_PROJECT_NAME=$ProjectName","API_PORT=$Port","RUNTIME_DIR=$($runtimeAbsolute.Replace('\','/'))",'BIND_ADDRESS=127.0.0.1',"CORS_ORIGINS=http://localhost:$Port,http://127.0.0.1:$Port")
[IO.File]::WriteAllLines((Join-Path $PWD '.env'),$lines,[Text.UTF8Encoding]::new($false))
Write-Host '恢复完毕；先核对镜像版本，再运行Start.ps1 -Offline与验收。密码沿用备份，局域网默认关闭。'
