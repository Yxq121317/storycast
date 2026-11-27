# StoryCast 一键验证：后端编译 + 全量单测 + 前端构建 + 端到端冒烟
# 用法：
#   powershell -ExecutionPolicy Bypass -File scripts/verify.ps1
#   powershell -ExecutionPolicy Bypass -File scripts/verify.ps1 -SkipFrontend
#   powershell -ExecutionPolicy Bypass -File scripts/verify.ps1 -Real   # 用 .env 真实模型跑冒烟

param(
    [switch]$SkipFrontend,
    [switch]$SkipSmoke,
    [switch]$Real
)

$ErrorActionPreference = "Stop"
$env:PYTHONIOENCODING = "utf-8"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Section($title) {
    Write-Host ""
    Write-Host "=== $title ===" -ForegroundColor Cyan
}

Section "1/4 backend compile"
Push-Location backend
python -m compileall -q storycast tests
if ($LASTEXITCODE -ne 0) { throw "compileall failed" }
Write-Host "compileall ok" -ForegroundColor Green

Section "2/4 backend tests (offline mock)"
python -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "pytest failed" }
Pop-Location

if (-not $SkipFrontend) {
    Section "3/4 frontend build"
    Push-Location frontend
    if (-not (Test-Path node_modules)) { pnpm install }
    pnpm build
    if ($LASTEXITCODE -ne 0) { throw "frontend build failed" }
    Pop-Location
}

if (-not $SkipSmoke) {
    Section "4/4 end-to-end smoke"
    $smokeArgs = @("scripts/smoke.py", "--start-server", "--port", "8010")
    if ($Real) { $smokeArgs += "--real" }
    python @smokeArgs
    if ($LASTEXITCODE -ne 0) { throw "smoke test failed" }
}

Write-Host ""
Write-Host "ALL CHECKS PASSED" -ForegroundColor Green
