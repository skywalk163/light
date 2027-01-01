#Requires -Version 5.1
<#
光明独立包安装脚本（Windows PowerShell 5.1+；不依赖解释器运行时或包管理器）

用法：
  powershell -ExecutionPolicy Bypass -File scripts\indep_install.ps1 -PackageDir <包目录> [-HomeDir <LIGHT_HOME>] [-NoPath] [-RcFile <文件>]

说明：
  - 默认安装到 $env:LIGHT_HOME（未设置时 %USERPROFILE%\.light），只做用户级安装，无需管理员权限。
  - 包目录需包含 bin\light.exe 或 bin\light.cmd；整目录文件按相对路径复制到安装目录。
  - 默认把 <LIGHT_HOME>\bin 追加到用户级 PATH（[Environment]::SetEnvironmentVariable("Path", ..., "User")）；-NoPath 不改 PATH，只打印手动配置说明。
  - 安装清单写到 <LIGHT_HOME>\install_manifest.txt（行式键值，schema=light.indep_install_manifest/v1，与 POSIX 脚本同格式）。
  - 可重复执行（幂等）：同哈希文件跳过复制，PATH 条目去重。
#>
[CmdletBinding()]
param(
    [string]$PackageDir = "",
    [string]$HomeDir = "",
    [switch]$NoPath,
    [string]$RcFile = "",
    [switch]$Help
)

$ErrorActionPreference = "Stop"
$Schema = "light.indep_install_manifest/v1"
$ManifestName = "install_manifest.txt"

