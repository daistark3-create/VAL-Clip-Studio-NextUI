# -*- coding: utf-8 -*-
"""hotkeys.py —— Windows 全局热键管理器（支持游戏内一键开/停录与动态改键）。

说明：
- 使用 Win32 RegisterHotKey + MOD_NOREPEAT，游戏窗口全屏/无边框全屏时也能全局响应。
- 笔记本/紧凑配列键盘上的 Fn+8 会在硬件层直接发送标准 F8 (VK_F8)，因此绑定 F8 即可同时
  响应独立 F8 键与 Fn+8 组合。
- 为避免误抢游戏常用按键（如 QWER / WASD / 1-9），字母与数字键必须搭配 Ctrl 或 Alt；
  功能键 F1-F12、Insert、Pause、Home、End、PageUp、PageDown、小键盘数字键可单键绑定。
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import queue
import threading
import time

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
DEBOUNCE_SEC = 0.35

SPECIAL_VKS = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "PAUSE": 0x13,
    "SCROLLLOCK": 0x91,
    **{f"NUM{i}": 0x60 + i for i in range(10)},
}

ALNUM_VKS = {
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
}

DISPLAY_NAMES = {
    "INSERT": "Insert",
    "DELETE": "Delete",
    "HOME": "Home",
    "END": "End",
    "PAGEUP": "PageUp",
    "PAGEDOWN": "PageDown",
    "PAUSE": "Pause",
    "SCROLLLOCK": "ScrollLock",
    **{f"NUM{i}": f"Num{i}" for i in range(10)},
}

PRESET_HOTKEYS = ["F8", "F7", "F10", "F6", "Alt+F8", "Ctrl+Shift+R", "Ctrl+F8"]


def parse_hotkey(spec: str):
    """解析快捷键字符串，返回 (canonical_str, mods_int, vk_int) 或抛出 ValueError。"""
    raw = (spec or "").strip()
    if not raw:
        raise ValueError("快捷键不能为空")

    parts = [p.strip() for p in raw.split("+") if p.strip()]
    if not parts:
        raise ValueError("快捷键格式无效")

    mods = 0
    mod_names = []
    key_token = None

    for part in parts:
        up = part.upper()
        if up in ("CTRL", "CONTROL"):
            if not (mods & MOD_CONTROL):
                mods |= MOD_CONTROL
                mod_names.append("Ctrl")
        elif up == "ALT":
            if not (mods & MOD_ALT):
                mods |= MOD_ALT
                mod_names.append("Alt")
        elif up == "SHIFT":
            if not (mods & MOD_SHIFT):
                mods |= MOD_SHIFT
                mod_names.append("Shift")
        else:
            if key_token is not None:
                raise ValueError(f"不支持同时包含多个主键：{raw}")
            key_token = up

    if not key_token:
        raise ValueError("请按下具体主键（如 F8、F7 或 Ctrl+Shift+R）")

    # 兼容浏览器 event.code 风格（如 KeyR / Digit8 / Numpad8）
    if key_token.startswith("KEY") and len(key_token) == 4:
        key_token = key_token[3:]
    elif key_token.startswith("DIGIT") and len(key_token) == 6:
        key_token = key_token[5:]
    elif key_token.startswith("NUMPAD") and len(key_token) == 7:
        key_token = "NUM" + key_token[6:]

    if key_token in SPECIAL_VKS:
        vk = SPECIAL_VKS[key_token]
        key_disp = DISPLAY_NAMES.get(key_token, key_token)
    elif key_token in ALNUM_VKS:
        if not (mods & (MOD_CONTROL | MOD_ALT)):
            raise ValueError("字母/数字键需搭配 Ctrl 或 Alt（防止与游戏按键冲突）")
        vk = ALNUM_VKS[key_token]
        key_disp = key_token
    else:
        raise ValueError(f"暂不支持按键：{key_token}（推荐使用 F1–F12 或 Ctrl/Alt 组合键）")

    # 统一修饰键显示顺序：Ctrl + Alt + Shift + Key
    ordered_mods = []
    if mods & MOD_CONTROL:
        ordered_mods.append("Ctrl")
    if mods & MOD_ALT:
        ordered_mods.append("Alt")
    if mods & MOD_SHIFT:
        ordered_mods.append("Shift")
    canonical = "+".join(ordered_mods + [key_disp])
    return canonical, mods | MOD_NOREPEAT, vk


class GlobalHotkeyManager(threading.Thread):
    """独立消息循环线程：统一管理多组全局热键，支持运行中动态改键与状态查询。"""

    def __init__(self, on_trigger, initial_bindings: dict[str, str] | None = None):
        super().__init__(daemon=True, name="GlobalHotkeyManager")
        self.on_trigger = on_trigger
        self._stop_ev = threading.Event()
        self._cmd_q: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._status: dict[str, dict] = {}
        self._ready = threading.Event()
        self._initial = dict(initial_bindings or {})

    def get_status(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._status.items()}

    def update_bindings(self, bindings: dict[str, str], timeout: float = 2.0) -> dict[str, dict]:
        """线程安全更新热键绑定，返回每个 action 的注册结果。"""
        done = threading.Event()
        res_box = {}
        self._cmd_q.put(("update", dict(bindings), done, res_box))
        done.wait(timeout)
        return res_box.get("status", self.get_status())

    def stop(self):
        self._stop_ev.set()

    def run(self):
        user32 = ctypes.windll.user32
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        id_to_action: dict[int, str] = {}
        # 双引擎兜底：RegisterHotKey (WM_HOTKEY) + GetAsyncKeyState 硬件状态轮询（防游戏吞 WM_HOTKEY，无注入无钩子）
        poll_specs: dict[str, tuple[int, int]] = {}
        prev_down: dict[str, bool] = {}
        last_fired: dict[str, float] = {}
        next_id = 100

        def emit_action(action: str):
            now = time.monotonic()
            if now - last_fired.get(action, 0.0) < DEBOUNCE_SEC:
                return
            last_fired[action] = now
            if self.on_trigger:
                try:
                    self.on_trigger(action)
                except Exception:
                    pass

        def apply_bindings(bindings: dict[str, str]):
            nonlocal next_id
            # 先注销旧热键
            for hk_id in list(id_to_action.keys()):
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            id_to_action.clear()
            poll_specs.clear()
            prev_down.clear()

            status: dict[str, dict] = {}
            seen_specs: dict[tuple[int, int], str] = {}

            for action, raw_spec in bindings.items():
                if not raw_spec:
                    status[action] = {"spec": "", "ok": False, "error": "未绑定"}
                    continue
                try:
                    canonical, mods, vk = parse_hotkey(raw_spec)
                except ValueError as exc:
                    status[action] = {"spec": str(raw_spec), "ok": False, "error": str(exc)}
                    continue
                sig = (mods, vk)
                if sig in seen_specs:
                    status[action] = {
                        "spec": canonical,
                        "ok": False,
                        "error": f"与 {seen_specs[sig]} 热键冲突",
                    }
                    continue
                hk_id = next_id
                next_id += 1
                ok = bool(user32.RegisterHotKey(None, hk_id, mods, vk))
                if ok:
                    id_to_action[hk_id] = action
                    seen_specs[sig] = action
                    poll_specs[action] = (mods & ~MOD_NOREPEAT, vk)
                    prev_down[action] = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                    status[action] = {"spec": canonical, "ok": True, "error": ""}
                else:
                    status[action] = {
                        "spec": canonical,
                        "ok": False,
                        "error": f"{canonical} 已被其他软件占用",
                    }

            with self._lock:
                self._status = status
            return status

        if self._initial:
            apply_bindings(self._initial)
        self._ready.set()

        msg = wintypes.MSG()
        try:
            while not self._stop_ev.is_set():
                # 处理动态改键请求
                while True:
                    try:
                        cmd, payload, done, res_box = self._cmd_q.get_nowait()
                    except queue.Empty:
                        break
                    if cmd == "update":
                        res_box["status"] = apply_bindings(payload)
                        done.set()

                # 引擎 1：消费所有待处理 WM_HOTKEY 消息
                while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == WM_HOTKEY:
                        action = id_to_action.get(int(msg.wParam))
                        if action:
                            emit_action(action)

                # 引擎 2：GetAsyncKeyState 硬件状态兜底轮询（适配拦截 WM_HOTKEY 的全屏游戏）
                if poll_specs:
                    cur_ctrl = bool(user32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
                    cur_alt = bool(user32.GetAsyncKeyState(VK_MENU) & 0x8000)
                    cur_shift = bool(user32.GetAsyncKeyState(VK_SHIFT) & 0x8000)
                    for action, (req_mods, vk) in list(poll_specs.items()):
                        down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                        was_down = prev_down.get(action, False)
                        prev_down[action] = down
                        if down and not was_down:
                            if (
                                cur_ctrl == bool(req_mods & MOD_CONTROL)
                                and cur_alt == bool(req_mods & MOD_ALT)
                                and cur_shift == bool(req_mods & MOD_SHIFT)
                            ):
                                emit_action(action)

                time.sleep(0.02)
        finally:
            for hk_id in list(id_to_action.keys()):
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
