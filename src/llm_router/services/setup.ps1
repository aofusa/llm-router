# 連携に使う道具を 1 つのフォルダに置く(FEAT-041)。Windows 付属の PowerShell 5.1 で動く。
# 公式の配布元から決まった版だけを取り、SHA-256 が合うものだけを展開する。このフォルダの外には何も入れない。
param([Parameter(Mandatory)][string]$Tools)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$list = @(
  @{ Name = 'pwsh'; Version = '7.6.11'; Exe = 'pwsh.exe'
    Url = 'https://github.com/PowerShell/PowerShell/releases/download/v7.6.11/PowerShell-7.6.11-win-x64.zip'
    Hash = '6be9b24d7675e053209e4c7a388f01524d95c8eb083523b45ee40523d91a463a' },
  @{ Name = 'ntn'; Version = '0.23.38'; Exe = 'ntn.exe'; Inner = 'ntn-x86_64-pc-windows-msvc'
    Url = 'https://ntn.dev/releases/v0.23.38/ntn-x86_64-pc-windows-msvc.zip'
    Hash = '02a3614b4619d0b52bff14ced767071f4b11d1295bdda7f2fc88d6c7ff72a1be' }
)
New-Item -ItemType Directory -Force $Tools | Out-Null
foreach ($t in $list) {
  $to = Join-Path $Tools "$($t.Name)-$($t.Version)"
  if (Test-Path -LiteralPath (Join-Path $to $t.Exe)) { Write-Host "$($t.Name) $($t.Version): ready"; continue }
  $zip = "$to.zip"; $part = "$to.part"
  Write-Host "$($t.Name) $($t.Version): $($t.Url)"
  Invoke-WebRequest -UseBasicParsing $t.Url -OutFile $zip
  $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zip).Hash
  if ($hash -ne $t.Hash) { Remove-Item -LiteralPath $zip; throw "$($t.Name): SHA-256 mismatch ($hash)" }
  if (Test-Path -LiteralPath $part) { Remove-Item -Recurse -Force -LiteralPath $part }
  Expand-Archive -LiteralPath $zip -DestinationPath $part
  $from = if ($t.Inner) { Join-Path $part $t.Inner } else { $part }
  Move-Item -LiteralPath $from -Destination $to
  foreach ($x in $zip, $part) { if (Test-Path -LiteralPath $x) { Remove-Item -Recurse -Force -LiteralPath $x } }
  Write-Host "$($t.Name) $($t.Version): installed"
}
Write-Host 'done'
