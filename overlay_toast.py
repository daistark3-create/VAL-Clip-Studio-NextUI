# -*- coding: utf-8 -*-
"""overlay_toast.py —— 显示器右上角游戏级悬浮提示弹窗（Next-UI 浅色/深色一致风格）。

设计特性：
- 纯 Win32 Layered Window (UpdateLayeredWindow) + Pillow 2x 超采样抗锯齿渲染：
  圆角平滑、真实柔和阴影、高分屏清晰，完美复刻 Next-UI 浅色默认与深色战术令牌。
- 严格设置 WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW：
  100% 鼠标穿透、绝不抢占游戏窗口焦点、不出现在任务栏或 Alt+Tab 中。
- 60fps 丝滑滑入/淡出动画，连续触发（例如刚开录又立刻关录）无缝衔接。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import queue
import threading
import time

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Win32 Constants
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0
BI_RGB = 0
SPI_GETWORKAREA = 0x0030
PM_REMOVE = 0x0001

# 64-bit safe types
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


def _setup_win32():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC

    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int

    user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
        wintypes.HDC, ctypes.POINTER(POINT), wintypes.COLORREF,
        ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
    ]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL

    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    user32.PeekMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    user32.SystemParametersInfoW.restype = wintypes.BOOL

    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC

    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP

    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ

    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    return user32, gdi32, kernel32


def _load_font(size_px: int, bold: bool = False):
    fonts_dir = r"C:\Windows\Fonts"
    cands = (
        ("msyhbd.ttc", "segoeuib.ttf", "simhei.ttf", "msyh.ttc")
        if bold else
        ("msyh.ttc", "segoeui.ttf", "simhei.ttf", "msyhbd.ttc")
    )
    for fn in cands:
        p = os.path.join(fonts_dir, fn)
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size_px)
            except Exception:
                continue
    return ImageFont.load_default()


def render_toast_image(
    kind: str = "start",
    title: str = "开始录制",
    subtitle: str = "快捷键 F8 可随时关闭",
    hotkey_label: str = "F8",
    theme: str = "light",
    scale: float = 1.0,
) -> Image.Image:
    """用 Pillow 2x 超采样绘制与 Next-UI 风格完全一致的右上角 HUD 悬浮卡片（RGBA）。"""
    ss = 2  # 2x supersampling
    s = max(1.0, float(scale)) * ss

    card_w = int(round(308 * s))
    card_h = int(round(74 * s))
    pad = int(round(18 * s))
    W = card_w + pad * 2
    H = card_h + pad * 2

    is_dark = str(theme).lower() == "dark"
    is_start = str(kind).lower() == "start"

    if is_dark:
        card_bg = (17, 24, 36, 246)          # --surface #111824
        border_col = (255, 255, 255, 36)
        shadow_col = (0, 0, 0, 128)
        title_col = (241, 245, 249, 255)     # --text #f1f5f9
        sub_col = (148, 163, 184, 255)       # --muted
        accent = (255, 70, 85, 255) if is_start else (94, 234, 212, 255)
        accent_soft = (46, 25, 38, 255) if is_start else (20, 48, 52, 255)
        accent_ring = (112, 42, 54, 255) if is_start else (42, 114, 112, 255)
        pill_bg = (54, 24, 36, 255) if is_start else (20, 52, 54, 255)
        pill_fg = (255, 112, 124, 255) if is_start else (94, 234, 212, 255)
        kbd_bg = (28, 38, 54, 255)
        kbd_border = (54, 68, 88, 255)
        kbd_fg = (203, 213, 225, 255)
    else:
        card_bg = (255, 255, 255, 248)       # --surface #ffffff
        border_col = (15, 23, 42, 28)
        shadow_col = (15, 23, 42, 42)
        title_col = (15, 23, 42, 255)        # --text #0f172a
        sub_col = (100, 116, 139, 255)       # --muted #64748b
        accent = (229, 72, 77, 255) if is_start else (13, 148, 136, 255)
        accent_soft = (253, 238, 239, 255) if is_start else (232, 248, 246, 255)
        accent_ring = (247, 206, 208, 255) if is_start else (186, 234, 228, 255)
        pill_bg = (253, 236, 237, 255) if is_start else (230, 247, 245, 255)
        pill_fg = (214, 48, 56, 255) if is_start else (13, 128, 118, 255)
        kbd_bg = (244, 246, 250, 255)
        kbd_border = (220, 226, 234, 255)
        kbd_fg = (51, 65, 85, 255)

    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    radius = int(round(16 * s))
    box = (pad, pad, pad + card_w, pad + card_h)

    # 1) Soft layered drop shadow
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh_d = ImageDraw.Draw(sh)
    dy = int(round(5 * s))
    sh_d.rounded_rectangle((box[0], box[1] + dy, box[2], box[3] + dy), radius=radius, fill=shadow_col)
    sh = sh.filter(ImageFilter.GaussianBlur(radius=int(round(7 * s))))
    img.alpha_composite(sh)

    # 2) Card surface + crisp border
    card = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(card)
    d.rounded_rectangle(box, radius=radius, fill=card_bg, outline=border_col, width=max(1, int(round(1.1 * s))))

    # Subtle ambient glow near the icon
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gx = box[0] + int(round(36 * s))
    gy = box[1] + card_h // 2
    gr = int(round(38 * s))
    gd.ellipse((gx - gr, gy - gr, gx + gr, gy + gr), fill=(accent[0], accent[1], accent[2], 24 if not is_dark else 34))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=int(round(14 * s))))
    # Clip glow inside card rounded rect
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    card.paste(Image.alpha_composite(card, glow), (0, 0), mask)
    d = ImageDraw.Draw(card)
    # Re-stroke border crisp on top
    d.rounded_rectangle(box, radius=radius, outline=border_col, width=max(1, int(round(1.1 * s))))

    # 3) Left accent vertical pill bar
    bar_x = box[0] + int(round(9 * s))
    bar_w = max(3, int(round(3.5 * s)))
    bar_pad_y = int(round(16 * s))
    d.rounded_rectangle(
        (bar_x, box[1] + bar_pad_y, bar_x + bar_w, box[3] - bar_pad_y),
        radius=bar_w,
        fill=accent,
    )

    # 4) Status squircle icon badge
    ico_size = int(round(38 * s))
    ico_x = bar_x + bar_w + int(round(11 * s))
    ico_y = box[1] + (card_h - ico_size) // 2
    ico_r = int(round(11 * s))
    d.rounded_rectangle(
        (ico_x, ico_y, ico_x + ico_size, ico_y + ico_size),
        radius=ico_r,
        fill=accent_soft,
        outline=accent_ring,
        width=max(1, int(round(1 * s))),
    )

    cx = ico_x + ico_size // 2
    cy = ico_y + ico_size // 2
    if is_start:
        # Pulsing REC rings + core dot (opaque blended ring to prevent alpha punch-through)
        r_out = int(round(10.5 * s))
        r_in = int(round(6.2 * s))
        ring_fill = (104, 34, 48, 255) if is_dark else (249, 198, 200, 255)
        d.ellipse((cx - r_out, cy - r_out, cx + r_out, cy + r_out), fill=ring_fill)
        d.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=accent)
        # Tiny glossy highlight
        hl_r = max(1, int(round(1.6 * s)))
        d.ellipse((cx - int(round(2.4 * s)), cy - int(round(2.4 * s)),
                   cx - int(round(2.4 * s)) + hl_r * 2, cy - int(round(2.4 * s)) + hl_r * 2),
                  fill=(255, 232, 234, 255))
    else:
        # Clean rounded stop square
        sq = int(round(6.5 * s))
        d.rounded_rectangle(
            (cx - sq, cy - sq, cx + sq, cy + sq),
            radius=max(2, int(round(3 * s))),
            fill=accent,
        )

    # 5) Title & Subtitle text
    tx = ico_x + ico_size + int(round(12 * s))
    f_title = _load_font(int(round(15.5 * s)), bold=True)
    f_sub = _load_font(int(round(11 * s)), bold=False)
    f_pill = _load_font(int(round(10 * s)), bold=True)

    title_y = box[1] + int(round(15 * s))
    sub_y = box[1] + int(round(42 * s))

    d.text((tx, title_y), title, font=f_title, fill=title_col)

    # Truncate subtitle cleanly if too wide
    max_sub_w = box[2] - int(round(16 * s)) - tx
    sub_text = subtitle or ""
    while len(sub_text) > 4:
        bb = d.textbbox((0, 0), sub_text, font=f_sub)
        if (bb[2] - bb[0]) <= max_sub_w:
            break
        sub_text = sub_text[:-2] + "…"
    if sub_text:
        d.text((tx, sub_y), sub_text, font=f_sub, fill=sub_col)

    # 6) Top-right status pill + hotkey tag
    pill_text = "REC" if is_start else "STOP"
    p_bb = d.textbbox((0, 0), pill_text, font=f_pill)
    pw = (p_bb[2] - p_bb[0]) + int(round(16 * s))
    ph = int(round(20 * s))
    px2 = box[2] - int(round(14 * s))
    px1 = px2 - pw
    py1 = box[1] + int(round(15 * s))
    d.rounded_rectangle((px1, py1, px2, py1 + ph), radius=ph // 2, fill=pill_bg)
    d.text((px1 + pw / 2, py1 + ph / 2), pill_text, font=f_pill, fill=pill_fg, anchor="mm")

    if hotkey_label:
        hk = str(hotkey_label).strip()
        k_bb = d.textbbox((0, 0), hk, font=f_pill)
        kw = (k_bb[2] - k_bb[0]) + int(round(12 * s))
        kx2 = px1 - int(round(6 * s))
        kx1 = kx2 - kw
        # Only draw hotkey pill if it does not collide with title
        t_bb = d.textbbox((tx, title_y), title, font=f_title)
        if kx1 > t_bb[2] + int(round(8 * s)):
            d.rounded_rectangle(
                (kx1, py1, kx2, py1 + ph),
                radius=int(round(6 * s)),
                fill=kbd_bg,
                outline=kbd_border,
                width=max(1, int(round(0.9 * s))),
            )
            d.text((kx1 + kw / 2, py1 + ph / 2), hk, font=f_pill, fill=kbd_fg, anchor="mm")

    img.alpha_composite(card)

    # Downsample 2x -> 1x for silky anti-aliasing
    final_w = int(round(W / ss))
    final_h = int(round(H / ss))
    return img.resize((final_w, final_h), Image.LANCZOS)


def _rgba_to_premul_bgra(img: Image.Image) -> bytes:
    """将 Pillow RGBA 图像转为 Windows UpdateLayeredWindow 所需的预乘 BGRA 字节流。"""
    rgba = img.convert("RGBA")
    try:
        import numpy as np
        arr = np.frombuffer(rgba.tobytes(), dtype=np.uint8).reshape((-1, 4))
        a = arr[:, 3:4].astype(np.uint16)
        out = np.empty_like(arr)
        out[:, 0] = (arr[:, 2].astype(np.uint16) * a[:, 0] // 255).astype(np.uint8)
        out[:, 1] = (arr[:, 1].astype(np.uint16) * a[:, 0] // 255).astype(np.uint8)
        out[:, 2] = (arr[:, 0].astype(np.uint16) * a[:, 0] // 255).astype(np.uint8)
        out[:, 3] = arr[:, 3]
        return out.tobytes()
    except Exception:
        raw = rgba.tobytes()
        out = bytearray(len(raw))
        for i in range(0, len(raw), 4):
            a = raw[i + 3]
            out[i] = (raw[i + 2] * a) // 255
            out[i + 1] = (raw[i + 1] * a) // 255
            out[i + 2] = (raw[i] * a) // 255
            out[i + 3] = a
        return bytes(out)


class OverlayToastManager:
    """屏幕右上角 HUD 悬浮弹窗控制器（单线程管理 Win32 Layered 窗口，绝对不抢焦点）。"""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._stop_ev = threading.Event()
        self._theme = "light"
        self._thread = threading.Thread(target=self._run, daemon=True, name="OverlayToastThread")
        self._thread.start()

    def set_theme(self, theme: str):
        self._theme = "dark" if str(theme).lower() == "dark" else "light"

    def show(
        self,
        kind: str = "start",
        title: str = "开始录制",
        subtitle: str = "",
        hotkey_label: str = "F8",
        theme: str | None = None,
        duration: float = 2.4,
    ):
        self._q.put({
            "kind": kind,
            "title": title,
            "subtitle": subtitle,
            "hotkey_label": hotkey_label,
            "theme": theme or self._theme,
            "duration": max(0.8, float(duration)),
        })

    def stop(self):
        self._stop_ev.set()
        self._q.put(None)

    def _run(self):
        try:
            user32, gdi32, kernel32 = _setup_win32()
        except Exception:
            return

        # Keep reference to WNDPROC so GC never collects it
        @WNDPROC
        def wnd_proc(hwnd, msg, wparam, lparam):
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"ValClipStudioNextOverlay_{os.getpid()}_{id(self)}"
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = wnd_proc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        ex_style = (
            WS_EX_LAYERED
            | WS_EX_TOPMOST
            | WS_EX_TOOLWINDOW
            | WS_EX_NOACTIVATE
            | WS_EX_TRANSPARENT
        )
        hwnd = user32.CreateWindowExW(
            ex_style, cls_name, "VAL Clip Studio HUD", WS_POPUP,
            0, 0, 10, 10, None, None, hinst, None,
        )
        if not hwnd:
            return

        def pump_msgs():
            m = wintypes.MSG()
            while user32.PeekMessageW(ctypes.byref(m), hwnd, 0, 0, PM_REMOVE):
                user32.TranslateMessage(ctypes.byref(m))
                user32.DispatchMessageW(ctypes.byref(m))

        def get_work_area():
            rc = RECT()
            if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rc), 0):
                if rc.right > rc.left and rc.bottom > rc.top:
                    return rc.left, rc.top, rc.right, rc.bottom
            return 0, 0, user32.GetSystemMetrics(0) or 1920, user32.GetSystemMetrics(1) or 1080

        def upload_frame(bgra_bytes: bytes, w: int, h: int, x: int, y: int, alpha: int):
            screen_dc = user32.GetDC(None)
            mem_dc = gdi32.CreateCompatibleDC(screen_dc)
            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
            if hbmp and bits.value:
                ctypes.memmove(bits.value, bgra_bytes, len(bgra_bytes))
                old = gdi32.SelectObject(mem_dc, hbmp)
                pt_dst = POINT(int(x), int(y))
                sz = SIZE(w, h)
                pt_src = POINT(0, 0)
                blend = BLENDFUNCTION(AC_SRC_OVER, 0, max(0, min(255, int(alpha))), AC_SRC_ALPHA)
                user32.UpdateLayeredWindow(
                    hwnd, screen_dc, ctypes.byref(pt_dst), ctypes.byref(sz),
                    mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), ULW_ALPHA,
                )
                gdi32.SelectObject(mem_dc, old)
                gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(None, screen_dc)

        def play_toast(req: dict):
            img = render_toast_image(
                kind=req["kind"],
                title=req["title"],
                subtitle=req["subtitle"],
                hotkey_label=req["hotkey_label"],
                theme=req["theme"],
                scale=1.0,
            )
            w, h = img.size
            bgra = _rgba_to_premul_bgra(img)
            _, top, right, _ = get_work_area()
            # Visual card has 18px shadow pad; anchor card cleanly 20px from top-right corner
            base_x = right - w - 6
            base_y = top + 6

            user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            user32.SetWindowPos(hwnd, HWND_TOPMOST, base_x, base_y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)

            # 1) Slide-in + Fade-in (~200ms)
            t0 = time.perf_counter()
            in_dur = 0.20
            while not self._stop_ev.is_set():
                if not self._q.empty():
                    return
                p = min(1.0, (time.perf_counter() - t0) / in_dur)
                ease = 1.0 - (1.0 - p) ** 3
                dx = int(round((1.0 - ease) * 22))
                upload_frame(bgra, w, h, base_x + dx, base_y, int(round(ease * 255)))
                pump_msgs()
                if p >= 1.0:
                    break
                time.sleep(0.016)

            # 2) Hold visible
            hold_end = time.perf_counter() + req["duration"]
            while not self._stop_ev.is_set() and time.perf_counter() < hold_end:
                if not self._q.empty():
                    return
                pump_msgs()
                time.sleep(0.04)

            # 3) Fade-out + gentle upward drift (~240ms)
            t1 = time.perf_counter()
            out_dur = 0.24
            while not self._stop_ev.is_set():
                if not self._q.empty():
                    return
                p = min(1.0, (time.perf_counter() - t1) / out_dur)
                ease = p * p
                dy = int(round(ease * -10))
                upload_frame(bgra, w, h, base_x, base_y + dy, int(round((1.0 - ease) * 255)))
                pump_msgs()
                if p >= 1.0:
                    break
                time.sleep(0.016)

            user32.ShowWindow(hwnd, SW_HIDE)

        try:
            while not self._stop_ev.is_set():
                pump_msgs()
                try:
                    req = self._q.get(timeout=0.15)
                except queue.Empty:
                    continue
                if req is None:
                    break
                # 如果连续触发多次，只展示最新一条
                while True:
                    try:
                        nxt = self._q.get_nowait()
                        if nxt is None:
                            req = None
                            break
                        req = nxt
                    except queue.Empty:
                        break
                if req is None:
                    break
                try:
                    play_toast(req)
                except Exception:
                    try:
                        user32.ShowWindow(hwnd, SW_HIDE)
                    except Exception:
                        pass
        finally:
            try:
                user32.DestroyWindow(hwnd)
            except Exception:
                pass
