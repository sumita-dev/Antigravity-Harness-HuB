<#
.SYNOPSIS
    Cài đặt Antigravity Harness Hub thành cấu hình Toàn cục (Global) cho Antigravity.
.DESCRIPTION
    Script này sao chép toàn bộ bộ luật (rules), các plugin (skills), vai trò (agents),
    workflows, rubrics và scripts từ Antigravity-Harness-Hub vào thư mục cấu hình toàn cục
    của người dùng (~/.gemini/config/), giúp mọi dự án trên Antigravity tự động áp dụng
    khung điều phối Maker-Checker và hệ thống kỹ năng.
    Tự động sao lưu cấu hình cũ (Backup) trước khi ghi đè.
.EXAMPLE
    pwsh -File .\install-global.ps1
#>

$ErrorActionPreference = "Stop"

$RepoRoot = $PSScriptRoot
$GlobalConfigDir = Join-Path $HOME ".gemini\config"
$GlobalRulesDir = Join-Path $GlobalConfigDir "rules"
$GlobalPluginsDir = Join-Path $GlobalConfigDir "plugins"
$GlobalAgentsDir = Join-Path $GlobalConfigDir "agents"
$GlobalRubricsDir = Join-Path $GlobalConfigDir "rubrics"
$GlobalScriptsDir = Join-Path $GlobalConfigDir "scripts"
$GlobalWorkflowsDir = Join-Path $GlobalConfigDir "workflows"

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "   Antigravity Harness Hub - Cài Đặt Toàn Cục (Global)    " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "Thư mục nguồn (Repo): $RepoRoot" -ForegroundColor Gray
Write-Host "Thư mục đích (Global): $GlobalConfigDir" -ForegroundColor Gray
Write-Host ""

# 0. Tự động sao lưu (Backup) cấu hình cũ trước khi thay đổi
if (Test-Path $GlobalConfigDir) {
    $Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
    $BackupDir = Join-Path $HOME ".gemini\backups\config_backup_$Timestamp"
    Write-Host "[...] Đang tạo bản sao lưu cấu hình hiện tại vào: $BackupDir" -ForegroundColor Yellow
    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null

    $KeyFilesToBackup = @("GEMINI.md", "harness_config.json", "hooks.json", "run_harness.py", ".agents", ".agent")
    foreach ($item in $KeyFilesToBackup) {
        $srcPath = Join-Path $GlobalConfigDir $item
        if (Test-Path $srcPath) {
            Copy-Item -Path $srcPath -Destination (Join-Path $BackupDir $item) -Recurse -Force
        }
    }
    Write-Host "[OK] Đã hoàn tất sao lưu an toàn." -ForegroundColor Green
}

# 1. Đảm bảo các thư mục đích tồn tại
$DirsToCreate = @($GlobalConfigDir, $GlobalRulesDir, $GlobalPluginsDir, $GlobalAgentsDir, $GlobalRubricsDir, $GlobalScriptsDir, $GlobalWorkflowsDir)
foreach ($dir in $DirsToCreate) {
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Write-Host "[+] Tạo thư mục: $dir" -ForegroundColor Green
    }
}

# 2. Xóa bỏ file rule rời rạc cũ và dọn dẹp .agent thừa (tránh trùng lặp)
$LegacyLooseRule = Join-Path $GlobalRulesDir "harness_orchestrator.md"
if (Test-Path $LegacyLooseRule) {
    Remove-Item -Path $LegacyLooseRule -Force -ErrorAction SilentlyContinue
}
$LegacyGlobalAgent = Join-Path $GlobalConfigDir ".agent"
if (Test-Path $LegacyGlobalAgent) {
    Remove-Item -Path $LegacyGlobalAgent -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "[OK] Đã dọn dẹp thư mục .agent dư thừa trong Global" -ForegroundColor Green
}
$LegacyPluginRule = Join-Path $GlobalPluginsDir "code\rules\AGENTS.md"
if (Test-Path $LegacyPluginRule) {
    Remove-Item -Path $LegacyPluginRule -Force -ErrorAction SilentlyContinue
}

# 3. Đồng bộ Plugins & Skills (không dùng /XO để bản sửa từ repo luôn ghi đè file cũ)
$SourcePlugins = Join-Path $RepoRoot "plugins"
if (Test-Path $SourcePlugins) {
    Write-Host "[...] Đang đồng bộ Plugins & Skills vào $GlobalPluginsDir..." -ForegroundColor Yellow
    robocopy $SourcePlugins $GlobalPluginsDir /E /NP /NFL /NDL | Out-Null
    Write-Host "[OK] Đồng bộ Plugins & Skills thành công!" -ForegroundColor Green
}

# 4. Đồng bộ Agents, Rubrics, Scripts, Workflows, Harness & Tools
$GlobalHarnessDir = Join-Path $GlobalConfigDir "harness"
$GlobalToolsDir   = Join-Path $GlobalConfigDir "tools"

