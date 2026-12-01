param(
    [string]$TargetDirectory = (Join-Path $env:USERPROFILE ".gemini\config"),
    [switch]$SkipSessionRestore,
    [switch]$SkipWatcher,
    [switch]$GlobalMinimalRules,
    [switch]$AdoptLegacyGlobal
)
$ErrorActionPreference = "Stop"
$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$targetDir = [IO.Path]::GetFullPath($TargetDirectory)
$separator = [IO.Path]::DirectorySeparatorChar
$script:isWindowsHost = ($PSVersionTable.PSVersion.Major -lt 6) -or $IsWindows
$script:pathComparer = if ($script:isWindowsHost) { [StringComparer]::OrdinalIgnoreCase } else { [StringComparer]::Ordinal }
$script:pathComparison = if ($script:isWindowsHost) { [StringComparison]::OrdinalIgnoreCase } else { [StringComparison]::Ordinal }
$script:targetDirPrefix = $targetDir.TrimEnd($separator) + $separator
$script:sha256Provider = [Security.Cryptography.SHA256]::Create()
$script:verifiedNoReparseDirs = [System.Collections.Generic.HashSet[string]]::new($script:pathComparer)
$script:verifiedMissingPaths = [System.Collections.Generic.HashSet[string]]::new($script:pathComparer)
$script:createdDirs = [System.Collections.Generic.HashSet[string]]::new($script:pathComparer)

function Assert-NoReparsePoint([string]$Path) {
    $current = [IO.Path]::GetFullPath($Path)
    $parentDir = [IO.Path]::GetDirectoryName($current)
    if ($parentDir -and $script:verifiedMissingPaths.Contains($parentDir)) {
        return
    }
    $dirsToCache = $null
    $missingToCache = $null
    $isLeaf = $true
    while ($current) {
        if ($script:verifiedNoReparseDirs.Contains($current) -or $script:verifiedMissingPaths.Contains($current)) {
            break
        }
        $attr = [IO.FileInfo]::new($current).Attributes
        if ([int]$attr -ne -1) {
            if (($attr -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Symlink or junction is not allowed: $current"
            }
            if (($attr -band [IO.FileAttributes]::Directory) -ne 0) {
                if ($null -eq $dirsToCache) { $dirsToCache = [System.Collections.Generic.List[string]]::new() }
                $dirsToCache.Add($current)
            }
        } elseif (-not $isLeaf) {
            if ($null -eq $missingToCache) { $missingToCache = [System.Collections.Generic.List[string]]::new() }
            $missingToCache.Add($current)
        }
        $isLeaf = $false
        $parent = [IO.Directory]::GetParent($current)
        if ($null -eq $parent) { break }
        $current = $parent.FullName
    }
    if ($null -ne $dirsToCache) {
        foreach ($d in $dirsToCache) { [void]$script:verifiedNoReparseDirs.Add($d) }
    }
    if ($null -ne $missingToCache) {
        foreach ($m in $missingToCache) { [void]$script:verifiedMissingPaths.Add($m) }
    }
}

function Assert-TargetChild([string]$Path) {
    $absolute = [IO.Path]::GetFullPath($Path)
    if (-not $absolute.StartsWith($script:targetDirPrefix, $script:pathComparison)) {
        throw "Copy target escapes destination: $absolute"
    }
    Assert-NoReparsePoint $absolute
    if ([IO.Directory]::Exists($absolute)) {
        foreach ($item in (Get-ChildItem -LiteralPath $absolute -Force -Recurse)) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Symlink or junction in cleanup target: $($item.FullName)"
            }
        }
    }
}

function Ensure-ParentDirectory([string]$FilePath) {
    $parentDir = [IO.Path]::GetDirectoryName($FilePath)
    if ($parentDir -and $script:createdDirs.Add($parentDir)) {
        [void][IO.Directory]::CreateDirectory($parentDir)
    }
}

function Copy-FileFast([string]$Source, [string]$Destination) {
    $fi = [IO.FileInfo]::new($Destination)
    $attr = $fi.Attributes
    if ([int]$attr -ne -1 -and (($attr -band [IO.FileAttributes]::ReadOnly) -ne 0)) {
        $fi.Attributes = [IO.FileAttributes]([int]$attr -band (-bnot [int][IO.FileAttributes]::ReadOnly))
    }
    [IO.File]::Copy($Source, $Destination, $true)
}

