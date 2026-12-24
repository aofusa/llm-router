# run の shell=pwsh で使えるコマンド。依頼ファイルを書いて結果を待つだけで、トークンは持たない(FEAT-041)。
function Invoke-Service([string]$Command, [hashtable]$Arguments) {
  $id = 'svc-' + [guid]::NewGuid().ToString('n').Substring(0, 16)
  $body = @{ id = $id; kind = 'service'; command = $Command; args = $Arguments; parent = $env:CCWORK_REQUEST_ID }
  $tmp = Join-Path $env:CCWORK_HANDOFF "active/$id.tmp"
  [IO.File]::WriteAllText($tmp, (ConvertTo-Json $body -Depth 30), [Text.UTF8Encoding]::new($false))
  [IO.File]::Move($tmp, (Join-Path $env:CCWORK_HANDOFF "queue/$id.json"))
  $done = Join-Path $env:CCWORK_HANDOFF "done/$id.result.json"
  while (-not [IO.File]::Exists($done)) { Start-Sleep -Milliseconds 100 }
  $r = Get-Content -Raw -LiteralPath $done | ConvertFrom-Json -DateKind String
  if ($r.status -ne 'done') { throw "$Command $($r.status): $($r.summary)" }
  Get-Content -Raw -LiteralPath (Join-Path $env:CCWORK_HANDOFF "done/$id.stdout.txt") | ConvertFrom-Json -DateKind String
}
function Search-Slack([Parameter(Mandatory)][string]$Query, [int]$Limit = 20) { Invoke-Service Search-Slack $PSBoundParameters }
function Get-SlackChannel([string]$Name, [int]$Limit = 100) { Invoke-Service Get-SlackChannel $PSBoundParameters }
function Get-SlackMessage([Parameter(Mandatory)][string]$Channel, [string]$Thread, [int]$Limit = 30) { Invoke-Service Get-SlackMessage $PSBoundParameters }
function Get-SlackUser([Parameter(Mandatory)][string]$Email) { Invoke-Service Get-SlackUser $PSBoundParameters }
function Send-SlackMessage([Parameter(Mandatory)][string]$Channel, [Parameter(Mandatory)][string]$Text, [string]$Thread) { Invoke-Service Send-SlackMessage $PSBoundParameters }
function Update-SlackMessage([Parameter(Mandatory)][string]$Channel, [Parameter(Mandatory)][string]$Time, [Parameter(Mandatory)][string]$Text) { Invoke-Service Update-SlackMessage $PSBoundParameters }
function Add-SlackReaction([Parameter(Mandatory)][string]$Channel, [Parameter(Mandatory)][string]$Time, [Parameter(Mandatory)][string]$Name) { Invoke-Service Add-SlackReaction $PSBoundParameters }
function Search-Notion([Parameter(Mandatory)][string]$Query, [int]$Limit = 20) { Invoke-Service Search-Notion $PSBoundParameters }
function Get-NotionPage([Parameter(Mandatory)][string]$Id) { Invoke-Service Get-NotionPage $PSBoundParameters }
function Get-NotionData([Parameter(Mandatory)][string]$Id, [hashtable]$Filter, [hashtable[]]$Sorts, [int]$Limit = 50) { Invoke-Service Get-NotionData $PSBoundParameters }
function New-NotionPage([Parameter(Mandatory)][string]$Title, [string]$Text, [string]$Parent) { Invoke-Service New-NotionPage $PSBoundParameters }
function Add-NotionText([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$Text) { Invoke-Service Add-NotionText $PSBoundParameters }
function Edit-NotionPage([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$Text) { Invoke-Service Edit-NotionPage $PSBoundParameters }
function Add-NotionComment([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$Text) { Invoke-Service Add-NotionComment $PSBoundParameters }
