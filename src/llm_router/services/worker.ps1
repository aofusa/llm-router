# 外部サービスを利用者本人のアカウントで操作する(FEAT-041)。PowerShell 7.6 以上で動く。
# 標準入力の JSON(command, args, token, ntn, api, preview)を 1 件だけ処理し、結果の JSON を 1 行で返す。
# トークンは標準入力でだけ受け取る。引数・出力・エラーには出さない。
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
$q = [IO.StreamReader]::new([Console]::OpenStandardInput(), $utf8).ReadToEnd() | ConvertFrom-Json -AsHashtable -DateKind String
$a = $q.args
$token = $q.token

class Refused : Exception { Refused([string]$m) : base($m) {} }   # 送る前、または相手が断ったもの
class Unknown : Exception { Unknown([string]$m) : base($m) {} }   # 届いたかどうか分からない書き込み

function Text([string]$name) {
  $v = [string]$a[$name]
  if ([string]::IsNullOrWhiteSpace($v)) { throw [Refused]::new("$name is required") }
  $v
}
function Limit([int]$default, [int]$max) {
  if ($null -eq $a.Limit) { return $default }
  $n = 0
  if (-not [int]::TryParse([string]$a.Limit, [ref]$n) -or $n -lt 1) { throw [Refused]::new('Limit must be a positive integer') }
  [Math]::Min($n, $max)
}

# ---- Slack ----