function Remove-FileFast([string]$Path) {
    $fi = [IO.FileInfo]::new($Path)
    $attr = $fi.Attributes
    if ([int]$attr -ne -1) {
        if (($attr -band [IO.FileAttributes]::ReadOnly) -ne 0) {
            $fi.Attributes = [IO.FileAttributes]([int]$attr -band (-bnot [int][IO.FileAttributes]::ReadOnly))
        }
        [IO.File]::Delete($Path)
    }
}

function ConvertTo-Map($Value) {
    if ($Value -is [System.Management.Automation.PSCustomObject]) {
        $map = @{}
        foreach ($property in $Value.PSObject.Properties) { $map[$property.Name] = ConvertTo-Map $property.Value }
        return $map
    }
    return $Value
}

function Merge-Defaults([hashtable]$Existing, [hashtable]$Defaults) {
    foreach ($key in $Defaults.Keys) {
        if (-not $Existing.ContainsKey($key)) { $Existing[$key] = $Defaults[$key] }
        elseif ($Existing[$key] -is [hashtable] -and $Defaults[$key] -is [hashtable]) {
            Merge-Defaults $Existing[$key] $Defaults[$key]
        }
    }
}

function Get-BytesHash([byte[]]$Bytes) {
    return [BitConverter]::ToString($script:sha256Provider.ComputeHash($Bytes)).Replace("-", "").ToLowerInvariant()
}

function Get-ContentHash([string]$Path) {
    $stream = [IO.File]::OpenRead($Path)
    try {
        return [BitConverter]::ToString($script:sha256Provider.ComputeHash($stream)).Replace("-", "").ToLowerInvariant()
    } finally {
        $stream.Dispose()
    }
}

