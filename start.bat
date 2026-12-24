@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "脚本\windows_start.py" %*
  goto :done
)

where py >nul 2>nul
if not errorlevel 1 (
  py -3.12 "脚本\windows_start.py" %*
  goto :done
)

where python >nul 2>nul
if not errorlevel 1 (
  python "脚本\windows_start.py" %*
  goto :done
)

echo [!
echo 未找到 Python。请安装 Python 3.12 ^(https://www.python.org/downloads/^)，
echo 安装时勾选 Add python.exe to PATH，然后再双击 start.bat。
set "RC=1"
goto :end

:done
set "RC=%ERRORLEVEL%"

:end
if not "%RC%"=="0" pause
endlocal & exit /b %RC%
