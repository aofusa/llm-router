# 連携に使う道具を導入する(FEAT-042)。Windows 付属の PowerShell 5.1 で動く。
# tools.json の版だけを公式の配布元から取り、ハッシュが合うものだけを使う。PowerShell 7 は、ここで置いた .NET SDK の
# dotnet tool で入れる。進み具合は 1 行ずつの JSON で標準出力に返す。
param([Parameter(Mandatory)][string]$Table, [Parameter(Mandatory)][string]$Tools, [Parameter(Mandatory)][string]$HomeDir, [Parameter(Mandatory)][string]$Names)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$out = [Console]::OpenStandardOutput()
function Tell([hashtable]$v) {
  $b = [Text.UTF8Encoding]::new($false).GetBytes((ConvertTo-Json $v -Compress) + "`n")
  $out.Write($b, 0, $b.Length); $out.Flush()
}

# dotnet が利用者のフォルダ、PATH、証明書ストアに触れないようにする。1 つでも欠けると外に書くので、dotnet を呼ぶ前にここで全部決める
$set = @{
  DOTNET_CLI_HOME = $HomeDir; NUGET_PACKAGES = "$HomeDir\nuget"; NUGET_HTTP_CACHE_PATH = "$HomeDir\nuget-http"
  ProgramData = "$HomeDir\programdata"; APPDATA = "$HomeDir\roaming"; LOCALAPPDATA = "$HomeDir\local"; TEMP = "$HomeDir\tmp"; TMP = "$HomeDir\tmp"
  DOTNET_ADD_GLOBAL_TOOLS_TO_PATH = 'false'; DOTNET_GENERATE_ASPNET_CERTIFICATE = 'false'; DOTNET_NOLOGO = '1'; DOTNET_CLI_TELEMETRY_OPTOUT = '1'
  DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE = 'true'; POWERSHELL_TELEMETRY_OPTOUT = '1'; POWERSHELL_UPDATECHECK = 'Off'
}

function Save([string]$name, $f, [string]$to) {
  $req = [Net.HttpWebRequest]::Create($f.url)
  $req.Timeout = 30000; $req.ReadWriteTimeout = 60000
  if ($env:HTTPS_PROXY) {
    $u = [Uri]$env:HTTPS_PROXY; $req.Proxy = [Net.WebProxy]::new($u.GetLeftPart('Authority').Replace("$($u.UserInfo)@", ''))
    if ($u.UserInfo) { $n, $p = $u.UserInfo -split ':', 2 | ForEach-Object { [Uri]::UnescapeDataString($_) }; $req.Proxy.Credentials = [Net.NetworkCredential]::new($n, $p) }
  }
  $res = $req.GetResponse()
  try {
    $from = $res.GetResponseStream(); $file = [IO.File]::Create($to)
    try {
      $buf = [byte[]]::new(1MB); $sum = 0L; $clock = [Diagnostics.Stopwatch]::StartNew()
      while (($n = $from.Read($buf, 0, $buf.Length)) -gt 0) {
        $file.Write($buf, 0, $n); $sum += $n
        if ($clock.ElapsedMilliseconds -gt 300) { Tell @{ tool = $name; state = 'download'; done = $sum; total = $f.bytes }; $clock.Restart() }
      }
    } finally { $file.Dispose() }
  } finally { $res.Dispose() }
  Tell @{ tool = $name; state = 'check' }
  $kind = if ($f.hash.Length -eq 128) { 'SHA512' } else { 'SHA256' }
  if ((Get-FileHash -Algorithm $kind -LiteralPath $to).Hash -ne $f.hash) { Remove-Item -LiteralPath $to; throw "$name`: the downloaded file does not match the expected hash" }
}
function Call([string]$exe, [string[]]$arguments) {
  $ErrorActionPreference = 'Continue'
  $text = (& $exe @arguments 2>&1 | Out-String).Trim()
  if ($LASTEXITCODE) { throw "$([IO.Path]::GetFileName($exe)) $($arguments[0]) failed ($LASTEXITCODE): $text" }
  $text
}
function Drop([string]$p) { if (Test-Path -LiteralPath $p) { Remove-Item -Recurse -Force -LiteralPath $p } }

try {
  foreach ($d in $Tools, $HomeDir, $set.ProgramData, $set.APPDATA, $set.LOCALAPPDATA, $set.TEMP) { New-Item -ItemType Directory -Force $d | Out-Null }
  foreach ($k in $set.Keys) { Set-Item "env:$k" $set[$k] }
  $spec = [IO.File]::ReadAllText($Table) | ConvertFrom-Json
  $dotnet = Join-Path $Tools "dotnet-$($spec.tools.dotnet.version)\dotnet.exe"
  foreach ($name in $Names -split ',') {
    $t = $spec.tools.$name; $f = $t.files.'win-x64'
    $to = Join-Path $Tools "$name-$($t.version)"; $part = "$to.part"; $got = "$to.download"
    if (Test-Path -LiteralPath $to) { Tell @{ tool = $name; state = 'done' }; continue }
    Drop $part; Drop $got
    New-Item -ItemType Directory -Force $part, $got | Out-Null
    $file = Join-Path $got ([IO.Path]::GetFileName($f.url))
    Tell @{ tool = $name; state = 'download'; done = 0; total = $f.bytes }
    Save $name $f $file
    Tell @{ tool = $name; state = 'install' }
    if ($t.package) {
      # 照合したファイルのあるフォルダだけを配布元にする
      $config = Join-Path $got 'nuget.config'
      [IO.File]::WriteAllText($config, "<configuration><packageSources><clear/><add key=`"checked`" value=`"$([Security.SecurityElement]::Escape($got))`"/></packageSources></configuration>")
      Call $dotnet @('tool', 'install', $t.package, '--version', $t.version, '--tool-path', $part, '--configfile', $config) | Out-Null
      $id = $t.package.ToLower()
      Call $dotnet @((Join-Path $part ".store\$id\$($t.version)\$id\$($t.version)\tools\net10.0\any\win\$name.dll"), '--version') | Out-Null
    } else {
      Call "$env:SystemRoot\System32\tar.exe" @('-xf', $file, '-C', $part) | Out-Null
      if ($f.inner) { $all = $part; $part = "$to.inner"; Drop $part; Move-Item -LiteralPath (Join-Path $all $f.inner) $part; Drop $all }
      Call (Join-Path $part "$name.exe") @('--version') | Out-Null
    }
    Move-Item -LiteralPath $part $to
    Drop $got
    Tell @{ tool = $name; state = 'done' }
  }
  Tell @{ finished = $true }
} catch {
  Tell @{ error = $_.Exception.Message }
  exit 1
}
