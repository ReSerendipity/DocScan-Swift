﻿#Requires -Version 5.1
<#
.SYNOPSIS
  DocScan-Swift 桌面版 staging 组装：只归档 git 跟踪代码 + 指定 runtime。

.DESCRIPTION
  产物布局（staging 根 = 安装根，壳按 <exe_dir>\app\scripts\desktop_launch.py 判定）：
    <StagingDir>\app\
      docscan_swift\ docs\
      scripts\desktop_launch.py
      runtime\python.exe ...
      requirements.txt README.md LICENSE NOTICE pyproject.toml ...

  硬约束：
  - 代码只来自 `git archive HEAD`（工作树必须先提交，保证 staging 与 commit 一致）。
  - models/、data/、output/、reports/、results/、.venv*、__pycache__、权重文件一律不进 staging。
  - 归档用 Windows System32\tar.exe，不用 MSYS tar。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$StagingDir,
    [string]$Version = '',
    [string]$Root = '',
    [string]$RuntimeDir = '',
    [switch]$SkipRuntime
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) { Write-Host "`n$Text" -ForegroundColor Yellow }
function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}
function Remove-TreeFast([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $full = (Resolve-Path -LiteralPath $Path).Path
    if ($full.Length -lt 12) { throw "拒绝删除可疑路径：$full" }
    $null = Invoke-NativeSoft 'cmd' @('/c', "rmdir /s /q `"$full`"")
}
function Copy-TreeBulk([string]$Source, [string]$Dest) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "源不存在：$Source" }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $r = Invoke-NativeSoft 'robocopy' @($Source, $Dest, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:1', '/W:1')
    if ($r.Code -ge 8) { throw "robocopy 失败（$($r.Code)）：$(($r.Output | Select-Object -Last 5) -join ' ')" }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}
function Invoke-NativeSoft([string]$Exe, [string[]]$Arguments) {
    # Windows PowerShell 5.1 在 $ErrorActionPreference='Stop' 时会把重定向的原生 stderr
    # 包装成 NativeCommandError 并终止脚本；这里局部降为 Continue，仍用退出码判定失败。
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $Exe @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    return [pscustomobject]@{ Code = $code; Output = @($output) }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}

if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path

if (-not $Version) {
    $match = [regex]::Match((Get-Content -LiteralPath (Join-Path $Root 'docscan_swift\__init__.py') -Raw -Encoding UTF8), '(?m)^__version__\s*=\s*"([^"]+)"')
    if (-not $match.Success) { throw '无法从 docscan_swift/__init__.py 解析版本号' }
    $Version = $match.Groups[1].Value
}

Write-Host '=============================================='
Write-Host " DocScan-Swift staging 组装 v$Version"
Write-Host " staging：$StagingDir"
Write-Host '=============================================='

$appDir = Join-Path $StagingDir 'app'
Remove-TreeFast $StagingDir
New-Item -ItemType Directory -Path $appDir -Force | Out-Null

# ------------------------------------------------------------ 代码归档 ----
Write-Step '[归档] git archive（暂存区树，等价于待提交代码）'
# 发版流程允许先构建后提交：先把归档路径加入索引，再用 write-tree 的树对象归档，
# 保证 staging 内容与随后的一笔 DCO 提交完全一致（不依赖未提交工作树）。
$archivePaths = @(
    'docscan_swift',
    'docs',
    'scripts/desktop_launch.py',
    'pyproject.toml',
    'requirements.txt',
    'requirements-dev.txt',
    'README.md',
    'LICENSE',
    'NOTICE',
    'docs/THIRD_PARTY_NOTICES.md'
)
& git -C $Root add -A -- @archivePaths
if ($LASTEXITCODE -ne 0) { throw "git add 归档路径失败（$LASTEXITCODE）" }
$archiveTree = (& git -C $Root write-tree).Trim()
if ($LASTEXITCODE -ne 0 -or -not $archiveTree) { throw 'git write-tree 失败' }
$tarPath = Join-Path $env:TEMP ("docscan-stage-{0}.tar" -f [guid]::NewGuid().ToString('N'))
& git -C $Root archive --format=tar --output=$tarPath $archiveTree -- @archivePaths
if ($LASTEXITCODE -ne 0) { throw "git archive 失败（$LASTEXITCODE）" }
& "$env:SystemRoot\System32\tar.exe" -xf $tarPath -C $appDir
if ($LASTEXITCODE -ne 0) { throw "解包 git archive 失败（$LASTEXITCODE）" }
Remove-Item -LiteralPath $tarPath -Force

$launch = Join-Path $appDir 'scripts\desktop_launch.py'
if (-not (Test-Path -LiteralPath $launch)) { throw 'staging 缺少 scripts/desktop_launch.py' }

$stagedInit = Get-Content -LiteralPath (Join-Path $appDir 'docscan_swift\__init__.py') -Raw -Encoding UTF8
$match = [regex]::Match($stagedInit, '(?m)^__version__\s*=\s*"([^"]+)"')
if (-not $match.Success -or $match.Groups[1].Value -ne $Version) {
    throw "staging docscan_swift/__init__.py 版本与 $Version 不一致"
}
$stagedGuide = Join-Path $appDir 'docs\MODEL_SETUP_GUIDE.md'
if (-not (Test-Path -LiteralPath $stagedGuide)) { throw 'staging 缺少 docs/MODEL_SETUP_GUIDE.md' }

# ---------------------------------------------------------------- runtime ----
Write-Step '[归档] 指定 Python runtime'
if ($SkipRuntime) {
    Write-Warning '跳过 runtime 归档（-SkipRuntime，仅开发冒烟）'
} else {
    if (-not $RuntimeDir) { throw '必须传 -RuntimeDir（含 python.exe 的独立运行时目录）' }
    $RuntimeDir = (Resolve-Path -LiteralPath $RuntimeDir).Path
    if (-not (Test-Path -LiteralPath (Join-Path $RuntimeDir 'python.exe'))) {
        throw "RuntimeDir 缺少 python.exe：$RuntimeDir"
    }
    $destRuntime = Join-Path $appDir 'runtime'
    Copy-TreeBulk $RuntimeDir $destRuntime
    if (-not (Test-Path -LiteralPath (Join-Path $destRuntime 'python.exe'))) {
        throw "runtime 复制后缺少 python.exe：$destRuntime"
    }
    $r = Invoke-NativeSoft (Join-Path $destRuntime 'python.exe') @('-B', '-c', "import sys; print(sys.version.split()[0])")
    if ($r.Code -ne 0) { throw "staging runtime 无法执行：$($r.Output -join ' ')" }
    $probe = ($r.Output -join ' ').Trim()
    Write-Host "    · runtime Python $probe"

    if (Test-Path -LiteralPath (Join-Path $destRuntime 'Lib\site-packages\torch')) {
        throw 'runtime 中混入 torch（本包只允许 Paddle GPU，不容忍 torch 共存）'
    }
}

# ------------------------------------------------------------ 缓存清理 ----
$cacheDirs = @(Get-ChildItem -LiteralPath $appDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($d in $cacheDirs) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $appDir -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -eq '.pyc' } | Remove-Item -Force -ErrorAction SilentlyContinue

# ------------------------------------------------------- 权重/数据零容忍 ----
Write-Step '[校验] 权重、数据与缓存零容忍'
foreach ($p in @('models', 'data', 'output', 'reports', 'results', '.venv', '.venv-real', '.pytest_cache', 'weights')) {
    if (Test-Path -LiteralPath (Join-Path $appDir $p)) { throw "staging 内出现 $p" }
}
$leftCaches = @(Get-ChildItem -LiteralPath $appDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
if ($leftCaches.Count -gt 0) { throw "staging 内仍有 $($leftCaches.Count) 个 __pycache__ 目录" }
$leftPyc = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -eq '.pyc' })
if ($leftPyc.Count -gt 0) { throw "staging 内仍有 $($leftPyc.Count) 个 .pyc 文件" }

$weightExtensions = @('.safetensors', '.pdparams', '.pdmodel', '.pdiparams', '.onnx', '.pt', '.ckpt')
$modelFiles = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $weightExtensions -contains $_.Extension })
if ($modelFiles.Count -gt 0) {
    throw ("staging 内出现模型文件：" + (($modelFiles | Select-Object -First 5).FullName -join '; '))
}
# .pth 是 Python 站点配置（distutils-precedence.pth）也是 torch 权重后缀；runtime 外的 .pth 才按权重拦截。
$pthOutsideRuntime = @(Get-ChildItem -LiteralPath $appDir -Recurse -File -Filter '*.pth' -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notlike "$appDir\runtime\*" })
if ($pthOutsideRuntime.Count -gt 0) {
    throw ("staging 代码区出现 .pth 权重文件：" + (($pthOutsideRuntime | Select-Object -First 5).FullName -join '; '))
}
Write-Host '    · 无权重文件、无数据目录、无字节码缓存'

# ---------------------------------------------------------------- 统计 ----
$codeStats = Get-TreeStats (Join-Path $appDir 'docscan_swift')
$allStats = Get-TreeStats $appDir
Write-Host ''
Write-Host ("[统计] app 合计 {0} 文件 / {1}" -f $allStats.Files, (Format-Size $allStats.Bytes))
Write-Host ("       其中 docscan_swift/ {0} 文件 / {1}" -f $codeStats.Files, (Format-Size $codeStats.Bytes))

# ------------------------------------------------------------ manifest ----
$gitHead = (& git -C $Root rev-parse HEAD).Trim()
$manifest = [pscustomobject]@{
    schema         = 1
    product        = 'DocScan-Swift-Desktop'
    app_version    = $Version
    git_head       = $gitHead
    arch           = 'win-x64'
    created_utc    = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
    staging_dir    = $StagingDir
    app_files      = $allStats.Files
    app_bytes      = $allStats.Bytes
    runtime_source = if ($SkipRuntime) { '(skipped)' } else { $RuntimeDir }
    weights_policy = 'PaddleOCR-VL-1.6 与 PP-DocLayoutV2 不入包；安装后 DOCSCAN_MODELS_DIR 指向 %LOCALAPPDATA%\\DocScan-Swift\\models'
}
[System.IO.File]::WriteAllText((Join-Path $StagingDir 'staging-manifest.json'), ($manifest | ConvertTo-Json -Depth 5), (New-Object System.Text.UTF8Encoding($false)))

Write-Host ''
Write-Host '[完成] staging 已组装（数据卷只打包 app/）' -ForegroundColor Green
