param([switch]$Offline)
$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
if(-not(Test-Path -LiteralPath '.env')){throw '请先运行scripts/Configure.ps1'}
docker info --format '{{.OSType}}'
if($LASTEXITCODE -ne 0){throw 'Docker尚未运行，请检查WSL2与BIOS虚拟化'}
docker compose config --quiet
if($LASTEXITCODE -ne 0){throw '配置无效'}
if($Offline){docker compose up -d --no-build --pull never} else {docker compose up -d --build}
if($LASTEXITCODE -ne 0){throw '启动失败，运行docker compose logs检查'}
docker compose ps
