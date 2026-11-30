param([string]$RuntimeDirectory='E:\cehui\runtime',[int]$Port=8000)
$ErrorActionPreference='Stop'
$projectRoot=Split-Path -Parent $PSScriptRoot
if(Test-Path -LiteralPath (Join-Path $projectRoot '.env')){throw '.env已存在。请保留原密码；如需修改，先备份并人工编辑，避免旧数据无法连接。'}
if($Port -lt 1024 -or $Port -gt 65535){throw '端口范围1024至65535'}
function New-Secret { $bytes=New-Object byte[] 32; $rng=[System.Security.Cryptography.RandomNumberGenerator]::Create(); try {$rng.GetBytes($bytes)} finally {$rng.Dispose()}; return [BitConverter]::ToString($bytes).Replace('-','').ToLower() }
function Read-Password([string]$Prompt) {
 $secure=Read-Host $Prompt -AsSecureString
 $ptr=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
 try {$plain=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)} finally {[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)}
 if($plain.Length -lt 12 -or $plain -notmatch '^[A-Za-z0-9!@%^*()_+=.,?-]+$'){throw '密码至少12位，仅支持字母数字及!@%^*()_+=.,?-，避免环境文件转义歧义。'}
 return $plain
}
$admin=Read-Password '设置admin管理密码'
$viewer=Read-Password '设置viewer查询密码'
if($admin -eq $viewer){throw '管理密码与查询密码不得相同'}
$runtimeAbsolute=[IO.Path]::GetFullPath($RuntimeDirectory)
New-Item -ItemType Directory -Force -Path $runtimeAbsolute | Out-Null
$lines=@(
 "DB_PASSWORD=$(New-Secret)","APP_DB_PASSWORD=$(New-Secret)","TOKEN_SECRET=$(New-Secret)",
 "API_ADMIN_PASSWORD=$admin","API_VIEWER_PASSWORD=$viewer",'BIND_ADDRESS=127.0.0.1',"API_PORT=$Port",
 "CORS_ORIGINS=http://localhost:$Port,http://127.0.0.1:$Port",
 "RUNTIME_DIR=$($runtimeAbsolute.Replace('\','/'))",'MAX_UPLOAD_BYTES=2147483648'
)
$envPath=Join-Path $projectRoot '.env'
[IO.File]::WriteAllLines($envPath,$lines,[Text.UTF8Encoding]::new($false))
Write-Host "已生成本机配置：$envPath。内含凭据，请勿发送；项目离线包会排除此文件。"
