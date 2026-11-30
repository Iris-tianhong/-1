param([int]$Port=8000)
$ErrorActionPreference='Continue'
Write-Host '只读预检：不会安装、重启、修改网络或删除数据。'
Get-CimInstance Win32_OperatingSystem | Select-Object Caption,OSArchitecture
Get-CimInstance Win32_Processor | Select-Object Name,VirtualizationFirmwareEnabled
Get-CimInstance Win32_ComputerSystem | Select-Object HypervisorPresent
if(Get-Command wsl -ErrorAction SilentlyContinue){wsl --version}
Write-Host "检查端口 $Port"
Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object LocalAddress,LocalPort,OwningProcess
if(-not(Get-Command docker -ErrorAction SilentlyContinue)){
 Write-Host 'PATH中未发现docker；先检查现有安装位置，不代表一定未安装。'
 return
}
docker version
docker compose version
docker info --format '容器系统={{.OSType}} 架构={{.Architecture}}'
if($LASTEXITCODE -ne 0){Write-Host 'Docker引擎未就绪，请检查Docker Desktop/WSL。';return}
Write-Host '现有gowalla相关容器（若有需避免冲突）'
docker ps -a --filter name=gowalla --format '{{.Names}} {{.Status}} {{.Ports}}'
Write-Host '现有gowalla相关卷（请勿删除）'
docker volume ls --filter name=gowalla
Write-Host '预检结束；以上为检查结果，不代表应用验收通过。'
