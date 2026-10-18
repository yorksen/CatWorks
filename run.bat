@echo off
REM =================================================================
REM  阅师傅 — 启停脚本 (Windows)
REM  用法: run.bat [start|stop|restart|status] [--port PORT]
REM =================================================================

setlocal enabledelayedexpansion

REM ── 路径配置 ────────────────────────────────────────────────────────
set "APP_DIR=%~dp0"
set "PY_SCRIPT=%APP_DIR%sources\entry\gui_main.py"
set "VENV_PY=%APP_DIR%venv\Scripts\python.exe"
REM Windows x64 开发环境使用 venv-win（venv 目录留给 macOS）
if not exist "%VENV_PY%" set "VENV_PY=%APP_DIR%venv-win\Scripts\python.exe"
set "PID_FILE=%APP_DIR%.gui_main.pid"
set "LOG_DIR=%APP_DIR%logs"
set "LOG_FILE=%LOG_DIR%\gui_main.log"
set "DEFAULT_PORT=8765"

REM ── 解析参数 ────────────────────────────────────────────────────────
set "ACTION=start"
set "PORT=%DEFAULT_PORT%"

:parse_args
if "%~1"=="" goto end_parse
if /i "%~1"=="start"   (set "ACTION=start"   & shift & goto parse_args)
if /i "%~1"=="stop"    (set "ACTION=stop"    & shift & goto parse_args)
if /i "%~1"=="restart" (set "ACTION=restart" & shift & goto parse_args)
if /i "%~1"=="status"  (set "ACTION=status"  & shift & goto parse_args)
if /i "%~1"=="--port"  (set "PORT=%~2"       & shift & shift & goto parse_args)
if /i "%~1"=="-p"      (set "PORT=%~2"       & shift & shift & goto parse_args)
echo 未知参数: %~1
exit /b 1
:end_parse

REM ── 分发 ────────────────────────────────────────────────────────────
if /i "%ACTION%"=="start"   goto :do_start
if /i "%ACTION%"=="stop"    goto :do_stop
if /i "%ACTION%"=="restart" goto :do_restart
if /i "%ACTION%"=="status"  goto :do_status
echo 用法: run.bat [start^|stop^|restart^|status] [--port PORT]
exit /b 1

REM ══════════════════════════════════════════════════════════════════════
REM  动作: start
REM ══════════════════════════════════════════════════════════════════════
:do_start
REM 1. 前置检查
if not exist "%PY_SCRIPT%" (
  echo [run] X 找不到 gui_main.py: %PY_SCRIPT%
  exit /b 1
)
if not exist "%VENV_PY%" (
  echo [run] X 找不到 venv 解释器: %VENV_PY%
  exit /b 1
)

REM 2. 检查已有实例
if exist "%PID_FILE%" (
  set /p EXIST_PID=<"%PID_FILE%"
  if exist "%PID_FILE%" call :pid_alive !EXIST_PID!
  if !PIDALIVE!==1 (
    echo [run] ! 服务已在运行 ^(PID=!EXIST_PID!, 端口=%PORT%^)
    exit /b 0
  )
  echo [run] ! PID 文件残留，清理 !EXIST_PID!
  del /f "%PID_FILE%" >nul 2>&1
)

REM 3. 检查端口占用
set "PORT_PID="
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr /r /c:":%PORT% " ^| findstr LISTENING') do (
  if "!PORT_PID!"=="" set "PORT_PID=%%a"
)
if not "!PORT_PID!"=="" (
  echo [run] ! 端口 %PORT% 已被占用 ^(PID=!PORT_PID!^)，尝试停止...
  taskkill /PID !PORT_PID! /T /F >nul 2>&1
  timeout /t 2 /nobreak >nul
  set "PORT_PID2="
  for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr /r /c:":%PORT% " ^| findstr LISTENING') do (
    if "!PORT_PID2!"=="" set "PORT_PID2=%%a"
  )
  if not "!PORT_PID2!"=="" (
    echo [run] X 端口 %PORT% 仍被占用，请手动处理
    exit /b 1
  )
  echo [run] v 端口已释放
)

