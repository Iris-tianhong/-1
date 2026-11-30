#requires -Version 5.1
[CmdletBinding()]
param([string]$RuntimeDirectory,[switch]$SampleOnly)
$ErrorActionPreference='Stop'
try{
 if($env:OS -ne 'Windows_NT'){throw '当前自动复现入口要求Windows PowerShell 5.1及Docker Desktop Linux/amd64。'}
 $packagePath=$PSScriptRoot
 & (Join-Path $packagePath 'Verify-Package.ps1') -PackageDirectory $packagePath
 $marker=Join-Path $packagePath 'gowalla-system\artifacts\receiver\receiver-instance.json'
 if(!$RuntimeDirectory -and (Test-Path -LiteralPath $marker)){
  $instance=Get-Content -LiteralPath $marker -Encoding UTF8 -Raw | ConvertFrom-Json
  $RuntimeDirectory=$instance.runtime_directory
 }
 if(!$RuntimeDirectory){
  $suggested=[IO.Path]::GetFullPath((Join-Path (Split-Path -Parent $packagePath) 'gowalla-runtime'))
  Write-Host ('建议运行数据目录：'+$suggested)
  $choice=Read-Host '输入运行目录，或按回车采用上述目录'
  if($choice.Trim()){$RuntimeDirectory=$choice.Trim().Trim('"')}else{$RuntimeDirectory=$suggested}
 }
 $RuntimeDirectory=[IO.Path]::GetFullPath($RuntimeDirectory)
 Write-Host ('本轮使用运行目录：'+$RuntimeDirectory)
 Write-Host '请确认Docker Desktop已经启动；首次配置时按提示输入两个不同且至少12位的密码。'
 & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $packagePath 'tools\Deploy-And-Verify.ps1') -PackageDirectory $packagePath -RuntimeDirectory $RuntimeDirectory
 if($LASTEXITCODE -ne 0){throw '部署或小样本复验未通过。请保留现场，查看窗口提示及生成的证据。'}
 if(!$SampleOnly){
  & powershell.exe -STA -NoProfile -ExecutionPolicy Bypass -File (Join-Path $packagePath 'tools\Full-Verify.ps1') -PackageDirectory $packagePath -DataFile (Join-Path $packagePath 'data\Gowalla_totalCheckins.txt.gz')
  if($LASTEXITCODE -ne 0){throw '全量复验未通过。已提交的数据与任务保留，请查看新生成的证据。'}
 }
 Write-Host '所选复现流程已通过，详细结果位于gowalla-system\artifacts\receiver。' -ForegroundColor Green
 Write-Host '后台服务继续运行。停止服务请进入gowalla-system后运行scripts\Stop.ps1。'
}catch{
 Write-Host ('复现停止：'+$_.Exception.Message) -ForegroundColor Yellow
 Write-Host '没有自动清空数据库、删除数据卷或重启Windows。'
 exit 1
}
