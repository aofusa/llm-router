# setup.ps1 の試験。Windows PowerShell 5.1 で動かす(このファイルにも BOM が要る)。小さい ntn だけを実際に取り込む。
param([Parameter(Mandatory)][string]$Root)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$source = Join-Path $here '..\..\src\llm_router\services'
New-Item -ItemType Directory -Force $Root | Out-Null
# 5.1 は BOM がないと UTF-8 と見なさない。アプリも BOM を付けて書き出す
$script = Join-Path $Root 'setup.ps1'; $good = Join-Path $Root 'good.json'; $bad = Join-Path $Root 'bad.json'
$bom = [Text.UTF8Encoding]::new($true)
[IO.File]::WriteAllText($script, [IO.File]::ReadAllText("$source\setup.ps1"), $bom)
$json = [IO.File]::ReadAllText("$source\tools.json"); $hash = ($json | ConvertFrom-Json).tools.ntn.files.'win-x64'.hash
[IO.File]::WriteAllText($good, $json, $bom); [IO.File]::WriteAllText($bad, $json.Replace($hash, '0' * 64), $bom)
$tools = Join-Path $Root "道具 it's"; $homeDir = Join-Path $Root 'home'
function Run($t) { $l = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $script -Table $t -Tools $tools -HomeDir $homeDir -Names ntn; @($l | % { $_ | ConvertFrom-Json }) }
$failed = 0
function Check($name, $ok, $detail) { if ($ok) { "ok   $name" } else { "FAIL $name : $($detail | ConvertTo-Json -Compress)"; $script:failed++ } }
$r = Run $bad
Check 'ハッシュが合わなければ使わない' ($r[-1].error -match 'expected hash' -and !(Test-Path "$tools\ntn-*\ntn.exe") -and !(Get-ChildItem $tools -Recurse -File)) $r[-1]
$r = Run $good
Check '取得して使える' ($r[-1].finished -and (& "$tools\ntn-0.23.38\ntn.exe" --version) -eq 'ntn 0.23.38' -and @(Get-ChildItem $tools).Count -eq 1) $r[-1]
$r = Run $good
Check '入れ直さない' ($r.Count -eq 2 -and $r[0].state -eq 'done') $r
Remove-Item -Recurse -Force $Root
exit $failed
