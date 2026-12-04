@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
set "PY_CMD="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY_CMD=py -3"
if not defined PY_CMD python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY_CMD=python"
if not defined PY_CMD (
    echo [错误] 未检测到 Python 3.10+ 运行环境，请先安装 Python 3.10 或更高版本。
    echo.
    pause
    exit /b 9009
)
%PY_CMD% "%~dp0mod_tool.py" menu %*
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [提示] 工具箱异常退出（退出码: %EXIT_CODE%）。
    pause
)
exit /b %EXIT_CODE%
