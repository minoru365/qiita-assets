<#
.SYNOPSIS
  既存の HelpdeskTickets に「内容」列（Details、複数行のプレーンテキスト、インデックスなし）を足し、
  data/items.jsonl の Details を全件に書き込む。

.DESCRIPTION
  既定はドライラン（何も書き込まない）。-Execute を付けたときだけ SharePoint に書き込む。
  - 列は XML で作る（RichText=FALSE。リッチテキストだと Get items が HTML で返し、サイズが増える）。
  - 既存の AgentView は変えない（既存の C・C' の取得内容と時間を変えないため）。
    本文つきのワークフロー用に、AgentView の列＋Details のビュー AgentViewDetails を別に作る。
  - 行の対応はリストから読んだ TicketNo → ID で取る（ID と行番号が一致するとは限らない）。
  - 更新は SystemUpdate（版と更新日時を増やさない）。Details が既に入っている行は飛ばすので、中断しても再実行で続きから入る。
  - items.jsonl の "_" で始まるキー（正解計算用のラベル）は上げない。Details だけを書く。
  - 列を消せば元の状態に戻る（Remove-PnPField -List HelpdeskTickets -Identity Details）。

.EXAMPLE
  pwsh scripts/add-details.ps1                          # ドライラン
  pwsh scripts/add-details.ps1 -Execute -DeviceLogin -Take 10   # 10件だけ入れて読み返す
  pwsh scripts/add-details.ps1 -Execute -DeviceLogin            # 残り全件
#>
param(
  [switch]$Execute,
  [switch]$DeviceLogin,
  [int]$LoginTimeoutMin = 10,
  [int]$BatchSize = 500,
  [int]$Take = 0,   # 0 = 全件。まず -Take 10 で保存形式を確かめる
  [switch]$Verify   # -Execute と併用。全件の Details を読み返して元データと照合するだけ（書き込まない）
)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent

$envFile = Join-Path $root '.env'
if (-not (Test-Path $envFile)) { throw ".env がありません。" }
$cfg = @{}
Get-Content $envFile -Encoding utf8 | Where-Object { $_ -match '^\s*([A-Z_]+)\s*=\s*(.*)\s*$' } | ForEach-Object { $cfg[$Matches[1]] = $Matches[2] }
$listName = if ($cfg.LIST_NAME) { $cfg.LIST_NAME } else { 'HelpdeskTickets' }

$items = Get-Content (Join-Path $root 'data/items.jsonl') -Encoding utf8 | ForEach-Object { $_ | ConvertFrom-Json }
$details = @{}
foreach ($x in $items) {
  if ($null -eq $x.Details) { throw "items.jsonl に Details がありません（$($x.TicketNo)）。node scripts/generate.mjs で作り直してください。" }
  $details[$x.TicketNo] = "$($x.Details)"
}
$avg = ($items | ForEach-Object { "$($_.Details)".Length } | Measure-Object -Average).Average
Write-Host ("対象リスト: {0} / 本文 {1} 件（平均 {2:N1} 字） / バッチ: {3} / 上限: {4}" -f $listName, $details.Count, $avg, $BatchSize, $(if ($Take) { $Take } else { '全件' }))
Write-Host '手順: 列 Details（内容、複数行プレーンテキスト）を作る → ビュー AgentViewDetails を作る → TicketNo で ID を引いて SystemUpdate で書く'
if (-not $Execute) { Write-Host 'ドライランのため終了します。書き込むには -Execute を付けてください。'; return }

