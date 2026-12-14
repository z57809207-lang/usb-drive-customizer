#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
U盘图标与名称自定义工具 (USB Drive Customizer)
==============================================
功能：
1. 自动识别已插入的 Windows U盘（同时识别可移动磁盘及 USB 总线外接盘/高速 U 盘）。
2. 导入任意常见图片（PNG/JPG/JPEG/WEBP/BMP/GIF/TIFF/ICO），自动转换格式与多分辨率
   （16/24/32/48/64/128/256 px）生成标准 Windows .ico 图标文件。
3. 内置交互式图像编辑器：支持鼠标拖拽移动、滚轮/滑块自由缩放、90°旋转、水平/垂直翻转、
   一键填满/完整适应、圆角调节与实时辅助线预览。
4. 自动写入 U盘根目录的图标文件与 autorun.inf，并可选设为隐藏+系统属性保持根目录整洁。
5. 支持修改 U盘卷标名称（自动适配 FAT32 / exFAT / NTFS 长度规则），并支持一键恢复默认图标。

依赖安装：
    pip install Pillow

打包为独立 Windows .exe（可选）：
    pip install pyinstaller
    pyinstaller --noconfirm --onefile --windowed --name "USBDriveCustomizer" --icon "app_icon.ico" --add-data "app_icon.ico;." usb_drive_customizer.py
"""

from __future__ import annotations

import ctypes
import os
import shutil
import string
import struct
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import tkinter as tk
from tkinter import filedialog, messagebox

try:
    from PIL import Image, ImageDraw, ImageOps, ImageTk
except ImportError:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(
        "缺少依赖库",
        "运行此程序需要安装 Pillow 图像处理库。\n\n请在命令行中运行：\npip install Pillow",
    )
    sys.exit(1)


# ---------------------------------------------------------------------------
# Constants & Windows API Helpers
# ---------------------------------------------------------------------------

IS_WINDOWS = sys.platform == "win32"

ICON_SIZES: List[Tuple[int, int]] = [
    (16, 16),
    (24, 24),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
]

DEFAULT_ICON_FILENAME = "usb_custom_icon.ico"
AUTORUN_FILENAME = "autorun.inf"

DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
BUS_TYPE_USB = 7

FILE_ATTRIBUTE_READONLY = 0x01
FILE_ATTRIBUTE_HIDDEN = 0x02
FILE_ATTRIBUTE_SYSTEM = 0x04
FILE_ATTRIBUTE_NORMAL = 0x80

SHCNE_ASSOCCHANGED = 0x08000000
SHCNE_UPDATEDIR = 0x00001000
SHCNF_IDLIST = 0x0000
SHCNF_PATHW = 0x0005

IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

SUPPORTED_IMAGE_FILETYPES = [
    ("图片文件", "*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tiff *.tif *.ico"),
    ("PNG 图片", "*.png"),
    ("JPEG 图片", "*.jpg *.jpeg"),
    ("ICO 图标", "*.ico"),
    ("所有文件", "*.*"),
]


@dataclass
class DriveInfo:
    """Represents a detected storage volume."""
    letter: str           # e.g., "E:\\"
    label: str            # Current volume label
    fs_type: str          # e.g., "FAT32", "exFAT", "NTFS"
    drive_type: int       # DRIVE_REMOVABLE or DRIVE_FIXED
    is_usb_bus: bool      # True if underlying storage bus is USB
    total_bytes: int
    free_bytes: int
    has_custom_icon: bool

    @property
    def display_type(self) -> str:
        if self.drive_type == DRIVE_REMOVABLE:
            return "可移动 U 盘"
        if self.is_usb_bus:
            return "USB 移动存储"
        return "本地非系统磁盘"

    @property
    def size_summary(self) -> str:
        if self.total_bytes <= 0:
            return "未知容量"
        used = self.total_bytes - self.free_bytes
        return f"已用 {format_bytes(used)} / 总计 {format_bytes(self.total_bytes)}"

    @property
    def display_title(self) -> str:
        name = self.label if self.label else "未命名磁盘"
        tag = " [已自定义]" if self.has_custom_icon else ""
        return f"{self.letter[:2]}  {name} ({self.fs_type}){tag}"


@dataclass
class ImageTransform:
    """
    Resolution-independent transform state for interactive image cropping, panning, and zooming.
    - zoom=1.0 corresponds to 'cover' fit (shorter side matches canvas_size).
    - offset_x / offset_y are normalized fractions of canvas_size (e.g., 0.1 shifts right by 10%).
    """
    zoom: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    rotation: int = 0          # 0, 90, 180, 270 clockwise
    flip_h: bool = False
    flip_v: bool = False
    stretch: bool = False
    corner_radius_pct: int = 12


def format_bytes(num_bytes: int) -> str:
    """Format byte size into a human-readable string."""
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} TB"


def get_resource_path(filename: str) -> Path:
    """Resolve bundled resource path for both direct Python and PyInstaller --onefile."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / filename


def enable_windows_dpi_awareness() -> None:
    """Enable crisp HiDPI rendering on Windows 10/11."""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def set_file_attributes(path: Path, attrs: int) -> None:
    """Set Windows file attributes safely (no-op on non-Windows)."""
    if IS_WINDOWS and path.exists():
        ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs)


def clear_file_attributes(path: Path) -> None:
    """Clear hidden/system/readonly attributes before modifying or deleting."""
    set_file_attributes(path, FILE_ATTRIBUTE_NORMAL)


def notify_shell_refresh(drive_root: str) -> None:
    """Notify Windows Explorer that icons/directory contents changed."""
    if not IS_WINDOWS:
        return
    try:
        shell32 = ctypes.windll.shell32
        shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, ctypes.c_wchar_p(drive_root), None)
        shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST, None, None)
    except Exception:
        pass


def get_system_drive_letter() -> str:
    """Return the uppercase system drive letter, e.g., 'C'."""
    sys_drive = os.environ.get("SystemDrive", "C:")
    return sys_drive[0].upper() if sys_drive else "C"


def is_usb_storage_bus(drive_letter: str) -> bool:
    """
    Query Windows StorageDeviceProperty via DeviceIoControl (without needing admin rights)
    to detect USB flash drives / USB SSDs that report DRIVE_FIXED instead of DRIVE_REMOVABLE.
    """
    if not IS_WINDOWS:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        kernel32.CreateFileW.restype = ctypes.c_void_p

        kernel32.DeviceIoControl.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        ]
        kernel32.DeviceIoControl.restype = ctypes.c_int

        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        device_path = f"\\\\.\\{drive_letter[0].upper()}:"
        handle = kernel32.CreateFileW(
            device_path,
            0,  # Metadata-only access; works without Administrator privileges
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            None,
            OPEN_EXISTING,
            0,
            None,
        )
        if not handle or handle == INVALID_HANDLE_VALUE:
            return False

        try:
            query = struct.pack("<II4s", 0, 0, b"\x00\x00\x00\x00")
            out_buf = ctypes.create_string_buffer(1024)
            bytes_returned = ctypes.c_uint32(0)

            ok = kernel32.DeviceIoControl(
                handle,
                IOCTL_STORAGE_QUERY_PROPERTY,
                query,
                len(query),
                out_buf,
                len(out_buf),
                ctypes.byref(bytes_returned),
                None,
            )
            if not ok or bytes_returned.value < 32:
                return False

            bus_type = struct.unpack_from("<I", out_buf.raw, 28)[0]
            return bus_type == BUS_TYPE_USB
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def get_mounted_drive_roots() -> List[str]:
    """Return all mounted logical drive roots (e.g., ['C:\\', 'E:\\']) using GetLogicalDrives bitmask."""
    if not IS_WINDOWS:
        return []
    kernel32 = ctypes.windll.kernel32
    kernel32.GetLogicalDrives.restype = ctypes.c_uint32
    bitmask = kernel32.GetLogicalDrives()
    if bitmask == 0:
        return []
    return [f"{letter}:\\" for idx, letter in enumerate(string.ascii_uppercase) if bitmask & (1 << idx)]