function Get-RelativeFileMap([string]$SourceRoot, [string]$DestinationPrefix) {
    $map = @{}
    if (-not (Test-Path -LiteralPath $SourceRoot -PathType Container)) { return $map }
    $sourceRootFull = [IO.Path]::GetFullPath($SourceRoot).TrimEnd($separator) + $separator
    foreach ($file in Get-ChildItem -LiteralPath $SourceRoot -File -Recurse -Force) {
        if ($file.FullName -match '[\\/](__pycache__|\.pytest_cache|\.git|\.sessions|\.brain|node_modules)[\\/]' -or
            $file.Extension -in @('.pyc', '.pyo', '.pyd') -or
            $file.Name -in @('.DS_Store', 'Thumbs.db')) {
            continue
        }
        $sourcePath = [IO.Path]::GetFullPath($file.FullName)
        $relative = $sourcePath.Substring($sourceRootFull.Length).Replace('\', '/')
        $targetRelative = (($DestinationPrefix.TrimEnd('/') + '/' + $relative).TrimStart('/'))
        $map[$targetRelative] = $sourcePath
    }
    return $map
}

if ($targetDir.TrimEnd($separator) -eq $repoRoot.TrimEnd($separator) -or
    $repoRoot.StartsWith($targetDir.TrimEnd($separator) + $separator, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Target must not be the repository or an ancestor of the repository"
}
Assert-NoReparsePoint $targetDir
$targetAttr = [IO.FileInfo]::new($targetDir).Attributes
if ([int]$targetAttr -ne -1 -and (($targetAttr -band [IO.FileAttributes]::Directory) -eq 0)) {
    throw "TargetDirectory must be a directory"
}

$directoryNames = @("plugins", "harness", "configs", "agents", "rubrics", "scripts", "workflows", "tools", ".agents", "docs", "specs", "tests")
$fileNames = @("AGENTS.md", "GEMINI.md", "requirements.txt", ".env.example", "run_harness.py", "switch-profile.ps1", "README.md", ".gitignore")
foreach ($name in $directoryNames) {
    $packagedSource = [IO.Path]::GetFullPath((Join-Path $repoRoot $name)).TrimEnd($separator)
    if ($targetDir.TrimEnd($separator).Equals($packagedSource, [StringComparison]::OrdinalIgnoreCase) -or
        $targetDir.StartsWith($packagedSource + $separator, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Target must not be inside a packaged source directory: $packagedSource"
    }
}
# Inventory the source files and validate every target before changing the profile.
$sourceFiles = @{}
$generatedBytes = @{}
foreach ($name in $directoryNames) {
    foreach ($entry in (Get-RelativeFileMap ([IO.Path]::Combine($repoRoot, $name)) $name).GetEnumerator()) {
        $sourceFiles[$entry.Key] = $entry.Value
    }
}
foreach ($name in $fileNames) {
    $source = [IO.Path]::Combine($repoRoot, $name)
    if ([IO.File]::Exists($source)) { $sourceFiles[$name] = $source }
}
$globalGeminiSource = [IO.Path]::Combine($repoRoot, ("configs" + $separator + "global_gemini.md"))
if ($GlobalMinimalRules -and [IO.File]::Exists($globalGeminiSource)) {
    $sourceFiles["GEMINI.md"] = $globalGeminiSource
}
$hooksSource = [IO.Path]::Combine($repoRoot, (".agents" + $separator + "hooks.json"))
$hooksRawHash = $null
if ([IO.File]::Exists($hooksSource)) {
    # Prevent duplicate global hooks registration (hooks.json + .agents/hooks.json)
    $sourceFiles.Remove(".agents/hooks.json")
    $targetScriptsPosix = ([IO.Path]::GetFullPath([IO.Path]::Combine($targetDir, "scripts"))).Replace('\', '/').TrimEnd('/')
    $hooksRaw = [IO.File]::ReadAllText($hooksSource, [Text.UTF8Encoding]::new($false))
    $hooksRawHash = Get-ContentHash $hooksSource
    $hooksRendered = [regex]::Replace(
        $hooksRaw,
        'python (?:\.\./)?scripts/([A-Za-z0-9_.\-/]+\.py)',
        { param($m) 'python \"' + $targetScriptsPosix + '/' + $m.Groups[1].Value + '\"' }
    )
    $generatedBytes["hooks.json"] = [Text.UTF8Encoding]::new($false).GetBytes($hooksRendered)
    $sourceFiles["hooks.json"] = $hooksSource
}
$manifestPath = [IO.Path]::Combine($targetDir, ".harness-hub-managed.json")
$previousManifest = @{ schemaVersion = 1; files = @{} }
$manifestAttr = [IO.FileInfo]::new($manifestPath).Attributes
if ([int]$manifestAttr -ne -1) {
    if (($manifestAttr -band [IO.FileAttributes]::Directory) -ne 0) { throw "Ownership manifest path conflict: $manifestPath" }
    $previousManifest = ConvertTo-Map ([IO.File]::ReadAllText($manifestPath, [Text.Encoding]::UTF8) | ConvertFrom-Json)
    if ($previousManifest -isnot [hashtable] -or $previousManifest.schemaVersion -ne 1 -or $previousManifest.files -isnot [hashtable]) {
        throw "Invalid harness ownership manifest: $manifestPath"
    }
}
$previousFiles = $previousManifest.files
$sourceHashes = @{}
$destHashes = @{}
$destPaths = @{}
$relNativePaths = @{}
$nextFiles = @{}
$staleFiles = [System.Collections.Generic.List[string]]::new()
foreach ($relative in $sourceFiles.Keys) {
    $relNative = if ($separator -eq '/') { $relative } else { $relative.Replace('/', [string]$separator) }
    $relNativePaths[$relative] = $relNative
    $destination = [IO.Path]::Combine($targetDir, $relNative)
    $destPaths[$relative] = $destination
    Assert-TargetChild $destination
    $destAttr = [IO.FileInfo]::new($destination).Attributes
    $destExists = ([int]$destAttr -ne -1)
    if ($destExists -and (($destAttr -band [IO.FileAttributes]::Directory) -ne 0)) {
        throw "File/directory conflict: $relative"
    }
    $sourceHash = if ($generatedBytes.ContainsKey($relative)) { Get-BytesHash $generatedBytes[$relative] } else { Get-ContentHash $sourceFiles[$relative] }
    $sourceHashes[$relative] = $sourceHash
    $unownedIdentical = $false
    if ($destExists) {
        $destHash = Get-ContentHash $destination
        $destHashes[$relative] = $destHash
        if (-not $previousFiles.ContainsKey($relative)) {
            if (-not $AdoptLegacyGlobal) {
                $legacyOwnedHooks = ($relative -eq "hooks.json" -and (
                    ($destHash -eq $sourceHash) -or
                    ($previousFiles.ContainsKey(".agent/hooks.json") -and ($destHash -eq [string]$previousFiles[".agent/hooks.json"] -or ($null -ne $hooksRawHash -and $destHash -eq $hooksRawHash))) -or
                    ($previousFiles.ContainsKey(".agents/hooks.json") -and ($destHash -eq [string]$previousFiles[".agents/hooks.json"] -or ($null -ne $hooksRawHash -and $destHash -eq $hooksRawHash)))
                ))
                $knownGeminiVariant = $false
                if ($relative -eq "GEMINI.md") {
                    $repoGeminiPath = [IO.Path]::Combine($repoRoot, "GEMINI.md")
                    if (([IO.File]::Exists($repoGeminiPath) -and $destHash -eq (Get-ContentHash $repoGeminiPath)) -or
                        ([IO.File]::Exists($globalGeminiSource) -and $destHash -eq (Get-ContentHash $globalGeminiSource))) {
                        $knownGeminiVariant = $true
                    }
                }
                if (-not $legacyOwnedHooks -and -not $knownGeminiVariant) {
                    if ($destHash -ne $sourceHash) { throw "Unowned file conflict: $relative" }
                    $unownedIdentical = $true
                }
            }
        }
    }
    if (-not $unownedIdentical) { $nextFiles[$relative] = $sourceHash }
}
foreach ($relative in $previousFiles.Keys) {
    if ($sourceFiles.ContainsKey($relative)) { continue }
    $relNative = if ($separator -eq '/') { $relative } else { $relative.Replace('/', [string]$separator) }
    $relNativePaths[$relative] = $relNative
    $destination = [IO.Path]::Combine($targetDir, $relNative)
    $destPaths[$relative] = $destination
    Assert-TargetChild $destination
    $destAttr = [IO.FileInfo]::new($destination).Attributes
    if ([int]$destAttr -ne -1 -and (($destAttr -band [IO.FileAttributes]::Directory) -eq 0) -and (Get-ContentHash $destination) -eq [string]$previousFiles[$relative]) {
        $staleFiles.Add($relative)
    }
}
foreach ($name in @("config.json", ".harness-hub-managed.json")) { Assert-TargetChild ([IO.Path]::Combine($targetDir, $name)) }
$sourceFile = Join-Path $PSScriptRoot "config.json"
$defaults = ConvertTo-Map ([IO.File]::ReadAllText($sourceFile, [Text.Encoding]::UTF8) | ConvertFrom-Json)
$targetFile = [IO.Path]::Combine($targetDir, "config.json")
$merged = @{}
if ([IO.File]::Exists($targetFile)) {
    $merged = ConvertTo-Map ([IO.File]::ReadAllText($targetFile, [Text.Encoding]::UTF8) | ConvertFrom-Json)
    if ($merged -isnot [hashtable]) { throw "Existing config must be a JSON object" }
}
Merge-Defaults $merged $defaults
$utf8NoBom = [Text.UTF8Encoding]::new($false)
$configBytes = $utf8NoBom.GetBytes(($merged | ConvertTo-Json -Depth 100))
$newManifest = @{ schemaVersion = 1; files = $nextFiles } | ConvertTo-Json -Depth 20
$stageRoot = [IO.Path]::Combine($targetDir, (".hhs-" + [Guid]::NewGuid().ToString("N").Substring(0, 8)))
$backupRoot = [IO.Path]::Combine($stageRoot, "backup")
$stageFilesRoot = [IO.Path]::Combine($stageRoot, "files")
$changed = [System.Collections.Generic.List[string]]::new()
foreach ($relative in $sourceFiles.Keys) {
    if (-not $destHashes.ContainsKey($relative) -or $destHashes[$relative] -ne $sourceHashes[$relative]) {
        $changed.Add($relative)
    }
}
$relNativePaths["config.json"] = "config.json"
$relNativePaths[".harness-hub-managed.json"] = ".harness-hub-managed.json"
$destPaths["config.json"] = $targetFile
$destPaths[".harness-hub-managed.json"] = $manifestPath
$commitTargets = [System.Collections.Generic.List[string]]::new($changed.Count + $staleFiles.Count + 2)
if ($changed.Count -gt 0) { $commitTargets.AddRange($changed) }
if ($staleFiles.Count -gt 0) { $commitTargets.AddRange($staleFiles) }
$commitTargets.Add("config.json")
$commitTargets.Add(".harness-hub-managed.json")

$script:verifiedMissingPaths.Clear()
[void][IO.Directory]::CreateDirectory($stageFilesRoot)
[void][IO.Directory]::CreateDirectory($backupRoot)
try {
    foreach ($relative in $changed) {
        $staged = [IO.Path]::Combine($stageFilesRoot, $relNativePaths[$relative])
        Ensure-ParentDirectory $staged
        if ($generatedBytes.ContainsKey($relative)) {
            [IO.File]::WriteAllBytes($staged, $generatedBytes[$relative])
        } else {
            [IO.File]::Copy($sourceFiles[$relative], $staged, $true)
        }
    }
    $manifestStaged = [IO.Path]::Combine($stageRoot, "manifest.json")
    [IO.File]::WriteAllText($manifestStaged, $newManifest, $utf8NoBom)
    $configStaged = [IO.Path]::Combine($stageRoot, "config.json")
    [IO.File]::WriteAllBytes($configStaged, $configBytes)
    if ([IO.File]::Exists($targetFile)) {
        [IO.File]::Copy($targetFile, ([IO.Path]::Combine($targetDir, ("config.json.bak_" + [Guid]::NewGuid().ToString("N")))), $true)
    }
    $rollback = @{}
    foreach ($relative in $commitTargets) {
        $destination = $destPaths[$relative]
        $destAttr = [IO.FileInfo]::new($destination).Attributes
        if ([int]$destAttr -ne -1) {
            if (($destAttr -band [IO.FileAttributes]::Directory) -ne 0) {
                throw "File/directory conflict during commit: $relative"
            }
            $backup = [IO.Path]::Combine($backupRoot, $relNativePaths[$relative])
            Ensure-ParentDirectory $backup
            [IO.File]::Copy($destination, $backup, $true)
            $rollback[$relative] = $backup
        }
    }
    [void][IO.Directory]::CreateDirectory($targetDir)
    try {
        # Deterministic failure injection is used only by the isolated installer rollback test.
        $failureThreshold = 0
        if ($env:HARNESS_SETUP_TEST_FAIL_AFTER_COPY) {
            if ($env:HARNESS_SETUP_TEST_FAIL_AFTER_COPY -notmatch '^\d+$') { throw "Invalid test failure threshold" }
            $failureThreshold = [int]$env:HARNESS_SETUP_TEST_FAIL_AFTER_COPY
        }
        $committedCopies = 0
        foreach ($relative in $changed) {
            $destination = $destPaths[$relative]
            Ensure-ParentDirectory $destination
            Copy-FileFast ([IO.Path]::Combine($stageFilesRoot, $relNativePaths[$relative])) $destination
            $committedCopies++
            if ($failureThreshold -gt 0 -and $committedCopies -ge $failureThreshold) {
                throw "Injected test failure after $committedCopies committed file copy/copies"
            }
        }
        foreach ($relative in $staleFiles) { Remove-FileFast $destPaths[$relative] }
        Copy-FileFast $configStaged $targetFile
        Copy-FileFast $manifestStaged $manifestPath
    } catch {
        foreach ($relative in $commitTargets) {
            $destination = $destPaths[$relative]
            if ($rollback.ContainsKey($relative)) {
                Ensure-ParentDirectory $destination
                Copy-FileFast $rollback[$relative] $destination
            } elseif ([IO.File]::Exists($destination)) {
                Remove-FileFast $destination
            }
        }
        throw
    }
} finally {
    if ([IO.Directory]::Exists($stageRoot)) {
        try {
            [IO.Directory]::Delete($stageRoot, $true)
        } catch {
            Remove-Item -LiteralPath $stageRoot -Recurse -Force
        }
    }
}
# Portable destinations never import sessions into the user's global profile.
if (-not $SkipSessionRestore -and -not $PSBoundParameters.ContainsKey("TargetDirectory") -and
    (Test-Path -LiteralPath (Join-Path $repoRoot ".sessions"))) {
    python (Join-Path $repoRoot "scripts\session_manager.py") --action import --repo-dir $repoRoot
    if ($LASTEXITCODE -ne 0) { throw "Session restore failed (exit $LASTEXITCODE)" }
}
if (-not $SkipWatcher -and -not $PSBoundParameters.ContainsKey("TargetDirectory")) {
    python (Join-Path $repoRoot "scripts\auto_session_sync.py") --install-startup --repo-dir $repoRoot
    if ($LASTEXITCODE -ne 0) { throw "Watcher startup installation failed (exit $LASTEXITCODE)" }
    Write-Host "Đã tự động tạo và khởi chạy watcher chạy ngầm trong Windows Startup."
}
Write-Host "Installed to $targetDir; existing user choices preserved."
Write-Host "Runtime tools, permissions, plugin availability and native execution must be verified in Antigravity."
