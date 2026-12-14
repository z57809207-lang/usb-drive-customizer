@echo off
chcp 65001 >nul
setlocal EnableDelayedExpansion

echo ========================================================
echo   U盘图标与名称自定义工具 - 一键打包脚本 (EXE + Inno Setup 7)
echo ========================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.9+ 并勾选 Add Python to PATH。
    pause
    exit /b 1
)

echo [1/3] 检查并安装依赖 (Pillow / PyInstaller)...
python -m pip install --upgrade pip >nul 2>nul
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络连接。
    pause
    exit /b 1
)

echo.
echo [2/3] 正在使用 PyInstaller 打包独立 EXE...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name "USBDriveCustomizer" ^
    --icon "app_icon.ico" ^
    --add-data "app_icon.ico;." ^
    usb_drive_customizer.py

if errorlevel 1 (
    echo [错误] PyInstaller 打包失败。
    pause
    exit /b 1
)
echo [完成] 已生成：dist\USBDriveCustomizer.exe

echo.
echo [3/3] 正在查找 Inno Setup 7 并编译安装包...
set "ISCC_PATH="
for %%P in (
    "C:\Program Files (x86)\Inno Setup 7\ISCC.exe"
    "C:\Program Files\Inno Setup 7\ISCC.exe"
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    "C:\Program Files\Inno Setup 6\ISCC.exe"
) do (
    if exist %%~P (
        set "ISCC_PATH=%%~P"
        goto :found_iscc
    )
)

where iscc >nul 2>nul
if not errorlevel 1 (
    set "ISCC_PATH=iscc"
    goto :found_iscc
)

echo [提示] 未在默认路径检测到 Inno Setup 7 (ISCC.exe)。
echo 独立程序 dist\USBDriveCustomizer.exe 已生成，可直接运行。
echo 如需生成安装包，请安装 Inno Setup 7 后右键 setup.iss 选择 Compile 即可。
pause
exit /b 0

:found_iscc
echo 检测到编译器：!ISCC_PATH!
"!ISCC_PATH!" setup.iss
if errorlevel 1 (
    echo [错误] Inno Setup 编译失败，请检查上方日志。
    pause
    exit /b 1
)

echo.
echo ========================================================
echo   全部打包完成！
echo   独立程序：dist\USBDriveCustomizer.exe
echo   安装程序：installer_output\USBDriveCustomizer_Setup_1.0.0.exe
echo ========================================================
pause