def list_drives(include_fixed: bool = False) -> List[DriveInfo]:
    """Enumerate removable USB drives (including USB-bus fixed drives) and optionally all non-system fixed drives."""
    if not IS_WINDOWS:
        return []

    drives: List[DriveInfo] = []
    kernel32 = ctypes.windll.kernel32
    old_mode = kernel32.SetErrorMode(0x0001)
    sys_letter = get_system_drive_letter()

    try:
        for root in get_mounted_drive_roots():
            letter = root[0].upper()
            drive_type = kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
            if drive_type not in (DRIVE_REMOVABLE, DRIVE_FIXED):
                continue

            usb_bus = False
            if drive_type == DRIVE_REMOVABLE:
                usb_bus = True
            elif letter != sys_letter:
                usb_bus = is_usb_storage_bus(letter)
                if not usb_bus and not include_fixed:
                    continue
            else:
                continue

            vol_name_buf = ctypes.create_unicode_buffer(261)
            fs_name_buf = ctypes.create_unicode_buffer(261)
            ok = kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root),
                vol_name_buf,
                len(vol_name_buf),
                None,
                None,
                None,
                fs_name_buf,
                len(fs_name_buf),
            )
            if not ok and not os.path.exists(root):
                continue

            try:
                usage = shutil.disk_usage(root)
                total_bytes, free_bytes = usage.total, usage.free
            except OSError:
                total_bytes, free_bytes = 0, 0

            autorun_path = Path(root) / AUTORUN_FILENAME
            has_custom = autorun_path.exists()

            drives.append(
                DriveInfo(
                    letter=root,
                    label=vol_name_buf.value,
                    fs_type=fs_name_buf.value or "未知",
                    drive_type=drive_type,
                    is_usb_bus=usb_bus,
                    total_bytes=total_bytes,
                    free_bytes=free_bytes,
                    has_custom_icon=has_custom,
                )
            )
    finally:
        kernel32.SetErrorMode(old_mode)

    return drives


def validate_volume_label(label: str, fs_type: str) -> Tuple[bool, str]:
    """Validate volume label against Windows filesystem limits."""
    if not label:
        return True, "留空将清除卷标名称"

    invalid_chars = set('<>:"/\\|?*')
    if any(ch in invalid_chars for ch in label):
        return False, '名称不能包含以下字符：< > : " / \\ | ? *'

    fs = (fs_type or "").upper()
    if "FAT" in fs and "EXFAT" not in fs:
        try:
            byte_len = len(label.encode("mbcs" if IS_WINDOWS else "gbk"))
        except UnicodeEncodeError:
            byte_len = len(label.encode("utf-8"))
        if byte_len > 11:
            return False, f"FAT32 卷标最多 11 字节（当前 {byte_len} 字节，中文约 5 字）；超长部分将仅通过 autorun.inf 显示"
        return True, f"FAT32 卷标有效（{byte_len}/11 字节）"

    if "EXFAT" in fs:
        if len(label) > 11:
            return False, f"exFAT 卷标最多 11 个字符（当前 {len(label)} 字）"
        return True, f"exFAT 卷标有效（{len(label)}/11 字）"

    if len(label) > 32:
        return False, f"NTFS 卷标最多 32 个字符（当前 {len(label)} 字）"
    return True, f"{fs or 'NTFS'} 卷标有效（{len(label)}/32 字）"


def set_volume_label(drive_root: str, new_label: str) -> Tuple[bool, str]:
    """Set the Windows filesystem volume label via SetVolumeLabelW."""
    if not IS_WINDOWS:
        return False, "当前非 Windows 系统，无法直接调用磁盘卷标接口。"

    kernel32 = ctypes.windll.kernel32
    label_arg = ctypes.c_wchar_p(new_label) if new_label else None
    ok = kernel32.SetVolumeLabelW(ctypes.c_wchar_p(drive_root), label_arg)
    if ok:
        return True, "卷标修改成功"

    err_code = ctypes.GetLastError()
    if err_code == 5:
        return False, "权限不足（错误码 5），请尝试以管理员身份运行本程序。"
    if err_code == 154:
        return False, "卷标名称过长，超出了该文件系统的限制（错误码 154）。"
    return False, f"修改卷标失败（Windows 错误码：{err_code}）。"


# ---------------------------------------------------------------------------
# Core Image Processing, Interactive Transform & Icon Generation
# ---------------------------------------------------------------------------

def load_source_rgba(source_path: Path) -> Image.Image:
    """Load an image file into RGBA with EXIF orientation corrected."""
    with Image.open(source_path) as raw:
        img = ImageOps.exif_transpose(raw)
        return img.convert("RGBA")


def apply_orientation(img: Image.Image, rotation: int = 0, flip_h: bool = False, flip_v: bool = False) -> Image.Image:
    """Apply clockwise rotation (0/90/180/270) and optional horizontal/vertical flip."""
    out = img
    rot = rotation % 360
    if rot == 90:
        out = out.transpose(Image.Transpose.ROTATE_270)
    elif rot == 180:
        out = out.transpose(Image.Transpose.ROTATE_180)
    elif rot == 270:
        out = out.transpose(Image.Transpose.ROTATE_90)
    if flip_h:
        out = out.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip_v:
        out = out.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    return out


def compute_contain_zoom(img_w: int, img_h: int) -> float:
    """Return the zoom factor that makes the entire image fit inside the square canvas."""
    if img_w <= 0 or img_h <= 0:
        return 1.0
    return min(img_w, img_h) / max(img_w, img_h)


def render_transformed_icon(
    source_rgba: Image.Image,
    transform: ImageTransform,
    canvas_size: int = 256,
    fast_preview: bool = False,
) -> Image.Image:
    """
    Render the transformed RGBA square icon image from an in-memory source RGBA image.
    Supports interactive pan (offset_x/offset_y), zoom, rotation, flip, stretch, and rounded corners.
    """
    oriented = apply_orientation(source_rgba, transform.rotation, transform.flip_h, transform.flip_v)
    resampling = Image.Resampling.BILINEAR if fast_preview else Image.Resampling.LANCZOS

    w, h = oriented.size
    if transform.stretch:
        master = oriented.resize((canvas_size, canvas_size), resampling)
    else:
        base_scale = canvas_size / float(min(w, h))
        zoom = max(0.15, min(6.0, float(transform.zoom)))
        scale = base_scale * zoom

        scaled_w = max(1, int(round(w * scale)))
        scaled_h = max(1, int(round(h * scale)))

        # Center placement plus user drag offset
        cx = canvas_size / 2.0 + transform.offset_x * canvas_size
        cy = canvas_size / 2.0 + transform.offset_y * canvas_size
        paste_x = int(round(cx - scaled_w / 2.0))
        paste_y = int(round(cy - scaled_h / 2.0))

        # Crop source region before resizing when zoomed far in to stay fast and memory-light
        vis_x0 = max(0, paste_x)
        vis_y0 = max(0, paste_y)
        vis_x1 = min(canvas_size, paste_x + scaled_w)
        vis_y1 = min(canvas_size, paste_y + scaled_h)

        master = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
        if vis_x1 > vis_x0 and vis_y1 > vis_y0:
            src_x0 = max(0.0, (vis_x0 - paste_x) / scale)
            src_y0 = max(0.0, (vis_y0 - paste_y) / scale)
            src_x1 = min(float(w), (vis_x1 - paste_x) / scale)
            src_y1 = min(float(h), (vis_y1 - paste_y) / scale)

            dst_w = max(1, vis_x1 - vis_x0)
            dst_h = max(1, vis_y1 - vis_y0)

            cropped_src = oriented.crop((src_x0, src_y0, src_x1, src_y1))
            resized_patch = cropped_src.resize((dst_w, dst_h), resampling)
            master.paste(resized_patch, (vis_x0, vis_y0), resized_patch)

    if transform.corner_radius_pct > 0:
        pct = max(0, min(50, int(transform.corner_radius_pct)))
        radius = int(round((canvas_size * pct) / 100.0))
        aa = 2 if fast_preview else 4
        big_size = canvas_size * aa
        mask_big = Image.new("L", (big_size, big_size), 0)
        draw = ImageDraw.Draw(mask_big)
        draw.rounded_rectangle(
            [(0, 0), (big_size - 1, big_size - 1)],
            radius=radius * aa,
            fill=255,
        )
        mask = mask_big.resize((canvas_size, canvas_size), Image.Resampling.LANCZOS)
        alpha = master.getchannel("A")
        combined_alpha = Image.composite(alpha, Image.new("L", alpha.size, 0), mask)
        master.putalpha(combined_alpha)

    return master


