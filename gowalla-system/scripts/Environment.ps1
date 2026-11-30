$ErrorActionPreference='Continue'
Get-CimInstance Win32_OperatingSystem | Select-Object Caption,OSArchitecture,TotalVisibleMemorySize,FreePhysicalMemory
Get-CimInstance Win32_Processor | Select-Object Name,VirtualizationFirmwareEnabled,SecondLevelAddressTranslationExtensions
Get-CimInstance Win32_ComputerSystem | Select-Object HypervisorPresent
foreach($feature in @('VirtualMachinePlatform','Microsoft-Windows-Subsystem-Linux')){Get-WindowsOptionalFeature -Online -FeatureName $feature | Select-Object FeatureName,State}
Get-Command docker,wsl -ErrorAction SilentlyContinue | Select-Object Name,Source
Write-Host '若VirtualizationFirmwareEnabled=False，先由机主在BIOS中启用AMD SVM/Intel VT-x；本脚本不会安装、重启或修改系统。'
