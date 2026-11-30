<#
.SYNOPSIS
    Chuyển đổi profile plugin cho Antigravity 2.0 theo chuẩn an toàn (Advisory-First + Atomic Write).
.DESCRIPTION
    Profiles:
      all       : Bật đầy đủ toàn bộ plugin (Code, BLA-Shield, Marketing, Second-Brain, Design, Tools)
      code      : Chuyên lập trình App/Web & Bảo mật build (Tắt Marketing, giữ Code + BLA-Shield + Design + Second-Brain + Tools)
      marketing : Chuyên sáng tạo nội dung & tăng trưởng (Tắt Code dev nặng & BLA-Shield, giữ Marketing + Second-Brain + Tools)

    Mặc định script chạy ở chế độ tư vấn (Advisory Mode), in danh sách lệnh `agy plugin` và liên kết `customization://`
    chuẩn Antigravity 2.0 để tránh ghi đè trực tiếp `config.json` khi IDE đang mở.
    Chỉ khi người dùng chủ động truyền `-ForceDirectWrite`, script mới ghi nguyên tử (Atomic Temp + Move-Item) với `-Depth 32`.
.EXAMPLE
    pwsh -File .\switch-profile.ps1 -Profile code
    pwsh -File .\switch-profile.ps1 -Profile marketing
    pwsh -File .\switch-profile.ps1 -Profile all -ForceDirectWrite
#>

param (
    [Parameter(Mandatory = $false)]
    [ValidateSet("all", "code", "marketing")]
    [string]$Profile = "all",

    [Parameter(Mandatory = $false)]
    [Nullable[bool]]$DevTools = $null,

    [Parameter(Mandatory = $false)]
    [switch]$ForceDirectWrite
)

$ProfileTargets = @{
    "all" = [ordered]@{
        "code"                   = $true
        "bla-shield"             = $true
        "marketing"              = $true
        "second-brain"           = $true
        "apple-inspired-design"  = $true
        "impeccable"             = $true
        "chrome-devtools-plugin" = $true
        "computer"               = $true
    }
    "code" = [ordered]@{
        "code"                   = $true
        "bla-shield"             = $true
        "apple-inspired-design"  = $true
        "impeccable"             = $true
        "chrome-devtools-plugin" = $true
        "marketing"              = $false
        "computer"               = $true
        "second-brain"           = $true
    }
    "marketing" = [ordered]@{
        "code"                   = $false
        "bla-shield"             = $false
        "apple-inspired-design"  = $false
        "impeccable"             = $false
        "marketing"              = $true
        "second-brain"           = $true
        "computer"               = $true
    }
}

$Desired = [ordered]@{}
foreach ($kv in $ProfileTargets[$Profile].GetEnumerator()) {
    $Desired[$kv.Key] = [bool]$kv.Value
}
if ($null -ne $DevTools) {
    $Desired["chrome-devtools-plugin"] = [bool]$DevTools
}

$EnabledList  = @($Desired.Keys | Where-Object { $Desired[$_] -eq $true })
$DisabledList = @($Desired.Keys | Where-Object { $Desired[$_] -eq $false })

Write-Host "--> Profile mục tiêu: $($Profile.ToUpper())" -ForegroundColor Cyan
Write-Host "    [+] Bật : $($EnabledList -join ', ')" -ForegroundColor Green
if ($DisabledList.Count -gt 0) {
    Write-Host "    [-] Tắt : $($DisabledList -join ', ')" -ForegroundColor Yellow
}

if (-not $ForceDirectWrite) {
    Write-Host ""
    Write-Host "[ADVISORY MODE] Khuyến nghị bật/tắt qua giao diện Customizations của Antigravity 2.0:" -ForegroundColor Cyan
    foreach ($pName in $Desired.Keys) {
        $stateLabel = if ($Desired[$pName]) { "Bật" } else { "Tắt" }
        Write-Host "    - [$pName](customization://$pName) ($stateLabel)"
    }
    Write-Host "hoặc dùng CLI chính thức:" -ForegroundColor Gray
    foreach ($pName in $Desired.Keys) {
        $verb = if ($Desired[$pName]) { "enable" } else { "disable" }
        Write-Host "    agy plugin $verb $pName"
    }
    Write-Host ""
    Write-Host "Nếu đã đóng IDE và muốn ghi nguyên tử (atomic) trực tiếp, thêm cờ -ForceDirectWrite." -ForegroundColor DarkGray
    exit 0
}

$ConfigDir  = Join-Path $HOME ".gemini" | Join-Path -ChildPath "config"
$ConfigPath = Join-Path $ConfigDir "config.json"
if (-not (Test-Path $ConfigPath)) {
    Write-Error "Không tìm thấy file cấu hình tại $ConfigPath"
    exit 1
}

$rawJson = Get-Content $ConfigPath -Raw -Encoding utf8
$config = $rawJson | ConvertFrom-Json

if ($null -eq $config.plugins) {
    $config | Add-Member -MemberType NoteProperty -Name "plugins" -Value ([PSCustomObject]@{})
}

function Set-PluginState([string]$pluginName, [bool]$enabled) {
    $existing = $config.plugins.$pluginName
    if ($null -eq $existing) {
        $config.plugins | Add-Member -MemberType NoteProperty -Name $pluginName -Value ([PSCustomObject]@{ enabled = $enabled }) -Force
    } else {
        $existing | Add-Member -MemberType NoteProperty -Name "enabled" -Value $enabled -Force
    }
}

foreach ($pName in $Desired.Keys) {
    Set-PluginState $pName $Desired[$pName]
}

$newJson  = $config | ConvertTo-Json -Depth 32
$TempPath = Join-Path $ConfigDir ("config.json.tmp." + $PID)
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
[System.IO.File]::WriteAllText($TempPath, $newJson, $utf8NoBom)
Move-Item -Path $TempPath -Destination $ConfigPath -Force

Write-Host "[OK] Đã cập nhật nguyên tử (atomic Depth-32) thành công vào $ConfigPath!" -ForegroundColor Green