def make_checkerboard(size: int, cell: int = 12, dark: bool = False) -> Image.Image:
    """Generate a subtle transparency checkerboard background."""
    c1 = (42, 48, 60, 255) if dark else (228, 232, 238, 255)
    c2 = (52, 60, 74, 255) if dark else (246, 248, 251, 255)
    bg = Image.new("RGBA", (size, size), c1)
    draw = ImageDraw.Draw(bg)
    for y in range(0, size, cell):
        for x in range(0, size, cell):
            if (x // cell + y // cell) % 2 == 0:
                draw.rectangle([x, y, x + cell - 1, y + cell - 1], fill=c2)
    return bg


def save_as_multi_res_ico(master_rgba: Image.Image, output_ico_path: Path) -> None:
    """Save a 256x256 RGBA image as a multi-resolution Windows .ico file."""
    output_ico_path.parent.mkdir(parents=True, exist_ok=True)
    if output_ico_path.exists():
        clear_file_attributes(output_ico_path)
    master_rgba.save(output_ico_path, format="ICO", sizes=ICON_SIZES)


def write_autorun_inf(
    drive_root: Path,
    icon_filename: Optional[str] = None,
    label: Optional[str] = None,
    hide_files: bool = True,
) -> Path:
    """Write autorun.inf (UTF-16 LE with BOM) to the target drive root."""
    autorun_path = drive_root / AUTORUN_FILENAME
    if autorun_path.exists():
        clear_file_attributes(autorun_path)

    lines = ["[autorun]"]
    if icon_filename:
        lines.append(f"icon={icon_filename}")
    if label:
        lines.append(f"label={label}")

    content = "\r\n".join(lines) + "\r\n"
    autorun_path.write_text(content, encoding="utf-16")

    if hide_files:
        set_file_attributes(autorun_path, FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)
        if icon_filename:
            icon_path = drive_root / icon_filename
            if icon_path.exists():
                set_file_attributes(icon_path, FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)

    return autorun_path


def parse_existing_autorun_icon(drive_root: Path) -> Optional[str]:
    """Read icon= entry from an existing autorun.inf if present."""
    autorun_path = drive_root / AUTORUN_FILENAME
    if not autorun_path.exists():
        return None
    for enc in ("utf-16", "utf-8-sig", "gbk", "latin-1"):
        try:
            text = autorun_path.read_text(encoding=enc)
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.lower().startswith("icon="):
                    val = stripped.split("=", 1)[1].strip()
                    return val.split(",", 1)[0].strip()
        except Exception:
            continue
    return None


def restore_default_usb_icon(drive_root: Path) -> List[str]:
    """Remove autorun.inf and custom icon file from the USB drive root."""
    removed: List[str] = []
    icon_ref = parse_existing_autorun_icon(drive_root)
    candidates = [drive_root / AUTORUN_FILENAME, drive_root / DEFAULT_ICON_FILENAME]
    if icon_ref:
        candidates.append(drive_root / icon_ref)

    seen = set()
    for path in candidates:
        resolved = str(path).lower()
        if resolved in seen:
            continue
        seen.add(resolved)
        if path.exists() and path.is_file():
            clear_file_attributes(path)
            path.unlink()
            removed.append(path.name)
    return removed


# ---------------------------------------------------------------------------
# Themes & Interactive Image Editor Dialog
# ---------------------------------------------------------------------------

THEMES = {
    "light": {
        "bg": "#F4F6FA",
        "card": "#FFFFFF",
        "card_border": "#E1E6EF",
        "text": "#1A1F2C",
        "subtext": "#5F6B7C",
        "accent": "#2563EB",
        "accent_hover": "#1D4ED8",
        "accent_fg": "#FFFFFF",
        "secondary_bg": "#EBF0F7",
        "secondary_fg": "#1E293B",
        "danger_bg": "#FEE2E2",
        "danger_fg": "#B91C1C",
        "input_bg": "#F8FAFC",
        "list_select_bg": "#DBEAFE",
        "list_select_fg": "#1E3A8A",
        "preview_bg": "#EEF2F7",
        "ok": "#15803D",
        "warn": "#B45309",
    },
    "dark": {
        "bg": "#111318",
        "card": "#1B1F27",
        "card_border": "#2C3340",
        "text": "#F1F5F9",
        "subtext": "#94A3B8",
        "accent": "#3B82F6",
        "accent_hover": "#2563EB",
        "accent_fg": "#FFFFFF",
        "secondary_bg": "#272E3B",
        "secondary_fg": "#E2E8F0",
        "danger_bg": "#3F1D24",
        "danger_fg": "#FCA5A5",
        "input_bg": "#141820",
        "list_select_bg": "#1E3A5F",
        "list_select_fg": "#EFF6FF",
        "preview_bg": "#232936",
        "ok": "#4ADE80",
        "warn": "#FBBF24",
    },
}


class ImageEditorDialog(tk.Toplevel):
    """Interactive modal editor for panning, zooming, rotating, and rounding custom icon images."""

    CANVAS_SIZE = 340

    def __init__(
        self,
        parent: tk.Tk,
        source_rgba: Image.Image,
        initial_transform: ImageTransform,
        theme_name: str,
        on_confirm: Callable[[ImageTransform], None],
    ) -> None:
        super().__init__(parent)
        self.title("编辑图标图像（拖拽移动 · 滚轮缩放）")
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.source_rgba = source_rgba
        self.transform = replace(initial_transform)
        self.theme_name = theme_name
        self.on_confirm = on_confirm

        self._drag_last: Optional[Tuple[int, int]] = None
        self._photo_ref: Optional[ImageTk.PhotoImage] = None
        self._checker = make_checkerboard(self.CANVAS_SIZE, cell=14, dark=(theme_name == "dark"))
        self._updating_scale = False

        self.show_grid_var = tk.BooleanVar(value=True)
        self.zoom_var = tk.DoubleVar(value=self.transform.zoom * 100.0)
        self.radius_var = tk.IntVar(value=self.transform.corner_radius_pct)

        self._build_ui()
        self._render_canvas(fast=False)

        # Center over parent window
        self.update_idletasks()
        px = parent.winfo_rootx() + (parent.winfo_width() - self.winfo_width()) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - self.winfo_height()) // 2
        self.geometry(f"+{max(20, px)}+{max(20, py)}")

    def _build_ui(self) -> None:
        t = THEMES[self.theme_name]
        font_title = ("Microsoft YaHei UI" if IS_WINDOWS else "Sans", 11, "bold")
        font_small = ("Microsoft YaHei UI" if IS_WINDOWS else "Sans", 9)

        self.configure(bg=t["bg"])
        wrapper = tk.Frame(self, bg=t["bg"], padx=18, pady=14)
        wrapper.pack(fill=tk.BOTH, expand=True)

        # Top hint
        tk.Label(
            wrapper,
            text="在画布内按住鼠标左键拖拽可自由移动位置，滚动鼠标滚轮可缩放画面",
            font=font_small,
            bg=t["bg"],
            fg=t["subtext"],
        ).pack(anchor="w", pady=(0, 10))

        body = tk.Frame(wrapper, bg=t["bg"])
        body.pack(fill=tk.BOTH, expand=True)

        # Left: Interactive Square Canvas
        canvas_holder = tk.Frame(
            body,
            bg=t["card"],
            padx=8,
            pady=8,
            highlightthickness=1,
            highlightbackground=t["card_border"],
        )
        canvas_holder.pack(side=tk.LEFT, padx=(0, 16))

        self.canvas = tk.Canvas(
            canvas_holder,
            width=self.CANVAS_SIZE,
            height=self.CANVAS_SIZE,
            highlightthickness=0,
            cursor="fleur",
            bg=t["preview_bg"],
        )
        self.canvas.pack()

        self.canvas.bind("<ButtonPress-1>", self._on_drag_start)
        self.canvas.bind("<B1-Motion>", self._on_drag_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_drag_end)
        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<Button-4>", lambda e: self._step_zoom(1.08))
        self.canvas.bind("<Button-5>", lambda e: self._step_zoom(1.0 / 1.08))

        # Right: Controls Card
        ctrl = tk.Frame(
            body,
            bg=t["card"],
            padx=14,
            pady=12,
            highlightthickness=1,
            highlightbackground=t["card_border"],
            width=250,
        )
        ctrl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tk.Label(ctrl, text="构图与缩放控制", font=font_title, bg=t["card"], fg=t["text"]).pack(anchor="w", pady=(0, 10))

        # Zoom slider
        self.zoom_lbl = tk.Label(
            ctrl,
            text=f"缩放比例：{int(round(self.transform.zoom * 100))}%",
            font=font_small,
            bg=t["card"],
            fg=t["text"],
        )
        self.zoom_lbl.pack(anchor="w")

        self.zoom_scale = tk.Scale(
            ctrl,
            from_=20,
            to=400,
            orient=tk.HORIZONTAL,
            variable=self.zoom_var,
            showvalue=False,
            length=210,
            highlightthickness=0,
            bg=t["card"],
            fg=t["text"],
            troughcolor=t["preview_bg"],
            activebackground=t["accent"],
            command=self._on_zoom_slider,
        )
        self.zoom_scale.pack(fill=tk.X, pady=(2, 10))

        # Quick fit buttons
        tk.Label(ctrl, text="快捷适配：", font=font_small, bg=t["card"], fg=t["subtext"]).pack(anchor="w", pady=(0, 4))
        fit_row = tk.Frame(ctrl, bg=t["card"])
        fit_row.pack(fill=tk.X, pady=(0, 10))

        def make_btn(parent_frame: tk.Frame, label: str, cmd: Callable[[], None], primary: bool = False) -> tk.Button:
            return tk.Button(
                parent_frame,
                text=label,
                font=font_small,
                relief=tk.FLAT,
                padx=8,
                pady=5,
                cursor="hand2",
                bg=t["accent"] if primary else t["secondary_bg"],
                fg=t["accent_fg"] if primary else t["secondary_fg"],
                activebackground=t["accent_hover"] if primary else t["card_border"],
                command=cmd,
            )

        make_btn(fit_row, "填满画布", self._fit_cover).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        make_btn(fit_row, "完整显示", self._fit_contain).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

        # Rotate & Flip
        tk.Label(ctrl, text="旋转与翻转：", font=font_small, bg=t["card"], fg=t["subtext"]).pack(anchor="w", pady=(0, 4))
        rot_row = tk.Frame(ctrl, bg=t["card"])
        rot_row.pack(fill=tk.X, pady=(0, 6))
        make_btn(rot_row, "逆时针 90°", lambda: self._rotate(-90)).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        make_btn(rot_row, "顺时针 90°", lambda: self._rotate(90)).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

        flip_row = tk.Frame(ctrl, bg=t["card"])
        flip_row.pack(fill=tk.X, pady=(0, 10))
        make_btn(flip_row, "水平翻转", self._flip_h).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        make_btn(flip_row, "垂直翻转", self._flip_v).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(4, 0))

        # Corner radius slider
        self.radius_lbl = tk.Label(
            ctrl,
            text=f"圆角比例：{self.transform.corner_radius_pct}%",
            font=font_small,
            bg=t["card"],
            fg=t["text"],
        )
        self.radius_lbl.pack(anchor="w")

        self.radius_scale = tk.Scale(
            ctrl,
            from_=0,
            to=50,
            orient=tk.HORIZONTAL,
            variable=self.radius_var,
            showvalue=False,
            length=210,
            highlightthickness=0,
            bg=t["card"],
            fg=t["text"],
            troughcolor=t["preview_bg"],
            activebackground=t["accent"],
            command=self._on_radius_slider,
        )
        self.radius_scale.pack(fill=tk.X, pady=(2, 8))

        tk.Checkbutton(
            ctrl,
            text="显示三分构图辅助线",
            variable=self.show_grid_var,
            font=font_small,
            bg=t["card"],
            fg=t["text"],
            activebackground=t["card"],
            activeforeground=t["text"],
            selectcolor=t["input_bg"],
            cursor="hand2",
            command=lambda: self._render_canvas(fast=False),
        ).pack(anchor="w", pady=(0, 10))

        make_btn(ctrl, "居中并重置全部调整", self._reset_all).pack(fill=tk.X)

        # Bottom Confirm / Cancel
        footer = tk.Frame(wrapper, bg=t["bg"], pady=12)
        footer.pack(fill=tk.X)
        make_btn(footer, "确定应用编辑", self._confirm, primary=True).pack(side=tk.RIGHT, padx=(8, 0))
        make_btn(footer, "取消", self.destroy).pack(side=tk.RIGHT)

    def _on_drag_start(self, event: tk.Event) -> None:
        self._drag_last = (event.x, event.y)

    def _on_drag_move(self, event: tk.Event) -> None:
        if self._drag_last is None:
            return
        dx = event.x - self._drag_last[0]
        dy = event.y - self._drag_last[1]
        self._drag_last = (event.x, event.y)
        self.transform.stretch = False
        self.transform.offset_x += dx / float(self.CANVAS_SIZE)
        self.transform.offset_y += dy / float(self.CANVAS_SIZE)
        self._render_canvas(fast=True)

    def _on_drag_end(self, _event: tk.Event) -> None:
        self._drag_last = None
        self._render_canvas(fast=False)

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        factor = 1.08 if event.delta > 0 else (1.0 / 1.08)
        self._step_zoom(factor)

    def _step_zoom(self, factor: float) -> None:
        self.transform.stretch = False
        new_zoom = max(0.20, min(4.00, self.transform.zoom * factor))
        self.transform.zoom = new_zoom
        self._sync_zoom_ui()
        self._render_canvas(fast=False)

    def _on_zoom_slider(self, val: str) -> None:
        if self._updating_scale:
            return
        self.transform.stretch = False
        self.transform.zoom = max(0.20, min(4.00, float(val) / 100.0))
        self.zoom_lbl.config(text=f"缩放比例：{int(round(self.transform.zoom * 100))}%")
        self._render_canvas(fast=True)

    def _on_radius_slider(self, val: str) -> None:
        pct = int(float(val))
        self.transform.corner_radius_pct = pct
        self.radius_lbl.config(text=f"圆角比例：{pct}%")
        self._render_canvas(fast=True)

    def _sync_zoom_ui(self) -> None:
        self._updating_scale = True
        pct = int(round(self.transform.zoom * 100))
        self.zoom_var.set(pct)
        self.zoom_lbl.config(text=f"缩放比例：{pct}%")
        self._updating_scale = False

    def _fit_cover(self) -> None:
        self.transform.stretch = False
        self.transform.zoom = 1.0
        self.transform.offset_x = 0.0
        self.transform.offset_y = 0.0
        self._sync_zoom_ui()
        self._render_canvas(fast=False)

    def _fit_contain(self) -> None:
        oriented = apply_orientation(self.source_rgba, self.transform.rotation, self.transform.flip_h, self.transform.flip_v)
        self.transform.stretch = False
        self.transform.zoom = compute_contain_zoom(*oriented.size)
        self.transform.offset_x = 0.0
        self.transform.offset_y = 0.0
        self._sync_zoom_ui()
        self._render_canvas(fast=False)

    def _rotate(self, delta: int) -> None:
        self.transform.rotation = (self.transform.rotation + delta) % 360
        self._render_canvas(fast=False)

    def _flip_h(self) -> None:
        self.transform.flip_h = not self.transform.flip_h
        self._render_canvas(fast=False)

    def _flip_v(self) -> None:
        self.transform.flip_v = not self.transform.flip_v
        self._render_canvas(fast=False)

    def _reset_all(self) -> None:
        self.transform = ImageTransform(corner_radius_pct=self.transform.corner_radius_pct)
        self._sync_zoom_ui()
        self._render_canvas(fast=False)

    def _render_canvas(self, fast: bool = False) -> None:
        fg = render_transformed_icon(
            self.source_rgba,
            self.transform,
            canvas_size=self.CANVAS_SIZE,
            fast_preview=fast,
        )
        composed = self._checker.copy()
        composed.alpha_composite(fg)

        self._photo_ref = ImageTk.PhotoImage(composed)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo_ref)

        if self.show_grid_var.get():
            s = self.CANVAS_SIZE
            for frac in (1 / 3, 2 / 3):
                pos = int(round(s * frac))
                self.canvas.create_line(pos, 0, pos, s, fill="#94A3B8", dash=(4, 4))
                self.canvas.create_line(0, pos, s, pos, fill="#94A3B8", dash=(4, 4))

    def _confirm(self) -> None:
        self.on_confirm(replace(self.transform))
        self.destroy()


