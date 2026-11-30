param([Parameter(Mandatory)][string]$PackageDirectory)
$ErrorActionPreference='Stop'
$packageAbsolute=(Resolve-Path -LiteralPath $PackageDirectory).Path
$imagePath=Join-Path $packageAbsolute 'images.tar'
$expected=(Get-Content -LiteralPath (Join-Path $packageAbsolute 'images.sha256.json') -Raw | ConvertFrom-Json).Hash
if((Get-FileHash -LiteralPath $imagePath -Algorithm SHA256).Hash -ne $expected){throw '镜像哈希不匹配'}
docker load -i $imagePath
if($LASTEXITCODE -ne 0){throw '镜像加载失败'}
Write-Host '镜像已加载。进入项目目录，运行Configure.ps1，然后Start.ps1 -Offline。'
