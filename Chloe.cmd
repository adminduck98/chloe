@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  python setup_chloe.py %*
) else (
  py -3 setup_chloe.py %*
)
set "rc=%errorlevel%"
pause
exit /b %rc%