REM 4. 启动（后台，最小化窗口）
echo [run] 启动 阅师傅 (端口=%PORT%) ...
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
pushd "%APP_DIR%"
start "阅师傅" /MIN "%VENV_PY%" -u "%PY_SCRIPT%" --port %PORT% >> "%LOG_FILE%" 2>&1
popd

REM 拿到 PID (Windows start 命令不返回 PID，用 wmic 查询刚启动的 python 进程)
timeout /t 2 /nobreak >nul
set "NEW_PID="
for /f "tokens=2" %%a in ('wmic process where "name='python.exe' and commandline like '%%gui_main%%'" get processid 2^>nul ^| findstr /r "[0-9]"') do (
  if "!NEW_PID!"=="" set "NEW_PID=%%a"
)
if not "!NEW_PID!"=="" (
  echo !NEW_PID!>"%PID_FILE%"
  echo [run] v 启动成功 — PID=!NEW_PID!, 端口=%PORT%
) else (
  echo [run] ! 启动中但未获取到 PID — 查看日志: %LOG_FILE%
)
echo [run]   访问地址: http://localhost:%PORT%/
echo [run]   日志文件: %LOG_FILE%
exit /b 0

REM ══════════════════════════════════════════════════════════════════════
REM  动作: stop
REM ══════════════════════════════════════════════════════════════════════
:do_stop
if not exist "%PID_FILE%" (
  echo [run] 服务未在运行 (无 PID 文件)
  exit /b 0
)

set /p PID=<"%PID_FILE%"
if "%PID%"=="" (
  del /f "%PID_FILE%" >nul 2>&1
  echo [run] 服务未在运行
  exit /b 0
)

echo [run] 停止服务 (PID=%PID%) ...
taskkill /PID %PID% /T /F >nul 2>&1
timeout /t 2 /nobreak >nul

REM 验证是否已停
call :pid_alive %PID%
if !PIDALIVE!==1 (
  echo [run] X 无法终止进程 %PID%，请手动 taskkill /PID %PID% /F
  exit /b 1
)

echo [run] v 已停止
del /f "%PID_FILE%" >nul 2>&1
exit /b 0

REM ══════════════════════════════════════════════════════════════════════
REM  动作: restart
REM ══════════════════════════════════════════════════════════════════════
:do_restart
call :do_stop
timeout /t 2 /nobreak >nul
call :do_start
exit /b 0

REM ══════════════════════════════════════════════════════════════════════
REM  动作: status
REM ══════════════════════════════════════════════════════════════════════
:do_status
set "PID_TEXT=未运行"
set "PORT_TEXT=未监听"

if exist "%PID_FILE%" (
  set /p CHECK_PID=<"%PID_FILE%"
  call :pid_alive !CHECK_PID!
  if !PIDALIVE!==1 (
    set "PID_TEXT=运行中 (PID=!CHECK_PID!)"
  ) else (
    set "PID_TEXT=PID 文件残留 (进程已死)"
  )
)

set "LISTEN_PID="
for /f "tokens=5" %%a in ('netstat -ano 2^>nul ^| findstr /r /c:":%PORT% " ^| findstr LISTENING') do (
  if "!LISTEN_PID!"=="" set "LISTEN_PID=%%a"
)
if not "!LISTEN_PID!"=="" set "PORT_TEXT=监听中 (端口 %PORT%)"

echo ──────────────────────────────
echo   阅师傅 状态
echo ──────────────────────────────
echo   PID:    !PID_TEXT!
echo   端口:   !PORT_TEXT!
echo   目录:   %APP_DIR%
echo   日志:   %LOG_FILE%
echo ──────────────────────────────
exit /b 0

REM ══════════════════════════════════════════════════════════════════════
REM  辅助: 判断 PID 是否存活  (设 %PIDALIVE%=1 或 0)
REM ══════════════════════════════════════════════════════════════════════
:pid_alive
set "PIDALIVE=0"
wmic process where "processid=%~1" get processid 2>nul | findstr /r "[0-9]" >nul
if !errorlevel!==0 set "PIDALIVE=1"
exit /b 0
