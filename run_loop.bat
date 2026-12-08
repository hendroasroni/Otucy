@echo off
setlocal EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"

set "NO_PAUSE=0"
set "PY_ARGS="

:parse_args
if "%~1"=="" goto run_script
if /i "%~1"=="--nopause" (
    set "NO_PAUSE=1"
) else (
    set "PY_ARGS=!PY_ARGS! "%~1""
)
shift
goto parse_args

:run_script
echo ============================================
echo   Stream Loop Video (Fade In/Out 3 Detik)
echo ============================================
echo.

python "%~dp0stream_loop.py" !PY_ARGS!
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if %EXIT_CODE% neq 0 (
    echo [GAGAL] Proses berakhir dengan error code %EXIT_CODE%.
) else (
    echo [SUKSES] Video berhasil diproses.
)

if "%NO_PAUSE%"=="0" pause
exit /b %EXIT_CODE%
