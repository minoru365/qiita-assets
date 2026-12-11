<#
.SYNOPSIS
  HelpdeskTickets リストを作り、インデックスを先に貼ってから data/items.jsonl を一括投入する。

.DESCRIPTION
  既定はドライラン（何も書き込まない）。-Execute を付けたときだけ SharePoint に書き込む。
  接続情報は .env から読む（SITE_URL, PNP_CLIENT_ID, LIST_NAME）。リポジトリには入れない。
  PnP.PowerShell 2.x（PowerShell 7.4 以上）と、委任権限 Sites.ReadWrite.All 等を持つ Entra アプリ登録が必要。

.EXAMPLE
  pwsh scripts/upload.ps1                 # ドライラン（計画の表示のみ）
  pwsh scripts/upload.ps1 -Execute        # リスト作成と全件投入
  pwsh scripts/upload.ps1 -Execute -Skip 20000   # 途中から再開
#>
param(
  [switch]$Execute,
  [switch]$DeviceLogin,   # 手元にブラウザが無いとき（外出先のスマホでサインインする）
  [int]$LoginTimeoutMin = 10,   # デバイスコードの待ち時間の上限（分）。過ぎたらプロセスを止める
  [switch]$Resume,   # 中断後に、リストの実際の件数から再開位置を決めて続きを入れる
  [int]$Skip = 0,
  [int]$BatchSize = 500,
  [int]$Take = 0   # 0 = 全件。まず -Take 10 で日付の保存形式を確かめる
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent

# .env 読み込み（KEY=VALUE 形式）
$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { throw ".env がありません。.env.example をコピーして値を入れてください。" }
$cfg = @{}
Get-Content $envFile -Encoding utf8 | Where-Object { $_ -match '^\s*([A-Z_]+)\s*=\s*(.*)\s*$' } | ForEach-Object { $cfg[$Matches[1]] = $Matches[2] }
$listName = if ($cfg.LIST_NAME) { $cfg.LIST_NAME } else { 'HelpdeskTickets' }

$items = Get-Content (Join-Path $root 'data/items.jsonl') -Encoding utf8 | ForEach-Object { $_ | ConvertFrom-Json }
$choices = @{
  Category   = $items.Category   | Sort-Object -Unique
  Status     = @('新規', '対応中', '保留', '解決済み', 'クローズ')
  Priority   = @('高', '中', '低')
  Location   = $items.Location   | Sort-Object -Unique
  Department = $items.Department | Sort-Object -Unique
  Channel    = $items.Channel    | Sort-Object -Unique
}
# 列定義: 内部名, 表示名, 型, インデックス
$columns = @(
  @{ Name = 'TicketNo';        Display = 'チケット番号'; Type = 'Text';     Index = $true }
  @{ Name = 'Category';        Display = 'カテゴリ';     Type = 'Choice';   Index = $true }
  @{ Name = 'Device';          Display = '機器';         Type = 'Text';     Index = $true }
  @{ Name = 'Status';          Display = '状態';         Type = 'Choice';   Index = $true }
  @{ Name = 'Priority';        Display = '優先度';       Type = 'Choice';   Index = $true }
  @{ Name = 'Location';        Display = '拠点';         Type = 'Choice';   Index = $true }
  @{ Name = 'Department';      Display = '部署';         Type = 'Choice';   Index = $true }
  @{ Name = 'Channel';         Display = '受付経路';     Type = 'Choice';   Index = $false }
  @{ Name = 'Assignee';        Display = '担当者';       Type = 'Text';     Index = $true }
  @{ Name = 'RequesterId';     Display = '依頼者ID';     Type = 'Text';     Index = $false }
  @{ Name = 'AssetTag';        Display = '資産番号';     Type = 'Text';     Index = $true }
  @{ Name = 'ReportedDate';    Display = '報告日';       Type = 'DateTime'; Index = $true }
  @{ Name = 'ResolvedDate';    Display = '解決日';       Type = 'DateTime'; Index = $false }
  @{ Name = 'ResolutionHours'; Display = '解決時間';     Type = 'Number';   Index = $false }
  # 2026-12-11 追加。既存リストへは scripts/add-details.ps1 で足した（AgentView には入れず、AgentViewDetails を別に作る）
  @{ Name = 'Details';         Display = '内容';         Type = 'Note';     Index = $false }
)

Write-Host "対象リスト: $listName / 件数: $($items.Count) / 開始位置: $Skip / バッチ: $BatchSize"
Write-Host "列: $(($columns | ForEach-Object { $_.Name + $(if ($_.Index) { '*' } else { '' }) }) -join ', ')  (* = インデックス)"
if (-not $Execute) { Write-Host 'ドライランのため終了します。書き込むには -Execute を付けてください。'; return }

if ($DeviceLogin) {
  # 別の端末（スマホ等）でサインインする。待ち時間に上限を設け、期限を過ぎたらこのプロセスごと止める
  # （放置されたコードが後から使われる余地を残さない）
  $deadline = (Get-Date).AddMinutes($LoginTimeoutMin)
  Write-Host ("デバイスコードの受付は {0:HH:mm} まで（{1}分）。過ぎたら処理を止めます。" -f $deadline, $LoginTimeoutMin)
  $watchdog = Start-Job -ScriptBlock { param($p, $m) Start-Sleep -Seconds ($m * 60); Stop-Process -Id $p -Force } -ArgumentList $PID, $LoginTimeoutMin
  try {
    Connect-PnPOnline -Url $cfg.SITE_URL -ClientId $cfg.PNP_CLIENT_ID -Tenant ([uri]$cfg.SITE_URL).Host.Replace('.sharepoint.com', '.onmicrosoft.com') -DeviceLogin
  } finally {
    Stop-Job $watchdog -ErrorAction SilentlyContinue; Remove-Job $watchdog -Force -ErrorAction SilentlyContinue
  }
  Write-Host 'サインインしました。'
} else {
  Connect-PnPOnline -Url $cfg.SITE_URL -ClientId $cfg.PNP_CLIENT_ID -Interactive
}

if (-not (Get-PnPList -Identity $listName -ErrorAction SilentlyContinue)) {
  New-PnPList -Title $listName -Template GenericList -OnQuickLaunch | Out-Null
  Set-PnPField -List $listName -Identity Title -Values @{ Title = '件名' } | Out-Null
  foreach ($c in $columns) {
    $p = @{ List = $listName; InternalName = $c.Name; DisplayName = $c.Display; AddToDefaultView = $true }
    switch ($c.Type) {
      'Choice'   { Add-PnPField @p -Type Choice -Choices $choices[$c.Name] | Out-Null }
      'Note'     { Add-PnPFieldFromXml -List $listName -FieldXml "<Field Type='Note' Name='$($c.Name)' StaticName='$($c.Name)' DisplayName='$($c.Display)' NumLines='6' RichText='FALSE' AppendOnly='FALSE' />" | Out-Null }
      'DateTime' { Add-PnPFieldFromXml -List $listName -FieldXml "<Field Type='DateTime' Format='DateOnly' Name='$($c.Name)' StaticName='$($c.Name)' DisplayName='$($c.Display)' />" | Out-Null }
      default    { Add-PnPField @p -Type $c.Type | Out-Null }
    }
  }
  # インデックスは空のうちに貼る（大量投入後に貼るとしきい値で失敗しやすい）
  foreach ($c in $columns | Where-Object Index) {
    Set-PnPField -List $listName -Identity $c.Name -Values @{ Indexed = $true } | Out-Null
  }
  # エージェント（B2/C）向けに列を絞ったビュー。ツールの戻り値を小さくしてトークンを抑える
  Add-PnPView -List $listName -Title 'AgentView' -Fields @('Title','TicketNo','Category','Device','Status','Priority','Location','Department','Assignee','AssetTag','ReportedDate','ResolutionHours') -RowLimit 5000 | Out-Null
  Write-Host 'リストと列・インデックス・AgentView を作成しました。'
}

# サイトの地域設定を UTC にする（日付のみ列が「前日15:00Z」で保存されるのを防ぐ）
$web = Get-PnPWeb -Includes RegionalSettings.TimeZone, RegionalSettings.TimeZones
# Id 93 = (UTC) 協定世界時。「協定世界時 - 11」などと取り違えないよう、ID か完全一致で判定する
$isUtc = { param($z) $z.Id -eq 93 -or $z.Description -match '^\(UTC\) (Coordinated Universal Time|協定世界時)$' }
if (-not (& $isUtc $web.RegionalSettings.TimeZone)) {
  $utc = $web.RegionalSettings.TimeZones | Where-Object { & $isUtc $_ } | Select-Object -First 1
  if (-not $utc) { $web.RegionalSettings.TimeZones | Where-Object Description -match '\(UTC\)' | ForEach-Object { Write-Host "候補: $($_.Id) $($_.Description)" }; throw 'UTC のタイムゾーン定義が見つかりません。' }
  $web.RegionalSettings.TimeZone = $utc
  $web.Update(); Invoke-PnPQuery
  Write-Host "サイトのタイムゾーンを $($utc.Description) に変更しました。"
}

function Add-ItemRange([int]$from, [int]$to) {
  $batch = New-PnPBatch
  foreach ($x in $items[$from..($to - 1)]) {
    $v = @{}
    foreach ($k in $x.PSObject.Properties.Name) {
      if ($k.StartsWith('_')) { continue }   # 正解計算用のラベルは上げない
      $val = $x.$k
      if ($null -ne $val -and "$val" -ne '') { $v[$k] = if ($k -eq 'ResolutionHours') { [double]$val } else { "$val" } }
    }
    Add-PnPListItem -List $listName -Values $v -Batch $batch
  }
  # -Details で行ごとの結果を受け取る（付けないと失敗が黙って捨てられる）
  $r = Invoke-PnPBatch -Batch $batch -Details
  $fail = @($r | Where-Object { $_.ResponseCode -ge 300 -or $_.ErrorMessage })
  if ($fail.Count -gt 0) {
    $fail | Select-Object -First 3 | ForEach-Object { Write-Host "失敗: $($_.ResponseCode) $($_.ErrorMessage)" }
    throw "$($fail.Count) 件の投入に失敗しました（範囲 $from-$to）。"
  }
}

if ($Resume) {
  # 中断後の再開: 最後に入った行のチケット番号から再開位置を決める。件数と番号が合わなければ重複・欠落の恐れがあるので止める
  $last = Invoke-PnPSPRestMethod -Url "/_api/web/lists/getbytitle('$listName')/items?`$select=TicketNo&`$orderby=ID desc&`$top=1"
  $lastNo = [int](@($last.value)[0].TicketNo -replace '\D', '')
  $count = (Get-PnPList -Identity $listName).ItemCount
  Write-Host "再開確認: 最後のチケット番号=$lastNo / リスト件数=$count"
  if ($lastNo -ne $count) { throw "件数($count)と最後の番号($lastNo)が一致しません。手動で確認してください。" }
  $Skip = $lastNo
}
$end = if ($Take -gt 0) { [Math]::Min($Skip + $Take, $items.Count) } else { $items.Count }
$sw = [Diagnostics.Stopwatch]::StartNew()
$i = $Skip
if ($Skip -eq 0) {
  # 最初の10件だけ入れて、保存された値を REST で読み返して照合する。合わなければ止める
  # 前回の試行で入った行を消す（誤って本番データを消さないよう100件以下のときだけ）
  $existing = @(Get-PnPListItem -List $listName -PageSize 100 -Fields ID)
  if ($existing.Count -gt 100) { throw "既に $($existing.Count) 件あります。-Skip で再開してください。" }
  foreach ($e in $existing) { Remove-PnPListItem -List $listName -Identity $e.Id -Force }
  if ($existing.Count) { Write-Host "既存の試行データ $($existing.Count) 件を削除しました。" }
  Add-ItemRange 0 10
  $res = Invoke-PnPSPRestMethod -Url "/_api/web/lists/getbytitle('$listName')/items?`$select=TicketNo,ReportedDate,ResolvedDate,ResolutionHours,Category&`$orderby=ID&`$top=10"
  $bad = 0
  $rows = @($res.value)
  Write-Host "読み返し件数: $($rows.Count) / リスト件数: $((Get-PnPList -Identity $listName).ItemCount)"
  foreach ($row in $rows) {
    $src = $items | Where-Object TicketNo -eq $row.TicketNo | Select-Object -First 1
    $got = "$($row.ReportedDate)"
    $ok = $got.StartsWith($src.ReportedDate) -and $row.Category -eq $src.Category
    if (-not $ok) { $bad++ }
    Write-Host ("照合 {0}: 元={1} 保存={2} {3}" -f $row.TicketNo, $src.ReportedDate, $got, $(if ($ok) { 'OK' } else { 'NG' }))
  }
  if ($bad -gt 0 -or $rows.Count -ne 10) { throw "照合NG（$bad 件）。投入を止めました。" }
  $i = 10
}
for (; $i -lt $end; $i += $BatchSize) {
  $to = [Math]::Min($i + $BatchSize, $end)
  Add-ItemRange $i $to
  Write-Host ("{0}/{1} 件 ({2:N0} 秒経過) 再開するときは -Skip {0}" -f $to, $end, $sw.Elapsed.TotalSeconds)
}
Write-Host "投入完了。リストの件数: $((Get-PnPList -Identity $listName).ItemCount)"
