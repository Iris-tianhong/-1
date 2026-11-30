#requires -Version 5.1
param([string]$PackageDirectory=$PSScriptRoot)
$ErrorActionPreference='Stop'
$rootPath=[IO.Path]::GetFullPath($PackageDirectory).TrimEnd('\')
$manifest=Join-Path $rootPath 'SHA256SUMS.txt'
if(!(Test-Path -LiteralPath $manifest)){throw '缺少SHA256SUMS.txt，无法核对完整性。'}
$count=0
foreach($line in Get-Content -LiteralPath $manifest -Encoding UTF8){
 if(!$line.Trim()){continue}
 if($line -notmatch '^([a-fA-F0-9]{64})  (.+)$'){throw 'SHA256清单格式不正确。'}
 $expectedHash=$Matches[1]
 $relativePath=$Matches[2]
 $path=[IO.Path]::GetFullPath((Join-Path $rootPath $relativePath))
 if(!$path.StartsWith($rootPath+'\',[StringComparison]::OrdinalIgnoreCase)){throw '校验路径超出提交目录。'}
 if(!(Test-Path -LiteralPath $path -PathType Leaf)){throw ('缺少文件：'+$relativePath)}
 if((Get-Item -LiteralPath $path).Length -gt 50MB){Write-Host ('正在校验大文件：'+$relativePath)}
 if((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $expectedHash){throw ('文件校验失败：'+$relativePath)}
 $count++
}
Write-Host ('文件完整性校验通过，共 '+$count+' 个文件。') -ForegroundColor Green
