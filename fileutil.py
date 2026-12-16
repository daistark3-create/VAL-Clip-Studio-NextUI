# -*- coding: utf-8 -*-
"""fileutil.py —— 文件属性小工具（隐藏附属文件等）。"""
from __future__ import annotations

import os

FILE_ATTRIBUTE_HIDDEN = 0x2


def hide(path: str) -> bool:
    """给文件加"隐藏"属性（保留原有属性）。"""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        attrs = k32.GetFileAttributesW(str(path))
        if attrs == -1 or attrs & FILE_ATTRIBUTE_HIDDEN:
            return True
        return bool(k32.SetFileAttributesW(str(path), attrs | FILE_ATTRIBUTE_HIDDEN))
    except Exception:
        return False


def hide_sidecar(path: str) -> bool:
    """录像的附属 JSON（*.mp4.json / *.clips.json）设为隐藏。"""
    if not path:
        return False
    p = str(path).lower()
    if p.endswith(".mp4.json") or p.endswith(".clips.json"):
        return hide(path)
    return False
