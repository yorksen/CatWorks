# 猫工坊（MaoGongFang）
# Copyright (C) 2026 yorksen, yangsu, 不屑猫
#
# 本文件依据 GNU Affero 通用公共许可证第 3 版（AGPL-3.0）发布：
# 可自由使用、修改与再分发，但衍生作品须同样以 AGPL-3.0 开放对应源码；
# 若通过网络向用户提供服务，须向这些用户提供完整对应源码。
# 商业闭源使用需另行取得商业许可，详见项目根目录 COMMERCIAL-LICENSE.md。
#
# 作者：yorksen, yangsu, 不屑猫
# 日期：2026-12-23
# SPDX-License-Identifier: AGPL-3.0-only
# =================================================================
#  猫工坊  启停脚本 (Windows / PowerShell)
#  用法: .\run.ps1 [start|stop|restart|status] [--port PORT]
#
#  说明:
#  - 取代原 run.bat（cmd 批处理在中文解析、端口检测、wmic 依赖上存在缺陷）
#  - Start-Process -PassThru 直接拿到子进程 PID，无需 wmic/命令行扫描
#  - stdout / stderr 分别重定向到 logs/gui_main.log 与 logs/gui_main.err.log
#    （PowerShell 5.1 不允许两个流指向同一文件；stderr 单独成文件更便于排查）
# =================================================================
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'restart', 'status')]
    [string]$Action = 'start',

    [Alias('p')]
    [int]$Port = 50051
)

$ErrorActionPreference = 'Stop'

# ---- 路径配置 ----
$AppDir   = $PSScriptRoot
$PyScript = Join-Path $AppDir 'sources\entry\gui_main.py'
$VenvPy   = Join-Path $AppDir 'venv\Scripts\python.exe'
# Windows x64 开发环境使用 venv-win（venv 目录留给 macOS）
if (-not (Test-Path $VenvPy)) {
    $VenvPy = Join-Path $AppDir 'venv-win\Scripts\python.exe'
}
$PidFile  = Join-Path $AppDir '.gui_main.pid'
$LogDir   = Join-Path $AppDir 'logs'
$LogFile  = Join-Path $LogDir 'gui_main.log'
$ErrFile  = Join-Path $LogDir 'gui_main.err.log'

function Read-PidFile {
    if (-not (Test-Path $PidFile)) { return 0 }
    $raw = (Get-Content $PidFile -Raw -ErrorAction SilentlyContinue)
    $pidNum = 0
    if ([int]::TryParse(($raw | Out-String).Trim(), [ref]$pidNum)) { return $pidNum }
    return 0
}

function Test-PidAlive {
    param([int]$ProcessId)
    if ($ProcessId -le 0) { return $false }
    return ($null -ne (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue))
}

function Get-PortListenerPid {
    param([int]$PortNum)
    $conn = Get-NetTCPConnection -LocalPort $PortNum -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1
    if ($conn) { return [int]$conn.OwningProcess }
    return 0
}

function Wait-ServiceReady {
    param([int]$PortNum, $Proc, [int]$TimeoutSec = 60)
    foreach ($i in 1..$TimeoutSec) {
        # 进程提前退出（如配置缺失、索引库异常）则立即返回，不再空等
        if ($null -ne $Proc -and $Proc.HasExited) { return 'exited' }
        Start-Sleep -Seconds 1
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$PortNum/" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) { return 'ready' }
        } catch { }
    }
    return 'timeout'
}

function Show-LogTail {
    param([string]$Path, [string]$Label, [int]$Lines = 10)
    if (-not (Test-Path $Path)) { return }
    $tail = Get-Content $Path -Encoding UTF8 -Tail $Lines -ErrorAction SilentlyContinue
    if ($tail) {
        Write-Host "[run] $Label 末尾 $Lines 行:"
        $tail | ForEach-Object { Write-Host "      $_" }
    }
}

