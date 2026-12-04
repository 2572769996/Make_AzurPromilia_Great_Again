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
%PY_CMD% "%~dp0mod_tool.py" apply --profile balanced %*
set "EXIT_CODE=%ERRORLEVEL%"
echo.
if "%EXIT_CODE%"=="0" (
    echo [完成] 已启用平衡档（Mimalloc 无锁 + 8 GiB 流送）。请照常从官方启动器启动游戏即可生效。
) else (
    echo [提示] 操作未完成（退出码: %EXIT_CODE%），请查看上方提示。
)
pause
exit /b %EXIT_CODE%
