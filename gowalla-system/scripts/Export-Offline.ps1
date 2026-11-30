param([string]$OutputDirectory='')
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot
if(-not $OutputDirectory){$OutputDirectory=Join-Path (Split-Path -Parent $projectRoot) 'output/offline'}
$outputAbsolute=[IO.Path]::GetFullPath($OutputDirectory)
if(Test-Path -LiteralPath $outputAbsolute){throw '请指定不存在的新导出目录，避免覆盖历史交付'}
docker image inspect gowalla-db:1.0.0 gowalla-app:1.0.0 | Out-Null
if($LASTEXITCODE -ne 0){throw '镜像未构建，不能生成可用的离线包。先完成构建与集群验收。'}
New-Item -ItemType Directory -Path $outputAbsolute | Out-Null
$copy=Join-Path $outputAbsolute 'gowalla-system';New-Item -ItemType Directory -Path $copy | Out-Null
foreach($name in @('app','db','web','chaxun','scripts','docs','tests','samples','compose.yaml','Dockerfile','requirements.txt','requirements-dev.txt','README.md','.dockerignore','.gitignore')){
 Copy-Item -LiteralPath (Join-Path $projectRoot $name) -Destination $copy -Recurse
}
Get-ChildItem -LiteralPath $copy -Directory -Filter '__pycache__' -Recurse | ForEach-Object {
 $cacheAbsolute=[IO.Path]::GetFullPath($_.FullName)
 if(-not $cacheAbsolute.StartsWith($copy+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw '缓存路径超出导出目录'}
 Remove-Item -LiteralPath $cacheAbsolute -Recurse -Force
}
docker image save -o (Join-Path $outputAbsolute 'images.tar') gowalla-db:1.0.0 gowalla-app:1.0.0
if($LASTEXITCODE -ne 0){throw '镜像导出失败，不可交付'}
docker image inspect gowalla-db:1.0.0 gowalla-app:1.0.0 | Set-Content -LiteralPath (Join-Path $outputAbsolute 'image-manifest.json') -Encoding utf8
Get-FileHash -LiteralPath (Join-Path $outputAbsolute 'images.tar') -Algorithm SHA256 | Select-Object Algorithm,Hash | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $outputAbsolute 'images.sha256.json') -Encoding utf8
Write-Host "离线包已导出：$outputAbsolute。镜像清单记录实际ID与架构；请另做空环境验收。"
