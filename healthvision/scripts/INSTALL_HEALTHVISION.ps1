<#
.SYNOPSIS
  HealthVision AI'ı bu bilgisayara kurar: Python ortamı, bağımlılıklar, modeller. Yönetici izni gerekmez.
.PARAMETER SkipLlm
  4,2 GB'lık dil modelini indirme (asistan şablon cevaplarla çalışır).
#>
[CmdletBinding()]
param([switch]$SkipLlm)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'
$Root = Split-Path $PSScriptRoot
function Write-Step([string]$t) { Write-Host "`n== $t" -ForegroundColor Cyan }
function Invoke-Checked([string]$Exe, [string[]]$Arguments) { & $Exe @Arguments; if ($LASTEXITCODE -ne 0) { throw "Başarısız (kod $LASTEXITCODE): $Exe $($Arguments -join ' ')" } }

Write-Step 'Donanım'
$free = [math]::Round((Get-PSDrive (Split-Path $Root -Qualifier).TrimEnd(':')).Free / 1GB); Write-Host "Boş disk: $free GB"
if ($free -lt 20) { throw 'En az 20 GB boş alan gerekli.' }
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader } else { Write-Warning 'NVIDIA GPU yok: EKG analizi ve asistan CPU''da, daha yavaş çalışır.' }

Write-Step 'Python 3.12'
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe"
if (-not (Test-Path $py)) { Invoke-Checked 'winget' @('install', '--id', 'Python.Python.3.12', '--exact', '--scope', 'user', '--silent', '--accept-package-agreements', '--accept-source-agreements') }
& $py --version

Write-Step 'Sanal ortam ve bağımlılıklar'
$venv = Join-Path $Root '.venv'; $vpy = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $vpy)) { Invoke-Checked $py @('-m', 'venv', $venv) }
# torch 2.7.1+cu118: CUDA 11.x sürücüleriyle (512.xx ve üzeri) çalışan son dal
Invoke-Checked $vpy @('-m', 'pip', 'install', '--disable-pip-version-check', 'torch==2.7.1', 'torchvision==0.22.1', '--index-url', 'https://download.pytorch.org/whl/cu118')
Invoke-Checked $vpy @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $Root 'server\requirements.txt'))

Write-Step 'Modeller (SHA-256 doğrulamalı)'
$names = @('tessdata', 'stt', 'ecg-digitizer', 'ecg-classifier', 'visit-track', 'visit-rhythmformer', 'visit-bigsmall', 'visit-cliffphys', 'visit-raft'); if (-not $SkipLlm) { $names += 'llama-cpp', 'llm' }
Invoke-Checked $vpy (@((Join-Path $Root 'server\healthvision\modelstore.py'), 'download') + $names)
# MediaPipe yalnızca Vizit sürecinin gördüğü ayrı klasöre kurulur; EKG ortamının paketleri değişmez
Invoke-Checked $vpy @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-deps', '--upgrade', '--target', (Join-Path $Root '.vizit-packages'), 'mediapipe==1.5.0', 'absl-py==2.3.1', 'sounddevice==0.5.3', 'flatbuffers==25.9.23')
if (-not (Test-Path (Join-Path $Root 'models\doc-detector\model.onnx'))) {
  Write-Warning 'Belge algılayıcı (models\doc-detector) yok. Bu model indirilmez, yerelde eğitilir: healthvision\docs\KURULUM.md, "Algılayıcıyı eğitme".'
}

Write-Step 'Denetim'
$env:PYTHONPATH = Join-Path $Root 'server'
Push-Location (Join-Path $Root 'server'); try { Invoke-Checked $vpy @('-W', 'ignore', '-m', 'pytest', 'tests', '-q', '--no-header', '-p', 'no:cacheprovider') } finally { Pop-Location }
Write-Host "`nKurulum tamam. Başlatmak için: $Root\START_HEALTHVISION.ps1" -ForegroundColor Green
Write-Host 'iPhone bağlanamazsa Windows Güvenlik Duvarı''nda Python için "Özel ağlar" iznini açın.'
