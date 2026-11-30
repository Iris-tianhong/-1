param([string]$Python='python',[string]$ApiUrl='')
$ErrorActionPreference='Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
if($ApiUrl){
 $env:GOWALLA_TEST_URL=$ApiUrl
 $secret=Read-Host '集群测试的admin密码' -AsSecureString
 $ptr=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
 try {$env:GOWALLA_TEST_ADMIN_PASSWORD=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)} finally {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)}
}
try {& $Python -m pytest -q tests;if($LASTEXITCODE -ne 0){throw '测试失败'}} finally {Remove-Item Env:GOWALLA_TEST_ADMIN_PASSWORD -ErrorAction SilentlyContinue;Remove-Item Env:GOWALLA_TEST_URL -ErrorAction SilentlyContinue}
