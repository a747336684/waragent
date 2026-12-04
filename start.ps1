<#
  WarAgent 一键启动脚本（Windows PowerShell）
  用法：在项目根目录的终端里执行：
    powershell -ExecutionPolicy Bypass -File .\start.ps1

  注意：本文件必须以 UTF-8 with BOM 保存。Windows PowerShell 5.1 对无 BOM 的 UTF-8
  按系统代码页（中文系为 GBK）解释，中文会变乱码并导致脚本无法解析。

  v1.41 变化：
    1. 脚本就在当前终端前台运行：按 Ctrl+C 即同时结束前后端，
       不再需要网页上的「结束程序」按钮（已移除）；
    2. 直接再跑一次本脚本即可一键重启并加载新版本（启动前自动清理
       占用端口的旧实例，所以忘了 Ctrl+C 也不会冲突）；
    3. 不再自动打开浏览器（世界创建页面请自行打开下方地址）；
    4. 终端内保留完整的启动进展提示，方便启动失败时定位问题。

  若需自定义端口，修改下面两个变量（同步修改 frontend/vite.config.ts 的 port /
  proxy target 与 .env 的 API_PORT）。
#>

$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$backendDir = Join-Path $root "backend"
$frontendDir = Join-Path $root "frontend"
$logDir = Join-Path $root "logs"
$frontendPort = 5180
$backendPort = 8010

Write-Host "== WarAgent 一键启动 ==" -ForegroundColor Cyan
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }

# --- 0. 前置检查 ---
$pythonCmd = $null
foreach ($cand in @("python", "python3", "py")) {
    if (Get-Command $cand -ErrorAction SilentlyContinue) { $pythonCmd = $cand; break }
}
if (-not $pythonCmd) {
    Write-Host "未检测到全局 Python 解释器，请先安装 Python 3.12+ 并加入 PATH。" -ForegroundColor Red
    exit 1
}
if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
    Write-Host "未检测到 npm，请先安装 Node.js。" -ForegroundColor Red
    exit 1
}
Write-Host "[后端] 使用全局解释器: $pythonCmd" -ForegroundColor Yellow

# --- 1. 清理上一版残留：占用端口的旧进程直接结束（含子进程）---
# taskkill 的 stderr 交给 cmd.exe 吞掉：直接在 PowerShell 里用 2>&1 会在
# $ErrorActionPreference = "Stop" 下变成终止错误，把脚本打断。
function Stop-Tree($processId) {
    if (-not $processId) { return }
    & cmd.exe /c "taskkill /PID $processId /T /F >nul 2>&1" | Out-Null
}
function Get-PortOwners($port) {
    $conns = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
    if ($null -eq $conns) { return @() }
    return @($conns | Select-Object -ExpandProperty OwningProcess -Unique)
}
function Stop-PortOwners($port, $label) {
    $owners = Get-PortOwners $port
    if ($owners.Count -eq 0) { return }
    foreach ($processId in $owners) {
        if ($processId -eq $PID) { continue }
        $name = (Get-Process -Id $processId -ErrorAction SilentlyContinue).ProcessName
        Write-Host "[清理] $label 端口 $port 仍被进程 $processId ($name) 占用，正在结束旧实例..." -ForegroundColor Yellow
        Stop-Tree $processId
    }
    $waited = 0
    while ((Get-PortOwners $port).Count -gt 0 -and $waited -lt 10) {
        Start-Sleep -Milliseconds 500
        $waited++
    }
    if ((Get-PortOwners $port).Count -gt 0) {
        Write-Host "端口 $port（$label）仍被占用，请手动结束占用进程后重试。" -ForegroundColor Red
        exit 1
    }
}

# v1.40：不再写 / 读 .waragent-run.json（「结束程序」已移除），清理只看端口。
$legacyRuntimeFile = Join-Path $root ".waragent-run.json"
if (Test-Path $legacyRuntimeFile) { Remove-Item $legacyRuntimeFile -ErrorAction SilentlyContinue }
Stop-PortOwners $backendPort "后端"
Stop-PortOwners $frontendPort "前端"

