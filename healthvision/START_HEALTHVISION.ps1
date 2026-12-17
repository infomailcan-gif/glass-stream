<#
.SYNOPSIS
  HealthVision AI sunucusunu başlatır ve servis durumlarını gösterir.
.EXAMPLE
  .\START_HEALTHVISION.ps1                # sunucu + panel
  .\START_HEALTHVISION.ps1 -GlassBridge   # mevcut GlassBridge yayını için node sunucusunu da aç (port 8000)
  .\START_HEALTHVISION.ps1 -NoLlm         # dil modeli olmadan (daha az bellek)
  .\START_HEALTHVISION.ps1 -Stop          # bu scriptin başlattığı süreçleri kapat
#>
[CmdletBinding()]
param([switch]$GlassBridge, [switch]$NoLlm, [switch]$NoBrowser, [switch]$Stop)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Root = $PSScriptRoot; $Repo = Split-Path $Root
$Py = Join-Path $Root '.venv\Scripts\python.exe'
$Logs = Join-Path $Root 'data\logs'; $PidFile = Join-Path $Logs 'pids.json'
$Panel = 'http://127.0.0.1:8101'

function Stop-Tracked {
  if (-not (Test-Path $PidFile)) { return }
  foreach ($p in (Get-Content $PidFile -Raw | ConvertFrom-Json)) {
    $x = Get-Process -Id $p.id -ErrorAction SilentlyContinue
    # Numara başka bir programa geçmiş olabilir: başlangıç zamanı da eşleşmeli
    if ($x -and $x.StartTime.ToString('o') -eq $p.start) { taskkill /PID $p.id /T /F | Out-Null; Write-Host "Kapatıldı: $($p.name)" }
  }
  Remove-Item $PidFile -Force
}
function Test-Port([int]$Port) { [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) }
function Write-State([string]$Name, [bool]$Ok, [string]$Note = '') {
  Write-Host ('  {0}  {1,-22} {2}' -f $(if ($Ok) { '●' } else { '○' }), $Name, $Note) -ForegroundColor $(if ($Ok) { 'Green' } else { 'DarkGray' })
}

if ($Stop) { Stop-Tracked; return }
if (-not (Test-Path $Py)) { throw "Kurulum yapılmamış. Önce çalıştırın: $Root\scripts\INSTALL_HEALTHVISION.ps1" }
New-Item -ItemType Directory -Force $Logs | Out-Null

$up = $false; try { $up = (Invoke-RestMethod "$Panel/api/ping" -TimeoutSec 2).app -eq 'healthvision' } catch {}
if ($up) { Write-Host 'HealthVision zaten çalışıyor.' }
else {
  Stop-Tracked
  foreach ($port in 8101, 8443) { if (Test-Port $port) { throw "Port $port başka bir program tarafından kullanılıyor. data\settings.json içinde tls_port / panel_port değerini değiştirin." } }
  $env:PYTHONPATH = Join-Path $Root 'server'; $env:PYTHONIOENCODING = 'utf-8'
  if ($NoLlm) { $env:HV_LLM_ENABLED = 'false' } else { Remove-Item Env:HV_LLM_ENABLED -ErrorAction SilentlyContinue }
  $procs = @()
  $p = Start-Process $Py -ArgumentList '-W ignore -m healthvision.app' -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput "$Logs\server.out.log" -RedirectStandardError "$Logs\server.err.log"
  $procs += @{ id = $p.Id; name = 'HealthVision sunucusu'; start = $p.StartTime.ToString('o') }
  if ($GlassBridge) {
    if (Test-Port 8000) { Write-Host 'Port 8000 zaten açık; mevcut GlassBridge sunucusu kullanılacak.' }
    else {
      $node = (Get-Command node -ErrorAction SilentlyContinue).Source; if (-not $node) { $node = Join-Path $Root '.tools\node\node.exe' }
      if (Test-Path $node) {
        $n = Start-Process $node -ArgumentList 'server.js' -WorkingDirectory $Repo -WindowStyle Hidden -PassThru -RedirectStandardOutput "$Logs\relay.log" -RedirectStandardError "$Logs\relay.err.log"
        $procs += @{ id = $n.Id; name = 'GlassBridge node sunucusu'; start = $n.StartTime.ToString('o') }
      } else { Write-Warning 'Node bulunamadı; GlassBridge sunucusu açılmadı.' }
    }
  }
  ConvertTo-Json -InputObject @($procs) | Set-Content $PidFile -Encoding utf8
  Write-Host 'Modeller yükleniyor (ilk açılış 1-2 dakika sürebilir)...'
}

$deadline = (Get-Date).AddSeconds(240); $h = $null
while ((Get-Date) -lt $deadline) {
  if (-not $up -and $p.HasExited) { Get-Content "$Logs\server.err.log" -Tail 15; throw 'Sunucu açılamadı; ayrıntı yukarıda.' }
  try {
    $h = Invoke-RestMethod "$Panel/api/health" -TimeoutSec 5
    $s = $h.services
    if ($s.ecg_analysis.state -ne 'starting' -and $s.laboratory_ocr.state -ne 'starting' -and $s.document_detection.ready) { break }
  } catch {}
  Start-Sleep -Milliseconds 800
}
if (-not $h) { throw "Sunucu yanıt vermiyor. Günlük: $Logs\server.err.log" }
$st = Invoke-RestMethod "$Panel/api/status" -TimeoutSec 10; $s = $h.services
Write-Host "`nHealthVision AI $($st.version)"
Write-State 'Belge algılama' $s.document_detection.ready
Write-State 'EKG analizi' $s.ecg_analysis.ready $s.ecg_analysis.error
Write-State 'Tahlil OCR' $s.laboratory_ocr.ready $s.laboratory_ocr.error
Write-State 'Konuşma tanıma' $s.speech_recognition.ready $s.speech_recognition.error
Write-State 'Dil modeli' $s.conversation.ready $(if ($s.conversation.error) { $s.conversation.error } else { if (-not $s.conversation.ready) { 'ısınıyor; ilk açılışta 2 dakikaya kadar sürebilir' } })
Write-State 'Şifreli arşiv' $s.medical_archive.ready
$g = $st.hardware.gpu
Write-Host ("`n  RAM   {0} GB boş / {1} GB" -f $st.hardware.ram.free_gb, $st.hardware.ram.total_gb)
if ($g) { Write-Host ('  GPU   {0} · {1} MB VRAM boş' -f $g.name, $g.vram_free_mb) }
Write-Host ('  iPhone adresi   {0}' -f (($st.addresses | ForEach-Object { "$($_):$($st.settings.tls_port)" }) -join ', '))
Write-Host "  Panel           $Panel`n"
Write-Host "Kapatmak için:  .\START_HEALTHVISION.ps1 -Stop"
if (-not $NoBrowser) { Start-Process $Panel }
