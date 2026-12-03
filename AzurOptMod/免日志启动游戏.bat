@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."
if not exist "%~dp0..\AzurPromilia.exe" (
    echo [错误] 未找到游戏主程序: "%~dp0..\AzurPromilia.exe"
    echo 请确认 AzurOptMod 文件夹位于游戏根目录（与 AzurPromilia.exe 同级）。
    echo.
    pause
    exit /b 1
)
echo 正在以 -nolog 模式启动 AzurPromilia.exe（跳过 Player.log 同步堆栈写盘）...
echo 提示：-nolog 不会更新 Player.log；如需使用「检验日志生效情况.bat」，请先常规启动并退出游戏一次。
start "" "%~dp0..\AzurPromilia.exe" -nolog
exit /b %ERRORLEVEL%