# ---------------------------------------------------------------------------
# Main Desktop GUI (Tkinter)
# ---------------------------------------------------------------------------

class USBCustomizerApp:
    """Main Tkinter GUI application for customizing USB drive icons and labels."""

    PREVIEW_SIZE = 144

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("U 盘图标与名称自定义工具")
        self.root.geometry("950x650")
        self.root.minsize(860, 580)
        self._load_window_icon()

        self.theme_name = "light"
        self.drives: List[DriveInfo] = []
        self.selected_drive: Optional[DriveInfo] = None
        self.source_image_path: Optional[Path] = None
        self.source_rgba: Optional[Image.Image] = None
        self.transform = ImageTransform()
        self.processed_master: Optional[Image.Image] = None

        self._preview_photo_lg: Optional[ImageTk.PhotoImage] = None
        self._preview_photo_sm: Optional[ImageTk.PhotoImage] = None
        self._preview_checker = make_checkerboard(self.PREVIEW_SIZE, cell=10, dark=False)
        self._drag_last: Optional[Tuple[int, int]] = None
        self._syncing_zoom = False

        # Tk state variables
        self.include_fixed_var = tk.BooleanVar(value=False)
        self.hide_files_var = tk.BooleanVar(value=True)
        self.drive_name_var = tk.StringVar(value="")
        self.fit_mode_var = tk.StringVar(value="cover")
        self.zoom_pct_var = tk.DoubleVar(value=100.0)
        self.corner_radius_var = tk.IntVar(value=12)
        self.status_var = tk.StringVar(value="请选择左侧 U 盘，导入图片后可直接在预览框拖拽/滚轮缩放，或点击「编辑图像...」。")
        self.label_hint_var = tk.StringVar(value="选择 U 盘后自动检测文件系统长度限制")
        self.image_info_var = tk.StringVar(value="尚未导入图片（支持 PNG / JPG / WEBP / BMP / GIF / ICO）")

        self.drive_name_var.trace_add("write", lambda *_: self._update_label_hint())

        self._build_ui()
        self._apply_theme()
        self.refresh_drives()

    def _load_window_icon(self) -> None:
        """Apply custom app_icon.ico to the main window if available."""
        icon_path = get_resource_path("app_icon.ico")
        if not icon_path.exists():
            return
        try:
            if IS_WINDOWS:
                self.root.iconbitmap(default=str(icon_path))
            else:
                img = ImageTk.PhotoImage(Image.open(icon_path))
                self.root.iconphoto(True, img)
                self._window_icon_ref = img
        except Exception:
            pass

    def _build_ui(self) -> None:
        self.font_title = ("Microsoft YaHei UI" if IS_WINDOWS else "Sans", 15, "bold")
        self.font_section = ("Microsoft YaHei UI" if IS_WINDOWS else "Sans", 11, "bold")
        self.font_body = ("Microsoft YaHei UI" if IS_WINDOWS else "Sans", 10)
        self.font_small = ("Microsoft YaHei UI" if IS_WINDOWS else "Sans", 9)

        # Header Bar
        self.header = tk.Frame(self.root, padx=22, pady=14)
        self.header.pack(fill=tk.X)

        self.title_lbl = tk.Label(self.header, text="U 盘图标与名称自定义工具", font=self.font_title)
        self.title_lbl.pack(side=tk.LEFT)

        self.subtitle_lbl = tk.Label(
            self.header,
            text="  自由裁剪缩放 · 自动转换多分辨率 ICO · 修改卷标名称",
            font=self.font_small,
        )
        self.subtitle_lbl.pack(side=tk.LEFT, padx=(6, 0), pady=(4, 0))

        self.theme_btn = tk.Button(
            self.header,
            text="切换深色模式",
            font=self.font_small,
            relief=tk.FLAT,
            padx=12,
            pady=5,
            cursor="hand2",
            command=self._toggle_theme,
        )
        self.theme_btn.pack(side=tk.RIGHT)

        # Main 2-column body
        self.main_container = tk.Frame(self.root, padx=20, pady=4)
        self.main_container.pack(fill=tk.BOTH, expand=True)
        self.main_container.columnconfigure(0, weight=4, uniform="col")
        self.main_container.columnconfigure(1, weight=6, uniform="col")
        self.main_container.rowconfigure(0, weight=1)

        # ---- Left Card: Drive Selector ----
        self.left_card = tk.Frame(self.main_container, padx=16, pady=14, highlightthickness=1)
        self.left_card.grid(row=0, column=0, sticky="nsew", padx=(0, 10), pady=(0, 10))

        left_top = tk.Frame(self.left_card)
        left_top.pack(fill=tk.X, pady=(0, 10))
        self.left_top = left_top

        self.sec_drives_lbl = tk.Label(left_top, text="1. 选择目标 U 盘", font=self.font_section)
        self.sec_drives_lbl.pack(side=tk.LEFT)

        self.refresh_btn = tk.Button(
            left_top,
            text="刷新列表",
            font=self.font_small,
            relief=tk.FLAT,
            padx=10,
            pady=3,
            cursor="hand2",
            command=self.refresh_drives,
        )
        self.refresh_btn.pack(side=tk.RIGHT)

        self.drive_listbox = tk.Listbox(
            self.left_card,
            font=self.font_body,
            relief=tk.FLAT,
            highlightthickness=1,
            activestyle="none",
            exportselection=False,
        )
        self.drive_listbox.pack(fill=tk.BOTH, expand=True)
        self.drive_listbox.bind("<<ListboxSelect>>", self._on_drive_select)

        self.include_fixed_chk = tk.Checkbutton(
            self.left_card,
            text="同时显示全部非系统本地磁盘",
            variable=self.include_fixed_var,
            font=self.font_small,
            command=self.refresh_drives,
            cursor="hand2",
        )
        self.include_fixed_chk.pack(anchor="w", pady=(10, 8))

        self.drive_detail_box = tk.Frame(self.left_card, padx=12, pady=10)
        self.drive_detail_box.pack(fill=tk.X)

        self.detail_text_lbl = tk.Label(
            self.drive_detail_box,
            text="未选中磁盘",
            font=self.font_small,
            justify=tk.LEFT,
            anchor="w",
        )
        self.detail_text_lbl.pack(fill=tk.X)

        # ---- Right Card: Name & Icon Customization ----
        self.right_card = tk.Frame(self.main_container, padx=18, pady=14, highlightthickness=1)
        self.right_card.grid(row=0, column=1, sticky="nsew", padx=(10, 0), pady=(0, 10))

        # Section 2: Drive Name
        self.sec_name_lbl = tk.Label(self.right_card, text="2. 修改 U 盘名称（卷标）", font=self.font_section)
        self.sec_name_lbl.pack(anchor="w", pady=(0, 6))

        self.name_entry = tk.Entry(
            self.right_card,
            textvariable=self.drive_name_var,
            font=self.font_body,
            relief=tk.FLAT,
            highlightthickness=1,
        )
        self.name_entry.pack(fill=tk.X, ipady=6)

        self.label_hint_lbl = tk.Label(
            self.right_card,
            textvariable=self.label_hint_var,
            font=self.font_small,
            anchor="w",
        )
        self.label_hint_lbl.pack(fill=tk.X, pady=(4, 14))

        # Section 3: Custom Icon
        icon_top = tk.Frame(self.right_card)
        icon_top.pack(fill=tk.X, pady=(0, 6))
        self.icon_top = icon_top

        self.sec_icon_lbl = tk.Label(icon_top, text="3. 自定义图标（支持拖拽移动与缩放）", font=self.font_section)
        self.sec_icon_lbl.pack(side=tk.LEFT)

        self.import_btn = tk.Button(
            icon_top,
            text="导入图片...",
            font=self.font_small,
            relief=tk.FLAT,
            padx=12,
            pady=4,
            cursor="hand2",
            command=self._choose_image,
        )
        self.import_btn.pack(side=tk.RIGHT)

        self.edit_img_btn = tk.Button(
            icon_top,
            text="编辑图像...",
            font=self.font_small,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._open_image_editor,
        )
        self.edit_img_btn.pack(side=tk.RIGHT, padx=(0, 8))

        self.image_info_lbl = tk.Label(
            self.right_card,
            textvariable=self.image_info_var,
            font=self.font_small,
            anchor="w",
        )
        self.image_info_lbl.pack(fill=tk.X, pady=(0, 10))

        # Preview + Options Row
        self.icon_work_area = tk.Frame(self.right_card)
        self.icon_work_area.pack(fill=tk.BOTH, expand=True)

        # Interactive Preview box
        self.preview_frame = tk.Frame(self.icon_work_area, padx=12, pady=12)
        self.preview_frame.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 14))

        self.preview_canvas = tk.Canvas(
            self.preview_frame,
            width=self.PREVIEW_SIZE,
            height=self.PREVIEW_SIZE,
            highlightthickness=1,
            cursor="fleur",
        )
        self.preview_canvas.pack()
        self.preview_canvas.bind("<ButtonPress-1>", self._on_preview_drag_start)
        self.preview_canvas.bind("<B1-Motion>", self._on_preview_drag_move)
        self.preview_canvas.bind("<ButtonRelease-1>", self._on_preview_drag_end)
        self.preview_canvas.bind("<MouseWheel>", self._on_preview_wheel)
        self.preview_canvas.bind("<Button-4>", lambda e: self._step_preview_zoom(1.08))
        self.preview_canvas.bind("<Button-5>", lambda e: self._step_preview_zoom(1.0 / 1.08))

        self.preview_hint_lbl = tk.Label(
            self.preview_frame,
            text="拖拽移动 · 滚轮缩放",
            font=self.font_small,
        )
        self.preview_hint_lbl.pack(pady=(6, 6))

        self.preview_sm_row = tk.Frame(self.preview_frame)
        self.preview_sm_row.pack()
        self.preview_sm_lbl = tk.Label(self.preview_sm_row, text="", width=4)
        self.preview_sm_lbl.pack(side=tk.LEFT, padx=(0, 6))
        self.preview_sm_caption = tk.Label(
            self.preview_sm_row,
            text="包含 16~256px\n7 档分辨率",
            font=self.font_small,
            justify=tk.LEFT,
        )
        self.preview_sm_caption.pack(side=tk.LEFT)

        # Options column
        self.options_col = tk.Frame(self.icon_work_area)
        self.options_col.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.fit_lbl = tk.Label(self.options_col, text="构图适配方式：", font=self.font_small)
        self.fit_lbl.pack(anchor="w", pady=(0, 2))

        self.radio_buttons: List[tk.Radiobutton] = []
        fit_options = [
            ("居中填满（可自由拖拽与缩放）", "cover"),
            ("完整适应（保留全图，透明留边）", "contain"),
            ("拉伸填充（强制缩放为正方形）", "stretch"),
        ]
        for text, val in fit_options:
            rb = tk.Radiobutton(
                self.options_col,
                text=text,
                variable=self.fit_mode_var,
                value=val,
                font=self.font_small,
                command=self._on_fit_mode_selected,
                cursor="hand2",
            )
            rb.pack(anchor="w", pady=1)
            self.radio_buttons.append(rb)

        # Quick Zoom Slider right in main panel
        self.zoom_lbl = tk.Label(self.options_col, text="缩放比例：100%", font=self.font_small)
        self.zoom_lbl.pack(anchor="w", pady=(8, 0))

        self.zoom_scale = tk.Scale(
            self.options_col,
            from_=20,
            to=400,
            orient=tk.HORIZONTAL,
            variable=self.zoom_pct_var,
            showvalue=False,
            length=180,
            highlightthickness=0,
            command=self._on_main_zoom_change,
        )
        self.zoom_scale.pack(anchor="w", fill=tk.X)

        self.radius_lbl = tk.Label(self.options_col, text="图标圆角比例：12%", font=self.font_small)
        self.radius_lbl.pack(anchor="w", pady=(6, 0))

        self.radius_scale = tk.Scale(
            self.options_col,
            from_=0,
            to=50,
            orient=tk.HORIZONTAL,
            variable=self.corner_radius_var,
            showvalue=False,
            length=180,
            highlightthickness=0,
            command=self._on_radius_change,
        )
        self.radius_scale.pack(anchor="w", fill=tk.X)

        self.hide_files_chk = tk.Checkbutton(
            self.options_col,
            text="隐藏 U 盘根目录的图标与 autorun.inf 文件",
            variable=self.hide_files_var,
            font=self.font_small,
            cursor="hand2",
        )
        self.hide_files_chk.pack(anchor="w", pady=(8, 6))

        self.export_ico_btn = tk.Button(
            self.options_col,
            text="仅导出转换后的 .ico 文件",
            font=self.font_small,
            relief=tk.FLAT,
            padx=10,
            pady=5,
            cursor="hand2",
            command=self._export_ico_only,
        )
        self.export_ico_btn.pack(anchor="w", pady=(2, 0))

        # Action buttons row at bottom of right card
        self.action_bar = tk.Frame(self.right_card, pady=10)
        self.action_bar.pack(fill=tk.X, side=tk.BOTTOM)

        self.apply_btn = tk.Button(
            self.action_bar,
            text="应用图标与名称到 U 盘",
            font=self.font_section,
            relief=tk.FLAT,
            padx=18,
            pady=8,
            cursor="hand2",
            command=self._apply_changes,
        )
        self.apply_btn.pack(side=tk.LEFT)

        self.restore_btn = tk.Button(
            self.action_bar,
            text="恢复默认图标",
            font=self.font_small,
            relief=tk.FLAT,
            padx=12,
            pady=8,
            cursor="hand2",
            command=self._restore_default,
        )
        self.restore_btn.pack(side=tk.RIGHT)

        # Footer Status Bar
        self.footer = tk.Frame(self.root, padx=22, pady=8)
        self.footer.pack(fill=tk.X, side=tk.BOTTOM)
        self.status_lbl = tk.Label(self.footer, textvariable=self.status_var, font=self.font_small, anchor="w")
        self.status_lbl.pack(fill=tk.X)

        self._draw_empty_preview()

    # ------------------------------------------------------------------
    # Theme Management
    # ------------------------------------------------------------------

    def _toggle_theme(self) -> None:
        self.theme_name = "dark" if self.theme_name == "light" else "light"
        self.theme_btn.config(text="切换浅色模式" if self.theme_name == "dark" else "切换深色模式")
        self._preview_checker = make_checkerboard(self.PREVIEW_SIZE, cell=10, dark=(self.theme_name == "dark"))
        self._apply_theme()
        if self.source_rgba is not None:
            self._rebuild_preview(fast=False)
        else:
            self._draw_empty_preview()

    def _apply_theme(self) -> None:
        t = THEMES[self.theme_name]
        self.root.config(bg=t["bg"])
        self.header.config(bg=t["bg"])
        self.main_container.config(bg=t["bg"])
        self.footer.config(bg=t["bg"])

        self.title_lbl.config(bg=t["bg"], fg=t["text"])
        self.subtitle_lbl.config(bg=t["bg"], fg=t["subtext"])
        self.status_lbl.config(bg=t["bg"], fg=t["subtext"])

        self.theme_btn.config(bg=t["secondary_bg"], fg=t["secondary_fg"], activebackground=t["card_border"])

        for card in (self.left_card, self.right_card):
            card.config(bg=t["card"], highlightbackground=t["card_border"], highlightcolor=t["card_border"])

        for frame in (
            self.left_top,
            self.icon_top,
            self.icon_work_area,
            self.options_col,
            self.action_bar,
        ):
            frame.config(bg=t["card"])

        for lbl in (
            self.sec_drives_lbl,
            self.sec_name_lbl,
            self.sec_icon_lbl,
            self.fit_lbl,
            self.zoom_lbl,
            self.radius_lbl,
        ):
            lbl.config(bg=t["card"], fg=t["text"])

        self.image_info_lbl.config(bg=t["card"], fg=t["subtext"])
        self.label_hint_lbl.config(bg=t["card"], fg=t["subtext"])

        self.drive_listbox.config(
            bg=t["input_bg"],
            fg=t["text"],
            selectbackground=t["list_select_bg"],
            selectforeground=t["list_select_fg"],
            highlightbackground=t["card_border"],
            highlightcolor=t["accent"],
        )

        self.name_entry.config(
            bg=t["input_bg"],
            fg=t["text"],
            insertbackground=t["text"],
            highlightbackground=t["card_border"],
            highlightcolor=t["accent"],
        )

        self.drive_detail_box.config(bg=t["preview_bg"])
        self.detail_text_lbl.config(bg=t["preview_bg"], fg=t["text"])

        self.preview_frame.config(bg=t["preview_bg"])
        self.preview_canvas.config(bg=t["preview_bg"], highlightbackground=t["card_border"])
        self.preview_hint_lbl.config(bg=t["preview_bg"], fg=t["subtext"])
        self.preview_sm_row.config(bg=t["preview_bg"])
        self.preview_sm_lbl.config(bg=t["preview_bg"])
        self.preview_sm_caption.config(bg=t["preview_bg"], fg=t["subtext"])

        for chk in (self.include_fixed_chk, self.hide_files_chk):
            chk.config(
                bg=t["card"],
                fg=t["text"],
                activebackground=t["card"],
                activeforeground=t["text"],
                selectcolor=t["input_bg"],
            )

        for rb in self.radio_buttons:
            rb.config(
                bg=t["card"],
                fg=t["text"],
                activebackground=t["card"],
                activeforeground=t["text"],
                selectcolor=t["input_bg"],
            )

        for scl in (self.zoom_scale, self.radius_scale):
            scl.config(bg=t["card"], fg=t["text"], troughcolor=t["preview_bg"], activebackground=t["accent"])

        self.refresh_btn.config(bg=t["secondary_bg"], fg=t["secondary_fg"], activebackground=t["card_border"])
        self.edit_img_btn.config(bg=t["secondary_bg"], fg=t["secondary_fg"], activebackground=t["card_border"])
        self.import_btn.config(bg=t["accent"], fg=t["accent_fg"], activebackground=t["accent_hover"])
        self.export_ico_btn.config(bg=t["secondary_bg"], fg=t["secondary_fg"], activebackground=t["card_border"])
        self.apply_btn.config(bg=t["accent"], fg=t["accent_fg"], activebackground=t["accent_hover"])
        self.restore_btn.config(bg=t["danger_bg"], fg=t["danger_fg"], activebackground=t["card_border"])

        self._update_label_hint()

    # ------------------------------------------------------------------
    # Drive Selection & Refresh
    # ------------------------------------------------------------------

    def refresh_drives(self) -> None:
        prev_letter = self.selected_drive.letter if self.selected_drive else None
        self.drives = list_drives(include_fixed=self.include_fixed_var.get())
        self.drive_listbox.delete(0, tk.END)

        if not IS_WINDOWS:
            self.drive_listbox.insert(tk.END, "（当前非 Windows 环境，仅支持图标编辑与导出）")
            self.selected_drive = None
            self.detail_text_lbl.config(text="请在 Windows 电脑上运行以直接修改 U 盘图标与名称。")
            self.status_var.set("非 Windows 环境：您仍可导入、编辑图片并点击「仅导出转换后的 .ico 文件」。")
            return

        if not self.drives:
            self.drive_listbox.insert(tk.END, "未检测到 U 盘（请插入后点击刷新）")
            self.selected_drive = None
            self.detail_text_lbl.config(text="未检测到可移动 U 盘或 USB 存储设备；可勾选下方「显示全部非系统本地磁盘」排查。")
            self.status_var.set("未检测到可移动 U 盘，请插入后点击「刷新列表」。")
            return

        select_idx = 0
        for i, drv in enumerate(self.drives):
            self.drive_listbox.insert(tk.END, drv.display_title)
            if prev_letter and drv.letter == prev_letter:
                select_idx = i

        self.drive_listbox.selection_set(select_idx)
        self._select_drive_by_index(select_idx)
        self.status_var.set(f"已检测到 {len(self.drives)} 个可用磁盘。")

    def _on_drive_select(self, _event: object) -> None:
        sel = self.drive_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        if 0 <= idx < len(self.drives):
            self._select_drive_by_index(idx)

    def _select_drive_by_index(self, idx: int) -> None:
        drv = self.drives[idx]
        self.selected_drive = drv
        self.drive_name_var.set(drv.label)

        custom_state = "已配置 autorun.inf" if drv.has_custom_icon else "系统默认图标"
        self.detail_text_lbl.config(
            text=(
                f"盘符：{drv.letter}  （{drv.display_type}）\n"
                f"文件系统：{drv.fs_type}    状态：{custom_state}\n"
                f"存储空间：{drv.size_summary}"
            )
        )
        self._update_label_hint()

    def _update_label_hint(self) -> None:
        t = THEMES[self.theme_name]
        fs = self.selected_drive.fs_type if self.selected_drive else "NTFS"
        ok, msg = validate_volume_label(self.drive_name_var.get().strip(), fs)
        self.label_hint_var.set(msg)
        self.label_hint_lbl.config(fg=t["ok"] if ok else t["warn"])

    # ------------------------------------------------------------------
    # Image Import, Interactive Preview & Editor Dialog
    # ------------------------------------------------------------------

    def _draw_empty_preview(self) -> None:
        t = THEMES[self.theme_name]
        self.preview_canvas.delete("all")
        self.preview_canvas.create_text(
            self.PREVIEW_SIZE // 2,
            self.PREVIEW_SIZE // 2,
            text="144×144\n图标预览",
            fill=t["subtext"],
            font=self.font_small,
            justify=tk.CENTER,
        )

    def _choose_image(self) -> None:
        file_path = filedialog.askopenfilename(
            title="选择要设为 U 盘图标的图片",
            filetypes=SUPPORTED_IMAGE_FILETYPES,
        )
        if not file_path:
            return

        path = Path(file_path)
        try:
            rgba = load_source_rgba(path)
            orig_w, orig_h = rgba.size
        except Exception as exc:
            messagebox.showerror("无法读取图片", f"读取图片失败：\n{exc}")
            return

        self.source_image_path = path
        self.source_rgba = rgba
        self.transform = ImageTransform(corner_radius_pct=self.corner_radius_var.get())
        self._apply_fit_mode_preset(self.fit_mode_var.get())

        self.image_info_var.set(f"已导入：{path.name}（{orig_w}×{orig_h} → 256px 多分辨率 ICO）")
        self._rebuild_preview(fast=False)
        self.status_var.set(f"已加载 {path.name}：可直接拖拽预览图/滚轮缩放，或点击「编辑图像...」精细调整。")

    def _open_image_editor(self) -> None:
        if self.source_rgba is None:
            messagebox.showinfo("提示", "请先点击「导入图片...」选择一张图片后再进行编辑。")
            return
        ImageEditorDialog(
            parent=self.root,
            source_rgba=self.source_rgba,
            initial_transform=self.transform,
            theme_name=self.theme_name,
            on_confirm=self._on_editor_confirmed,
        )

    def _on_editor_confirmed(self, new_transform: ImageTransform) -> None:
        self.transform = new_transform
        self.corner_radius_var.set(new_transform.corner_radius_pct)
        self.radius_lbl.config(text=f"图标圆角比例：{new_transform.corner_radius_pct}%")
        self._sync_main_zoom_ui()
        if not new_transform.stretch and self.fit_mode_var.get() == "stretch":
            self.fit_mode_var.set("cover")
        self._rebuild_preview(fast=False)
        self.status_var.set("已应用图像编辑结果，可直接点击「应用图标与名称到 U 盘」。")

    def _apply_fit_mode_preset(self, mode: str) -> None:
        if self.source_rgba is None:
            return
        self.transform.offset_x = 0.0
        self.transform.offset_y = 0.0
        if mode == "stretch":
            self.transform.stretch = True
            self.transform.zoom = 1.0
        elif mode == "contain":
            oriented = apply_orientation(self.source_rgba, self.transform.rotation, self.transform.flip_h, self.transform.flip_v)
            self.transform.stretch = False
            self.transform.zoom = compute_contain_zoom(*oriented.size)
        else:
            self.transform.stretch = False
            self.transform.zoom = 1.0
        self._sync_main_zoom_ui()

    def _on_fit_mode_selected(self) -> None:
        if self.source_rgba is None:
            return
        self._apply_fit_mode_preset(self.fit_mode_var.get())
        self._rebuild_preview(fast=False)

    def _sync_main_zoom_ui(self) -> None:
        self._syncing_zoom = True
        pct = int(round(self.transform.zoom * 100))
        self.zoom_pct_var.set(pct)
        self.zoom_lbl.config(text=f"缩放比例：{pct}%")
        self._syncing_zoom = False

    def _on_main_zoom_change(self, val: str) -> None:
        if self._syncing_zoom or self.source_rgba is None:
            return
        self.transform.stretch = False
        if self.fit_mode_var.get() == "stretch":
            self.fit_mode_var.set("cover")
        self.transform.zoom = max(0.20, min(4.00, float(val) / 100.0))
        self.zoom_lbl.config(text=f"缩放比例：{int(round(self.transform.zoom * 100))}%")
        self._rebuild_preview(fast=True)

    def _on_radius_change(self, val: str) -> None:
        pct = int(float(val))
        self.transform.corner_radius_pct = pct
        self.radius_lbl.config(text=f"图标圆角比例：{pct}%")
        if self.source_rgba is not None:
            self._rebuild_preview(fast=True)

    def _on_preview_drag_start(self, event: tk.Event) -> None:
        if self.source_rgba is None:
            return
        self._drag_last = (event.x, event.y)

    def _on_preview_drag_move(self, event: tk.Event) -> None:
        if self.source_rgba is None or self._drag_last is None:
            return
        dx = event.x - self._drag_last[0]
        dy = event.y - self._drag_last[1]
        self._drag_last = (event.x, event.y)
        self.transform.stretch = False
        if self.fit_mode_var.get() == "stretch":
            self.fit_mode_var.set("cover")
        self.transform.offset_x += dx / float(self.PREVIEW_SIZE)
        self.transform.offset_y += dy / float(self.PREVIEW_SIZE)
        self._rebuild_preview(fast=True)

    def _on_preview_drag_end(self, _event: tk.Event) -> None:
        if self.source_rgba is None:
            return
        self._drag_last = None
        self._rebuild_preview(fast=False)

    def _on_preview_wheel(self, event: tk.Event) -> None:
        if self.source_rgba is None:
            return
        factor = 1.08 if event.delta > 0 else (1.0 / 1.08)
        self._step_preview_zoom(factor)

    def _step_preview_zoom(self, factor: float) -> None:
        if self.source_rgba is None:
            return
        self.transform.stretch = False
        if self.fit_mode_var.get() == "stretch":
            self.fit_mode_var.set("cover")
        self.transform.zoom = max(0.20, min(4.00, self.transform.zoom * factor))
        self._sync_main_zoom_ui()
        self._rebuild_preview(fast=False)

    def _rebuild_preview(self, fast: bool = False) -> None:
        if self.source_rgba is None:
            return
        try:
            master = render_transformed_icon(
                self.source_rgba,
                self.transform,
                canvas_size=256,
                fast_preview=fast,
            )
        except Exception as exc:
            messagebox.showerror("图像处理失败", f"转换图标预览时出错：\n{exc}")
            return

        self.processed_master = master
        preview_fg = master.resize(
            (self.PREVIEW_SIZE, self.PREVIEW_SIZE),
            Image.Resampling.BILINEAR if fast else Image.Resampling.LANCZOS,
        )
        composed = self._preview_checker.copy()
        composed.alpha_composite(preview_fg)

        preview_sm = master.resize((32, 32), Image.Resampling.LANCZOS)
        self._preview_photo_lg = ImageTk.PhotoImage(composed)
        self._preview_photo_sm = ImageTk.PhotoImage(preview_sm)

        self.preview_canvas.delete("all")
        self.preview_canvas.create_image(0, 0, anchor="nw", image=self._preview_photo_lg)
        self.preview_sm_lbl.config(image=self._preview_photo_sm, width=32)

    def _export_ico_only(self) -> None:
        if self.source_rgba is None:
            messagebox.showinfo("提示", "请先点击「导入图片...」选择一张图片。")
            return

        # Always render final high-quality LANCZOS master before saving
        master = render_transformed_icon(self.source_rgba, self.transform, canvas_size=256, fast_preview=False)
        self.processed_master = master

        default_name = (self.source_image_path.stem + ".ico") if self.source_image_path else "custom_icon.ico"
        save_path = filedialog.asksaveasfilename(
            title="导出多分辨率 Windows 图标",
            defaultextension=".ico",
            initialfile=default_name,
            filetypes=[("Windows 图标文件", "*.ico")],
        )
        if not save_path:
            return

        try:
            save_as_multi_res_ico(master, Path(save_path))
            self.status_var.set(f"已导出多分辨率 ICO 图标：{save_path}")
            messagebox.showinfo("导出成功", f"已成功生成包含 16~256px 多分辨率的图标文件：\n{save_path}")
        except Exception as exc:
            messagebox.showerror("导出失败", f"保存 ICO 文件失败：\n{exc}")

    # ------------------------------------------------------------------
    # Apply & Restore Operations
    # ------------------------------------------------------------------

    def _apply_changes(self) -> None:
        if not IS_WINDOWS:
            messagebox.showwarning("环境提示", "修改 U 盘图标与名称需要在 Windows 系统上运行。")
            return
        if not self.selected_drive:
            messagebox.showwarning("未选择 U 盘", "请先在左侧列表中选择目标 U 盘。")
            return

        drv = self.selected_drive
        drive_root = Path(drv.letter)
        new_label = self.drive_name_var.get().strip()
        want_icon = self.source_rgba is not None
        want_label_change = new_label != drv.label

        if not want_icon and not want_label_change:
            messagebox.showinfo("没有需要应用的更改", "请先导入自定义图片，或输入新的 U 盘名称。")
            return

        messages: List[str] = []
        icon_filename_to_write: Optional[str] = None

        if want_icon and self.source_rgba is not None:
            try:
                master = render_transformed_icon(self.source_rgba, self.transform, canvas_size=256, fast_preview=False)
                self.processed_master = master
                target_ico = drive_root / DEFAULT_ICON_FILENAME
                save_as_multi_res_ico(master, target_ico)
                icon_filename_to_write = DEFAULT_ICON_FILENAME
                messages.append(f"已写入多分辨率图标文件：{DEFAULT_ICON_FILENAME}")
            except PermissionError:
                messagebox.showerror("权限不足", "写入 U 盘根目录失败，请检查 U 盘是否开启写保护，或以管理员身份运行。")
                return
            except Exception as exc:
                messagebox.showerror("图标写入失败", f"保存图标到 U 盘时出错：\n{exc}")
                return
        else:
            icon_filename_to_write = parse_existing_autorun_icon(drive_root)

        if want_label_change:
            valid, hint = validate_volume_label(new_label, drv.fs_type)
            if valid:
                ok, res_msg = set_volume_label(drv.letter, new_label)
                if ok:
                    messages.append(f"卷标已修改为：{new_label or '（空）'}")
                else:
                    messages.append(f"卷标修改提示：{res_msg}")
            else:
                messages.append(f"提示：{hint}")

        if icon_filename_to_write or (want_label_change and new_label):
            try:
                write_autorun_inf(
                    drive_root=drive_root,
                    icon_filename=icon_filename_to_write,
                    label=new_label if new_label else None,
                    hide_files=self.hide_files_var.get(),
                )
                hide_tip = "（已设为隐藏+系统属性）" if self.hide_files_var.get() else ""
                messages.append(f"已更新 autorun.inf {hide_tip}")
            except Exception as exc:
                messagebox.showerror("配置文件写入失败", f"写入 autorun.inf 失败：\n{exc}")
                return

        notify_shell_refresh(drv.letter)
        self.refresh_drives()

        summary = "\n".join(f"• {m}" for m in messages)
        self.status_var.set("修改已应用！如资源管理器未立即刷新图标，请安全弹出并重新插拔 U 盘。")
        messagebox.showinfo(
            "应用成功",
            f"已完成对 {drv.letter} 的修改：\n\n{summary}\n\n"
            "提示：Windows 会缓存 U 盘图标，如果未立即显示新图标，安全弹出后重新插拔 U 盘即可生效。",
        )

    def _restore_default(self) -> None:
        if not IS_WINDOWS or not self.selected_drive:
            messagebox.showwarning("提示", "请先在 Windows 环境下选择目标 U 盘。")
            return

        drv = self.selected_drive
        confirm = messagebox.askyesno(
            "确认恢复默认图标",
            f"确定要移除 {drv.letter} 根目录下的自定义图标与 autorun.inf 配置吗？\n（不会影响 U 盘中的其他文件）",
        )
        if not confirm:
            return

        try:
            removed = restore_default_usb_icon(Path(drv.letter))
            notify_shell_refresh(drv.letter)
            self.refresh_drives()
            if removed:
                self.status_var.set(f"已移除 {', '.join(removed)}，重新插拔 U 盘后恢复默认图标。")
                messagebox.showinfo(
                    "恢复成功",
                    f"已清除以下文件：{', '.join(removed)}\n重新插拔 U 盘后即可恢复系统默认图标。",
                )
            else:
                self.status_var.set("该 U 盘未找到自定义图标配置文件。")
                messagebox.showinfo("提示", "该 U 盘根目录中未发现自定义图标配置文件。")
        except Exception as exc:
            messagebox.showerror("恢复失败", f"清理配置文件时出错：\n{exc}")


def main() -> None:
    enable_windows_dpi_awareness()
    root = tk.Tk()
    USBCustomizerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