# --- 2. 后端依赖（缺失时才安装，不创建 venv）---
$checkScript = "import importlib.util, sys; mods = ['fastapi', 'uvicorn', 'pydantic', 'yaml', 'httpx']; sys.exit(1 if [m for m in mods if importlib.util.find_spec(m) is None] else 0)"
& $pythonCmd -c $checkScript
if ($LASTEXITCODE -ne 0) {
    Write-Host "[后端] 检测到缺失依赖，使用全局解释器安装..." -ForegroundColor Yellow
    & $pythonCmd -m pip install --quiet -e $root
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[后端] 标准安装失败，回退安装最小依赖集..." -ForegroundColor Yellow
        & $pythonCmd -m pip install --quiet fastapi uvicorn pydantic pyyaml httpx
    }
} else {
    Write-Host "[后端] 已检测到必需依赖，跳过安装。" -ForegroundColor Green
}

# --- 3. .env 文件 ---
$envFile = Join-Path $root ".env"
$envExample = Join-Path $root ".env.example"
if ((-not (Test-Path $envFile)) -and (Test-Path $envExample)) {
    Copy-Item $envExample $envFile
    Write-Host "[配置] 已从 .env.example 创建 .env，请填写 LLM_API_KEY 等字段后重新运行本脚本。" -ForegroundColor Yellow
}

# --- 4. 前端依赖 ---
if (-not (Test-Path (Join-Path $frontendDir "node_modules"))) {
    Write-Host "[前端] 首次运行，执行 npm install..." -ForegroundColor Yellow
    Push-Location $frontendDir
    npm install
    Pop-Location
}

# --- 5. 启动后端（隐藏窗口，日志落盘）---
# 不使用 --reload：热重载会派生子进程，不利于 Ctrl+C 时干净收尾。
Write-Host "[后端] 启动 uvicorn -> http://127.0.0.1:$backendPort" -ForegroundColor Green
$backendProc = Start-Process -FilePath $pythonCmd `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--port", "$backendPort") `
    -WorkingDirectory $backendDir `
    -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logDir "backend.log") `
    -RedirectStandardError (Join-Path $logDir "backend.err.log")

# --- 6. 启动前端（隐藏窗口，日志落盘）---
Write-Host "[前端] 启动 vite dev server -> http://127.0.0.1:$frontendPort" -ForegroundColor Green
$frontendProc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList @("/c", "npm run dev") `
    -WorkingDirectory $frontendDir `
    -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $logDir "frontend.log") `
    -RedirectStandardError (Join-Path $logDir "frontend.err.log")

# --- 7. 等端口就绪 ---
function Wait-ForPort($port, $label, $timeoutSec = 90) {
    $elapsed = 0
    while ((Get-PortOwners $port).Count -eq 0) {
        Start-Sleep -Seconds 1
        $elapsed++
        if ($elapsed -ge $timeoutSec) {
            Write-Host "等待 $label 端口 $port 就绪超时（${timeoutSec}s），请查看 logs 目录下的日志。" -ForegroundColor Red
            return $false
        }
    }
    return $true
}
Write-Host "[等待] 正在等待后端端口就绪..." -ForegroundColor Yellow
$backendReady = Wait-ForPort $backendPort "后端" 60
Write-Host "[等待] 正在等待前端端口就绪（首次启动 vite 预编译可能需要一些时间）..." -ForegroundColor Yellow
$frontendReady = Wait-ForPort $frontendPort "前端" 90

if ($backendReady -and $frontendReady) {
    Write-Host ""
    Write-Host "WarAgent 已启动：" -ForegroundColor Cyan
    Write-Host "  后端 API : http://127.0.0.1:$backendPort  (PID $($backendProc.Id))"
    Write-Host "  前端面板: http://127.0.0.1:$frontendPort  (PID $($frontendProc.Id))"
    Write-Host "  运行日志: $logDir"
    Write-Host ""
    Write-Host "在浏览器里打开 http://127.0.0.1:$frontendPort 即可创建世界。" -ForegroundColor Cyan
    Write-Host "本终端保持运行：按 Ctrl+C 即同时结束前后端；再跑一次本脚本即可一键重启并加载新版本。" -ForegroundColor Yellow
} else {
    Write-Host "启动未完全就绪，请查看 $logDir 下的日志。" -ForegroundColor Red
}

# --- 8. 前台驻留：Ctrl+C / 关终端即连带结束前后端 ---
try {
    while ($true) {
        if ($backendProc.HasExited -and $frontendProc.HasExited) { break }
        Start-Sleep -Seconds 1
    }
} finally {
    Stop-Tree $frontendProc.Id
    Stop-Tree $backendProc.Id
}
