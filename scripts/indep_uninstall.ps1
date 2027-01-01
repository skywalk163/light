#Requires -Version 5.1
<#
光明独立包卸载脚本（Windows PowerShell 5.1+；不依赖解释器运行时或包管理器）

用法：
  powershell -ExecutionPolicy Bypass -File scripts\indep_uninstall.ps1 [-HomeDir <LIGHT_HOME>] [-Manifest <清单文件>] [-Purge]

行为：
  - 只删除安装清单（默认 <LIGHT_HOME>\install_manifest.txt）里登记的文件与空目录；
  - 删除安装时写入的 PATH 条目（用户级 PATH 环境变量或 -RcFile 托管块）；
  - 保留用户项目文件与包缓存（默认 <LIGHT_HOME>\packages）；只有显式 -Purge 才删除包缓存目录；
  - 找不到清单时报错退出（exit 2），不递归删安装目录。
#>
[CmdletBinding()]
param(
    [string]$HomeDir = "",
    [string]$Manifest = "",
    [switch]$Purge,
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$Schema = "light.indep_install_manifest/v1"
$ManifestName = "install_manifest.txt"

function Write-Usage {
    @"
用法: powershell -ExecutionPolicy Bypass -File scripts\indep_uninstall.ps1 [选项]

选项:
  -HomeDir DIR     安装目录（默认 `$env:LIGHT_HOME，再默认 %USERPROFILE%\.light）
  -Manifest FILE   安装清单路径（默认 <安装目录>\install_manifest.txt）
  -Purge           同时删除包缓存目录 <安装目录>\packages（默认保留）
  -Help            显示本帮助

示例:
  powershell -ExecutionPolicy Bypass -File scripts\indep_uninstall.ps1
  powershell -ExecutionPolicy Bypass -File scripts\indep_uninstall.ps1 -Purge
"@
}

if ($Help) { Write-Usage; exit 0 }

if ([string]::IsNullOrWhiteSpace($HomeDir)) {
    if (-not [string]::IsNullOrWhiteSpace($env:LIGHT_HOME)) {
        $HomeDir = $env:LIGHT_HOME
    } else {
        if ([string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
            Write-Error "USERPROFILE 未设置，请通过 -HomeDir 或 LIGHT_HOME 指定安装目录"
            exit 2
        }
        $HomeDir = Join-Path $env:USERPROFILE ".light"
    }
}
$HomeDir = [System.IO.Path]::GetFullPath($HomeDir)

if ([string]::IsNullOrWhiteSpace($Manifest)) {
    $Manifest = Join-Path $HomeDir $ManifestName
} else {
    $Manifest = [System.IO.Path]::GetFullPath($Manifest)
}

if (-not (Test-Path -LiteralPath $Manifest -PathType Leaf)) {
    Write-Error "找不到安装清单: $Manifest；未做任何删除（未安装或已卸载？）"
    exit 2
}

$kv = @{}
$fileRels = New-Object System.Collections.Generic.List[string]
$dirRels = New-Object System.Collections.Generic.List[string]
foreach ($ln in (Get-Content -LiteralPath $Manifest -Encoding UTF8)) {
    if ($ln.StartsWith("file=")) {
        $rel = ($ln.Substring(5) -split '\|')[0]
        if ($rel) { $fileRels.Add($rel) }
    } elseif ($ln.StartsWith("dir=")) {
        $rel = $ln.Substring(4)
        if ($rel) { $dirRels.Add($rel) }
    } elseif ($ln -match '^([A-Za-z_]+)=(.*)$') {
        $kv[$Matches[1]] = $Matches[2]
    }
}

if ($kv['schema'] -ne $Schema) {
    Write-Error "安装清单 schema 不匹配: '$($kv['schema'])'（期望 $Schema）"
    exit 2
}
if (-not [string]::IsNullOrWhiteSpace($kv['light_home'])) {
    $HomeDir = $kv['light_home']
}

function Remove-ManagedBlockFromFile([string]$File, [string]$StartMarker, [string]$EndMarker) {
    if (-not (Test-Path -LiteralPath $File -PathType Leaf)) { return }
    $lines = @(Get-Content -LiteralPath $File -Encoding UTF8)
    $out = New-Object System.Collections.Generic.List[string]
    $skip = $false
    foreach ($ln in $lines) {
        if ($ln -eq $StartMarker) { $skip = $true; continue }
        if ($skip -and $ln -eq $EndMarker) { $skip = $false; continue }
        if (-not $skip) { $out.Add($ln) }
    }
    Set-Content -LiteralPath $File -Value $out -Encoding UTF8
}

# 1) 删除清单登记的文件（拒绝绝对路径与 .. 逃逸）
$removedFiles = 0
foreach ($rel in $fileRels) {
    if ($rel.StartsWith("/") -or $rel -match '(^|/)\.\.(/|$)') { continue }
    $target = Join-Path $HomeDir $rel
    if (Test-Path -LiteralPath $target -PathType Leaf) {
        Remove-Item -LiteralPath $target -Force
        $removedFiles++
    }
}

# 2) 清理 PATH 变更
$pathApplied = $kv['path_applied']
$rcFile = $kv['rc_file']
$rcCreated = $kv['rc_created']
$ms = if ($kv['marker_start']) { $kv['marker_start'] } else { "# >>> light >>>" }
$me = if ($kv['marker_end']) { $kv['marker_end'] } else { "# <<< light <<<" }
$binDir = Join-Path $HomeDir "bin"

if ($pathApplied -eq "true") {
    if ($rcFile -eq "USER_ENV:Path") {
        $currentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
        if ($null -ne $currentUserPath -and $currentUserPath -ne "") {
            $parts = @($currentUserPath -split ';' | Where-Object { $_ -ne "" -and ($_.TrimEnd('\') -ine $binDir.TrimEnd('\')) })
            [Environment]::SetEnvironmentVariable("Path", ($parts -join ';'), "User")
        }
    } elseif (-not [string]::IsNullOrWhiteSpace($rcFile) -and (Test-Path -LiteralPath $rcFile -PathType Leaf)) {
        Remove-ManagedBlockFromFile $rcFile $ms $me
        if ($rcCreated -eq "true" -and ((Get-Item -LiteralPath $rcFile).Length -eq 0)) {
            Remove-Item -LiteralPath $rcFile -Force
        }
    }
}

# 3) 删除空目录（由深到浅）
foreach ($rel in ($dirRels | Sort-Object -Descending)) {
    if ($rel.StartsWith("/") -or $rel -match '(^|/)\.\.(/|$)') { continue }
    $d = Join-Path $HomeDir $rel
    if (Test-Path -LiteralPath $d -PathType Container) {
        try {
            Remove-Item -LiteralPath $d -Force -ErrorAction Stop
        } catch {
            # 非空目录保留（可能含用户内容或包缓存）
        }
    }
}

# 4) 删除清单本身
Remove-Item -LiteralPath $Manifest -Force

# 5) -Purge：删除包缓存目录（默认保留）
$purged = $false
$pkgCache = Join-Path $HomeDir "packages"
if ($Purge) {
    if (Test-Path -LiteralPath $pkgCache -PathType Container) {
        Remove-Item -LiteralPath $pkgCache -Recurse -Force
        $purged = $true
    }
}

# 6) 安装目录已空则移除
if ((Test-Path -LiteralPath $HomeDir -PathType Container) -and -not (Get-ChildItem -LiteralPath $HomeDir -Force)) {
    Remove-Item -LiteralPath $HomeDir -Force
}

Write-Output "indep_uninstall: 已移除 $removedFiles 个清单文件；PATH 条目已清理"
if ($Purge) {
    if ($purged) {
        Write-Output "indep_uninstall: -Purge 已删除包缓存目录 $pkgCache"
    } else {
        Write-Output "indep_uninstall: -Purge 未发现包缓存目录 $pkgCache（无操作）"
    }
} else {
    Write-Output "indep_uninstall: 已保留包缓存 $pkgCache（如存在）与用户项目文件"
}