function Start-Service {
    # 1. 已有实例在跑则直接退出
    $existPid = Read-PidFile
    if ($existPid -gt 0 -and (Test-PidAlive $existPid)) {
        Write-Host "[run] 服务已在运行 (PID=$existPid, 端口=$Port)"
        return
    }
    if ($existPid -gt 0) {
        Write-Host "[run] PID 文件残留，清理 (PID=$existPid)"
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }

    # 2. 端口被其他进程占用则终止占用进程
    $portPid = Get-PortListenerPid $Port
    if ($portPid -gt 0) {
        Write-Host "[run] 端口 $Port 已被占用 (PID=$portPid)，尝试停止..."
        Stop-Process -Id $portPid -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        if ((Get-PortListenerPid $Port) -gt 0) {
            Write-Host "[run] 错误: 端口 $Port 仍被占用，请手动处理"
            exit 1
        }
    }

    # 3. 检查环境
    if (-not (Test-Path $VenvPy)) {
        Write-Host "[run] 错误: 找不到虚拟环境 Python: $VenvPy"
        Write-Host "       请先创建 venv-win 并安装 requirements_win.txt"
        exit 1
    }
    if (-not (Test-Path $PyScript)) {
        Write-Host "[run] 错误: 找不到 gui_main.py: $PyScript"
        exit 1
    }

    # 4. 后台启动（最小化窗口；stdout/stderr 分别写入日志文件）
    Write-Host "[run] 启动 猫工坊 (端口=$Port) ..."
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
    $proc = Start-Process -FilePath $VenvPy `
        -ArgumentList '-u', "`"$PyScript`"", '--port', "$Port" `
        -WorkingDirectory $AppDir `
        -WindowStyle Minimized `
        -RedirectStandardOutput $LogFile `
        -RedirectStandardError $ErrFile `
        -PassThru
    $proc.Id | Out-File -FilePath $PidFile -Encoding ascii -NoNewline

    # 5. 等待服务就绪（进程提前退出则立即报错，不再空等超时）
    $state = Wait-ServiceReady -PortNum $Port -Proc $proc
    if ($state -eq 'ready') {
        Write-Host "[run] 启动成功 — PID=$($proc.Id), 端口=$Port"
    } elseif ($state -eq 'exited') {
        $code = $proc.ExitCode
        Write-Host "[run] 启动失败 — 进程已退出 (退出码 $code)"
        Show-LogTail -Path $ErrFile -Label '错误日志'
        Show-LogTail -Path $LogFile -Label '日志'
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
        exit 1
    } else {
        Write-Host "[run] 启动超时未就绪 — 查看日志: $LogFile"
        Show-LogTail -Path $ErrFile -Label '错误日志'
        Show-LogTail -Path $LogFile -Label '日志'
    }
    Write-Host ""
    Write-Host "  访问地址: http://localhost:$Port"
    Write-Host "  日志文件: $LogFile"
    Write-Host "  错误日志: $ErrFile"
    Write-Host ""
}

function Stop-Service {
    $existPid = Read-PidFile
    if ($existPid -le 0) {
        Write-Host "[run] 服务未在运行（无 PID 文件）"
        return
    }
    if (Test-PidAlive $existPid) {
        Write-Host "[run] 正在停止服务 (PID=$existPid) ..."
        Stop-Process -Id $existPid -Force -ErrorAction SilentlyContinue
        $proc = Get-Process -Id $existPid -ErrorAction SilentlyContinue
        if ($proc) { $proc.WaitForExit(5000) | Out-Null }
        Write-Host "[run] 服务已停止"
    } else {
        Write-Host "[run] 进程不存在 (PID=$existPid)"
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

function Show-Status {
    $existPid = Read-PidFile
    if ($existPid -gt 0 -and (Test-PidAlive $existPid)) {
        $pidText = "运行中 (PID=$existPid)"
    } elseif ($existPid -gt 0) {
        $pidText = "PID 文件残留 (进程已退出)"
    } else {
        $pidText = "未运行"
    }
    $portPid = Get-PortListenerPid $Port
    if ($portPid -gt 0) {
        $portText = "监听中 (端口 $Port, PID=$portPid)"
    } else {
        $portText = "未监听"
    }
    Write-Host "----------------------------------------"
    Write-Host "  猫工坊 状态"
    Write-Host "----------------------------------------"
    Write-Host "  PID:    $pidText"
    Write-Host "  端口:   $portText"
    Write-Host "  目录:   $AppDir"
    Write-Host "  日志:   $LogFile"
    Write-Host "----------------------------------------"
}

switch ($Action) {
    'start'   { Start-Service }
    'stop'    { Stop-Service }
    'restart' { Stop-Service; Start-Sleep -Seconds 1; Start-Service }
    'status'  { Show-Status }
}
