<#
.SYNOPSIS
    Cài đặt Antigravity Harness Hub thành cấu hình Toàn cục (Global) cho Antigravity (SSOT qua setup/setup.ps1).
.DESCRIPTION
    Script này sao lưu an toàn cấu hình cũ, dọn dẹp các tệp/thư mục legacy dư thừa (tránh duplicate hooks/skills),
    sau đó gọi trực tiếp `setup/setup.ps1 -GlobalMinimalRules` để đồng bộ nguyên tử và cập nhật đúng manifest
    `.harness-hub-managed.json` (1 cơ chế SSOT duy nhất).
.EXAMPLE
    pwsh -File .\install-global.ps1
    pwsh -File .\install-global.ps1 -TargetDirectory .brain/global-smoke -SkipBackup -SkipWatcher
#>

param(
    [string]$TargetDirectory = (Join-Path $HOME ".gemini\config"),
    [switch]$SkipBackup,
    [switch]$SkipWatcher
)

$ErrorActionPreference = "Stop"

$RepoRoot = $PSScriptRoot
$GlobalConfigDir = [IO.Path]::GetFullPath($TargetDirectory)
$SetupScript = Join-Path $RepoRoot "setup\setup.ps1"

if (-not (Test-Path -LiteralPath $SetupScript -PathType Leaf)) {
    throw "Không tìm thấy script đồng bộ SSOT: $SetupScript"
}

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "   Antigravity Harness Hub - Cài Đặt Toàn Cục (Global)    " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "Thư mục nguồn (Repo): $RepoRoot" -ForegroundColor Gray
Write-Host "Thư mục đích (Global): $GlobalConfigDir" -ForegroundColor Gray
Write-Host ""

# 0. Tự động sao lưu (Backup) cấu hình cũ trước khi thay đổi
if (-not $SkipBackup -and (Test-Path -LiteralPath $GlobalConfigDir)) {
    $Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $BackupDir = Join-Path $HOME ".gemini\backups\config_backup_$Timestamp"
    Write-Host "[...] Đang tạo bản sao lưu cấu hình hiện tại vào: $BackupDir" -ForegroundColor Yellow
    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null

    $KeyFilesToBackup = @("GEMINI.md", "harness_config.json", "hooks.json", "run_harness.py", ".agents", ".agent", ".harness-hub-managed.json")
    foreach ($item in $KeyFilesToBackup) {
        $srcPath = Join-Path $GlobalConfigDir $item
        if (Test-Path -LiteralPath $srcPath) {
            Copy-Item -LiteralPath $srcPath -Destination (Join-Path $BackupDir $item) -Recurse -Force
        }
    }
    Write-Host "[OK] Đã hoàn tất sao lưu an toàn." -ForegroundColor Green
}

# 1. Dọn dẹp các tệp/thư mục legacy dư thừa (tránh trùng lặp rules, hooks, skills)
$LegacyRemovals = @(
    @{ Path = (Join-Path $GlobalConfigDir "rules\harness_orchestrator.md"); Recurse = $false; Label = "rules/harness_orchestrator.md" },
    @{ Path = (Join-Path $GlobalConfigDir ".agent"); Recurse = $true; Label = ".agent" },
    @{ Path = (Join-Path $GlobalConfigDir "plugins\code\rules\AGENTS.md"); Recurse = $false; Label = "plugins/code/rules/AGENTS.md" },
    @{ Path = (Join-Path $GlobalConfigDir "skills\universal-quality-gate"); Recurse = $true; Label = "skills/universal-quality-gate (trùng .agents/skills)" },
    @{ Path = (Join-Path $GlobalConfigDir ".agents\hooks.json"); Recurse = $false; Label = ".agents/hooks.json (trùng top-level hooks.json)" }
)
foreach ($entry in $LegacyRemovals) {
    if (Test-Path -LiteralPath $entry.Path) {
        if ($entry.Recurse) {
            Remove-Item -LiteralPath $entry.Path -Recurse -Force -ErrorAction SilentlyContinue
        } else {
            Remove-Item -LiteralPath $entry.Path -Force -ErrorAction SilentlyContinue
        }
        Write-Host "[OK] Đã dọn dẹp mục legacy: $($entry.Label)" -ForegroundColor Green
    }
}

# 2. Đồng bộ SSOT qua setup/setup.ps1 (cập nhật nguyên tử + .harness-hub-managed.json + rendered hooks.json)
Write-Host "[...] Đang đồng bộ SSOT qua setup/setup.ps1..." -ForegroundColor Yellow
$setupArgs = @{
    TargetDirectory    = $GlobalConfigDir
    SkipSessionRestore = $true
    SkipWatcher        = $true
    GlobalMinimalRules = $true
    AdoptLegacyGlobal  = $true
}
& $SetupScript @setupArgs
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
    throw "setup/setup.ps1 thất bại với exit code $LASTEXITCODE"
}

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " HOÀN TẤT! Đã đồng bộ Global Config theo chuẩn SSOT       " -ForegroundColor Cyan
Write-Host " (.harness-hub-managed.json + rendered hooks.json).       " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
