# USB Drive Customizer

在 Windows 资源管理器中，为 U 盘和 USB 移动硬盘设置自定义图标与卷标。

**[下载 Windows x64 安装包（v1.0.0 · EXE）](https://github.com/z57809207-lang/usb-drive-customizer/releases/download/v1.0.0/USBDriveCustomizer_Setup_1.0.0.exe)**

下载完成后，双击 `USBDriveCustomizer_Setup_1.0.0.exe`，按向导完成安装。

## 自定义图标和名称

1. 插入设备并启动程序。工具枚举已挂载的盘符，按可移动设备属性和 USB 总线类型识别目标，因此也能识别部分报告为固定磁盘的外接 SSD。操作前请核对盘符。
2. 导入图片，在预览区按住鼠标左键拖动以调整位置，滚动滚轮或移动缩放滑块来调整大小。在图像编辑器中可按 90° 旋转、水平或垂直翻转、调整圆角比例，也可选择填满、完整显示或居中。
3. 确认构图后应用图标。程序自动生成含 16、24、32、48、64、128 和 256 像素七种尺寸的 ICO，并将图标和显示配置写入目标盘根目录。
4. 输入新名称可修改卷标，程序会根据文件系统校验名称。若资源管理器仍显示旧图标，可安全弹出并重新插入设备。

**恢复默认图标。** 此操作移除图标配置和相关图标文件，卷标需另行修改。如果盘内已有其他软件创建的 `autorun.inf`，请先备份该文件并检查其图标引用，再使用本工具。应用新配置会覆盖原配置，恢复操作可能删除原配置引用的文件。

## 在 Windows 上运行

安装带 Tkinter 的 Python，并将 Python 加入 PATH。在工程根目录打开 PowerShell，运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe .\usb_drive_customizer.py
```

图像处理依赖为 Pillow 10.0.0 或更高版本。目标卷需要有写入权限。

## 打包独立程序与安装包

在 Windows 上安装 Inno Setup 7。在工程根目录双击 `build_installer.bat`，或在 PowerShell 中执行：

```powershell
.\build_installer.bat
```

脚本使用 PATH 中的 Python 安装依赖并运行 PyInstaller，然后查找 Inno Setup 编译器 `ISCC.exe` 编译 `setup.iss`。若编译器安装在自定义目录，可将其所在目录加入 PATH。未找到编译器时，脚本会在生成独立程序后结束。

| 产物 | 路径 |
| --- | --- |
| 独立程序 | `dist\USBDriveCustomizer.exe` |
| 安装包（x64 兼容系统） | `installer_output\USBDriveCustomizer_Setup_1.0.0.exe` |

## 许可证

[MIT License](LICENSE)
