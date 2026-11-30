param([Parameter(Mandatory)][string]$BackupDirectory,[string]$ProjectName='gowalla',[string]$EnvFile='')
$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
if($ProjectName -notmatch '^[a-z0-9][a-z0-9_-]*$'){throw '项目名无效'}
if(-not $EnvFile){$EnvFile=Join-Path $PWD '.env'}
$backupAbsolute=[IO.Path]::GetFullPath($BackupDirectory)
if(Test-Path -LiteralPath $backupAbsolute){throw '备份目录必须是新目录'}
foreach($name in @('coordinator-data','worker1-data','worker2-data')){docker volume inspect "${ProjectName}_$name" | Out-Null;if($LASTEXITCODE -ne 0){throw "不存在数据卷${ProjectName}_$name"}}
New-Item -ItemType Directory -Path $backupAbsolute | Out-Null
docker compose -p $ProjectName --env-file $EnvFile stop
if($LASTEXITCODE -ne 0){throw '停止失败，禁止备份'}
$envLines=Get-Content -LiteralPath $EnvFile
$runtimePath=($envLines | Where-Object {$_ -match '^RUNTIME_DIR='}) -replace '^RUNTIME_DIR=',''
foreach($name in @('coordinator-data','worker1-data','worker2-data')){
 $archive="$name.tar.gz"
 docker run --rm --user 0 --entrypoint python --mount "type=volume,src=${ProjectName}_$name,dst=/source,readonly" --mount "type=bind,src=$backupAbsolute,dst=/backup" gowalla-app:1.0.0 -c "import tarfile; t=tarfile.open('/backup/$archive','w:gz'); t.add('/source',arcname='data'); t.close()"
 if($LASTEXITCODE -ne 0){throw "备份$name失败；服务保持停止，请排查"}
}
Copy-Item -LiteralPath $EnvFile -Destination (Join-Path $backupAbsolute '.env')
Copy-Item -LiteralPath $runtimePath -Destination (Join-Path $backupAbsolute 'runtime') -Recurse
docker image inspect gowalla-db:1.0.0 gowalla-app:1.0.0 | Set-Content -LiteralPath (Join-Path $backupAbsolute 'image-manifest.json') -Encoding utf8
Write-Host '冷备份完成。备份包含凭据和原始数据，请妥善保管，不放入公开交付包。检查后运行Start.ps1 -Offline恢复服务。'
