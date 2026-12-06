# PowerShell twin of scripts/run_tests.sh for Windows hosts without bash.
# Usage:
#   $env:DATABASE_URL="postgresql+psycopg://postgres:CHANGE_ME@<host>:5432/gw_quotas_test"
#   $env:REDIS_URL="redis://<host>:6379/11"
#   pwsh -File scripts/run_tests.ps1        # extra args are forwarded to pytest
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$PytestArgs)

if (-not $env:DATABASE_URL) { throw "DATABASE_URL is required (PostgreSQL 16)" }
if (-not $env:REDIS_URL) { throw "REDIS_URL is required (Redis 3.0+)" }
if (-not $env:GW_QUOTA_TZ) { $env:GW_QUOTA_TZ = "Asia/Shanghai" }

Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "[run_tests] python: $(python -V 2>&1)"
Write-Host "[run_tests] alembic upgrade head"
python -m alembic upgrade head
if ($LASTEXITCODE -ne 0) { Write-Host "[run_tests] alembic failed"; exit $LASTEXITCODE }

Write-Host "[run_tests] pytest"
python -m pytest -v @PytestArgs
exit $LASTEXITCODE
