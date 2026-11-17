param([Parameter(ValueFromRemainingArguments = $true)] [string[]] $Rest)
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$env:PYTHONPATH = Join-Path $root "src"
Write-Host "Контур: локальный режим (без надзора)"
Write-Host "Корень: $root"
Write-Host "Откройте http://127.0.0.1:8000"
py -3.12 -m kontur web --root $root --local --host 127.0.0.1 --port 8000 --log-file ".kontur/logs/kontur.jsonl" @Rest
