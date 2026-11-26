#Requires -Version 5.1
<#
.SYNOPSIS
  DocScan-Swift 桌面版完整构建：runtime → staging → 冒烟 → 数据分卷 → NSIS → SHA256SUMS。

.DESCRIPTION
  所有 target/staging/分卷/临时解包落 D 盘构建根（默认 D:\R5Build\DocScan-Swift）：
    cargo-target\              CARGO_TARGET_DIR
    tmp\                       TEMP/TMP
    runtime\                   由 C:\Python312 base + .venv-real\Lib\site-packages 复制的独立运行时
    staging\                   app\ + 冒烟用壳 exe
    dist\                      Setup / Data 分卷 / SHA256SUMS / upload-list.json
    logs\                      每步构建日志

  门禁（可用开关跳过，跳过后报告必须如实标注）：
    cargo test / cargo clippy -D warnings / cargo build --release
    staging 直启 → /api/health → /api/models NOT_READY → 关窗退出清理
    7z t 回读、Setup ProductVersion、SHA256 校验
#>
[CmdletBinding()]
param(
    [string]$Version = '',
    [string]$Root = '',
    [string]$BuildRoot = 'D:\R5Build\DocScan-Swift',
    [string]$BasePython = '',
    [string]$VenvDir = '',
    [string]$MaxPartBytes = '1900MB',
    [int]$Level = 5,
    [switch]$SkipCargoGates,
    [switch]$SkipSmoke,
    [switch]$SkipInstaller,
    [switch]$ReuseRuntime
)

$ErrorActionPreference = 'Stop'