function Write-Usage {
    @"
用法: powershell -ExecutionPolicy Bypass -File scripts\indep_install.ps1 -PackageDir <包目录> [选项]

选项:
  -PackageDir DIR   必填，独立包目录（需含 bin\light.exe 或 bin\light.cmd）
  -HomeDir DIR      安装目录（默认 `$env:LIGHT_HOME，再默认 %USERPROFILE%\.light）
  -NoPath           不修改用户级 PATH，只打印手动配置说明
  -RcFile FILE      可选：改为在指定配置文件写托管块（默认修改用户级 PATH 环境变量）
  -Help             显示本帮助

示例:
  powershell -ExecutionPolicy Bypass -File scripts\indep_install.ps1 -PackageDir .\dist\light
  powershell -ExecutionPolicy Bypass -File scripts\indep_install.ps1 -PackageDir .\dist\light -NoPath
"@
}

if ($Help) { Write-Usage; exit 0 }
if ([string]::IsNullOrWhiteSpace($PackageDir)) {
    Write-Error "缺少必填参数 -PackageDir（用 -Help 查看用法）"
    exit 2
}
if (-not (Test-Path -LiteralPath $PackageDir -PathType Container)) {
    Write-Error "包目录不存在: $PackageDir"
    exit 2
}
$PkgRoot = (Resolve-Path -LiteralPath $PackageDir).Path.TrimEnd('\', '/')

$LauncherRel = $null
foreach ($cand in @("bin\light.exe", "bin\light.cmd")) {
    if (Test-Path -LiteralPath (Join-Path $PkgRoot $cand) -PathType Leaf) {
        $LauncherRel = $cand
        break
    }
}
if (-not $LauncherRel) {
    Write-Error "包目录缺少 bin\light.exe 或 bin\light.cmd: $PkgRoot"
    exit 2
}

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
if ($HomeDir.TrimEnd('\', '/').ToLowerInvariant() -eq $PkgRoot.ToLowerInvariant()) {
    Write-Error "-PackageDir 不能与安装目录相同: $HomeDir"
    exit 2
}
if (-not (Test-Path -LiteralPath $HomeDir -PathType Container)) {
    New-Item -ItemType Directory -Force -Path $HomeDir | Out-Null
}

function Get-Sha256Lower([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

# 1) 复制文件（同哈希跳过，幂等）
$DirLines = New-Object System.Collections.Generic.List[string]
$FileLines = New-Object System.Collections.Generic.List[string]

Get-ChildItem -LiteralPath $PkgRoot -Recurse -Directory -Force | ForEach-Object {
    $relDir = $_.FullName.Substring($PkgRoot.Length).TrimStart('\', '/') -replace '\\', '/'
    if ($relDir -and $relDir -ne $ManifestName) {
        $destDir = Join-Path $HomeDir $relDir
        if (-not (Test-Path -LiteralPath $destDir -PathType Container)) {
            New-Item -ItemType Directory -Force -Path $destDir | Out-Null
        }
        $DirLines.Add("dir=$relDir")
    }
}

Get-ChildItem -LiteralPath $PkgRoot -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
    $rel = $_.FullName.Substring($PkgRoot.Length).TrimStart('\', '/') -replace '\\', '/'
    if ($rel -eq $ManifestName) { return }
    $dest = Join-Path $HomeDir $rel
    $destParent = Split-Path -Parent $dest
    if ($destParent -and -not (Test-Path -LiteralPath $destParent -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $destParent | Out-Null
    }
    $srcHash = Get-Sha256Lower $_.FullName
    $needCopy = $true
    if (Test-Path -LiteralPath $dest -PathType Leaf) {
        if ((Get-Sha256Lower $dest) -eq $srcHash) { $needCopy = $false }
    }
    if ($needCopy) {
        Copy-Item -LiteralPath $_.FullName -Destination $dest -Force
    }
    $size = (Get-Item -LiteralPath $dest).Length
    $FileLines.Add("file=$rel|$srcHash|$size")
}

# 2) 清理上一次清单里已不存在于新包的文件
$OldManifestPath = Join-Path $HomeDir $ManifestName
if (Test-Path -LiteralPath $OldManifestPath -PathType Leaf) {
    $newRels = @{}
    foreach ($ln in $FileLines) {
        $rel = ($ln.Substring(5) -split '\|')[0]
        $newRels[$rel] = $true
    }
    foreach ($ln in (Get-Content -LiteralPath $OldManifestPath -Encoding UTF8)) {
        if ($ln.StartsWith("file=")) {
            $oldRel = ($ln.Substring(5) -split '\|')[0]
            if ($oldRel -and -not $newRels.ContainsKey($oldRel)) {
                if (-not ($oldRel.StartsWith("/") -or $oldRel -match '(^|/)\.\.(/|$)')) {
                    $oldTarget = Join-Path $HomeDir $oldRel
                    if (Test-Path -LiteralPath $oldTarget -PathType Leaf) {
                        Remove-Item -LiteralPath $oldTarget -Force
                    }
                }
            }
        }
    }
}

# 3) 用户级 PATH
$PathApplied = "false"
$RcFileOut = ""
$RcCreated = "false"
$ManualHint = ""
$BinDir = Join-Path $HomeDir "bin"
$MarkerStart = "# >>> light >>>"
$MarkerEnd = "# <<< light <<<"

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

if ($NoPath) {
    $ManualHint = "`$env:LIGHT_HOME='$HomeDir'; `$env:Path=`"$BinDir;`$env:Path`""
} else {
    if (-not [string]::IsNullOrWhiteSpace($RcFile)) {
        # 可选：PowerShell 配置文件托管块
        $RcFileOut = [System.IO.Path]::GetFullPath($RcFile)
        $rcDir = Split-Path -Parent $RcFileOut
        if ($rcDir -and -not (Test-Path -LiteralPath $rcDir -PathType Container)) {
            New-Item -ItemType Directory -Force -Path $rcDir | Out-Null
        }
        if (-not (Test-Path -LiteralPath $RcFileOut -PathType Leaf)) {
            Set-Content -LiteralPath $RcFileOut -Value "" -Encoding UTF8
            $RcCreated = "true"
        }
        # 重复安装时保留“该 rc 文件由安装器首次创建”的事实
        if (Test-Path -LiteralPath $OldManifestPath -PathType Leaf) {
            $oldLines = @(Get-Content -LiteralPath $OldManifestPath -Encoding UTF8)
            $oldRc = ($oldLines | Where-Object { $_ -like "rc_file=*" } | Select-Object -First 1)
            $oldCreated = ($oldLines | Where-Object { $_ -like "rc_created=*" } | Select-Object -First 1)
            if ($oldRc -eq "rc_file=$RcFileOut" -and $oldCreated -eq "rc_created=true") {
                $RcCreated = "true"
            }
        }
        Remove-ManagedBlockFromFile $RcFileOut $MarkerStart $MarkerEnd
        $block = @(
            $MarkerStart
            "`$env:LIGHT_HOME='$HomeDir'"
            "if (`$env:Path -notlike `"*$BinDir*`") { `$env:Path = `"$BinDir;`$env:Path`" }"
            $MarkerEnd
        )
        Add-Content -LiteralPath $RcFileOut -Value $block -Encoding UTF8
        $PathApplied = "true"
    } else {
        # 默认：写用户级 PATH 环境变量（无需管理员权限）
        $currentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
        if ($null -eq $currentUserPath) { $currentUserPath = "" }
        $parts = @($currentUserPath -split ';' | Where-Object { $_ -ne "" })
        $exists = $false
        foreach ($p in $parts) {
            if ($p.TrimEnd('\') -ieq $BinDir.TrimEnd('\')) { $exists = $true; break }
        }
        if (-not $exists) {
            $newPath = if ($parts.Count -gt 0) { ($parts + $BinDir) -join ';' } else { $BinDir }
            [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        }
        $PathApplied = "true"
        $RcFileOut = "USER_ENV:Path"
    }
}

# 4) 写安装清单（行式键值，与 POSIX 脚本同格式）
function Convert-ToManifestValue([string]$Value) {
    if ($null -eq $Value) { return "" }
    return ($Value -replace "`r", "" -replace "`n", " ")
}

$now = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("schema=$Schema")
$lines.Add("light_home=$(Convert-ToManifestValue $HomeDir)")
$lines.Add("package_dir=$(Convert-ToManifestValue $PkgRoot)")
$lines.Add("installed_at=$now")
$lines.Add("path_applied=$PathApplied")
$lines.Add("rc_file=$(Convert-ToManifestValue $RcFileOut)")
$lines.Add("rc_created=$RcCreated")
$lines.Add("marker_start=$MarkerStart")
$lines.Add("marker_end=$MarkerEnd")
$lines.Add("manual_hint=$(Convert-ToManifestValue $ManualHint)")
foreach ($d in $DirLines) { $lines.Add($d) }
foreach ($f in $FileLines) { $lines.Add($f) }
Set-Content -LiteralPath $OldManifestPath -Value $lines -Encoding UTF8

if ($NoPath) {
    Write-Output "indep_install: 已安装到 $HomeDir（未修改 PATH）"
    Write-Output "手动配置 PATH："
    Write-Output "  setx LIGHT_HOME `"$HomeDir`""
    Write-Output "  setx Path `"%Path%;$BinDir`""
    Write-Output "或重新运行并去掉 -NoPath，自动写入用户级 PATH。"
} else {
    Write-Output "indep_install: 已安装到 $HomeDir；PATH 已更新（$RcFileOut，新开终端后生效）"
    Write-Output "  light --version"
}
