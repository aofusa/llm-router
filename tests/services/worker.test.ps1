# worker.ps1 を、模擬の Slack / Notion API に対して試す。PowerShell 7.6 以上と ntn が要る。外部には通信しない。
#   pwsh -NoProfile -File tests/services/worker.test.ps1 -Worker <worker.ps1> -Ntn <ntn>
param([Parameter(Mandatory)][string]$Worker, [Parameter(Mandatory)][string]$Ntn, [ValidateSet('Slack', 'Notion', 'All')][string]$Only = 'All', [int]$Port = 18741)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$OutputEncoding = [Text.UTF8Encoding]::new($false)
$log = [Collections.Concurrent.ConcurrentQueue[object]]::new()
$page = '0123456789abcdef0123456789abcdef'; $db = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'; $src = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
$http = [Net.HttpListener]::new(); $http.Prefixes.Add("http://localhost:$Port/"); $http.Start()
$server = Start-ThreadJob {
  $http = $using:http; $log = $using:log; $page = $using:page; $db = $using:db; $src = $using:src; $limited = 0
  while ($http.IsListening) {
    try { $c = $http.GetContext() } catch { break }
    $body = [IO.StreamReader]::new($c.Request.InputStream, [Text.Encoding]::UTF8).ReadToEnd()
    $path = $c.Request.Url.AbsolutePath; $form = @{}
    if ($path -like '/slack/*') { foreach ($p in $body -split '&' | Where-Object { $_ }) { $k, $v = $p -split '=', 2; $form[$k] = [Net.WebUtility]::UrlDecode($v) } }
    $log.Enqueue(@{ path = $path; method = $c.Request.HttpMethod; body = $body; form = $form; auth = $c.Request.Headers['Authorization'] })
    $status = 200
    $title = @{ type = 'title'; title = @(@{ plain_text = '議事録 “A”' }) }
    $r = switch -Regex ("$($c.Request.HttpMethod) $path") {
      'auth.test' { @{ ok = $true; user = 'taro'; team = 'Example' } }
      'users.info' { @{ ok = $true; user = @{ real_name = "名前 $($form.user)"; name = 'x'; profile = @{ display_name = '' } } } }
      'users.conversations' { if ($form.cursor) { @{ ok = $true; channels = @(@{ id = 'C0000002'; name = '雑談' }) } } else { @{ ok = $true; channels = @(@{ id = 'C0000001'; name = 'general' }, @{ id = 'D0000001'; is_im = $true; user = 'U0000009' }); response_metadata = @{ next_cursor = 'n' } } } }
      'conversations.info' { if ($form.channel -eq 'CMISSING1') { @{ ok = $false; error = 'missing_scope'; needed = 'channels:read' } } else { @{ ok = $true; channel = @{ id = $form.channel; name = '雑談' } } } }
      'conversations.history' { if ($limited++ -eq 0) { $status = 429; $c.Response.Headers['Retry-After'] = '1'; @{ ok = $false } } else { @{ ok = $true; messages = @(@{ ts = '1700000002.000200'; user = 'U1'; text = "二つ目`n😀" }, @{ ts = '1700000001.000100'; user = 'U1'; text = '一つ目'; reply_count = 2 }) } } }
      'conversations.open' { @{ ok = $true; channel = @{ id = 'D0000009' } } }
      'chat.postMessage' { if ($form.text -eq 'BREAK') { $status = 503; 'oops' } elseif ($form.text -eq 'LIMIT') { $status = 429; @{ ok = $false } } else { @{ ok = $true; ts = '1700000003.000300'; channel = $form.channel } } }
      'chat.getPermalink' { @{ ok = $true; permalink = 'https://example.slack.com/p1' } }
      'users/me' { @{ object = 'user'; type = 'bot'; name = 'PAT'; bot = @{ workspace_name = '作業場'; owner = @{ type = 'user'; user = @{ name = '花子' } } } } }
      'v1/search' { @{ results = @(@{ object = 'page'; id = $page; url = 'https://n/p'; last_edited_time = '2026-12-01T00:00:00.000Z'; properties = @{ Name = $title } }) } }
      'POST .*data_sources/b+/query' { @{ has_more = $false; results = @(@{ id = $page; url = 'u'; properties = @{ Name = $title; Tag = @{ type = 'multi_select'; multi_select = @(@{ name = 'あ' }) }; N = @{ type = 'number'; number = 3 } } }) } }
      'GET .*data_sources/b+' { @{ object = 'data_source'; id = $src; title = @(@{ plain_text = '課題' }) } }
      'GET .*databases/a+' { @{ object = 'database'; id = $db; title = @(@{ plain_text = '課題' }); data_sources = @(@{ id = $src; name = '課題' }) } }
      'GET .*pages/0123[^/]*/markdown' { @{ object = 'page_markdown'; id = $page; markdown = "# 見出し`n本文 ×÷"; truncated = $false; unknown_block_ids = @() } }
      'PATCH .*pages/0123[^/]*/markdown' { @{ object = 'page_markdown'; id = $page; markdown = 'x'; truncated = $false; unknown_block_ids = @() } }
      'GET .*pages/0123[^/]*$' { @{ object = 'page'; id = $page; url = 'https://n/p'; properties = @{ Name = $title } } }
      'POST .*/pages$' { @{ object = 'page'; id = $page; url = 'https://n/new'; properties = @{} } }
      'POST .*/comments' { @{ object = 'comment'; id = 'c1' } }
      default { $status = 404; @{ object = 'error'; status = 404; code = 'object_not_found'; message = 'Could not find object' } }
    }
    $b = [Text.Encoding]::UTF8.GetBytes(($r -is [string] ? $r : (ConvertTo-Json $r -Depth 20)))
    $c.Response.StatusCode = $status; $c.Response.ContentType = 'application/json; charset=utf-8'
    $c.Response.OutputStream.Write($b); $c.Response.Close()
  }
}
$fails = 0; $count = 0
function Call([string]$command, [hashtable]$arguments = @{}, [bool]$preview = $false) {
  $svc = if ($command -match 'Slack') { "http://localhost:$Port/slack" } else { "http://localhost:$Port" }
  $in = ConvertTo-Json @{ command = $command; args = $arguments; token = 'secret-token-1'; ntn = $Ntn; api = $svc; preview = $preview } -Depth 20 -Compress
  $out = @($in | & (Get-Process -Id $PID).Path -NoLogo -NoProfile -NonInteractive -File $Worker 2>&1)
  if ("$out" -match 'secret-token-1') { throw 'token leaked' }
  try { $out[-1] | ConvertFrom-Json -AsHashtable -DateKind String } catch { throw "bad output from ${command}: $out" }
}
function Check([string]$name, [bool]$ok, $detail) { $script:count++; if (-not $ok) { $script:fails++; Write-Host "NG  $name : $(ConvertTo-Json $detail -Depth 20 -Compress) last=$(@($log.ToArray())[-1].method) $(@($log.ToArray())[-1].path)" } }
function Last([string]$like) { @($log.ToArray() | Where-Object { $_.path -like $like })[-1] }
# PowerShell は “ ” も二重引用符として扱うので、単引用符の中に書く
$tricky = "改行`nと" + '"引用符" ''q'' & | % $x \n 3×4÷2 “引用” 😀'
try {
  if ($Only -ne 'Notion') {
  $r = Call 'Test-Slack'; Check 'slack account' ($r.data -eq 'taro @ Example' -and (Last '*auth.test').auth -eq 'Bearer secret-token-1') $r
  $r = Call 'Get-SlackChannel'; Check 'channels, paged' ($r.data.Count -eq 3 -and $r.data[1].Name -eq 'DM: 名前 U0000009' -and $r.data[2].Name -eq '雑談') $r
  $r = Call 'Get-SlackMessage' @{ Channel = '#雑談' }; Check 'history after 429' ($r.ok -and $r.data[0].Text -eq '一つ目' -and $r.data[0].Time -eq '1700000001.000100' -and $r.data[1].Text -eq "二つ目`n😀" -and $r.data[0].User -eq '名前 U1') $r
  $r = Call 'Get-SlackMessage' @{ Channel = 'CMISSING1' }; Check 'missing scope is explained' (-not $r.ok -and $r.error -like '*channels:read*') $r
  $r = Call 'Send-SlackMessage' @{ Channel = '#雑談'; Text = $tricky } $true
  Check 'preview does not send' ($r.data.target -eq '#雑談' -and $r.data.args.Channel -eq 'C0000002' -and $r.data.args.Text -ceq $tricky -and -not (Last '*chat.postMessage')) $r
  $r = Call 'Send-SlackMessage' $r.data.args; Check 'sends the same text' ($r.data.Url -and (Last '*chat.postMessage').form.text -ceq $tricky) (Last '*chat.postMessage')
  $r = Call 'Send-SlackMessage' @{ Channel = 'U0000009'; Text = 'dm' }; Check 'opens a DM' ((Last '*chat.postMessage').form.channel -eq 'D0000009') $r
  $r = Call 'Send-SlackMessage' @{ Channel = 'C0000002'; Text = 'BREAK' }; Check 'unknown on 5xx' (-not $r.ok -and $r.unknown) $r
  $n = $log.Count; $r = Call 'Send-SlackMessage' @{ Channel = 'C0000002'; Text = 'LIMIT' }; Check 'write is not retried' (-not $r.ok -and -not $r.unknown -and $log.Count -eq $n + 1) $r
  $r = Call 'Send-SlackMessage' @{ Channel = '#ない'; Text = 'x' } $true; Check 'unknown channel' ($r.error -like '*not found*') $r
  $r = Call 'Send-SlackMessage' @{ Channel = 'C0000002' } $true; Check 'required argument' ($r.error -like '*Text is required*') $r
  $r = Call 'Remove-Item' @{ Path = '/' }; Check 'only listed commands' ($r.error -like 'unknown command*') $r
  }
  if ($Only -ne 'Slack') {
  $r = Call 'Test-Notion'; Check 'notion account' ($r.data -eq '花子 @ 作業場' -and (Last '*users/me').auth -eq 'Bearer secret-token-1') $r
  $r = Call 'Search-Notion' @{ Query = '議事録' }; Check 'search' ($r.data[0].Title -eq '議事録 “A”' -and $r.data[0].Edited -eq '2026-12-01T00:00:00.000Z' -and ((Last '*search').body | ConvertFrom-Json).query -eq '議事録') $r
  $r = Call 'Get-NotionPage' @{ Id = "https://www.notion.so/x/Title-${page}?v=cccccccccccccccccccccccccccccccc" }; Check 'page as markdown' ($r.data.Text -like '*本文 ×÷*' -and $r.data.Id -eq $page) $r
  $r = Call 'Get-NotionData' @{ Id = $db; Filter = @{ property = 'N'; number = @{ equals = 3 } } }; Check 'database rows' ($r.data.Rows[0].Tag[0] -eq 'あ' -and $r.data.Rows[0].N -eq 3 -and ((Last '*query').body | ConvertFrom-Json).filter.number.equals -eq 3) $r
  $r = Call 'New-NotionPage' @{ Title = "題: `"名`" #1"; Text = $tricky; Parent = $page } $true
  Check 'new page preview' ($r.data.target -eq 'ページ「議事録 “A”」の下' -and $r.data.args.Parent -eq "page:$page" -and -not (Last '/v1/pages')) $r
  $r = Call 'New-NotionPage' $r.data.args; $b = (Last '/v1/pages').body; Check 'new page' ($r.data.Url -eq 'https://n/new' -and $b -like '*題: *名*#1*' -and ($b | ConvertFrom-Json).markdown -like '*3×4÷2*😀*') $b
  $r = Call 'New-NotionPage' @{ Title = 't'; Parent = $db } $true; Check 'parent database' ($r.data.args.Parent -eq "data-source:$src") $r
  $r = Call 'Add-NotionText' @{ Id = $page; Text = $tricky }; $b = (Last '*markdown').body | ConvertFrom-Json; Check 'append' ($r.ok -and $b.type -eq 'insert_content' -and $b.insert_content.content -ceq $tricky) $r
  $r = Call 'Edit-NotionPage' @{ Id = $page; Text = "新しい本文`n二行目" }; Check 'replace' ($r.ok -and (Last '*markdown').body -like '*新しい本文*') $r
  $r = Call 'Add-NotionComment' @{ Id = $page; Text = $tricky }; Check 'comment' ($r.data.Id -eq 'c1' -and ((Last '*comments').body | ConvertFrom-Json).rich_text[0].text.content -ceq $tricky) $r
  $r = Call 'Add-NotionText' @{ Id = 'ffffffffffffffffffffffffffffffff'; Text = 'x' } $true; Check 'missing page' (-not $r.ok -and -not $r.unknown) $r
  }
} finally { $http.Stop(); $server | Stop-Job -PassThru | Remove-Job -Force }
Write-Host "$($count - $fails)/$count passed"
exit [int]($fails -gt 0)
