param([Parameter(Mandatory)][string]$ServerIP,[Parameter(Mandatory)][string]$ClientIP,[string[]]$FrontendOrigins=@(),[switch]$Disable)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
$envPath=Join-Path $projectRoot '.env'
if(-not(Test-Path -LiteralPath $envPath)){throw '请先完成本机Configure'}
$lines=Get-Content -LiteralPath $envPath
$port=[int](($lines | Where-Object {$_ -match '^API_PORT='}) -replace '^API_PORT=','')
$rule='Gowalla-API-Private'
function Set-Value($key,$value){$script:lines=@($script:lines | Where-Object {$_ -notmatch "^$key="})+"$key=$value"}
if($Disable){
 Remove-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
 Set-Value 'BIND_ADDRESS' '127.0.0.1'
 Set-Value 'CORS_ORIGINS' "http://localhost:$port,http://127.0.0.1:$port"
} else {
 [void][Net.IPAddress]::Parse($ServerIP);[void][Net.IPAddress]::Parse($ClientIP)
 $adapter=Get-NetIPAddress -IPAddress $ServerIP -AddressFamily IPv4 -ErrorAction Stop
 $profile=Get-NetConnectionProfile -InterfaceIndex $adapter.InterfaceIndex
 if($profile.NetworkCategory -ne 'Private'){throw '热点网卡当前不是专用网络。请确认这是受信任热点后，在Windows设置中改为专用网络，再执行。脚本不会自动更改网络类别。'}
 foreach($origin in $FrontendOrigins){$uri=[Uri]$origin;if($uri.Scheme -notin @('http','https') -or $uri.AbsolutePath -ne '/' -or $uri.Query -or $uri.Fragment){throw '前端来源必须是http(s)://主机:端口，不包含路径、查询或片段'}}
 Remove-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
 New-NetFirewallRule -DisplayName $rule -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -LocalAddress $ServerIP -RemoteAddress $ClientIP -Profile Private | Out-Null
 Set-Value 'BIND_ADDRESS' $ServerIP
 Set-Value 'CORS_ORIGINS' ((@("http://localhost:$port","http://127.0.0.1:$port","http://${ServerIP}:$port")+$FrontendOrigins | Select-Object -Unique) -join ',')
}
[IO.File]::WriteAllLines($envPath,$lines,[Text.UTF8Encoding]::new($false))
Set-Location $projectRoot
docker compose up -d --no-build --pull never api
if($LASTEXITCODE -ne 0){throw '后端重建失败，请检查服务'}
Write-Host '局域网配置已更新。热点地址变化后需重新执行；未开放任何数据库端口。'