$SyncPairs = @(
    @{ Src = (Join-Path $RepoRoot "agents");    Dest = $GlobalAgentsDir;    Label = "Agents" },
    @{ Src = (Join-Path $RepoRoot "rubrics");   Dest = $GlobalRubricsDir;   Label = "Rubrics" },
    @{ Src = (Join-Path $RepoRoot "scripts");   Dest = $GlobalScriptsDir;   Label = "Scripts" },
    @{ Src = (Join-Path $RepoRoot "workflows"); Dest = $GlobalWorkflowsDir; Label = "Workflows" },
    @{ Src = (Join-Path $RepoRoot "harness");   Dest = $GlobalHarnessDir;   Label = "Harness" },
    @{ Src = (Join-Path $RepoRoot "tools");     Dest = $GlobalToolsDir;     Label = "Tools" }
)

foreach ($pair in $SyncPairs) {
    if (Test-Path $pair.Src) {
        Write-Host "[...] Đang đồng bộ $($pair.Label)..." -ForegroundColor Yellow
        robocopy $pair.Src $pair.Dest /E /NP /NFL /NDL | Out-Null
        Write-Host "[OK] Đồng bộ $($pair.Label) thành công!" -ForegroundColor Green
    }
}

# Đồng bộ run_harness.py vào Global Config
$SourceRunHarness = Join-Path $RepoRoot "run_harness.py"
$DestRunHarness = Join-Path $GlobalConfigDir "run_harness.py"
if (Test-Path $SourceRunHarness) {
    Copy-Item -Path $SourceRunHarness -Destination $DestRunHarness -Force
    Write-Host "[OK] Đã cập nhật run_harness.py trong Global Config" -ForegroundColor Green
}

# 5. Đồng bộ cấu hình harness_config.json
$SourceConfig = Join-Path $RepoRoot "configs\harness_config.json"
$DestConfig = Join-Path $GlobalConfigDir "harness_config.json"
if (Test-Path $SourceConfig) {
    Copy-Item -Path $SourceConfig -Destination $DestConfig -Force
    Write-Host "[OK] Đã cài đặt cấu hình định tuyến: $DestConfig" -ForegroundColor Green
}

# 6. Cài đặt Rule Toàn cục tinh gọn vào Global Config (Context Budget Economics < 8KB)
$GlobalGeminiTemplate = Join-Path $RepoRoot "configs\global_gemini.md"
$DestGlobalGemini = Join-Path $GlobalConfigDir "GEMINI.md"
if (Test-Path $GlobalGeminiTemplate) {
    Copy-Item -Path $GlobalGeminiTemplate -Destination $DestGlobalGemini -Force
    Write-Host "[OK] Đã cài đặt Rule Toàn cục tinh gọn (< 8KB): $DestGlobalGemini" -ForegroundColor Green
}

# 7. Cài đặt hooks.json chuẩn (đường dẫn tuyệt đối) vào $GlobalConfigDir\hooks.json
#    và chuẩn hóa .agents (tránh duplicate hooks/skills)
$DotAgentsDir = Join-Path $GlobalConfigDir ".agents"
if (-not (Test-Path $DotAgentsDir)) {
    New-Item -ItemType Directory -Path $DotAgentsDir -Force | Out-Null
}
$GlobalSkillsJson = Join-Path $DotAgentsDir "skills.json"
[IO.File]::WriteAllText($GlobalSkillsJson, "{`"entries`": []}`n", [Text.UTF8Encoding]::new($false))
if (Test-Path (Join-Path $RepoRoot ".agents\plugins.json")) {
    Copy-Item -Path (Join-Path $RepoRoot ".agents\plugins.json") -Destination (Join-Path $DotAgentsDir "plugins.json") -Force
}
$LegacyDotAgentsHooks = Join-Path $DotAgentsDir "hooks.json"
if (Test-Path $LegacyDotAgentsHooks) {
    Remove-Item -Path $LegacyDotAgentsHooks -Force -ErrorAction SilentlyContinue
}
$SourceHooksJson = Join-Path $RepoRoot ".agents\hooks.json"
$DestTopHooksJson = Join-Path $GlobalConfigDir "hooks.json"
if (Test-Path $SourceHooksJson) {
    $scriptsPosix = ([IO.Path]::GetFullPath($GlobalScriptsDir)).Replace('\', '/').TrimEnd('/')
    $hooksRaw = [IO.File]::ReadAllText($SourceHooksJson, [Text.UTF8Encoding]::new($false))
    $hooksRendered = [regex]::Replace(
        $hooksRaw,
        'python (?:\.\./)?scripts/([A-Za-z0-9_.\-/]+\.py)',
        { param($m) 'python \"' + $scriptsPosix + '/' + $m.Groups[1].Value + '\"' }
    )
    [IO.File]::WriteAllText($DestTopHooksJson, $hooksRendered, [Text.UTF8Encoding]::new($false))
    Write-Host "[OK] Đã cài đặt Global hooks.json (absolute paths): $DestTopHooksJson" -ForegroundColor Green
}
Write-Host "[OK] Đã chuẩn hóa .agents Toàn cục (skills.json rỗng để nạp qua plugins)" -ForegroundColor Green

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host " HOÀN TẤT! Antigravity giờ đây sẽ tự động nạp Harness Hub " -ForegroundColor Cyan
Write-Host " cho MỌI DỰ ÁN mở trên máy tính này (qua Global Plugin).  " -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan
