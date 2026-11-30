$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
docker compose stop
if($LASTEXITCODE -ne 0){throw '停止失败'}
Write-Host '服务已停止，数据卷保留。不要运行docker compose down -v。'