function Write-Step([string]$Text) { Write-Host "`n$Text" -ForegroundColor Yellow }
function Format-Size([long]$Bytes) {
    if ($Bytes -ge 1GB) { return ('{0:N1} GB' -f ($Bytes / 1GB)) }
    if ($Bytes -ge 1MB) { return ('{0:N1} MB' -f ($Bytes / 1MB)) }
    return ('{0:N0} KB' -f ($Bytes / 1KB))
}
function Convert-ToBytes([string]$Text) {
    if ($Text -match '^\s*(\d+(?:\.\d+)?)\s*(MB|GB|B)?\s*$') {
        $value = [double]$Matches[1]
        switch ($Matches[2]) {
            'GB' { return [long]($value * 1GB) }
            'MB' { return [long]($value * 1MB) }
            default { return [long]$value }
        }
    }
    return [long]$Text
}
function Remove-TreeFast([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $full = (Resolve-Path -LiteralPath $Path).Path
    if ($full.Length -lt 12) { throw "拒绝删除可疑路径：$full" }
    $null = Invoke-NativeSoft 'cmd' @('/c', "rmdir /s /q `"$full`"")
}
function Copy-TreeBulk([string]$Source, [string]$Dest, [string[]]$ExcludeDirs = @(), [string[]]$ExcludeFiles = @()) {
    if (-not (Test-Path -LiteralPath $Source)) { throw "源不存在：$Source" }
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $roboArgs = @($Source, $Dest, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/R:1', '/W:1')
    if ($ExcludeDirs.Count -gt 0) { $roboArgs += '/XD'; $roboArgs += $ExcludeDirs }
    if ($ExcludeFiles.Count -gt 0) { $roboArgs += '/XF'; $roboArgs += $ExcludeFiles }
    $r = Invoke-NativeSoft 'robocopy' $roboArgs
    if ($r.Code -ge 8) { throw "robocopy 失败（$($r.Code)）：$(($r.Output | Select-Object -Last 5) -join ' ')" }
}
function Get-TreeStats([string]$Path) {
    $files = @(Get-ChildItem -LiteralPath $Path -Recurse -File -Force -ErrorAction SilentlyContinue)
    $bytes = [long]0
    foreach ($f in $files) { $bytes += $f.Length }
    return [pscustomobject]@{ Files = $files.Count; Bytes = $bytes }
}
function Invoke-Logged([string]$Name, [string]$LogDir, [string]$Exe, [string[]]$Arguments) {
    $log = Join-Path $LogDir "$Name.log"
    $r = Invoke-NativeSoft $Exe $Arguments
    Write-Utf8Log $log @($r.Output)
    return $r
}
function Get-ShellVersion([string]$ExePath) {
    return (Get-Item -LiteralPath $ExePath).VersionInfo.ProductVersion
}
function Write-Utf8Log([string]$Path, [object[]]$Lines) {
    $text = ((@($Lines) | ForEach-Object { [string]$_ }) -join "`r`n")
    if ($text.Length -gt 0) { $text += "`r`n" }
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding($false)))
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

# ---------------------------------------------------------------- 环境 ----
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }
$Root = (Resolve-Path -LiteralPath $Root).Path
if (-not $VenvDir) { $VenvDir = Join-Path $Root '.venv-real' }
if (-not $BasePython) {
    $cfg = Join-Path $VenvDir 'pyvenv.cfg'
    if (-not (Test-Path -LiteralPath $cfg)) { throw "找不到 pyvenv.cfg：$cfg" }
    $line = (Get-Content -LiteralPath $cfg | Where-Object { $_ -match '^home\s*=' } | Select-Object -First 1)
    if (-not $line) { throw 'pyvenv.cfg 缺少 home 行' }
    $BasePython = ($line -split '=', 2)[1].Trim()
}
$BasePython = (Resolve-Path -LiteralPath $BasePython).Path
if (-not (Test-Path -LiteralPath (Join-Path $BasePython 'python.exe'))) {
    throw "BasePython 缺少 python.exe：$BasePython"
}

if (-not $Version) {
    $match = [regex]::Match((Get-Content -LiteralPath (Join-Path $Root 'docscan_swift\__init__.py') -Raw -Encoding UTF8), '(?m)^__version__\s*=\s*"([^"]+)"')
    if (-not $match.Success) { throw '无法从 docscan_swift/__init__.py 解析版本号' }
    $Version = $match.Groups[1].Value
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "版本号必须是三段数字：$Version" }

$BuildRoot = [System.IO.Path]::GetFullPath($BuildRoot)
if ($BuildRoot -notmatch '^D:\\') { throw "构建根必须在 D 盘（当前 $BuildRoot）" }
$targetDir = Join-Path $BuildRoot 'cargo-target'
$tempDir = Join-Path $BuildRoot 'tmp'
$runtimeDir = Join-Path $BuildRoot 'runtime'
$stagingDir = Join-Path $BuildRoot 'staging'
$distDir = Join-Path $BuildRoot 'dist'
$logDir = Join-Path $BuildRoot 'logs'
$smokeDir = Join-Path $BuildRoot 'smoke'
foreach ($dir in @($targetDir, $tempDir, $stagingDir, $distDir, $logDir, $smokeDir)) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
}

$env:CARGO_TARGET_DIR = $targetDir
$env:TEMP = $tempDir
$env:TMP = $tempDir
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONUNBUFFERED = '1'

Write-Host '=============================================='
Write-Host " DocScan-Swift 桌面版构建 v$Version"
Write-Host " 仓库：$Root"
Write-Host " 构建根：$BuildRoot"
Write-Host '=============================================='

# ------------------------------------------------------- 版本三件套 ----
Write-Step '[门禁] 版本三件套与主仓一致'
$pkgVersion = (Get-Content -LiteralPath (Join-Path $Root 'desktop\package.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
$confVersion = (Get-Content -LiteralPath (Join-Path $Root 'desktop\src-tauri\tauri.conf.json') -Raw -Encoding UTF8 | ConvertFrom-Json).version
$cargoVersion = [regex]::Match(
    (Get-Content -LiteralPath (Join-Path $Root 'desktop\src-tauri\Cargo.toml') -Raw -Encoding UTF8),
    '(?m)^version\s*=\s*"([^"]+)"'
).Groups[1].Value
foreach ($v in @($pkgVersion, $confVersion, $cargoVersion)) {
    if ($v -ne $Version) { throw "版本三件套不一致：__version__=$Version package.json=$pkgVersion tauri.conf=$confVersion Cargo=$cargoVersion" }
}
Write-Host "    · __version__ / package.json / tauri.conf.json / Cargo.toml = $Version"

# --------------------------------------------------------- runtime ----
Write-Step '[准备] 独立 Python runtime（base + .venv-real site-packages）'
if ($ReuseRuntime -and (Test-Path -LiteralPath (Join-Path $runtimeDir 'python.exe'))) {
    Write-Host '    [复用] 已有 runtime（-ReuseRuntime）'
} else {
    Remove-TreeFast $runtimeDir
    New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null
    $sitePackagesExclude = Join-Path $BasePython 'Lib\site-packages'
    Copy-TreeBulk $BasePython $runtimeDir `
        -ExcludeDirs @(
            $sitePackagesExclude,
            (Join-Path $BasePython 'include'),
            (Join-Path $BasePython 'libs'),
            (Join-Path $BasePython 'tcl'),
            (Join-Path $BasePython 'Lib\test'),
            (Join-Path $BasePython 'Lib\tkinter'),
            (Join-Path $BasePython 'Lib\turtledemo'),
            (Join-Path $BasePython 'Lib\idlelib')
        ) `
        -ExcludeFiles @('*.pdb', '*.lib', '*.exp')
    $venvSite = Join-Path $VenvDir 'Lib\site-packages'
    if (-not (Test-Path -LiteralPath $venvSite)) { throw "缺少 venv site-packages：$venvSite" }
    $targetSite = Join-Path $runtimeDir 'Lib\site-packages'
    Remove-TreeFast $targetSite
    Copy-TreeBulk $venvSite $targetSite -ExcludeDirs @('__pycache__')
}

$runtimePython = Join-Path $runtimeDir 'python.exe'
if (-not (Test-Path -LiteralPath $runtimePython)) { throw "runtime 缺少 python.exe：$runtimeDir" }
$probeCode = "import sys, fastapi, uvicorn, paddle, paddleocr, paddlex, pypdfium2, PIL; print('runtime_ok', sys.version.split()[0], 'paddle', paddle.__version__, 'cuda', paddle.is_compiled_with_cuda())"
$r = Invoke-NativeSoft $runtimePython @('-B', '-c', $probeCode)
$probe = $r.Output
if ($r.Code -ne 0) { throw ("runtime 冒烟失败：" + ($probe -join "`n")) }
Write-Host "    · $probe"
$r = Invoke-NativeSoft $runtimePython @('-B', '-c', "import importlib.util as u; print('torch_present', u.find_spec('torch') is not None)")
$torchProbe = $r.Output
if ($r.Code -ne 0 -or ($torchProbe -join '').Trim() -ne 'torch_present False') {
    throw ("runtime 混入 torch 或探测失败：" + ($torchProbe -join "`n"))
}
Write-Host '    · torch 未安装（符合 Paddle-only 边界）'
$torchDirs = @(Get-ChildItem -LiteralPath (Join-Path $runtimeDir 'Lib\site-packages') -Directory -Filter 'torch*' -ErrorAction SilentlyContinue)
if ($torchDirs.Count -gt 0) { throw 'runtime 中混入 torch 系列目录（本包只允许 Paddle GPU）' }
$rtStats = Get-TreeStats $runtimeDir
Write-Host ("    · runtime {0} 文件 / {1}" -f $rtStats.Files, (Format-Size $rtStats.Bytes))

# ------------------------------------------------------- cargo 门禁 ----
if ($SkipCargoGates) {
    Write-Warning '跳过 cargo test/clippy/build（-SkipCargoGates）'
} else {
    $manifestPath = Join-Path $Root 'desktop\src-tauri\Cargo.toml'
    $cargoExe = (Get-Command cargo -ErrorAction SilentlyContinue).Source
    if (-not $cargoExe) { throw '未找到 cargo' }

    Write-Step '[门禁] cargo test'
    $r = Invoke-Logged 'cargo-test' $logDir $cargoExe @('test', '--manifest-path', $manifestPath)
    if ($r.Code -ne 0) { throw ("cargo test 失败（$($r.Code)），日志：$logDir\cargo-test.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }

    Write-Step '[门禁] cargo clippy --all-targets -- -D warnings'
    $r = Invoke-Logged 'cargo-clippy' $logDir $cargoExe @('clippy', '--manifest-path', $manifestPath, '--all-targets', '--', '-D', 'warnings')
    if ($r.Code -ne 0) { throw ("cargo clippy 失败（$($r.Code)），日志：$logDir\cargo-clippy.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }

    Write-Step '[构建] cargo build --release'
    $r = Invoke-Logged 'cargo-build' $logDir $cargoExe @('build', '--manifest-path', $manifestPath, '--release')
    if ($r.Code -ne 0) { throw ("cargo build --release 失败（$($r.Code)），日志：$logDir\cargo-build.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }
}

$shellExe = Join-Path $targetDir 'release\DocScan-Swift.exe'
if (-not (Test-Path -LiteralPath $shellExe)) { throw "找不到壳产物：$shellExe" }
$shellVersion = Get-ShellVersion $shellExe
if ($shellVersion -ne $Version) { throw "壳 ProductVersion=$shellVersion 与主仓 $Version 不一致" }
Write-Host "    · 壳 ProductVersion = $shellVersion"

# ---------------------------------------------------------- staging ----
Write-Step '[组装] staging（代码 + runtime）'
& (Join-Path $PSScriptRoot 'assemble_desktop_staging.ps1') `
    -StagingDir $stagingDir -Version $Version -Root $Root -RuntimeDir $runtimeDir
if ($LASTEXITCODE -ne 0) { throw "assemble_desktop_staging.ps1 失败（$LASTEXITCODE）" }
Copy-Item -LiteralPath $shellExe -Destination (Join-Path $stagingDir 'DocScan-Swift.exe') -Force
$stagedShell = Join-Path $stagingDir 'DocScan-Swift.exe'
if ((Get-ShellVersion $stagedShell) -ne $Version) { throw 'staging 壳 ProductVersion 不一致' }
$stagingStats = Get-TreeStats $stagingDir
Write-Host ("    · staging {0} 文件 / {1}" -f $stagingStats.Files, (Format-Size $stagingStats.Bytes))

# ----------------------------------------------------------- 冒烟 ----
if ($SkipSmoke) {
    Write-Warning '跳过 staging 直启冒烟（-SkipSmoke）'
} else {
    Write-Step '[冒烟] staging 直启 → /api/health → /api/models NOT_READY → 关窗退出'
    Remove-TreeFast $smokeDir
    foreach ($sub in @('logs', 'models\PaddleOCR-VL-1.6', 'models\PP-DocLayoutV2', 'data')) {
        New-Item -ItemType Directory -Path (Join-Path $smokeDir $sub) -Force | Out-Null
    }
    $env:DOCSCAN_LOG_DIR = Join-Path $smokeDir 'logs'
    $env:DOCSCAN_MODELS_DIR = Join-Path $smokeDir 'models'
    $env:DOCSCAN_DATA_DIR = Join-Path $smokeDir 'data'
    $env:DOCSCAN_STARTUP_TIMEOUT_SECS = '150'

    $shellLog = Join-Path $smokeDir 'logs\docscan-swift-shell.log'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $process = Start-Process -FilePath $stagedShell -WorkingDirectory $stagingDir -PassThru
    $deadline = (Get-Date).AddSeconds(150)
    $readyLine = $null
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Test-Path -LiteralPath $shellLog) {
            $readyLine = (Get-Content -LiteralPath $shellLog -Raw -Encoding UTF8 -ErrorAction SilentlyContinue |
                Select-String -Pattern 'Python 服务就绪，端口=(\d+)' | Select-Object -First 1)
            if ($readyLine) { break }
        }
        if ($process.HasExited) { throw "壳提前退出（ExitCode=$($process.ExitCode)），日志：$shellLog" }
    }
    if (-not $readyLine) { throw "150s 内未见「Python 服务就绪」日志：$shellLog" }
    $port = [int]$readyLine.Matches[0].Groups[1].Value

    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 10
    if ($health.status -ne 'ok') { throw "staging /api/health 状态异常：$($health.status)" }
    if ($health.bind -ne '127.0.0.1') { throw "staging /api/health bind 异常：$($health.bind)" }
    $models = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/models" -TimeoutSec 10
    if ($models.models.Count -ne 2) { throw "staging /api/models 模型数异常：$($models.models.Count)" }
    $notReady = @($models.models | Where-Object { $_.readiness_status -ne 'READY' })
    if ($notReady.Count -ne 2) { throw "staging 无权重时应全部 NOT_READY，实际 $($notReady.Count)/2" }
    Write-Host ("    · 端口 {0}；/api/health ok；NOT_READY {1}/2（{2}）" -f $port, $notReady.Count, (($notReady | ForEach-Object { $_.id }) -join ','))

    $pythonLog = Get-ChildItem -LiteralPath (Join-Path $smokeDir 'logs') -Filter 'desktop_python_*.log' |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $pythonLog) { throw '未生成 desktop_python_*.log' }
    $anchor = Select-String -LiteralPath $pythonLog.FullName -Pattern '监听端口: (\d+)' -Encoding UTF8 | Select-Object -First 1
    if (-not $anchor -or [int]$anchor.Matches[0].Groups[1].Value -ne $port) {
        throw "端口日志锚点不一致：shell=$port，python日志=$($anchor.Line)"
    }
    $modelLine = Select-String -LiteralPath $pythonLog.FullName -Pattern ([regex]::Escape((Join-Path $smokeDir 'models'))) -Encoding UTF8 | Select-Object -First 1
    if (-not $modelLine) { throw "python 日志未采纳 DOCSCAN_MODELS_DIR：$(Join-Path $smokeDir 'models')" }
    $dataLine = Select-String -LiteralPath $shellLog -Pattern ([regex]::Escape((Join-Path $smokeDir 'data'))) -Encoding UTF8 | Select-Object -First 1
    if (-not $dataLine) { throw "shell 日志未采纳 DOCSCAN_DATA_DIR：$(Join-Path $smokeDir 'data')" }
    Write-Host "    · shell 日志：$shellLog"
    Write-Host "    · python 日志：$($pythonLog.FullName)"

    & taskkill /PID $process.Id 2>$null | Out-Null
    $graceDeadline = (Get-Date).AddSeconds(20)
    while (-not $process.HasExited -and (Get-Date) -lt $graceDeadline) { Start-Sleep -Milliseconds 500 }
    if (-not $process.HasExited) {
        Write-Warning '壳未在 20s 内退出，强制杀进程树'
        & taskkill /PID $process.Id /T /F 2>$null | Out-Null
    }
    Start-Sleep -Seconds 1

    $orphans = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like "*$stagingDir*desktop_launch.py*" })
    if ($orphans.Count -gt 0) { throw "退出后仍有 $($orphans.Count) 个孤儿 python 进程" }
    $exitLog = Select-String -LiteralPath $shellLog -Pattern 'Python 进程树已停止|DocScan-Swift 壳已退出' -Encoding UTF8 -ErrorAction SilentlyContinue
    if (-not $exitLog) { Write-Warning '壳日志未出现退出清理锚点（可能被强制终止）' }
    Write-Host '    · 退出后无孤儿 python 进程'
    Remove-Item Env:DOCSCAN_LOG_DIR, Env:DOCSCAN_MODELS_DIR, Env:DOCSCAN_DATA_DIR, Env:DOCSCAN_STARTUP_TIMEOUT_SECS, Env:PYTHONDONTWRITEBYTECODE -ErrorAction SilentlyContinue
}

# ------------------------------------------------ 包前缓存零容忍 ----
$cacheDirs = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($d in $cacheDirs) { Remove-Item -LiteralPath $d.FullName -Recurse -Force }
Get-ChildItem -LiteralPath $stagingDir -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.Extension -eq '.pyc' } | Remove-Item -Force -ErrorAction SilentlyContinue
$leftCaches = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
$leftPyc = @(Get-ChildItem -LiteralPath $stagingDir -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -eq '.pyc' })
if ($leftCaches.Count -gt 0 -or $leftPyc.Count -gt 0) {
    throw "打包前 staging 仍含字节码缓存：__pycache__=$($leftCaches.Count)，pyc=$($leftPyc.Count)"
}

# --------------------------------------------------------- 数据分卷 ----
Write-Step '[打包] 7z 数据分卷（只含 staging\app）'
$sevenZip = (Get-Command 7z -ErrorAction SilentlyContinue).Source
if (-not $sevenZip) {
    foreach ($c in @('C:\Program Files\7-Zip\7z.exe', 'C:\Program Files (x86)\7-Zip\7z.exe')) {
        if (Test-Path -LiteralPath $c) { $sevenZip = $c; break }
    }
}
if (-not $sevenZip) { throw '未找到 7z.exe' }
$maxBytes = Convert-ToBytes $MaxPartBytes
if ($maxBytes -gt 1900MB) { throw "单卷上限不得超过 1900MB（当前 $MaxPartBytes）" }

$archiveBase = Join-Path $distDir 'DocScan-Swift-Data.7z'
$stale = @(Get-ChildItem -LiteralPath $distDir -Filter 'DocScan-Swift-Data.7z.*' -File -ErrorAction SilentlyContinue)
foreach ($f in $stale) { Remove-Item -LiteralPath $f.FullName -Force }
Remove-Item -LiteralPath (Join-Path $distDir "DocScan-Swift-Setup-v$Version.exe") -Force -ErrorAction SilentlyContinue
Push-Location $stagingDir
try {
    $r = Invoke-NativeSoft $sevenZip @('a', '-t7z', "-mx=$Level", "-v${maxBytes}b", $archiveBase, 'app', '-bso0', '-bsp0')
    if ($r.Code -ne 0) { throw ("7z 打包失败（$($r.Code)）：" + ($r.Output -join "`n")) }
} finally {
    Pop-Location
}
$volumes = @(Get-ChildItem -LiteralPath $distDir -Filter 'DocScan-Swift-Data.7z.*' -File | Sort-Object Name)
if ($volumes.Count -eq 0) { throw '未生成任何数据分卷' }
$firstVolume = $volumes[0].FullName
$r = Invoke-NativeSoft $sevenZip @('t', $firstVolume, '-bso0', '-bsp0')
if ($r.Code -ne 0) { throw ("7z t 回读失败（$($r.Code)）：" + ($r.Output -join "`n")) }
foreach ($v in $volumes) {
    if ($v.Length -gt 1900MB) { throw "分卷 $($v.Name) 超过 1900MB" }
    Write-Host ("    · {0} {1}" -f $v.Name, (Format-Size $v.Length))
}
Write-Host '    · 7z t 回读通过'
$r = Invoke-NativeSoft $sevenZip @('l', $firstVolume, '-bso0', '-bsp0')
if ($r.Code -ne 0) { throw "7z l 失败（$($r.Code)）" }
$cacheList = $r.Output
$cacheHits = @($cacheList | Select-String -Pattern '__pycache__|\.pyc$')
if ($cacheHits.Count -gt 0) { throw "数据卷含字节码缓存 $($cacheHits.Count) 项，拒绝出包" }
$weightHits = @($cacheList | Select-String -Pattern '\.(safetensors|pdparams|pdmodel|pdiparams|onnx|pt|ckpt)$')
if ($weightHits.Count -gt 0) { throw "数据卷含权重文件 $($weightHits.Count) 项，拒绝出包" }
Write-Host '    · 数据卷无 __pycache__/*.pyc、无权重文件'

# ------------------------------------------------------------ NSIS ----
$setupExe = Join-Path $distDir "DocScan-Swift-Setup-v$Version.exe"
if ($SkipInstaller) {
    Write-Warning '跳过 NSIS 安装器（-SkipInstaller）'
} else {
    Write-Step '[打包] NSIS 当前用户安装器'
    $sevenZipExe = 'C:\Program Files\7-Zip\7z.exe'
    $sevenZipDll = 'C:\Program Files\7-Zip\7z.dll'
    if (-not (Test-Path -LiteralPath $sevenZipExe) -or -not (Test-Path -LiteralPath $sevenZipDll)) {
        throw '缺少 7-Zip 安装目录的 7z.exe / 7z.dll（安装器解压工具）'
    }
    $makensis = (Get-Command makensis -ErrorAction SilentlyContinue).Source
    if (-not $makensis) { throw '未找到 makensis（NSIS 3.x）' }
    $icon = Join-Path $Root 'desktop\src-tauri\icons\icon.ico'
    $nsi = Join-Path $PSScriptRoot 'installer\setup.nsi'
    if (-not (Test-Path -LiteralPath $nsi)) { throw "缺少 $nsi" }
    $sizeKb = [int]([math]::Ceiling($stagingStats.Bytes / 1KB))

    $nsisArgs = @(
        "/DAPP_VERSION=$Version",
        "/DSRC_DIR=$stagingDir",
        "/DOUT_DIR=$distDir",
        "/DSRC_DATA_DIR=$distDir",
        "/DSRC_SHELL=$stagedShell",
        "/DSRC_7Z=$sevenZipExe",
        "/DSRC_7ZDLL=$sevenZipDll",
        "/DAPP_ICON=$icon",
        "/DAPP_SIZE_KB=$sizeKb",
        $nsi
    )
    $r = Invoke-NativeSoft $makensis $nsisArgs
    Write-Utf8Log (Join-Path $logDir 'makensis.log') @($r.Output)
    if ($r.Code -ne 0) { throw ("makensis 失败（$($r.Code)），日志：$logDir\makensis.log`n" + (($r.Output | Select-Object -Last 15) -join "`n")) }
    if (-not (Test-Path -LiteralPath $setupExe)) { throw "未生成安装器：$setupExe" }
    $setupVersion = (Get-Item -LiteralPath $setupExe).VersionInfo.ProductVersion
    if ($setupVersion -ne $Version) { throw "安装器 ProductVersion=$setupVersion != $Version" }
    Write-Host ("    · {0} / {1} / ProductVersion {2}" -f (Split-Path -Leaf $setupExe), (Format-Size (Get-Item $setupExe).Length), $setupVersion)
}

# ------------------------------------------------- SHA256 / 清单 ----
Write-Step '[产出] SHA256SUMS 与 upload-list.json'
$artifacts = @()
if (Test-Path -LiteralPath $setupExe) {
    $artifacts += Get-Item -LiteralPath $setupExe
}
$artifacts += $volumes
$sumLines = @()
$upload = @()
foreach ($file in $artifacts) {
    $hash = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLower()
    $sumLines += "$hash  $($file.Name)"
    $upload += [pscustomobject]@{ file = $file.Name; bytes = $file.Length; sha256 = $hash }
}
[System.IO.File]::WriteAllText((Join-Path $distDir 'SHA256SUMS'), ($sumLines -join "`n") + "`n", [System.Text.Encoding]::ASCII)
[System.IO.File]::WriteAllText((Join-Path $distDir 'upload-list.json'), (ConvertTo-Json -InputObject @($upload) -Depth 4), (New-Object System.Text.UTF8Encoding($false)))
$upload | Format-Table -AutoSize | Out-String -Width 200 | Write-Host

Write-Host ''
Write-Host ("[完成] v{0} 产物目录：{1}" -f $Version, $distDir) -ForegroundColor Green
Get-ChildItem -LiteralPath $distDir | Select-Object Name, Length | Format-Table -AutoSize | Out-String -Width 120 | Write-Host
