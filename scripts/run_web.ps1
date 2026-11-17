param([Parameter(ValueFromRemainingArguments = $true)] [string[]] $Rest)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:PYTHONPATH = Join-Path $root "src"
$env:KONTUR_AUTH = "1"
if (-not $env:KONTUR_SECRET_KEY) { $env:KONTUR_SECRET_KEY = "change-me-in-production" }
Write-Host "Контур: веб-режим с надзором"
Write-Host "Корень: $root"
Write-Host "Создайте администратора: py -3.12 -m kontur user-add --root `"$root`" --login admin --password `"change-me`" --role admin"
Write-Host "Откройте http://127.0.0.1:8000"
py -3.12 -m kontur web --root $root --host 0.0.0.0 --port 8000 --log-file ".kontur/logs/kontur.jsonl" @Rest
