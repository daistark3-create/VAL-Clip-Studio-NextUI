# -*- coding: utf-8 -*-
"""tray.py —— Win32 托盘图标（不依赖第三方库，纯 ctypes）。

用法：
    t = TrayIcon("Valorant Clip Studio", r"...\\app.ico",
                 on_open=lambda: ..., on_quit=lambda: ...)
    t.start()      # 内部线程跑消息循环
    t.stop()
"""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes as wt

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32

WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_TRAY_SHOW = WM_USER + 21
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4

WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

MF_STRING = 0x0000
TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_RETURNCMD = 0x0100

ID_OPEN = 1001
ID_QUIT = 1002
ID_SHOW_OBS = 1003

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
LRESULT = ctypes.c_ssize_t


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
    ]


# ---- 显式声明参数类型，避免 64 位句柄被当成 32 位 int ----
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user32.CreateWindowExW.restype = wt.HWND
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT,
                              ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.LoadIconW.argtypes = [wt.HINSTANCE, wt.LPCWSTR]
user32.LoadIconW.restype = wt.HICON
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.AppendMenuW.restype = wt.BOOL
user32.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, wt.HWND, wt.LPVOID]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyIcon.argtypes = [wt.HICON]
shell32.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wt.BOOL
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE


class TrayIcon(threading.Thread):
    def __init__(self, tooltip, icon_path, on_open=None, on_quit=None, on_show_obs=None,
                 class_name="ValorantClipStudioTray"):
        super().__init__(daemon=True)
        self.tooltip = tooltip
        self.icon_path = icon_path
        self.on_open = on_open
        self.on_quit = on_quit
        self.on_show_obs = on_show_obs
        self.class_name = class_name or "ValorantClipStudioTray"
        self.hwnd = None
        self.hicon = None
        self._nid = None
        self.ok = False
        self._ready = threading.Event()
        self._wndproc_ref = None

    def _dispatch(self, fn):
        if fn:
            threading.Thread(target=fn, daemon=True).start()

    # ---- 内部 ----
    def _load_icon(self):
        LR_LOADFROMFILE, IMAGE_ICON = 0x10, 1
        h = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
        if not h:
            h = user32.LoadIconW(None, ctypes.cast(32512, wt.LPCWSTR))  # IDI_APPLICATION
        return h

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._dispatch(self.on_open)
                elif lparam == WM_RBUTTONUP:
                    self._popup(hwnd)
                return 0
            if msg == WM_TRAY_SHOW:
                self._dispatch(self.on_open)
                return 0
            if msg == WM_COMMAND:
                cmd = int(wparam) & 0xFFFF
                if cmd == ID_OPEN:
                    self._dispatch(self.on_open)
                elif cmd == ID_QUIT:
                    self._dispatch(self.on_quit)
                elif cmd == ID_SHOW_OBS:
                    self._dispatch(self.on_show_obs)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                if self._nid is not None:
                    try:
                        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                    except Exception:
                        pass
                    self._nid = None
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup(self, hwnd):
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, ID_OPEN, "打开主界面")
        if self.on_show_obs:
            user32.AppendMenuW(menu, MF_STRING, ID_SHOW_OBS, "显示 OBS 窗口")
        user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "退出程序")
        pt = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(hwnd)
        cmd = user32.TrackPopupMenu(
            menu, TPM_LEFTALIGN | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN | TPM_RETURNCMD,
            pt.x, pt.y, 0, hwnd, None)
        user32.PostMessageW(hwnd, 0, 0, 0)
        user32.DestroyMenu(menu)
        if cmd == ID_OPEN:
            self._dispatch(self.on_open)
        elif cmd == ID_QUIT:
            self._dispatch(self.on_quit)
        elif cmd == ID_SHOW_OBS:
            self._dispatch(self.on_show_obs)

    def stop(self):
        try:
            if self._nid is not None:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                self._nid = None
            if self.hwnd:
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    # ---- 线程入口 ----
    def run(self):
        try:
            hinst = kernel32.GetModuleHandleW(None)
            cls_name = self.class_name
            self._wndproc_ref = WNDPROC(self._wndproc)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            user32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = user32.CreateWindowExW(0, cls_name, "tray", 0, 0, 0, 0, 0,
                                               None, None, hinst, None)
            if not self.hwnd:
                self._ready.set()
                return
            # 管理员模式运行时允许普通权限进程发送 WM_TRAY_SHOW 唤醒主窗口（绕开 UIPI 拦截）
            try:
                user32.ChangeWindowMessageFilterEx.argtypes = [wt.HWND, wt.UINT, wt.DWORD, ctypes.c_void_p]
                user32.ChangeWindowMessageFilterEx.restype = wt.BOOL
                user32.ChangeWindowMessageFilterEx(self.hwnd, WM_TRAY_SHOW, 1, None)  # MSGFLT_ALLOW = 1
            except Exception:
                pass
            self.hicon = self._load_icon()

            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = self.hicon
            nid.szTip = (self.tooltip or "")[:127]
            added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
            self.ok = added
            if added:
                self._nid = nid
            self._ready.set()

            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            self._ready.set()