function Slack([string]$method, [hashtable]$body = @{}, [switch]$Write) {
  $base = if ($q.api) { $q.api } else { 'https://slack.com/api' }
  $form = @{}
  foreach ($k in $body.Keys) { if ($null -ne $body[$k] -and "$($body[$k])" -ne '') { $form[$k] = [string]$body[$k] } }
  for ($try = 0; ; $try++) {
    try {
      $r = Invoke-WebRequest "$base/$method" -Method Post -Body $form -ContentType 'application/x-www-form-urlencoded; charset=utf-8' `
        -Headers @{ Authorization = "Bearer $token" } -SkipHttpErrorCheck -TimeoutSec 30 -MaximumRedirection 0
    } catch {
      if ($Write) { throw [Unknown]::new("no response from Slack: $($_.Exception.Message)") }
      throw [Refused]::new("cannot reach Slack: $($_.Exception.Message)")
    }
    if ($r.StatusCode -eq 429) {
      $wait = [int]("$($r.Headers['Retry-After'])" -replace '\D', '' -replace '^$', '5')
      if (-not $Write -and $try -lt 2 -and $wait -le 30) { Start-Sleep -Seconds $wait; continue }
      throw [Refused]::new("Slack rate limit; try again after $wait s")
    }
    $j = $null
    try { $j = [Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray()) | ConvertFrom-Json -AsHashtable -DateKind String } catch { }
    if ($r.StatusCode -ge 500 -or $null -eq $j) {
      if ($Write) { throw [Unknown]::new("Slack answered HTTP $($r.StatusCode)") }
      throw [Refused]::new("Slack answered HTTP $($r.StatusCode)")
    }
    if (-not $j.ok) {
      $m = "Slack: $($j.error)"
      if ($j.needed) { $m += " (add the user token scope '$($j.needed)' to the app and reinstall it)" }
      throw [Refused]::new($m)
    }
    return $j
  }
}
$people = @{}
function Person([string]$id) {
  if (-not $id) { return '' }
  if (-not $people.ContainsKey($id)) {
    if ($people.Count -ge 40) { return $id }
    try {
      $u = (Slack 'users.info' @{ user = $id }).user
      $people[$id] = @($u.profile.display_name, $u.real_name, $u.name, $id).Where({ $_ })[0]
    } catch { $people[$id] = $id }
  }
  $people[$id]
}
function SlackPlaces([int]$max) {
  $cursor = ''; $n = 0
  do {
    $r = Slack 'users.conversations' @{ types = 'public_channel,private_channel,mpim,im'; exclude_archived = 'true'; limit = 200; cursor = $cursor }
    foreach ($c in $r.channels) { if ($n -lt $max) { $n++; $c } }
    $cursor = $r.response_metadata.next_cursor
  } while ($cursor -and $n -lt $max)
}
# 宛先(チャンネル ID・#名前・利用者 ID)を、ID と表示名に直す
function SlackPlace([string]$to) {
  if ($to -match '^[UW][A-Z0-9]{5,}$') { return @{ id = $to; name = "$(Person $to) への DM" } }
  if ($to -notmatch '^[CGD][A-Z0-9]{5,}$') {
    $name = $to.TrimStart('#')
    $c = @(SlackPlaces 2000 | Where-Object { $_.name -eq $name })
    if ($c.Count -ne 1) { throw [Refused]::new("channel '$to' was not found among the channels you joined; use its id") }
    $to = $c[0].id
  }
  $c = (Slack 'conversations.info' @{ channel = $to }).channel
  $name = if ($c.is_im) { "$(Person $c.user) への DM" } elseif ($c.is_mpim) { "グループ DM $($c.name)" } elseif ($c.is_private) { "非公開 #$($c.name)" } else { "#$($c.name)" }
  if ($c.is_ext_shared) { $name += '(社外と共有)' }
  @{ id = $to; name = $name }
}
function SlackMessage($m) {
  [ordered]@{ Time = $m.ts; At = [DateTimeOffset]::FromUnixTimeMilliseconds([long]([double]::Parse($m.ts, [cultureinfo]::InvariantCulture) * 1000)).ToLocalTime().ToString('yyyy-MM-dd HH:mm')
    User = if ($m.user) { Person $m.user } else { $m.username }; Text = $m.text; Replies = [int]$m.reply_count; Files = @($m.files | ForEach-Object { $_.name }) }
}
function SlackAccount { $me = Slack 'auth.test'; "$($me.user) @ $($me.team)" }
function SlackPost([string]$id) {
  if ($id -match '^[UW]') { return (Slack 'conversations.open' @{ users = $id }).channel.id }
  $id
}

# ---- Notion ----

function Ntn([string[]]$arguments, $body, [switch]$Write, [switch]$Raw) {
  $env:NOTION_API_TOKEN = $token
  # 固定しないと、ntn が毎回、最新の版を外部に問い合わせる
  $env:NOTION_API_VERSION = '2026-12-01'
  if ($q.api) { $env:NOTION_API_BASE_URL = $q.api }
  $err = [IO.Path]::GetTempFileName()
  try {
    $PSNativeCommandUseErrorActionPreference = $false
    # 標準入力を必ず閉じ、CLI が入力や編集画面を待たないようにする
    $out = ("$body" | & $q.ntn @arguments 2>$err) -join "`n"
    $code = $LASTEXITCODE
    $why = ((Get-Content -Raw -LiteralPath $err) ?? '').Trim()
  } finally {
    $env:NOTION_API_TOKEN = $null
    Remove-Item -LiteralPath $err -ErrorAction Ignore
  }
  if ($code -ne 0) {
    if (-not $why) { $why = "ntn exited with code $code" }
    if ($Write -and $why -match 'sending request|timed? ?out|connection|\b50\d\b|internal') { throw [Unknown]::new($why) }
    throw [Refused]::new("Notion: $why")
  }
  if ($Raw) { return $out }
  $out | ConvertFrom-Json -AsHashtable -DateKind String
}
function NtnApi([string]$method, [string]$path, $body, [switch]$Write) {
  $arguments = @('api', "v1/$path", '-X', $method)
  if ($null -ne $body) { $arguments += @('-d', '@-') }
  Ntn $arguments ($null -ne $body ? (ConvertTo-Json $body -Depth 30 -Compress) : '') -Write:$Write
}
function NotionId([string]$s) {
  # URL の末尾にある ID を取り出す。?v= は表示の ID なので見ない
  $m = [regex]::Match(($s -split '[?#]')[0].Replace('-', ''), '[0-9a-fA-F]{32}/?$', 'RightToLeft')
  if (-not $m.Success) { throw [Refused]::new("'$s' is not a Notion page or database id") }
  $m.Value.TrimEnd('/').ToLowerInvariant()
}
function Plain($rich) { -join @($rich | ForEach-Object { $_.plain_text }) }
function NotionTitle($o) {
  if ($o.title) { return Plain $o.title }
  foreach ($p in $o.properties.Values) { if ($p.type -eq 'title') { return Plain $p.title } }
  ''
}
function NotionValue($p) {
  $v = $p[$p.type]
  switch ($p.type) {
    { $_ -in 'title', 'rich_text' } { return Plain $v }
    { $_ -in 'select', 'status' } { return $v.name }
    { $_ -in 'multi_select', 'people' } { return @($v | ForEach-Object { $_.name }) }
    'date' { return @($v.start, $v.end).Where({ $_ }) -join ' → ' }
    'relation' { return @($v | ForEach-Object { $_.id }) }
    default { return $v }
  }
}
function NotionAccount {
  $me = NtnApi GET 'users/me'
  $who = @($me.bot.owner.user.name, $me.name).Where({ $_ })[0]
  "$who @ $($me.bot.workspace_name)"
}
function NotionPage([string]$id) {
  $p = NtnApi GET "pages/$id"
  @{ id = $id; name = "$(NotionTitle $p)"; url = $p.url }
}
# データベースの ID も受け付け、データソースの ID に直す
function NotionSource([string]$id) {
  try { $d = NtnApi GET "data_sources/$id"; return @{ id = $id; name = NotionTitle $d } } catch [Refused] { if ($_.Exception.Message -notmatch 'not.?find|not.?found|404') { throw } }
  $d = NtnApi GET "databases/$id"
  if (@($d.data_sources).Count -ne 1) { throw [Refused]::new("the database has several data sources; use one of: $(@($d.data_sources | ForEach-Object { "$($_.id) ($($_.name))" }) -join ', ')") }
  @{ id = $d.data_sources[0].id; name = NotionTitle $d }
}

# ---- 操作 ----

# 読む操作は結果を返す。
$read = @{
  'Search-Slack' = {
    $r = Slack 'search.messages' @{ query = (Text 'Query'); count = (Limit 20 100); sort = 'timestamp' }
    @($r.messages.matches | ForEach-Object { [ordered]@{ Channel = $_.channel.id; ChannelName = $_.channel.name; Time = $_.ts; User = $_.username; Text = $_.text; Url = $_.permalink } })
  }
  'Get-SlackChannel' = {
    $name = "$($a.Name)".TrimStart('#'); $max = Limit 100 1000
    @(SlackPlaces 2000 | ForEach-Object {
        $n = if ($_.is_im) { if ($name) { '' } else { "DM: $(Person $_.user)" } } else { $_.name }
        if (-not $name -or $n -like "*$name*") { [ordered]@{ Channel = $_.id; Name = $n; Private = [bool]($_.is_private -or $_.is_im) } }
      } | Select-Object -First $max)
  }
  'Get-SlackMessage' = {
    $c = (SlackPlace (Text 'Channel')).id
    $body = @{ channel = $c; limit = (Limit 30 200) }
    $r = if ($a.Thread) { Slack 'conversations.replies' ($body + @{ ts = $a.Thread }) } else { Slack 'conversations.history' $body }
    @($r.messages | Sort-Object { [double]::Parse($_.ts, [cultureinfo]::InvariantCulture) } | ForEach-Object { SlackMessage $_ })
  }
  'Get-SlackUser' = {
    $u = (Slack 'users.lookupByEmail' @{ email = (Text 'Email') }).user
    [ordered]@{ User = $u.id; Name = $u.real_name }
  }
  'Search-Notion' = {
    $r = NtnApi POST 'search' @{ query = (Text 'Query'); page_size = (Limit 20 100) }
    @($r.results | ForEach-Object { [ordered]@{ Id = $_.id; Kind = $_.object; Title = NotionTitle $_; Url = $_.url; Edited = $_.last_edited_time } })
  }
  'Get-NotionPage' = {
    $id = NotionId (Text 'Id'); $p = NotionPage $id
    [ordered]@{ Id = $id; Title = $p.name; Url = $p.url; Text = Ntn @('pages', 'get', $id) '' -Raw }
  }
  'Get-NotionData' = {
    $s = NotionSource (NotionId (Text 'Id'))
    $body = @{ page_size = (Limit 50 100) }
    if ($a.Filter) { $body.filter = $a.Filter }
    if ($a.Sorts) { $body.sorts = @($a.Sorts) }
    $r = NtnApi POST "data_sources/$($s.id)/query" $body
    [ordered]@{ Id = $s.id; Title = $s.name; More = [bool]$r.has_more
      Rows = @($r.results | ForEach-Object { $row = [ordered]@{ Id = $_.id; Url = $_.url }; foreach ($k in $_.properties.Keys) { $row[$k] = NotionValue $_.properties[$k] }; $row }) }
  }
}
# 書く操作は 2 段階。look は宛先を調べ、送る内容(args)を確定する。do は、承認された args だけを使って送る。
$write = @{
  'Send-SlackMessage' = @{
    look = {
      $p = SlackPlace (Text 'Channel'); $out = @{ Channel = $p.id; Text = (Text 'Text') }
      if ($a.Thread) { $out.Thread = [string]$a.Thread }
      @{ account = SlackAccount; target = $p.name; what = $a.Thread ? 'スレッドに返信' : '投稿'; args = $out }
    }
    do = {
      $c = SlackPost $a.Channel
      $r = Slack 'chat.postMessage' @{ channel = $c; text = $a.Text; thread_ts = $a.Thread } -Write
      $url = try { (Slack 'chat.getPermalink' @{ channel = $c; message_ts = $r.ts }).permalink } catch { '' }
      [ordered]@{ Channel = $c; Time = $r.ts; Url = $url }
    }
  }
  'Update-SlackMessage' = @{
    look = { $p = SlackPlace (Text 'Channel'); @{ account = SlackAccount; target = $p.name; what = '自分の投稿を書き換え'; args = @{ Channel = $p.id; Time = (Text 'Time'); Text = (Text 'Text') } } }
    do = { $r = Slack 'chat.update' @{ channel = $a.Channel; ts = $a.Time; text = $a.Text } -Write; [ordered]@{ Channel = $r.channel; Time = $r.ts } }
  }
  'Add-SlackReaction' = @{
    look = { $p = SlackPlace (Text 'Channel'); @{ account = SlackAccount; target = $p.name; what = 'リアクション'; args = @{ Channel = $p.id; Time = (Text 'Time'); Name = (Text 'Name').Trim(':') } } }
    do = { $null = Slack 'reactions.add' @{ channel = $a.Channel; timestamp = $a.Time; name = $a.Name } -Write; [ordered]@{ Channel = $a.Channel; Time = $a.Time } }
  }
  'New-NotionPage' = @{
    look = {
      $out = @{ Title = (Text 'Title'); Text = [string]$a.Text }; $target = '自分だけのページ(ワークスペース直下)'; $url = ''
      if ($a.Parent) {
        $id = NotionId $a.Parent
        try { $p = NotionPage $id; $out.Parent = "page:$id"; $target = "ページ「$($p.name)」の下"; $url = $p.url }
        catch [Refused] {
          if ($_.Exception.Message -notmatch 'not.?find|not.?found|404|database') { throw }
          $s = NotionSource $id; $out.Parent = "data-source:$($s.id)"; $target = "データベース「$($s.name)」"
        }
      }
      @{ account = NotionAccount; target = $target; url = $url; what = 'ページを作成'; args = $out }
    }
    do = {
      $arguments = @('pages', 'create', '--json')
      if ($a.Parent) { $arguments += @('--parent', $a.Parent) }
      $r = Ntn $arguments "---`ntitle: $(ConvertTo-Json ([string]$a.Title))`n---`n$($a.Text)" -Write
      [ordered]@{ Id = $r.id; Url = $r.url }
    }
  }
  'Add-NotionText' = @{
    look = { $p = NotionPage (NotionId (Text 'Id')); @{ account = NotionAccount; target = "ページ「$($p.name)」"; url = $p.url; what = '末尾に追記'; args = @{ Id = $p.id; Text = (Text 'Text') } } }
    do = {
      $null = NtnApi PATCH "pages/$($a.Id)/markdown" @{ type = 'insert_content'; insert_content = @{ content = $a.Text; position = @{ type = 'end' } } } -Write
      [ordered]@{ Id = $a.Id }
    }
  }
  'Edit-NotionPage' = @{
    look = { $p = NotionPage (NotionId (Text 'Id')); @{ account = NotionAccount; target = "ページ「$($p.name)」"; url = $p.url; what = '今の本文をすべて置き換え'; args = @{ Id = $p.id; Text = (Text 'Text') } } }
    do = { $null = Ntn @('pages', 'edit', $a.Id, '--json') $a.Text -Write -Raw; [ordered]@{ Id = $a.Id } }
  }
  'Add-NotionComment' = @{
    look = { $p = NotionPage (NotionId (Text 'Id')); @{ account = NotionAccount; target = "ページ「$($p.name)」"; url = $p.url; what = 'コメント'; args = @{ Id = $p.id; Text = (Text 'Text') } } }
    do = {
      $r = NtnApi POST 'comments' @{ parent = @{ page_id = $a.Id }; rich_text = @(@{ type = 'text'; text = @{ content = $a.Text } }) } -Write
      [ordered]@{ Id = $r.id }
    }
  }
}

$answer = try {
  if ($q.command -eq 'Test-Slack') { @{ ok = $true; data = SlackAccount } }
  elseif ($q.command -eq 'Test-Notion') { @{ ok = $true; data = NotionAccount } }
  # 一覧は、1 件でも空でも配列のまま返す
  elseif ($q.command -in 'Search-Slack', 'Get-SlackChannel', 'Get-SlackMessage', 'Search-Notion') { @{ ok = $true; data = @(& $read[$q.command]) } }
  elseif ($read.ContainsKey($q.command)) { @{ ok = $true; data = & $read[$q.command] } }
  elseif ($write.ContainsKey($q.command)) { @{ ok = $true; data = $q.preview ? (& $write[$q.command].look) : (& $write[$q.command].do) } }
  else { @{ ok = $false; error = "unknown command: $($q.command)" } }
} catch [Unknown] { @{ ok = $false; unknown = $true; error = $_.Exception.Message } }
catch { @{ ok = $false; error = $_.Exception.Message } }
$line = ConvertTo-Json $answer -Depth 30 -Compress
if ($token) { $line = $line.Replace($token, '***') }
[Console]::Out.WriteLine($line)
