# -*- coding: utf-8 -*-
"""agent_icons.py —— 英雄头像资源（透明背景 PNG，96×96）。

头像来自 valorant-api.com 的官方素材（displayicon.png，带透明通道），
已按中文英雄名保存到 assets/agents/<英雄名>.png。
查找时对文件名做非法字符替换（如 K/O → K_O）。
"""
from __future__ import annotations

import os
import re

BASE = os.path.dirname(os.path.abspath(__file__))
ICON_DIR = os.path.join(BASE, "assets", "agents")


def sanitize(name: str) -> str:
    """把英雄名换成合法文件名（与抓取时保持一致）。"""
    return re.sub(r'[\\/:*?"<>|]', "_", (name or "").strip())


def icon_path(name):
    """按英雄名找本地头像；没有返回 None。"""
    key = sanitize(name)
    if not key:
        return None
    path = os.path.join(ICON_DIR, f"{key}.png")
    return path if os.path.exists(path) else None


def available():
    """已缓存的英雄名列表。"""
    if not os.path.isdir(ICON_DIR):
        return []
    return sorted(os.path.splitext(f)[0] for f in os.listdir(ICON_DIR) if f.lower().endswith(".png"))