if ($DeviceLogin) {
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

if (-not (Get-PnPField -List $listName -Identity Details -ErrorAction SilentlyContinue)) {
  Add-PnPFieldFromXml -List $listName -FieldXml "<Field Type='Note' Name='Details' StaticName='Details' DisplayName='内容' NumLines='6' RichText='FALSE' RichTextMode='Compatible' AppendOnly='FALSE' UnlimitedLengthInDocumentLibrary='FALSE' />" | Out-Null
  Write-Host '列 Details（内容）を作成しました。'
}
if (-not (Get-PnPView -List $listName -Identity 'AgentViewDetails' -ErrorAction SilentlyContinue)) {
  Add-PnPView -List $listName -Title 'AgentViewDetails' -Fields @('Title','TicketNo','Category','Device','Status','Priority','Location','Department','Assignee','AssetTag','ReportedDate','ResolutionHours','Details') -RowLimit 5000 | Out-Null
  Write-Host 'ビュー AgentViewDetails を作成しました（AgentView は変更していません）。'
}

Write-Host 'リストから ID・TicketNo・Details を読み込みます…'
$sw = [Diagnostics.Stopwatch]::StartNew()
$rows = @(Get-PnPListItem -List $listName -PageSize 5000 -Fields 'ID', 'TicketNo', 'Details')
Write-Host ("読み込み {0} 件（{1:N0} 秒）" -f $rows.Count, $sw.Elapsed.TotalSeconds)
$todo = [System.Collections.Generic.List[object]]::new()
$unknown = 0
foreach ($row in $rows) {
  $no = "$($row['TicketNo'])"
  if (-not $details.ContainsKey($no)) { $unknown++; continue }
  if ("$($row['Details'])" -ne '') { continue }
  $todo.Add([pscustomobject]@{ Id = $row.Id; TicketNo = $no })
}
if ($unknown -gt 0) { throw "items.jsonl に無い TicketNo の行が $unknown 件あります。リストとデータの対応を確認してください。" }
if ($rows.Count -ne $details.Count) { throw "リストの件数（$($rows.Count)）と items.jsonl の件数（$($details.Count)）が違います。" }
if ($Verify) {
  # 全件の Details を元データと突き合わせるだけ（書き込まない）
  $mismatch = @($rows | Where-Object { ("$($_['Details'])" -replace "`r`n", "`n") -ne $details["$($_['TicketNo'])"] })
  Write-Host ("全件照合: {0} 件中 一致 {1} 件 / 不一致 {2} 件" -f $rows.Count, ($rows.Count - $mismatch.Count), $mismatch.Count)
  $mismatch | Select-Object -First 5 | ForEach-Object { Write-Host "不一致: $($_['TicketNo']) (ID $($_.Id))" }
  return
}
if ($Take -gt 0 -and $todo.Count -gt $Take) { $todo = [System.Collections.Generic.List[object]]($todo | Select-Object -First $Take) }
Write-Host "未入力 $($todo.Count) 件に書き込みます。"

for ($i = 0; $i -lt $todo.Count; $i += $BatchSize) {
  $part = $todo[$i..([Math]::Min($i + $BatchSize, $todo.Count) - 1)]
  $batch = New-PnPBatch
  foreach ($t in $part) {
    Set-PnPListItem -List $listName -Identity $t.Id -Values @{ Details = $details[$t.TicketNo] } -UpdateType SystemUpdate -Batch $batch
  }
  $r = Invoke-PnPBatch -Batch $batch -Details
  $fail = @($r | Where-Object { $_.ResponseCode -ge 300 -or $_.ErrorMessage })
  if ($fail.Count -gt 0) {
    $fail | Select-Object -First 3 | ForEach-Object { Write-Host "失敗: $($_.ResponseCode) $($_.ErrorMessage)" }
    throw "$($fail.Count) 件の書き込みに失敗しました。再実行すると未入力の行から続けます。"
  }
  Write-Host ("{0}/{1} 件（{2:N0} 秒経過）" -f ($i + $part.Count), $todo.Count, $sw.Elapsed.TotalSeconds)
}

# 書いた行のうち先頭10件を読み返して照合する
$check = @($todo | Select-Object -First 10)
$bad = 0
foreach ($t in $check) {
  $got = (Get-PnPListItem -List $listName -Id $t.Id -Fields 'Details', 'Modified', '_UIVersionString')
  $ok = "$($got['Details'])" -replace "`r`n", "`n" -eq $details[$t.TicketNo]
  if (-not $ok) { $bad++ }
  Write-Host ("照合 {0} (ID {1}): {2} / 版 {3} / 更新日時 {4}" -f $t.TicketNo, $t.Id, $(if ($ok) { 'OK' } else { 'NG' }), $got['_UIVersionString'], $got['Modified'])
}
if ($bad -gt 0) { throw "照合NG（$bad 件）。" }
Write-Host '完了。'
