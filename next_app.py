# -*- coding: utf-8 -*-
"""next_app.py —— Valorant Clip Studio Next-UI 桌面版主程序。

后端 100% 复用最新修复版核心模块（obs_control / wegame_client / ocr_engine /
match_watch / killfeed / keyframes / agent_icons / fileutil / tray / ValorantClipStudio），
前端通过本地 HTTP + Byte-Range 媒体服务驱动现代化浅色默认/一键深色 Web UI，
并以 Windows 原生 Edge App 模式（零 Electron 体积膨胀）呈现桌面窗口。
"""
from __future__ import annotations

import base64
import ctypes
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape as _xml_escape

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import agent_icons
import fileutil
import hotkeys
import keyframes
import killfeed
import match_watch
import obs_control
import ocr_engine
import overlay_toast
import sound_cue
import tray
import updater
import ValorantClipStudio as vcs
import wegame_client

# ---- 本目录独立运行（随包内置 Python / OBS / FFmpeg，数据全存本机） ----
VIDEO_DIR = os.path.join(BASE, "录像")
CLIP_DIR = os.path.join(BASE, "剪辑")
LOG_DIR = os.path.join(BASE, "_logs")
WEB_DIR = os.path.join(BASE, "web_ui")
CONFIG_PATH = os.path.join(BASE, "config.json")
STATS_PATH = os.path.join(BASE, "stats.json")
AUTH_PATH = os.path.join(BASE, "_wegame_auth.json")

FFMPEG = os.path.join(BASE, "ffmpeg.exe")
OBS_DIR = os.path.join(BASE, "tools", "obs")

# 同步路径到复用模块（仅影响当前进程内存）
vcs.BASE = BASE
vcs.VIDEO_DIR = VIDEO_DIR
vcs.CLIP_DIR = CLIP_DIR
vcs.FFMPEG = FFMPEG
vcs.CONFIG = CONFIG_PATH
vcs.STATS = STATS_PATH
obs_control.OBS_DIR = OBS_DIR
obs_control.OBS_EXE = os.path.join(OBS_DIR, "bin", "64bit", "obs64.exe")
wegame_client.BASE_DIR = BASE
wegame_client.AUTH_PATH = AUTH_PATH
agent_icons.BASE = BASE
agent_icons.ICON_DIR = os.path.join(BASE, "assets", "agents")

CREATE_NO_WINDOW = 0x08000000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
MEDIA_OPEN_RANGE_MAX = 4 * 1024 * 1024  # 4 MB：限制开放 Range 单次推送，避免拖拽/加载 10GB+ 视频撑爆线程与磁盘 IO
MEDIA_SOCKET_TIMEOUT = 15.0
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ValorantClipStudioNextUI"

# 排除团队死斗专属地图（与 stats_ui 一致，地图分析展示标准竞技图）
TDM_MAP_IDS = {
    "690b3ed2-4dff-945b-8223-6da834e30d24",  # 商街
    "12452a9d-48c3-0b02-e7eb-0381c3520404",  # 古城
    "2c09d728-42d5-30d8-43dc-96a05cc7ee9d",  # 渔市
    "d6336a5a-428f-c591-98db-c8a291159134",  # 乱次元
    "de28aa9b-4cbe-1003-320e-6cb3ec309557",  # 小镇
}


AUTOSTART_TASK_NAME = "VALClipStudioNextUI_Autostart"
_AUTOSTART_CACHE = {"ts": 0.0, "enabled": False, "admin": False, "refreshing": False}
_AUTOSTART_LOCK = threading.Lock()


def _reg_autostart_exists() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def _remove_reg_autostart():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass
    except OSError:
        pass


def _task_autostart_exists() -> bool:
    try:
        r = subprocess.run(
            ["schtasks", "/Query", "/TN", AUTOSTART_TASK_NAME],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=4,
        )
        return r.returncode == 0
    except Exception:
        return False


def _delete_task_autostart() -> bool:
    try:
        r = subprocess.run(
            ["schtasks", "/Delete", "/TN", AUTOSTART_TASK_NAME, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
            timeout=6,
        )
        return r.returncode == 0
    except Exception:
        return False


def _create_admin_autostart_task() -> tuple[bool, str]:
    """创建 Windows 最高权限登录计划任务（开机自动管理员静默进托盘，免弹 UAC）。"""
    py_exe = os.path.join(BASE, "python", "pythonw.exe")
    if not os.path.isfile(py_exe):
        py_exe = sys.executable
    script = os.path.join(BASE, "next_app.py")
    args = f'"{script}" --tray'
    dom = os.environ.get("USERDOMAIN") or os.environ.get("COMPUTERNAME") or ""
    usr = os.environ.get("USERNAME") or ""
    user_id = f"{dom}\\{usr}" if dom and usr else usr
    uid_xml = f"<UserId>{_xml_escape(user_id)}</UserId>" if user_id else ""
    xml_text = f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>VAL Clip Studio NextUI 最高权限开机自启（静默托盘，免 UAC）</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      {uid_xml}
      <Delay>PT3S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      {uid_xml}
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>false</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{_xml_escape(py_exe)}</Command>
      <Arguments>{_xml_escape(args)}</Arguments>
      <WorkingDirectory>{_xml_escape(BASE)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="vcs_autostart_", suffix=".xml")
        os.close(fd)
        with open(tmp_path, "w", encoding="utf-16") as f:
            f.write(xml_text)
        r = subprocess.run(
            ["schtasks", "/Create", "/TN", AUTOSTART_TASK_NAME, "/XML", tmp_path, "/F"],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            timeout=10,
        )
        if r.returncode == 0:
            return True, ""
        err = (r.stderr or r.stdout or b"").decode("gbk", errors="ignore").strip()
        return False, err or f"schtasks 退出码 {r.returncode}"
    except Exception as exc:
        return False, str(exc)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _refresh_autostart_cache_sync() -> tuple[bool, bool]:
    task_ok = _task_autostart_exists()
    reg_ok = _reg_autostart_exists()
    enabled = bool(task_ok or reg_ok)
    admin_task = bool(task_ok)
    now = time.monotonic()
    with _AUTOSTART_LOCK:
        _AUTOSTART_CACHE.update({"ts": now, "enabled": enabled, "admin": admin_task, "refreshing": False})
    return enabled, admin_task


def get_next_autostart_status(force: bool = False, non_blocking: bool = False) -> tuple[bool, bool]:
    """返回 (enabled, is_admin_task)，带 30 秒缓存；non_blocking=True 时绝不在请求线程里同步拉起 schtasks。"""
    now = time.monotonic()
    with _AUTOSTART_LOCK:
        ts = _AUTOSTART_CACHE["ts"]
        enabled = _AUTOSTART_CACHE["enabled"]
        admin_task = _AUTOSTART_CACHE["admin"]
        fresh = (ts > 0.0) and ((now - ts) < 30.0)
        if not force and fresh:
            return enabled, admin_task
        if non_blocking and not force:
            if not _AUTOSTART_CACHE["refreshing"]:
                _AUTOSTART_CACHE["refreshing"] = True
                threading.Thread(target=_refresh_autostart_cache_sync, daemon=True).start()
            return enabled, admin_task
    return _refresh_autostart_cache_sync()


def next_autostart_enabled():
    enabled, _ = get_next_autostart_status()
    return enabled


def set_next_autostart(enable):
    import winreg
    if enable:
        if is_admin():
            ok, err = _create_admin_autostart_task()
            if ok:
                _remove_reg_autostart()
                get_next_autostart_status(force=True)
                return {"enabled": True, "admin": True}
            raise RuntimeError(f"创建最高权限计划任务失败：{err}")
        # 普通权限下无法直接创建 HighestAvailable 计划任务，回退注册表并等待提权后自动迁移
        bat = os.path.join(BASE, "启动NextUI.bat")
        cmd = f'"{bat}"'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, cmd)
        get_next_autostart_status(force=True)
        return {"enabled": True, "admin": False}
    else:
        _remove_reg_autostart()
        if _task_autostart_exists():
            if not _delete_task_autostart() and not is_admin():
                raise RuntimeError("关闭最高权限开机自启需要先「以管理员重启」后再关闭")
        get_next_autostart_status(force=True)
        return {"enabled": False, "admin": False}


def migrate_autostart_to_admin_if_needed() -> bool:
    """当以管理员身份启动且存在旧版普通权限注册表自启项时，自动无感升级为最高权限计划任务。"""
    if not is_admin():
        return False
    if _reg_autostart_exists():
        ok, _ = _create_admin_autostart_task()
        if ok:
            _remove_reg_autostart()
            get_next_autostart_status(force=True)
            return True
    return False


def _safe_filename(name: str) -> str:
    base = os.path.basename((name or "").strip())
    if not base or base in (".", "..") or "/" in base or "\\" in base:
        return ""
    return base


def _load_wegame_tables():
    agents_map = {}
    map_table = {}
    try:
        ap = os.path.join(BASE, "assets", "wegame", "agents.json")
        with open(ap, "r", encoding="utf-8") as f:
            for item in json.load(f).get("data", []):
                uid = str(item.get("uuid") or "").lower()
                nm = item.get("displayName") or ""
                if uid and nm:
                    agents_map[uid] = nm
    except Exception:
        pass
    try:
        mp = os.path.join(BASE, "assets", "wegame", "maps.json")
        with open(mp, "r", encoding="utf-8") as f:
            for m in json.load(f).get("data", []):
                parts = [p for p in (m.get("mapUrl") or "").split("/")
                         if p and p.lower() not in ("game", "maps")]
                info = {
                    "name": m.get("displayName", ""),
                    "uuid": m.get("uuid", ""),
                    "icon": m.get("listViewIcon") or m.get("displayIcon") or m.get("splash") or "",
                }
                for key in (parts[-1] if parts else "", parts[-2] if len(parts) > 1 else ""):
                    if key:
                        map_table.setdefault(key.lower(), info)
                if info["name"]:
                    map_table.setdefault(info["name"].lower(), info)
    except Exception:
        pass
    return agents_map, map_table


def _build_roster(players, agents_map, subject):
    roster = []
    for p in players:
        ph = float(p.get("totalHeadshots") or 0)
        pb = float(p.get("totalBodyshots") or 0)
        pl = float(p.get("totalLegshots") or 0)
        ptot = ph + pb + pl
        pdmg = float(p.get("totalDamage") or 0)
        prd = int(p.get("statsRoundsPlayed") or 0) or 0
        roster.append({
            "name": p.get("name") or "",
            "uid": p.get("subject") or "",
            "agent": agents_map.get(str(p.get("characterId", "")).lower(), ""),
            "team": p.get("teamId") or "",
            "k": int(p.get("statsKills") or 0),
            "d": int(p.get("statsDeaths") or 0),
            "a": int(p.get("statsAssists") or 0),
            "hs": round(ph / ptot * 100, 1) if ptot else "",
            "adr": round(pdmg / prd) if (pdmg and prd >= 5) else "",
            "score": int(round(float(p.get("performanceScore") or 0))),
            "is_me": str(p.get("subject")) == subject,
        })
    return roster


def _battle_to_stat(battle, detail_raw, agents_map, map_table):
    detail = (detail_raw or {}).get("battle_detail") or {}
    players = detail.get("players") or []
    subject = str(battle.get("subject") or "")
    me = next((p for p in players if str(p.get("subject")) == subject), {})

    def g(src, *keys, default=""):
        for k in keys:
            if isinstance(src, dict) and src.get(k) not in (None, ""):
                return src[k]
        return default

    k = int(g(me, "statsKills") or g(battle, "statsKills", default=0) or 0)
    d = int(g(me, "statsDeaths") or g(battle, "statsDeaths", default=0) or 0)
    a = int(g(me, "statsAssists") or g(battle, "statsAssists", default=0) or 0)

    heads = float(g(me, "totalHeadshots", default=0) or 0)
    body = float(g(me, "totalBodyshots", default=0) or 0)
    legs = float(g(me, "totalLegshots", default=0) or 0)
    hs = round(heads / (heads + body + legs) * 100, 1) if (heads + body + legs) else ""

    damage = float(g(me, "totalDamage", default=0) or 0)
    rounds = int(g(me, "statsRoundsPlayed") or g(battle, "statsRoundsPlayed") or g(battle, "roundsPlayed") or 0)
    adr = round(damage / rounds) if (damage and rounds >= 5) else ""

    tstr = str(g(battle, "dtEventTime", default="")).strip()
    if tstr:
        t = tstr[:16]
    else:
        try:
            ms = int(g(battle, "gameStartMillis", default=0) or 0)
            t = time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))
        except Exception:
            t = time.strftime("%Y-%m-%d %H:%M")

    agent = agents_map.get(str(battle.get("characterId", "")).lower(), "")
    map_path = str(battle.get("mapId") or g(detail.get("playerGameView") or {}, "mapId", default=""))
    parts = [p for p in map_path.split("/") if p]
    map_info = {}
    for key in ((parts[-1] if parts else ""), (parts[-2] if len(parts) > 1 else "")):
        if key and key.lower() in map_table:
            map_info = map_table[key.lower()]
            break
    map_name = map_info.get("name") or (parts[-1] if parts else "")
    map_id = map_info.get("uuid") or ""
    map_icon = map_info.get("icon") or ""

    roster = _build_roster(players, agents_map, subject)
    score_raw = g(me, "performanceScore", default="")
    if score_raw in ("", None):
        score_raw = g(battle, "performanceScore", default="")
    try:
        score = int(round(float(score_raw)))
    except Exception:
        score = 0
    if score <= 0:
        score = ""

    won = str(g(battle, "wonMatch", default="")) in ("1", "True", "true")
    rw = int(g(battle, "roundsWon", default=0) or 0)
    played = int(g(battle, "roundsPlayed", default=0) or g(me, "statsRoundsPlayed", default=0) or 0)
    rl = max(0, played - rw) if played and rw else int(g(battle, "roundsLost", default=0) or 0)
    queue = str(g(battle, "queueId", default=""))
    mode = {
        "competitive": "竞技", "unrated": "普通", "deathmatch": "死斗",
        "hurm": "团队乱斗", "swiftplay": "极速", "spikerush": "速攻",
        "ggteam": "超激进", "onefa": "一对一", "newmap": "新地图",
    }.get(queue, queue)
    team_mode = queue in ("competitive", "unrated", "swiftplay", "spikerush", "ggteam")

    return {
        "time": t,
        "agent": agent,
        "k": k, "d": d, "a": a,
        "hs": hs, "adr": adr,
        "kda": round((k + a) / max(1, d), 2),
        "kd": round(k / max(1, d), 2),
        "fb": g(me, "firstKillCount", default=""),
        "fd": g(me, "firstDeathCount", default=""),
        "score": score,
        "map": map_name,
        "map_id": map_id,
        "map_icon": map_icon,
        "mode": mode,
        "result": ("胜利" if won else "失败") if team_mode else "",
        "score_line": f"{rw}/{rl}" if (team_mode and (rw or rl)) else "",
        "rounds": rounds,
        "queue": queue,
        "match_id": battle.get("apEventId") or "",
        "players": roster,
        "subject": subject,
        "source": "wegame",
    }


def _build_demo_matches():
    """高质量内置演示对局（全部使用本地真实特工名和真实高清地图 UUID，仅内存展示不落盘）。"""
    templates = [
        ("隐世修所", "2bee0dc9-4ffe-519b-1cbd-7fbe763a6047", "捷风", "竞技", "胜利", "13/9", 22, 24, 15, 5, 31.4, 189, 4, 2, 368),
        ("莲华古城", "2fe4ed3a-450a-948b-6d6b-e89a78e680a9", "暮蝶", "竞技", "胜利", "13/10", 23, 27, 17, 6, 34.2, 204, 3, 2, 412),
        ("霓虹町", "d960549e-485c-e861-8d71-aa9d1aed12a2", "雷兹", "竞技", "胜利", "13/8", 21, 21, 14, 7, 24.8, 178, 3, 1, 342),
        ("幽邃地窟", "224b0a95-48b9-f703-1bd8-67aca101a61f", "幽影", "竞技", "失败", "11/13", 24, 17, 18, 9, 28.6, 146, 1, 3, 279),
        ("源工重镇", "2c9d57ec-4431-9c5e-2939-8f9ef6dd5cba", "猎枭", "普通", "胜利", "13/7", 20, 19, 11, 8, 26.5, 165, 2, 1, 336),
        ("日落之城", "92584fbe-486a-b1b2-9faa-39b0f486b498", "芮娜", "竞技", "胜利", "13/11", 24, 25, 16, 4, 32.1, 192, 5, 2, 384),
        ("森寒冬港", "e2ad5c54-4114-a870-9641-8ea21279579a", "奇乐", "竞技", "失败", "9/13", 22, 15, 16, 5, 23.0, 134, 1, 2, 258),
        ("深海明珠", "fd267378-4d1d-484f-ff52-77821ed10dc2", "尚勃勒", "极速", "胜利", "5/3", 8, 11, 5, 2, 38.5, 198, 2, 1, 351),
        ("裂变峡谷", "b529448b-4d60-346e-e89e-00a4c527a405", "夜露", "竞技", "失败", "10/13", 23, 18, 17, 5, 25.4, 154, 2, 3, 291),
        ("盐海矿镇", "1c18ab1f-420d-0d8b-71d0-77ad3c439115", "壹决", "普通", "胜利", "13/6", 19, 23, 10, 4, 35.0, 212, 4, 1, 428),
        ("天枢云阙", "756da597-416b-c0f2-f47b-afbdf28670bc", "幻棱", "竞技", "胜利", "13/10", 23, 20, 15, 6, 27.9, 171, 3, 2, 329),
        ("隐世修所", "2bee0dc9-4ffe-519b-1cbd-7fbe763a6047", "斯凯", "竞技", "失败", "8/13", 21, 14, 16, 11, 21.8, 128, 1, 2, 245),
    ]
    ally_agents = ["奇乐", "幽影", "猎枭", "贤者"]
    enemy_agents = ["芮娜", "尚勃勒", "炼狱", "斯凯", "铁臂"]
    ally_names = ["NightOwl#204", "Kuro#991", "Vex#412", "Sora#773"]
    enemy_names = ["RivalAce#118", "ZeroPing#602", "Misty#319", "Flux#509", "Drift#812"]

    now = time.time()
    out = []
    for idx, (mname, mid, ag, mode, res, line, rds, k, d, a, hs, adr, fb, fd, sc) in enumerate(templates):
        tstr = time.strftime("%Y-%m-%d %H:%M", time.localtime(now - idx * 4200))
        roster = [{
            "name": "示例玩家#0001", "uid": "demo-me", "agent": ag, "team": "Blue",
            "k": k, "d": d, "a": a, "hs": hs, "adr": adr, "score": sc, "is_me": True,
        }]
        for j in range(4):
            ak = max(8, k - 3 - j * 2)
            ad = max(9, d - 1 + j)
            aa = 4 + j * 2
            roster.append({
                "name": ally_names[j], "uid": f"ally-{j+1}",
                "agent": ally_agents[j] if ally_agents[j] != ag else "零",
                "team": "Blue", "k": ak, "d": ad, "a": aa,
                "hs": round(20.5 + j * 2.1, 1), "adr": max(105, adr - 18 - j * 14),
                "score": max(180, sc - 35 - j * 26), "is_me": False,
            })
        for j in range(5):
            ek = max(9, 21 - j * 2)
            ed = max(10, 14 + j)
            ea = 3 + j * 2
            roster.append({
                "name": enemy_names[j], "uid": f"enemy-{j+1}",
                "agent": enemy_agents[j],
                "team": "Red", "k": ek, "d": ed, "a": ea,
                "hs": round(29.0 - j * 2.4, 1), "adr": max(98, 176 - j * 16),
                "score": max(175, 338 - j * 31), "is_me": False,
            })
        out.append({
            "time": tstr, "agent": ag, "k": k, "d": d, "a": a,
            "hs": hs, "adr": adr,
            "kda": round((k + a) / max(1, d), 2),
            "kd": round(k / max(1, d), 2),
            "fb": fb, "fd": fd, "score": sc,
            "map": mname, "map_id": mid, "map_icon": "",
            "mode": mode, "result": res, "score_line": line,
            "rounds": rds, "queue": "competitive" if mode == "竞技" else "unrated",
            "match_id": f"demo-{idx+1}", "players": roster,
            "subject": "demo-me", "source": "demo",
        })
    return out


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class StudioBackend:
    def __init__(self, start_obs_bg=True, start_hotkeys=True):
        os.makedirs(VIDEO_DIR, exist_ok=True)
        os.makedirs(CLIP_DIR, exist_ok=True)
        os.makedirs(LOG_DIR, exist_ok=True)

        self.lock = threading.RLock()
        self.cfg = dict(vcs.DEFAULT_CONFIG)
        self.cfg.setdefault("record_hotkey", "F8")
        self.cfg.setdefault("marker_hotkey", "F9")
        self.cfg.setdefault("overlay_enabled", True)
        self.cfg.setdefault("sound_cue_enabled", True)
        self.cfg.setdefault("sound_cue_volume", 55)
        self.cfg.setdefault("close_to_tray", True)
        self.cfg.setdefault("ui_theme", "light")
        self.cfg.setdefault("update_url", "https://api.github.com/repos/daistark3-create/VAL-Clip-Studio-NextUI/releases/latest")
        self.cfg.setdefault("auto_check_update", True)
        self.cfg.update(vcs.load_json(CONFIG_PATH, {}))
        self.stats = vcs.load_json(STATS_PATH, [])
        self.recorder = vcs.Recorder()
        self.kill_monitor = None
        self.game_running = False
        self.game_was_running = False
        self.sync_busy = False
        self._rec_busy = False
        self._last_rec_hotkey_ts = 0.0
        self._export_lock = threading.Lock()
        self._obs_ready = False
        self._obs_ready_ts = 0.0
        self._videos_count = 0
        self._videos_count_ts = 0.0
        self._dur_cache = {}
        self._cred_cache = {"sig": None, "cred": None}
        self._agents_cache = agent_icons.available()
        self.logs = []
        self.qr_sessions = {}
        self._stop_ev = threading.Event()
        self._shutdown_done = False
        self._obs_fail = 0
        self._agents_map, self._map_table = _load_wegame_tables()
        self.on_quit_callback = None
        self.on_restart_callback = None
        self.on_relaunch_admin_callback = None
        self.on_theme_changed = None

        vinfo = updater.get_local_version_info(BASE)
        self.update_state = {
            "version": vinfo.get("version", "1.2.16"),
            "build_date": vinfo.get("build_date", ""),
            "checking": False,
            "updating": False,
            "update_available": False,
            "latest_version": "",
            "notes": "",
            "published_at": "",
            "download_url": "",
            "sha256": "",
            "error": "",
            "checked_at": "",
            "applied_version": "",
            "needs_restart": False,
        }

        self.overlay = overlay_toast.OverlayToastManager()
        self.overlay.set_theme(self.cfg.get("ui_theme", "light"))
        self.sound_cue = sound_cue.SoundCuePlayer()
        self.hotkey_mgr = None

        self.log(
            "Next-UI 后端服务已启动（本机独立运行 · 管理员高权限模式，已适配无畏契约等高权限游戏热键）"
            if is_admin()
            else "Next-UI 后端服务已启动（普通权限模式：若在无畏契约内按热键无反应，请点击「以管理员重启」）"
        )
        if migrate_autostart_to_admin_if_needed():
            self.log("已自动将旧版开机自启升级为「最高权限计划任务」（重启电脑自动管理员静默运行，免弹 UAC）")
        threading.Thread(target=_refresh_autostart_cache_sync, daemon=True).start()
        if start_obs_bg:
            threading.Thread(target=self._boot_obs, daemon=True).start()
        if start_hotkeys:
            self.hotkey_mgr = hotkeys.GlobalHotkeyManager(
                on_trigger=self._on_global_hotkey,
                initial_bindings={
                    "record_toggle": self.cfg.get("record_hotkey", "F8"),
                    "marker": self.cfg.get("marker_hotkey", "F9"),
                },
            )
            self.hotkey_mgr.start()
            self.hotkey_mgr._ready.wait(2.0)
            self._log_hotkey_status()
        threading.Thread(target=self._watch_game, daemon=True).start()
        threading.Thread(target=self._watch_match, daemon=True).start()
        threading.Thread(target=self._watch_obs, daemon=True).start()
        if self.cfg.get("auto_check_update", True) and str(self.cfg.get("update_url") or "").strip():
            def _boot_check():
                if not self._stop_ev.wait(3.0):
                    self.check_for_update(silent=True)
            threading.Thread(target=_boot_check, daemon=True).start()

    def _log_hotkey_status(self):
        if not self.hotkey_mgr:
            return
        st = self.hotkey_mgr.get_status()
        rec_st = st.get("record_toggle", {})
        mk_st = st.get("marker", {})
        if rec_st.get("ok"):
            spec = rec_st.get("spec", "F8")
            fn_tip = "（笔记本/紧凑键盘按 Fn+8 同样触发）" if spec == "F8" else ""
            self.log(f"全局录制快捷键 {spec} 已就绪{fn_tip}，任意游戏中按下即可开/停录")
        elif rec_st.get("spec"):
            self.log(f"⚠ 全局录制快捷键注册失败：{rec_st.get('error') or rec_st.get('spec')}")
        if mk_st.get("spec") and not mk_st.get("ok"):
            self.log(f"⚠ 全局打点热键注册失败：{mk_st.get('error') or mk_st.get('spec')}")

    def _play_sound_cue(self, kind: str, volume: int | None = None, force: bool = False):
        if not force and not self.cfg.get("sound_cue_enabled", True):
            return False
        try:
            vol = self.cfg.get("sound_cue_volume", 55) if volume is None else volume
            vol = max(0, min(100, int(vol)))
            return self.sound_cue.play(kind, vol)
        except Exception:
            return False

    def _show_overlay(self, kind: str, title: str, subtitle: str = "", theme: str | None = None):
        # 无论悬浮弹窗是否开启或是否被独占全屏遮挡，只要开启了轻柔提示音就立即播放
        self._play_sound_cue(kind)
        if not self.cfg.get("overlay_enabled", True):
            return
        try:
            self.overlay.show(
                kind=kind,
                title=title,
                subtitle=subtitle,
                hotkey_label=self.cfg.get("record_hotkey", "F8"),
                theme=theme or self.cfg.get("ui_theme", "light"),
            )
        except Exception:
            pass

    def _on_global_hotkey(self, action: str):
        if action == "record_toggle":
            now = time.time()
            if now - self._last_rec_hotkey_ts < 0.65:
                return
            self._last_rec_hotkey_ts = now
            if self._rec_busy:
                return
            spec = self.cfg.get("record_hotkey", "F8")
            self.log(f"触发全局快捷键 {spec} → {'停止录制' if self.recorder.running else '开始录制'}")
            threading.Thread(target=self.toggle_record, daemon=True).start()
        elif action == "marker":
            res = self.add_marker()
            if not res.get("ok"):
                mk = self.cfg.get("marker_hotkey", "F9")
                self.log(f"按下 {mk}：当前未在录制中")

    def log(self, msg: str):
        entry = {"time": time.strftime("%H:%M:%S"), "msg": str(msg)}
        with self.lock:
            self.logs.append(entry)
            if len(self.logs) > 200:
                self.logs = self.logs[-200:]

    def _boot_obs(self):
        if obs_control.available():
            ok = obs_control.start_obs()
            self._obs_ready = bool(ok)
            self._obs_ready_ts = time.monotonic()
            if ok:
                self.log("便携版 OBS 33.0.0 已在后台静默就绪")
            else:
                self.log("⚠ 便携版 OBS 启动未就绪，录制时将自动重试或回退内置 ffmpeg")
        else:
            self._obs_ready = False
            self._obs_ready_ts = time.monotonic()
            self.log("未检测到便携版 OBS，录制将使用内置 ffmpeg 路径")

    def _watch_game(self):
        k32 = ctypes.windll.kernel32
        from ctypes import wintypes
        while not self._stop_ev.is_set():
            try:
                snap = k32.CreateToolhelp32Snapshot(2, 0)
                running = False
                if snap and snap != -1:
                    class PE32(ctypes.Structure):
                        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
                    pe = PE32()
                    pe.dwSize = ctypes.sizeof(PE32)
                    ok = k32.Process32First(snap, ctypes.byref(pe))
                    while ok:
                        if pe.szExeFile.decode("mbcs", errors="ignore").lower() == vcs.GAME_PROC.lower():
                            running = True
                            break
                        ok = k32.Process32Next(snap, ctypes.byref(pe))
                    k32.CloseHandle(snap)
                if running and not self.game_was_running:
                    self.log("检测到无畏契约已启动，等待进入局内…")
                elif not running and self.game_was_running:
                    if self.recorder.running:
                        self.log("游戏已退出，自动停止录制")
                        self.toggle_record()
                self.game_was_running = running
                self.game_running = running
            except Exception:
                pass
            self._stop_ev.wait(3.0)

    def _watch_match(self):
        dbg = os.path.join(LOG_DIR, "hud.log")
        watcher = match_watch.MatchWatcher(interval=3, miss_limit=3, debug_log=dbg)
        while not self._stop_ev.is_set():
            try:
                if self.game_running and self.cfg.get("auto_record", True):
                    ev = watcher.poll()
                    if ev == "started" and not self.recorder.running:
                        self.log("检测到进入局内，自动开始录制")
                        self.toggle_record()
                    elif ev == "ended" and self.recorder.running:
                        self.log("检测到对局结束，2 秒后停止录制")
                        time.sleep(2.0)
                        if self.recorder.running:
                            self.toggle_record()
                else:
                    watcher.in_match = False
                    watcher._miss = 0
                    ocr_engine.release_if_idle()
            except Exception:
                pass
            self._stop_ev.wait(3.0)

    def _watch_obs(self):
        while not self._stop_ev.is_set():
            try:
                is_obs_rec = getattr(self.recorder, "backend", "") == "obs" and self.recorder.running
                if is_obs_rec:
                    if time.time() - getattr(self.recorder, "_obs_started", 0) > 3.5:
                        st = obs_control.record_state()
                        self._obs_ready = st is not None
                        self._obs_ready_ts = time.monotonic()
                        if st is True:
                            self._obs_fail = 0
                        else:
                            self._obs_fail += 1
                            if self._obs_fail >= 2:
                                self._obs_fail = 0
                                meta = self.recorder._stop_with_obs()
                                self._stop_kill_monitor()
                                self._videos_count_ts = 0.0
                                if meta:
                                    self.log(f"⚠ OBS 录制中断，已保存：{meta['video']}")
                                    self._show_overlay("stop", "关闭录制", f"OBS 录制中断 · 已保存 {vcs.fmt_time(meta['duration'])}")
                                else:
                                    self.log("⚠ OBS 录制中断且未取得有效文件")
                                    self._show_overlay("stop", "关闭录制", "OBS 录制已中断")
                else:
                    self._obs_fail = 0
                    # 待机时每 5 秒轻检一次 OBS 端口即可，避免高频 TCP 探测惊动 OBS
                    if obs_control.available() and (time.monotonic() - self._obs_ready_ts >= 5.0):
                        self._obs_ready = obs_control._port_open()
                        self._obs_ready_ts = time.monotonic()
            except Exception:
                pass
            self._stop_ev.wait(2.5)

    def _start_kill_monitor(self):
        if not self.cfg.get("auto_killfeed"):
            return
        me = (self.cfg.get("player_name") or "").strip()
        if not me:
            self.log("未填游戏名，跳过自动多杀侦测")
            return
        if self.kill_monitor and self.kill_monitor.is_alive():
            return
        self.kill_monitor = killfeed.Monitor(
            me=me,
            on_kill=lambda ts, killer, victim: self.log(f"击杀：{killer} → {victim}"),
            on_multikill=self._on_multikill,
            log=self.log,
        )
        self.kill_monitor.start()

    def _on_multikill(self, ts, n):
        label = {2: "双杀", 3: "三杀", 4: "四杀", 5: "五杀"}.get(n, f"{n} 杀")
        if self.recorder.running:
            t = ts - self.recorder.started_at
            if 0 <= t <= self.recorder.elapsed():
                self.recorder.add_marker_at(t)
                self.log(f"★ 侦测到{label}，已在 {vcs.fmt_time(t)} 自动打点")

    def _stop_kill_monitor(self):
        if self.kill_monitor is not None:
            try:
                self.kill_monitor.stop()
            except Exception:
                pass
            self.kill_monitor = None

    def _load_cred_cached(self):
        try:
            st = os.stat(AUTH_PATH)
            sig = (int(st.st_size), int(st.st_mtime_ns))
        except OSError:
            sig = None
        if sig == self._cred_cache["sig"]:
            return self._cred_cache["cred"]
        cred = wegame_client.load_credential() if sig is not None else None
        self._cred_cache = {"sig": sig, "cred": cred}
        return cred

    def _get_videos_count_cached(self):
        now = time.monotonic()
        if (now - self._videos_count_ts) < 4.0:
            return self._videos_count
        try:
            cnt = len([
                f for f in os.listdir(VIDEO_DIR)
                if f.lower().endswith(".mp4") and not f.startswith("OBS_录制中")
            ]) if os.path.isdir(VIDEO_DIR) else 0
        except OSError:
            cnt = self._videos_count
        self._videos_count = cnt
        self._videos_count_ts = now
        return cnt

    # ---- API Operations ----
    def get_state(self):
        # 绝不在持有 self.lock 时拉起 schtasks 或做 TCP 探测，彻底消除轮询卡顿
        as_enabled, as_admin = get_next_autostart_status(non_blocking=True)
        cred = self._load_cred_cached()
        vcount = self._get_videos_count_cached()
        with self.lock:
            running = self.recorder.running
            dur = round(self.recorder.elapsed(), 1) if running else 0.0
            size_mb = 0.0
            backend_name = getattr(self.recorder, "backend", "obs" if obs_control.available() else "ffmpeg")
            if running:
                if self.recorder.path and os.path.isfile(self.recorder.path):
                    size_mb = round(os.path.getsize(self.recorder.path) / 1048576, 1)
                elif backend_name == "obs" and os.path.isdir(VIDEO_DIR):
                    started_ts = getattr(self.recorder, "_obs_started", 0) or self.recorder.started_at
                    try:
                        cands = []
                        for f in os.listdir(VIDEO_DIR):
                            if f.lower().endswith(".mp4"):
                                fp = os.path.join(VIDEO_DIR, f)
                                st_f = os.stat(fp)
                                if st_f.st_mtime >= started_ts - 3:
                                    cands.append((st_f.st_mtime, st_f.st_size))
                        if cands:
                            cands.sort(reverse=True)
                            size_mb = round(cands[0][1] / 1048576, 1)
                    except Exception:
                        pass
            return {
                "recording": running,
                "backend": backend_name,
                "elapsed": dur,
                "markers": list(self.recorder.markers) if running else [],
                "size_mb": size_mb,
                "obs_available": obs_control.available(),
                "obs_ready": bool(self._obs_ready),
                "has_nvenc": obs_control.has_nvenc(),
                "game_running": self.game_running,
                "autostart": as_enabled,
                "autostart_admin": as_admin,
                "wegame_logged_in": bool(cred and cred.get("tgp_ticket")),
                "wegame_id": str(cred.get("tgp_id", "")) if cred else "",
                "sync_busy": self.sync_busy,
                "config": dict(self.cfg),
                "logs": list(self.logs[-60:]),
                "resolutions": [{"index": i, "label": r[0], "w": r[1], "h": r[2]} for i, r in enumerate(vcs.RESOLUTIONS)],
                "fps_choices": vcs.FPS_CHOICES,
                "audio_modes": [{"label": lbl, "value": val} for lbl, val in vcs.AUDIO_MODES],
                "agents": list(self._agents_cache),
                "stats_count": len(self.stats),
                "videos_count": vcount,
                "rec_busy": self._rec_busy,
                "app_version": self.update_state.get("version", "1.2.16"),
                "is_admin": is_admin(),
                "update_available": bool(self.update_state.get("update_available")),
                "update_needs_restart": bool(self.update_state.get("needs_restart")),
                "hotkey_presets": list(hotkeys.PRESET_HOTKEYS),
                "hotkey_status": self.hotkey_mgr.get_status() if self.hotkey_mgr else {
                    "record_toggle": {"spec": self.cfg.get("record_hotkey", "F8"), "ok": True, "error": ""},
                    "marker": {"spec": self.cfg.get("marker_hotkey", "F9"), "ok": True, "error": ""},
                },
            }

    def update_config(self, payload: dict):
        with self.lock:
            allowed = {
                "resolution", "fps", "encoder", "bitrate_mbps",
                "auto_record", "auto_killfeed", "player_name",
                "audio_mode", "audio_mic_device", "audio_system_device",
                "overlay_enabled", "sound_cue_enabled", "sound_cue_volume",
                "close_to_tray", "ui_theme",
                "update_url", "auto_check_update",
            }
            for k, v in (payload or {}).items():
                if k in allowed:
                    if k == "sound_cue_volume":
                        try:
                            v = max(0, min(100, int(round(float(v)))))
                        except Exception:
                            continue
                    self.cfg[k] = v
            if "ui_theme" in (payload or {}):
                self.overlay.set_theme(self.cfg.get("ui_theme", "light"))
            vcs.save_json(CONFIG_PATH, self.cfg)
            self.log("录制设置已保存到 config.json")
            return {"ok": True, "config": dict(self.cfg)}

    def update_hotkeys(self, record_hotkey=None, marker_hotkey=None):
        with self.lock:
            rec_raw = self.cfg.get("record_hotkey", "F8") if record_hotkey is None else str(record_hotkey).strip()
            mk_raw = self.cfg.get("marker_hotkey", "F9") if marker_hotkey is None else str(marker_hotkey).strip()
            try:
                rec_canon, rec_mods, rec_vk = hotkeys.parse_hotkey(rec_raw)
                mk_canon, mk_mods, mk_vk = hotkeys.parse_hotkey(mk_raw)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            if (rec_mods, rec_vk) == (mk_mods, mk_vk):
                return {"ok": False, "error": f"录制快捷键不能与打点快捷键（{mk_canon}）相同"}

            self.cfg["record_hotkey"] = rec_canon
            self.cfg["marker_hotkey"] = mk_canon
            vcs.save_json(CONFIG_PATH, self.cfg)

            status = {}
            if self.hotkey_mgr:
                status = self.hotkey_mgr.update_bindings({
                    "record_toggle": rec_canon,
                    "marker": mk_canon,
                })
                rec_st = status.get("record_toggle", {})
                if rec_st.get("ok"):
                    fn_tip = "（笔记本/紧凑键盘按 Fn+8 同样触发）" if rec_canon == "F8" else ""
                    self.log(f"全局录制快捷键已绑定为 {rec_canon}{fn_tip}")
                else:
                    err = rec_st.get("error") or f"{rec_canon} 注册失败"
                    self.log(f"⚠ {err}")
                    return {"ok": False, "error": err, "config": dict(self.cfg), "hotkey_status": status}
            else:
                status = {
                    "record_toggle": {"spec": rec_canon, "ok": True, "error": ""},
                    "marker": {"spec": mk_canon, "ok": True, "error": ""},
                }
                self.log(f"全局录制快捷键已保存为 {rec_canon}")
            return {"ok": True, "config": dict(self.cfg), "hotkey_status": status}

    def set_theme(self, theme: str, page: str = ""):
        mode = "dark" if str(theme).lower() == "dark" else "light"
        with self.lock:
            self.cfg["ui_theme"] = mode
            self.overlay.set_theme(mode)
            try:
                vcs.save_json(CONFIG_PATH, self.cfg)
            except Exception:
                pass
            cb = self.on_theme_changed
        if cb:
            try:
                threading.Thread(target=cb, args=(mode, page), daemon=True).start()
            except Exception:
                pass
        return {"ok": True, "ui_theme": mode}

    def preview_overlay(self, kind: str = "start", theme: str | None = None):
        hk = self.cfg.get("record_hotkey", "F8")
        if str(kind).lower() == "stop":
            self._play_sound_cue("stop")
            self.overlay.show(
                kind="stop",
                title="关闭录制",
                subtitle="已保存 · 时长 02:18（效果预览）",
                hotkey_label=hk,
                theme=theme or self.cfg.get("ui_theme", "light"),
            )
        else:
            self._play_sound_cue("start")
            self.overlay.show(
                kind="start",
                title="开始录制",
                subtitle=f"按 {hk} 可随时关闭 · 全场景捕获",
                hotkey_label=hk,
                theme=theme or self.cfg.get("ui_theme", "light"),
            )
        return {"ok": True}

    def preview_sound(self, kind: str = "start", volume: int | None = None):
        k = "stop" if str(kind or "").lower() == "stop" else "start"
        vol = self.cfg.get("sound_cue_volume", 55) if volume is None else volume
        try:
            vol = max(0, min(100, int(round(float(vol)))))
        except Exception:
            vol = 55
        played = self._play_sound_cue(k, volume=vol, force=True)
        return {"ok": True, "played": bool(played), "kind": k, "volume": vol}

    def save_player_name(self, name: str):
        name = (name or "").strip()
        if not name:
            return {"ok": False, "error": "请先填写游戏名"}
        with self.lock:
            self.cfg["player_name"] = name
            self.cfg["auto_killfeed"] = True
            vcs.save_json(CONFIG_PATH, self.cfg)
            self.log(f"游戏名已保存：{name}，自动侦测多杀已开启")
            return {"ok": True, "config": dict(self.cfg)}

    def toggle_record(self):
        with self.lock:
            if self._rec_busy:
                return {"ok": False, "recording": self.recorder.running, "error": "正在切换录制状态，请稍候…"}
            self._rec_busy = True
            was_running = self.recorder.running
            cfg_snap = dict(self.cfg)
            hk = cfg_snap.get("record_hotkey", "F8")
        try:
            if was_running:
                meta = self.recorder.stop()
                self._stop_kill_monitor()
                self._videos_count_ts = 0.0
                if meta:
                    self.log(f"已保存：{meta['video']} · 时长 {vcs.fmt_time(meta['duration'])} · 打点 {len(meta['markers'])} 个")
                    self._show_overlay("stop", "关闭录制", f"已保存 · 时长 {vcs.fmt_time(meta['duration'])}")
                    return {"ok": True, "recording": False, "meta": meta}
                self.log("⚠ 停止录制后未取到有效文件（OBS 可能异常退出）")
                self._show_overlay("stop", "关闭录制", "录制已停止")
                return {"ok": False, "recording": False, "error": "停止录制后未取到有效文件"}
            ok, info = self.recorder.start(cfg_snap)
            if ok:
                if getattr(self.recorder, "backend", "ffmpeg") == "obs":
                    self._obs_ready = True
                    self._obs_ready_ts = time.monotonic()
                    self.log("开始录制 → OBS（停止后自动生成并归档文件）")
                    if getattr(self.recorder, "_obs_nvenc_fallback", False):
                        self.log("⚠ 未检测到 NVIDIA NVENC，已自动切换为 x264 编码")
                else:
                    self.log(f"开始录制 → {os.path.basename(info)}")
                    if getattr(self.recorder, "obs_error", ""):
                        self.log(f"⚠ OBS 不可用，已回退内置录制：{self.recorder.obs_error}")
                self._start_kill_monitor()
                self._show_overlay("start", "开始录制", f"按 {hk} 可随时关闭 · 全场景捕获")
                return {"ok": True, "recording": True}
            self.log(f"录制失败：{info}")
            return {"ok": False, "recording": False, "error": str(info)}
        finally:
            with self.lock:
                self._rec_busy = False

    def add_marker(self):
        with self.lock:
            if not self.recorder.running:
                return {"ok": False, "error": "当前未在录制中"}
            t = self.recorder.add_marker()
            self.log(f"★ 手动打点：{vcs.fmt_time(t)}（共 {len(self.recorder.markers)} 个）")
            return {"ok": True, "time": round(t, 2), "count": len(self.recorder.markers)}

    # ---- Videos & Clipping ----
    def _clip_candidate_name(self, video_filename: str, seg: dict, seg_index: int) -> str:
        base = os.path.splitext(video_filename)[0]
        tag = f"片段{seg_index + 1}"
        safe = re.sub(r'[\\/:*?"<>|]', "_", (str(seg.get("name") or "") or tag).strip()) or tag
        return f"{base}_{safe}.mp4"

    def _resolve_exported_clip_path(self, video_filename: str, seg: dict, seg_index: int) -> str:
        if not isinstance(seg, dict):
            return ""
        ef = _safe_filename(str(seg.get("exported_file") or ""))
        if ef:
            ep = os.path.join(CLIP_DIR, ef)
            if os.path.isfile(ep):
                return ep
        cand = os.path.join(CLIP_DIR, self._clip_candidate_name(video_filename, seg, seg_index))
        if os.path.isfile(cand):
            return cand
        return ""

    def _enrich_segments(self, video_filename: str, segs: list) -> list:
        out = []
        for idx, s in enumerate(segs or []):
            if not isinstance(s, dict):
                continue
            item = {
                "start": s.get("start", 0),
                "end": s.get("end", 0),
                "name": s.get("name") or f"片段{idx + 1}",
            }
            cp = self._resolve_exported_clip_path(video_filename, s, idx)
            item["exported"] = bool(cp)
            item["exported_file"] = os.path.basename(cp) if cp else ""
            out.append(item)
        return out

    def _write_segments_sidecar(self, video_path: str, segs: list):
        cpath = video_path + ".clips.json"
        tmp = cpath + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(segs, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cpath)
        fileutil.hide_sidecar(cpath)

    def list_videos(self):
        os.makedirs(VIDEO_DIR, exist_ok=True)
        files = sorted(
            [f for f in os.listdir(VIDEO_DIR) if f.lower().endswith(".mp4") and not f.startswith("OBS_录制中")],
            reverse=True,
        )
        self._videos_count = len(files)
        self._videos_count_ts = time.monotonic()
        out = []
        for fn in files:
            p = os.path.join(VIDEO_DIR, fn)
            meta = vcs.load_json(p + ".json", {})
            clips = vcs.load_json(p + ".clips.json", [])
            if not isinstance(clips, list):
                clips = []
            try:
                st_f = os.stat(p)
                size_bytes = int(st_f.st_size)
                mtime_ns = int(st_f.st_mtime_ns)
                mtime_s = st_f.st_mtime
            except OSError:
                size_bytes, mtime_ns, mtime_s = 0, 0, time.time()
            dur = float(meta.get("duration") or 0)
            if dur <= 0 and size_bytes > 0:
                ck = (fn, size_bytes, mtime_ns)
                if ck in self._dur_cache:
                    dur = self._dur_cache[ck]
                else:
                    dur = round(vcs.ffmpeg_duration(p), 2)
                    self._dur_cache[ck] = dur
            started = meta.get("started") or time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime_s))
            out.append({
                "name": fn,
                "started": started,
                "duration": dur,
                "markers": meta.get("markers") or [],
                "segments": self._enrich_segments(fn, clips),
                "size_bytes": size_bytes,
                "size_mb": round(size_bytes / 1048576, 1),
                "url": "/media/" + urllib.parse.quote(fn),
            })
        return out

    def save_segments(self, filename: str, segments: list):
        fn = _safe_filename(filename)
        p = os.path.join(VIDEO_DIR, fn)
        if not fn or not os.path.isfile(p):
            return {"ok": False, "error": "视频文件不存在"}
        clean = []
        for s in (segments or []):
            try:
                st = max(0.0, float(s.get("start", 0)))
                en = max(st + 0.2, float(s.get("end", st + 1)))
                nm = str(s.get("name") or "").strip() or f"片段{len(clean)+1}"
                entry = {"start": round(st, 2), "end": round(en, 2), "name": nm}
                ef = _safe_filename(str(s.get("exported_file") or ""))
                if ef and os.path.isfile(os.path.join(CLIP_DIR, ef)):
                    entry["exported_file"] = ef
                clean.append(entry)
            except Exception:
                continue
        self._write_segments_sidecar(p, clean)
        return {"ok": True, "segments": self._enrich_segments(fn, clean)}

    def export_video(self, filename: str, mode: str = "selected", seg_index=None):
        fn = _safe_filename(filename)
        p = os.path.join(VIDEO_DIR, fn)
        if not fn or not os.path.isfile(p):
            return {"ok": False, "error": "视频文件不存在"}
        if not os.path.exists(FFMPEG):
            return {"ok": False, "error": f"找不到 ffmpeg.exe（{FFMPEG}）"}
        if not self._export_lock.acquire(blocking=False):
            return {"ok": False, "error": "已有片段正在导出中，请等待当前导出完成"}
        os.makedirs(CLIP_DIR, exist_ok=True)
        base = os.path.splitext(fn)[0]
        t_start = time.perf_counter()

        used_out_names = set()
        ff_flags = CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS

        def export_one(seg, tag, kf_list):
            start, end = float(seg["start"]), float(seg["end"])
            ss = keyframes.snap(kf_list, start) if kf_list else start
            dur = max(0.5, end - ss)
            safe = re.sub(r'[\\/:*?"<>|]', "_", (seg.get("name") or tag).strip()) or tag
            cand_name = f"{base}_{safe}.mp4"
            suffix = 2
            while cand_name.lower() in used_out_names:
                cand_name = f"{base}_{safe}_{suffix}.mp4"
                suffix += 1
            used_out_names.add(cand_name.lower())
            out = os.path.join(CLIP_DIR, cand_name)
            part = out + ".tmp.mp4"
            try:
                subprocess.run(
                    [
                        FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                        "-ss", f"{ss:.3f}", "-i", p,
                        "-t", f"{dur:.3f}",
                        "-map", "0:v?", "-map", "0:a?", "-sn", "-dn",
                        "-c", "copy", "-avoid_negative_ts", "make_zero",
                        "-movflags", "+faststart",
                        part,
                    ],
                    timeout=300,
                    check=True,
                    creationflags=ff_flags,
                )
                os.replace(part, out)
                return os.path.basename(out)
            finally:
                if os.path.exists(part):
                    try:
                        os.remove(part)
                    except OSError:
                        pass

        try:
            if mode == "full":
                out = os.path.join(CLIP_DIR, f"{base}_完整.mp4")
                part = out + ".tmp.mp4"
                try:
                    subprocess.run(
                        [
                            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                            "-i", p,
                            "-map", "0:v?", "-map", "0:a?", "-sn", "-dn",
                            "-c", "copy",
                            part,
                        ],
                        timeout=600,
                        check=True,
                        creationflags=ff_flags,
                    )
                    os.replace(part, out)
                finally:
                    if os.path.exists(part):
                        try:
                            os.remove(part)
                        except OSError:
                            pass
                elapsed_ms = int((time.perf_counter() - t_start) * 1000)
                self.log(f"已导出完整副本 → {os.path.basename(out)}（用时 {elapsed_ms / 1000:.2f}s）")
                return {"ok": True, "files": [os.path.basename(out)], "elapsed_ms": elapsed_ms}

            segs = vcs.load_json(p + ".clips.json", [])
            if not isinstance(segs, list):
                segs = []
            # 仅解析一次 moov 关键帧表（毫秒级、数 MB 内存），批量导出零重复扫描
            kf_list = keyframes.keyframe_times(p)

            if mode == "all":
                if not segs:
                    return {"ok": False, "error": "该视频还没有自定义片段"}
                done = []
                for i, s in enumerate(segs):
                    out_name = export_one(s, f"片段{i+1}", kf_list)
                    s["exported_file"] = out_name
                    done.append(out_name)
                self._write_segments_sidecar(p, segs)
                elapsed_ms = int((time.perf_counter() - t_start) * 1000)
                self.log(f"已批量导出 {len(done)} 个片段到 剪辑\\ 目录（总用时 {elapsed_ms / 1000:.2f}s）")
                return {
                    "ok": True,
                    "files": done,
                    "segments": self._enrich_segments(fn, segs),
                    "elapsed_ms": elapsed_ms,
                }

            idx = int(seg_index)
            if idx < 0 or idx >= len(segs):
                return {"ok": False, "error": "请先选中一个有效片段"}
            out_name = export_one(segs[idx], f"片段{idx+1}", kf_list)
            segs[idx]["exported_file"] = out_name
            self._write_segments_sidecar(p, segs)
            elapsed_ms = int((time.perf_counter() - t_start) * 1000)
            self.log(f"已导出片段 → {out_name}（用时 {elapsed_ms / 1000:.2f}s）")
            return {
                "ok": True,
                "files": [out_name],
                "segments": self._enrich_segments(fn, segs),
                "elapsed_ms": elapsed_ms,
            }
        except Exception as exc:
            return {"ok": False, "error": f"导出失败：{exc}"}
        finally:
            self._export_lock.release()

    def delete_video(self, filename: str):
        fn = _safe_filename(filename)
        p = os.path.join(VIDEO_DIR, fn)
        if not fn or not os.path.isfile(p):
            return {"ok": False, "error": "文件不存在"}
        ok = vcs.recycle_files([p, p + ".json", p + ".clips.json"])
        if ok:
            self._videos_count_ts = 0.0
            self.log(f"已移入回收站：{fn}")
            return {"ok": True}
        return {"ok": False, "error": "移入回收站失败"}

    def open_folder(self, filename: str = "", seg_index=None):
        fn = _safe_filename(filename)
        p = os.path.join(VIDEO_DIR, fn) if fn else VIDEO_DIR
        try:
            # 选中了具体片段且该片段已导出 → 直接打开 剪辑\ 并定位到该片段文件
            if fn and seg_index is not None:
                try:
                    idx = int(seg_index)
                except (TypeError, ValueError):
                    idx = -1
                if idx >= 0 and os.path.isfile(p):
                    segs = vcs.load_json(p + ".clips.json", [])
                    if isinstance(segs, list) and 0 <= idx < len(segs):
                        clip_path = self._resolve_exported_clip_path(fn, segs[idx], idx)
                        if clip_path:
                            subprocess.Popen(["explorer", "/select,", os.path.normpath(clip_path)])
                            return {"ok": True, "target": "clip", "file": os.path.basename(clip_path)}
                        # 未导出该片段 → 回退打开总录像所在文件夹
                        subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
                        return {"ok": True, "target": "video", "file": fn, "clip_not_exported": True}

            if fn and os.path.exists(p):
                subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])
                return {"ok": True, "target": "video", "file": fn}
            os.makedirs(VIDEO_DIR, exist_ok=True)
            os.startfile(VIDEO_DIR)
            return {"ok": True, "target": "video", "file": ""}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_system(self, filename: str):
        fn = _safe_filename(filename)
        p = os.path.join(VIDEO_DIR, fn)
        if not fn or not os.path.isfile(p):
            return {"ok": False, "error": "文件不存在"}
        try:
            os.startfile(p)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ---- Stats & WeGame ----
    def get_stats_payload(self):
        with self.lock:
            cred = wegame_client.load_credential()
            return {
                "rows": list(self.stats),
                "logged_in": bool(cred and cred.get("tgp_ticket")),
                "sync_busy": self.sync_busy,
                "tdm_map_ids": sorted(TDM_MAP_IDS),
                "agents": agent_icons.available(),
            }

    def add_manual_stat(self, payload: dict):
        try:
            k = int(payload.get("k") or 0)
            d = int(payload.get("d") or 0)
            a = int(payload.get("a") or 0)
        except Exception:
            return {"ok": False, "error": "K / D / A 必须为整数"}
        if k == 0 and d == 0:
            return {"ok": False, "error": "请至少填写 K 或 D"}
        agent = str(payload.get("agent") or "").strip()
        mname = str(payload.get("map") or "").strip()
        minfo = self._map_table.get(mname.lower(), {})
        def _parse_opt_float(val, label):
            s = str(val if val is not None else "").strip().rstrip("%").strip()
            if not s:
                return ""
            try:
                return round(float(s), 1)
            except Exception:
                raise ValueError(f"{label} 必须为有效数字")

        def _parse_opt_int(val, label):
            s = str(val if val is not None else "").strip()
            if not s:
                return ""
            try:
                return int(round(float(s)))
            except Exception:
                raise ValueError(f"{label} 必须为有效数字")

        try:
            hs_val = _parse_opt_float(payload.get("hs", ""), "爆头率")
            adr_val = _parse_opt_int(payload.get("adr", ""), "回合伤害 ADR")
            fb_val = _parse_opt_int(payload.get("fb", ""), "首杀")
            fd_val = _parse_opt_int(payload.get("fd", ""), "首死")
            score_val = _parse_opt_int(payload.get("score", ""), "表现分")
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        row = {
            "time": time.strftime("%Y-%m-%d %H:%M"),
            "agent": agent,
            "k": k, "d": d, "a": a,
            "hs": hs_val,
            "adr": adr_val,
            "kda": round((k + a) / max(1, d), 2),
            "kd": round(k / max(1, d), 2),
            "fb": fb_val,
            "fd": fd_val,
            "score": score_val,
            "map": minfo.get("name") or mname,
            "map_id": minfo.get("uuid") or "",
            "map_icon": "",
            "mode": str(payload.get("mode") or "竞技"),
            "result": str(payload.get("result") or ""),
            "score_line": str(payload.get("score_line") or ""),
            "rounds": 0, "queue": "", "match_id": "", "players": [],
        }
        with self.lock:
            self.stats = [row] + [r for r in self.stats if r.get("source") != "demo"]
            self.stats = self.stats[:50]
            vcs.save_json(STATS_PATH, self.stats)
            self.log(f"已手动录入一局战绩（{agent or '未填特工'} {k}/{d}/{a}）")
            return {"ok": True, "row": row}

    def delete_stat(self, idx: int):
        with self.lock:
            if idx < 0 or idx >= len(self.stats):
                return {"ok": False, "error": "记录不存在"}
            removed = self.stats.pop(idx)
            if removed.get("source") != "demo":
                vcs.save_json(STATS_PATH, [r for r in self.stats if r.get("source") != "demo"])
            self.log(f"已删除战绩记录（{removed.get('time', '')}）")
            return {"ok": True}

    def load_demo_stats(self):
        with self.lock:
            demos = _build_demo_matches()
            real = [r for r in self.stats if r.get("source") != "demo"]
            self.stats = (demos + real)[:50]
            self.log("已载入演示战绩数据（12 场，含高清地图与 10 人特工头像，仅内存展示不落盘）")
            return {"ok": True, "count": len(demos)}

    def start_qr(self, kind: str = "wechat"):
        now = time.time()
        for old_sid in [k for k, v in list(self.qr_sessions.items()) if now - v.get("created", 0) > 600]:
            self.qr_sessions.pop(old_sid, None)
        sid = uuid.uuid4().hex[:12]
        try:
            if kind == "qq":
                sess, state, png = wegame_client.create_qr_qq()
                self.qr_sessions[sid] = {"kind": "qq", "session": sess, "state": state, "created": time.time()}
            else:
                sess, state, uid, png = wegame_client.create_qr()
                self.qr_sessions[sid] = {"kind": "wechat", "session": sess, "state": state, "uuid": uid, "last": None, "created": time.time()}
            b64 = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
            return {"ok": True, "sid": sid, "kind": kind, "qr": b64}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def poll_qr(self, sid: str):
        info = self.qr_sessions.get(sid)
        if not info:
            return {"ok": False, "status": "expired", "error": "二维码会话已失效"}
        try:
            if info["kind"] == "qq":
                res = wegame_client.poll_qr_qq(info["session"], info["state"])
                st = res.get("status", "waiting")
                if st == "confirmed":
                    cred = wegame_client.exchange_ticket_qq(info["session"], res["redirect"])
                    wegame_client.save_credential(cred)
                    self.qr_sessions.pop(sid, None)
                    self.log("WeGame QQ 扫码登录成功，开始同步最近 50 场战绩…")
                    self.sync_wegame(cred=cred)
                    return {"ok": True, "status": "confirmed"}
                return {"ok": True, "status": st}
            else:
                res = wegame_client.poll_qr(info["session"], info["uuid"], info.get("last"))
                info["last"] = res.get("last")
                st = res.get("status", "waiting")
                if st == "confirmed" and res.get("code"):
                    cred = wegame_client.exchange_ticket(info["session"], info["state"], res["code"])
                    wegame_client.save_credential(cred)
                    self.qr_sessions.pop(sid, None)
                    self.log("WeGame 微信扫码登录成功，开始同步最近 50 场战绩…")
                    self.sync_wegame(cred=cred)
                    return {"ok": True, "status": "confirmed"}
                return {"ok": True, "status": st}
        except Exception as exc:
            return {"ok": False, "status": "error", "error": str(exc)}

    def sync_wegame(self, cred=None):
        cred = cred or wegame_client.load_credential()
        if not cred:
            return {"ok": False, "need_login": True, "error": "请先扫码登录 WeGame"}
        with self.lock:
            if self.sync_busy:
                return {"ok": True, "busy": True, "message": "正在同步中，请稍候…"}
            self.sync_busy = True

        def work():
            try:
                cred2 = wegame_client.refresh_credential(cred)
                try:
                    wegame_client.save_credential(cred2)
                except Exception:
                    pass
                battles = []
                for _ in range(3):
                    try:
                        battles = wegame_client.get_battle_list_paged(cred2, limit=50)
                    except Exception:
                        battles = []
                    if battles:
                        break
                    time.sleep(1.2)
                if not battles:
                    self.log("WeGame 没有返回可用的对局")
                    return
                battles = battles[:50]
                details = {}

                def fetch(b):
                    mid = b.get("apEventId")
                    try:
                        details[mid] = wegame_client.get_battle_detail(cred2, mid) or {}
                    except Exception:
                        details[mid] = {}

                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(fetch, battles))

                rows = []
                for b in battles:
                    try:
                        rows.append(_battle_to_stat(b, details.get(b.get("apEventId"), {}), self._agents_map, self._map_table))
                    except Exception:
                        pass
                if rows:
                    with self.lock:
                        keep = [r for r in self.stats if r.get("source") not in ("wegame", "demo")]
                        self.stats = (rows + keep)[:50]
                        vcs.save_json(STATS_PATH, self.stats)
                    self.log(f"WeGame 同步完成：已更新 {len(rows)} 场对局")
            except Exception as exc:
                self.log(f"WeGame 同步失败：{exc}")
            finally:
                with self.lock:
                    self.sync_busy = False

        threading.Thread(target=work, daemon=True).start()
        return {"ok": True, "started": True}

    def logout_wegame(self):
        with self.lock:
            try:
                if os.path.exists(AUTH_PATH):
                    try:
                        os.remove(AUTH_PATH)
                    except PermissionError:
                        os.chmod(AUTH_PATH, 0o666)
                        os.remove(AUTH_PATH)
            except Exception:
                pass
            self.stats = []
            vcs.save_json(STATS_PATH, [])
            self.log("已退出 WeGame 登录并清空本机战绩缓存")
            return {"ok": True}

    # ---- Online Hot-Update ----
    def get_update_status(self):
        with self.lock:
            st = dict(self.update_state)
            st["update_url"] = str(self.cfg.get("update_url") or "")
            st["auto_check_update"] = bool(self.cfg.get("auto_check_update", True))
            st["ok"] = True
            return st

    def set_update_url(self, url: str):
        try:
            clean = updater.validate_http_url(url)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        with self.lock:
            old = str(self.cfg.get("update_url") or "")
            self.cfg["update_url"] = clean
            vcs.save_json(CONFIG_PATH, self.cfg)
            if clean != old:
                self.update_state.update({
                    "update_available": False,
                    "latest_version": "",
                    "notes": "",
                    "published_at": "",
                    "download_url": "",
                    "sha256": "",
                    "error": "",
                })
            self.log(f"在线更新源地址已{'更新' if clean else '清空'}")
        return self.get_update_status()

    def check_for_update(self, url: str | None = None, silent: bool = False):
        with self.lock:
            if self.update_state["checking"]:
                return {"ok": False, "error": "正在检查更新中，请稍候…"}
            if self.update_state["updating"]:
                return {"ok": False, "error": "正在下载安装更新中，请稍候…"}
            target_url = str(self.cfg.get("update_url") or "") if url is None else str(url or "").strip()
            self.update_state["checking"] = True
            self.update_state["error"] = ""
        try:
            if url is not None:
                target_url = updater.validate_http_url(target_url)
                with self.lock:
                    self.cfg["update_url"] = target_url
                    vcs.save_json(CONFIG_PATH, self.cfg)
            res = updater.check_update(target_url, base_dir=BASE)
            with self.lock:
                self.update_state["checking"] = False
                self.update_state["checked_at"] = time.strftime("%H:%M:%S")
                if res.get("ok"):
                    self.update_state["version"] = res["current_version"]
                    self.update_state["latest_version"] = res["latest_version"]
                    self.update_state["update_available"] = bool(res["update_available"])
                    self.update_state["notes"] = res.get("notes", "")
                    self.update_state["published_at"] = res.get("published_at", "")
                    self.update_state["download_url"] = res.get("download_url", "")
                    self.update_state["sha256"] = res.get("sha256", "")
                    self.update_state["error"] = ""
                    if res["update_available"]:
                        self.log(f"发现新版本 v{res['latest_version']}（当前 v{res['current_version']}），可在「偏好与外观」一键更新")
                    elif not silent:
                        self.log(f"检查更新完成：当前 v{res['current_version']} 已是最新版本")
                else:
                    self.update_state["error"] = res.get("error", "检查更新失败")
            out = self.get_update_status()
            if not res.get("ok"):
                out["ok"] = False
            return out
        except Exception as exc:
            err = f"检查更新失败：{exc}"
            with self.lock:
                self.update_state["checking"] = False
                self.update_state["error"] = err
                self.update_state["checked_at"] = time.strftime("%H:%M:%S")
            if not silent:
                self.log(f"⚠ {err}")
            out = self.get_update_status()
            out["ok"] = False
            return out
        finally:
            with self.lock:
                self.update_state["checking"] = False

    def apply_pending_update(self):
        with self.lock:
            if self.recorder.running:
                return {"ok": False, "error": "当前正在录制中，请先停止录制后再执行更新"}
            if self.update_state["updating"]:
                return {"ok": False, "error": "正在下载安装更新，请稍候…"}
            dl_url = str(self.update_state.get("download_url") or "").strip()
            target_ver = str(self.update_state.get("latest_version") or "").strip()
            sha = str(self.update_state.get("sha256") or "").strip()
            if not dl_url:
                return {"ok": False, "error": "请先点击「检查更新」获取可用的更新包"}
            self.update_state["updating"] = True
            self.update_state["error"] = ""
        try:
            res = updater.apply_update(dl_url, target_version=target_ver, expected_sha256=sha, base_dir=BASE)
            with self.lock:
                self.update_state["updating"] = False
                new_ver = res.get("applied_version") or target_ver or self.update_state["version"]
                self.update_state["version"] = new_ver
                self.update_state["applied_version"] = new_ver
                self.update_state["update_available"] = False
                self.update_state["needs_restart"] = True
                self.update_state["error"] = ""
            self.log(f"★ 已成功更新至 v{new_ver}（共更新 {res.get('files_updated', 0)} 个文件），重启程序后生效")
            out = self.get_update_status()
            out["files_updated"] = res.get("files_updated", 0)
            return out
        except Exception as exc:
            err = str(exc)
            with self.lock:
                self.update_state["updating"] = False
                self.update_state["error"] = err
            self.log(f"⚠ 在线更新失败：{err}")
            out = self.get_update_status()
            out["ok"] = False
            return out
        finally:
            with self.lock:
                self.update_state["updating"] = False

    def shutdown(self):
        with self.lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        self._stop_ev.set()
        if self.hotkey_mgr:
            try:
                self.hotkey_mgr.stop()
            except Exception:
                pass
        try:
            self.overlay.stop()
        except Exception:
            pass
        self._stop_kill_monitor()
        if self.recorder.running:
            try:
                self.recorder.stop()
            except Exception:
                pass
        try:
            obs_control.stop_obs()
        except Exception:
            pass


def make_handler(backend: StudioBackend):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, obj, code=200):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self):
            ln = int(self.headers.get("Content-Length") or 0)
            if ln <= 0:
                return {}
            raw = self.rfile.read(ln)
            try:
                return json.loads(raw.decode("utf-8"))
            except Exception:
                return {}

        def _serve_file(self, path, ctype=None, cache="public, max-age=3600"):
            if not path or not os.path.isfile(path):
                self.send_error(404)
                return
            ctype = ctype or mimetypes.guess_type(path)[0] or "application/octet-stream"
            data = open(path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(data)

        def _serve_media_range(self, path, head_only=False):
            """支持 HTTP Byte-Range (206 Partial Content) 流式播放，开放 Range 分块窗口限流防 10GB+ 文件撑爆线程与磁盘缓存。"""
            if not os.path.isfile(path):
                self.send_error(404)
                return
            try:
                self.connection.settimeout(MEDIA_SOCKET_TIMEOUT)
            except Exception:
                pass
            size = os.path.getsize(path)
            if size <= 0:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            status = 200
            if rng and rng.startswith("bytes="):
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m and (m.group(1) or m.group(2)):
                    if m.group(1):
                        start = int(m.group(1))
                        if m.group(2):
                            end = min(int(m.group(2)), size - 1)
                        else:
                            # 开放区间 Range: bytes=X- 限制单次窗口为 4MB，Edge 按需续拉，避免单线程狂读 13GB
                            end = min(size - 1, start + MEDIA_OPEN_RANGE_MAX - 1)
                    else:
                        # Suffix byte range: bytes=-N
                        suffix = int(m.group(2))
                        start = max(0, size - suffix)
                        end = size - 1
                    if start >= size or end < start:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.end_headers()
                        return
                    status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if head_only:
                return
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(262144, left))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError, OSError):
                        break
                    left -= len(chunk)

        def do_HEAD(self):
            parsed = urllib.parse.urlparse(self.path)
            p = parsed.path
            if p.startswith("/media/"):
                fn = _safe_filename(urllib.parse.unquote(p[len("/media/"):]))
                return self._serve_media_range(os.path.join(VIDEO_DIR, fn), head_only=True)
            self.send_error(404)

        def do_GET(self):
            parsed = urllib.parse.urlparse(self.path)
            p = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if p == "/" or p == "/index.html":
                return self._serve_file(os.path.join(WEB_DIR, "index.html"), "text/html; charset=utf-8", "no-store")
            if p == "/styles.css":
                return self._serve_file(os.path.join(WEB_DIR, "styles.css"), "text/css; charset=utf-8", "no-store")
            if p == "/app.js":
                return self._serve_file(os.path.join(WEB_DIR, "app.js"), "application/javascript; charset=utf-8", "no-store")
            if p == "/app.ico":
                return self._serve_file(os.path.join(BASE, "app.ico"), "image/x-icon")
            if p == "/icon.png":
                return self._serve_file(os.path.join(BASE, "icon.png"), "image/png")
            if p == "/splash_emblem_3d.png":
                return self._serve_file(os.path.join(WEB_DIR, "splash_emblem_3d.png"), "image/png")

            if p.startswith("/assets/agents/"):
                raw_name = urllib.parse.unquote(p[len("/assets/agents/"):])
                if raw_name.lower().endswith(".png"):
                    raw_name = raw_name[:-4]
                ap = agent_icons.icon_path(raw_name)
                return self._serve_file(ap, "image/png")

            if p.startswith("/assets/maps_hd/"):
                mid = _safe_filename(urllib.parse.unquote(p[len("/assets/maps_hd/"):]))
                if mid and not mid.lower().endswith(".png"):
                    mid += ".png"
                hd = os.path.join(BASE, "assets", "maps_hd", mid)
                sd = os.path.join(BASE, "assets", "maps", mid)
                return self._serve_file(hd if os.path.isfile(hd) else sd, "image/png")

            if p.startswith("/media/"):
                fn = _safe_filename(urllib.parse.unquote(p[len("/media/"):]))
                return self._serve_media_range(os.path.join(VIDEO_DIR, fn))

            if p == "/api/state":
                return self._send_json(backend.get_state())
            if p == "/api/videos":
                return self._send_json({"videos": backend.list_videos()})
            if p == "/api/stats":
                return self._send_json(backend.get_stats_payload())
            if p == "/api/wegame/qr/poll":
                sid = (qs.get("sid") or [""])[0]
                return self._send_json(backend.poll_qr(sid))
            if p == "/api/update/status":
                return self._send_json(backend.get_update_status())

            self.send_error(404)

        def do_POST(self):
            p = urllib.parse.urlparse(self.path).path
            body = self._read_json()

            if p == "/api/config":
                return self._send_json(backend.update_config(body))
            if p == "/api/hotkey":
                return self._send_json(backend.update_hotkeys(
                    record_hotkey=body.get("record_hotkey"),
                    marker_hotkey=body.get("marker_hotkey"),
                ))
            if p == "/api/theme":
                return self._send_json(backend.set_theme(body.get("theme", "light"), body.get("page", "")))
            if p == "/api/overlay/preview":
                return self._send_json(backend.preview_overlay(body.get("kind", "start"), body.get("theme")))
            if p == "/api/sound/preview":
                return self._send_json(backend.preview_sound(body.get("kind", "start"), body.get("volume")))
            if p == "/api/player-name":
                return self._send_json(backend.save_player_name(body.get("player_name", "")))
            if p == "/api/autostart":
                try:
                    enabled = bool(body.get("enabled"))
                    res_as = set_next_autostart(enabled)
                    if enabled:
                        if res_as.get("admin"):
                            backend.log("已开启 Next-UI 最高权限开机自启（计划任务，重启自动管理员运行且免弹 UAC）")
                        else:
                            backend.log("已开启普通权限开机自启（点击「以管理员重启」后将自动升级为最高权限计划任务）")
                    else:
                        backend.log("已关闭 Next-UI 开机自启")
                    return self._send_json({
                        "ok": True,
                        "autostart": res_as["enabled"],
                        "autostart_admin": res_as["admin"],
                    })
                except Exception as exc:
                    return self._send_json({"ok": False, "error": str(exc)}, 500)
            if p == "/api/record/toggle":
                return self._send_json(backend.toggle_record())
            if p == "/api/record/marker":
                return self._send_json(backend.add_marker())
            if p == "/api/videos/segments":
                return self._send_json(backend.save_segments(body.get("name", ""), body.get("segments", [])))
            if p == "/api/videos/export":
                return self._send_json(backend.export_video(body.get("name", ""), body.get("mode", "selected"), body.get("index")))
            if p == "/api/videos/delete":
                return self._send_json(backend.delete_video(body.get("name", "")))
            if p == "/api/videos/open-folder":
                return self._send_json(backend.open_folder(body.get("name", ""), body.get("seg_index")))
            if p == "/api/videos/open-system":
                return self._send_json(backend.open_system(body.get("name", "")))
            if p == "/api/stats/manual":
                return self._send_json(backend.add_manual_stat(body))
            if p == "/api/stats/delete":
                return self._send_json(backend.delete_stat(int(body.get("index", -1))))
            if p == "/api/stats/demo":
                return self._send_json(backend.load_demo_stats())
            if p == "/api/wegame/qr/start":
                return self._send_json(backend.start_qr(body.get("kind", "wechat")))
            if p == "/api/wegame/sync":
                return self._send_json(backend.sync_wegame())
            if p == "/api/wegame/logout":
                return self._send_json(backend.logout_wegame())
            if p == "/api/obs/show":
                try:
                    obs_control.show_obs_window()
                    return self._send_json({"ok": True})
                except Exception as exc:
                    return self._send_json({"ok": False, "error": str(exc)})
            if p == "/api/update/config":
                return self._send_json(backend.set_update_url(body.get("update_url", "")))
            if p == "/api/update/check":
                url_arg = body.get("update_url") if "update_url" in body else None
                return self._send_json(backend.check_for_update(url=url_arg, silent=False))
            if p == "/api/update/apply":
                return self._send_json(backend.apply_pending_update())
            if p == "/api/app/relaunch_admin":
                if is_admin():
                    return self._send_json({"ok": True, "already_admin": True})
                if backend.on_relaunch_admin_callback:
                    res = backend.on_relaunch_admin_callback()
                    return self._send_json(res)
                return self._send_json({"ok": False, "error": "当前模式不支持提权重启"})
            if p == "/api/app/restart":
                self._send_json({"ok": True})
                if backend.on_restart_callback:
                    threading.Thread(target=backend.on_restart_callback, daemon=True).start()
                elif backend.on_quit_callback:
                    threading.Thread(target=backend.on_quit_callback, daemon=True).start()
                return
            if p == "/api/app/quit":
                self._send_json({"ok": True})
                if backend.on_quit_callback:
                    threading.Thread(target=backend.on_quit_callback, daemon=True).start()
                return

            self.send_error(404)

    return Handler


def _pick_port(preferred=8788):
    for port in (preferred, preferred + 1, preferred + 2, 0):
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
        except OSError:
            continue
    return 0


def _find_edge():
    for cand in (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ):
        if os.path.exists(cand):
            return cand
    return None


TRAY_CLASS_NAME = "ValorantClipStudioNextUITray"
APP_WINDOW_TITLE_TOKEN = "\u200b"


def _ensure_edge_frame_theme(profile_dir, theme="light"):
    """准备浅色(#FFFFFF)或深色(#0B1018)窗口顶栏主题扩展并关闭 Edge 默认蓝主题。"""
    is_dark = str(theme).lower() == "dark"
    folder = "edge_frame_theme_dark" if is_dark else "edge_frame_theme"
    theme_dir = os.path.join(WEB_DIR, folder)
    manifest_path = os.path.join(theme_dir, "manifest.json")
    try:
        os.makedirs(theme_dir, exist_ok=True)
        if not os.path.isfile(manifest_path):
            colors = {
                "frame": [11, 16, 24],
                "frame_inactive": [11, 16, 24],
                "frame_incognito": [11, 16, 24],
                "toolbar": [11, 16, 24],
                "tab_text": [241, 245, 249],
                "tab_background_text": [241, 245, 249],
                "bookmark_text": [241, 245, 249],
                "ntp_background": [9, 13, 20],
            } if is_dark else {
                "frame": [255, 255, 255],
                "frame_inactive": [255, 255, 255],
                "frame_incognito": [255, 255, 255],
                "toolbar": [255, 255, 255],
                "tab_text": [15, 23, 42],
                "tab_background_text": [15, 23, 42],
                "bookmark_text": [15, 23, 42],
                "ntp_background": [255, 255, 255],
            }
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({
                    "manifest_version": 3,
                    "name": "VAL Clip Studio Dark Frame" if is_dark else "VAL Clip Studio Frame",
                    "version": "1.0",
                    "theme": {"colors": colors},
                }, f, ensure_ascii=False, indent=2)
    except Exception:
        theme_dir = None

    try:
        pref_path = os.path.join(profile_dir, "Default", "Preferences")
        if os.path.isfile(pref_path):
            with open(pref_path, "r", encoding="utf-8") as f:
                prefs = json.load(f)
            br = prefs.setdefault("browser", {})
            if br.get("default_blue_theme_enrolled", True) is not False or br.get("has_used_default_theme", True) is not False:
                br["default_blue_theme_enrolled"] = False
                br["has_used_default_theme"] = False
                with open(pref_path, "w", encoding="utf-8") as f:
                    json.dump(prefs, f, ensure_ascii=False)
    except Exception:
        pass
    return theme_dir


def _get_window_geometry(hwnd):
    if not hwnd:
        return None
    from ctypes import wintypes as wt
    u32 = ctypes.windll.user32
    try:
        is_max = bool(u32.IsZoomed(hwnd))
        rc = wt.RECT()
        if u32.GetWindowRect(hwnd, ctypes.byref(rc)):
            w = max(800, rc.right - rc.left)
            h = max(560, rc.bottom - rc.top)
            return {"maximized": is_max, "x": rc.left, "y": rc.top, "w": w, "h": h}
    except Exception:
        pass
    return None


def _find_app_window(target_pid=None):
    """查找当前已打开的 NextUI 桌面窗口句柄（兼容仅图标无文字的纯白标题栏）。"""
    from ctypes import wintypes as wt
    u32 = ctypes.windll.user32
    matched = []
    cb_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd, _lp):
        try:
            if not u32.IsWindowVisible(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(64)
            u32.GetClassNameW(hwnd, cls, 64)
            if cls.value != "Chrome_WidgetWin_1":
                return True
            rc = wt.RECT()
            u32.GetWindowRect(hwnd, ctypes.byref(rc))
            if (rc.right - rc.left) < 200 or (rc.bottom - rc.top) < 120:
                return True
            n = u32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, buf, n + 1)
            title = buf.value
            if title == APP_WINDOW_TITLE_TOKEN or "VAL Clip Studio NextUI" in title:
                pid = wt.DWORD()
                u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                matched.append((pid.value, hwnd))
        except Exception:
            pass
        return True

    try:
        u32.EnumWindows(cb_type(_cb), 0)
    except Exception:
        pass
    if target_pid:
        for pid, hwnd in matched:
            if pid == target_pid:
                return hwnd
    return matched[0][1] if matched else None


def _focus_app_window(hwnd):
    if not hwnd:
        return False
    u32 = ctypes.windll.user32
    try:
        SW_SHOW, SW_RESTORE = 5, 9
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
        else:
            u32.ShowWindow(hwnd, SW_SHOW)
        u32.BringWindowToTop(hwnd)
        u32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _close_app_window(hwnd):
    if not hwnd:
        return
    try:
        WM_CLOSE = 0x0010
        ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    except Exception:
        pass


def main():
    server_only = "--server-only" in sys.argv
    no_obs = "--no-obs" in sys.argv
    start_in_tray = "--tray" in sys.argv
    relaunch_wait = "--relaunch-wait" in sys.argv
    port_arg = 8788
    for a in sys.argv[1:]:
        if a.startswith("--port="):
            port_arg = int(a.split("=", 1)[1])

    _mutex = None
    if relaunch_wait and not server_only:
        deadline = time.time() + 6.0
        while time.time() < deadline:
            m = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ValorantClipStudioNextUIInstance")
            if ctypes.windll.kernel32.GetLastError() != 183:
                _mutex = m
                break
            ctypes.windll.kernel32.CloseHandle(m)
            time.sleep(0.15)
    if _mutex is None:
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ValorantClipStudioNextUIInstance")
        if not server_only and ctypes.windll.kernel32.GetLastError() == 183:
            # 如果当前是管理员启动，且旧后台实例是普通权限（且未在录制中），自动优雅接管升级为管理员实例
            took_over = False
            if is_admin():
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port_arg}/api/state", timeout=0.8) as resp:
                        old_st = json.loads(resp.read().decode("utf-8"))
                    if not old_st.get("is_admin") and not old_st.get("recording"):
                        ctypes.windll.kernel32.CloseHandle(_mutex)
                        _mutex = None
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{port_arg}/api/app/quit",
                            data=b"{}",
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        try:
                            urllib.request.urlopen(req, timeout=1.2).read()
                        except Exception:
                            pass
                        deadline = time.time() + 5.0
                        while time.time() < deadline:
                            m = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\ValorantClipStudioNextUIInstance")
                            if ctypes.windll.kernel32.GetLastError() != 183:
                                _mutex = m
                                took_over = True
                                break
                            ctypes.windll.kernel32.CloseHandle(m)
                            time.sleep(0.15)
                except Exception:
                    pass
            if not took_over:
                try:
                    hwnd = ctypes.windll.user32.FindWindowW(TRAY_CLASS_NAME, None)
                    if hwnd:
                        ctypes.windll.user32.PostMessageW(hwnd, tray.WM_TRAY_SHOW, 0, 0)
                    else:
                        app_hwnd = _find_app_window()
                        if app_hwnd:
                            _focus_app_window(app_hwnd)
                except Exception:
                    pass
                sys.exit(0)

    port = _pick_port(port_arg)
    backend = StudioBackend(start_obs_bg=not no_obs, start_hotkeys=not server_only)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(backend))
    url = f"http://127.0.0.1:{port}/"
    quit_ev = threading.Event()
    win_lock = threading.Lock()
    win_state = {
        "proc": None,
        "was_open": False,
        "seen_hwnd": False,
        "launched_at": 0.0,
        "last_open_ts": 0.0,
        "frame_theme": None,
        "switching_theme": False,
        "pending_theme": None,
        "splash_played": False,
    }

    edge = _find_edge() if not server_only else None
    profile_dir = os.path.join(BASE, "_edge_profile")
    if edge:
        os.makedirs(profile_dir, exist_ok=True)

    def _spawn_edge_locked(mode, page="", geom=None):
        theme_dir = _ensure_edge_frame_theme(profile_dir, mode)
        show_splash = not win_state["splash_played"]
        if show_splash:
            win_state["splash_played"] = True
        qs = "?splash=1" if show_splash else ""
        frag = f"#page={page}" if page in ("rec", "lib", "stats", "settings") else ""
        target_url = f"{url}{qs}{frag}"
        cmd = [
            edge,
            f"--app={target_url}",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-mode",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-default-apps",
            "--disable-features=msImplicitSignIn,Windows11MicaTitlebar",
        ]
        if geom and geom.get("maximized"):
            cmd.append("--start-maximized")
        elif geom:
            cmd.append(f"--window-position={geom['x']},{geom['y']}")
            cmd.append(f"--window-size={geom['w']},{geom['h']}")
        else:
            cmd.append("--window-size=1320,840")
        if theme_dir:
            cmd.append(f"--load-extension={theme_dir}")
        proc = subprocess.Popen(cmd)
        now = time.time()
        win_state["proc"] = proc
        win_state["was_open"] = True
        win_state["seen_hwnd"] = False
        win_state["launched_at"] = now
        win_state["last_open_ts"] = now
        win_state["frame_theme"] = mode

    def open_or_focus_window():
        if server_only or quit_ev.is_set():
            return
        with win_lock:
            now = time.time()
            cur_pid = win_state["proc"].pid if win_state["proc"] is not None else None
            hwnd = _find_app_window(cur_pid)
            if hwnd:
                _focus_app_window(hwnd)
                win_state["was_open"] = True
                win_state["seen_hwnd"] = True
                return
            # 防止托盘双击在窗口启动瞬间重复拉起两个 Edge 进程
            if now - win_state["last_open_ts"] < 1.2:
                return
            if edge:
                mode = backend.cfg.get("ui_theme", "light")
                _spawn_edge_locked(mode)
            else:
                win_state["last_open_ts"] = now
                import webbrowser
                webbrowser.open(url)

    def switch_window_theme(mode, page=""):
        if server_only or not edge or quit_ev.is_set():
            return
        mode = "dark" if str(mode).lower() == "dark" else "light"
        with win_lock:
            if not win_state["was_open"]:
                return
            if win_state["switching_theme"]:
                # 连续快速切换时排队保存最新目标，不丢弃
                win_state["pending_theme"] = (mode, page)
                return
            if win_state["frame_theme"] == mode:
                return
            win_state["switching_theme"] = True
            next_req = (mode, page)

        try:
            while next_req and not quit_ev.is_set():
                target_mode, target_page = next_req
                with win_lock:
                    if win_state["frame_theme"] == target_mode:
                        next_req = win_state["pending_theme"]
                        win_state["pending_theme"] = None
                        continue
                    cur_pid = win_state["proc"].pid if win_state["proc"] is not None else None
                    hwnd = _find_app_window(cur_pid)
                    if not hwnd:
                        break
                    geom = _get_window_geometry(hwnd)
                    old_proc = win_state["proc"]

                _close_app_window(hwnd)
                deadline = time.time() + 2.2
                while time.time() < deadline:
                    if _find_app_window(cur_pid) is None and (old_proc is None or old_proc.poll() is not None):
                        break
                    time.sleep(0.08)
                if old_proc is not None and old_proc.poll() is None:
                    try:
                        old_proc.terminate()
                        old_proc.wait(timeout=0.8)
                    except Exception:
                        pass
                with win_lock:
                    if quit_ev.is_set():
                        break
                    _spawn_edge_locked(target_mode, page=target_page, geom=geom)
                # 等待新窗口真正就绪，避免下一次排队切换找不到新 hwnd
                wait_new = time.time() + 2.5
                while time.time() < wait_new and not quit_ev.is_set():
                    with win_lock:
                        new_pid = win_state["proc"].pid if win_state["proc"] is not None else None
                    if _find_app_window(new_pid) is not None:
                        break
                    time.sleep(0.08)
                with win_lock:
                    next_req = win_state["pending_theme"]
                    win_state["pending_theme"] = None
        finally:
            with win_lock:
                win_state["switching_theme"] = False
                win_state["pending_theme"] = None

    def do_quit():
        if quit_ev.is_set():
            return
        quit_ev.set()
        if server_only:
            time.sleep(0.15)
            backend.shutdown()
            httpd.shutdown()

    def do_restart():
        if not server_only:
            try:
                py_exe = os.path.join(BASE, "python", "pythonw.exe")
                if not os.path.isfile(py_exe):
                    py_exe = sys.executable
                script = os.path.join(BASE, "next_app.py")
                helper = (
                    "import time, subprocess; time.sleep(1.3); "
                    f"subprocess.Popen([{py_exe!r}, {script!r}], cwd={BASE!r}, close_fds=True)"
                )
                DETACHED = 0x00000008 | 0x00000200 | CREATE_NO_WINDOW
                subprocess.Popen([py_exe, "-c", helper], cwd=BASE, creationflags=DETACHED, close_fds=True)
            except Exception:
                pass
        do_quit()

    def do_relaunch_admin():
        if server_only:
            return {"ok": False, "error": "服务端调试模式不支持 UAC 提权"}
        try:
            py_exe = os.path.join(BASE, "python", "pythonw.exe")
            if not os.path.isfile(py_exe):
                py_exe = sys.executable
            script = os.path.join(BASE, "next_app.py")
            params = f'"{script}" --relaunch-wait'
            rc = ctypes.windll.shell32.ShellExecuteW(None, "runas", py_exe, params, BASE, 1)
            if int(rc) <= 32:
                return {"ok": False, "error": "已取消管理员授权，程序保持当前普通模式运行"}
            threading.Timer(0.18, do_quit).start()
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": f"拉起管理员权限失败：{exc}"}

    backend.on_quit_callback = do_quit
    backend.on_restart_callback = do_restart
    backend.on_relaunch_admin_callback = do_relaunch_admin
    backend.on_theme_changed = switch_window_theme
    print(f"Valorant Clip Studio Next-UI running at {url}", flush=True)

    if server_only:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            backend.shutdown()
        return

    tray_icon = None
    try:
        tray_icon = tray.TrayIcon(
            "VAL Clip Studio NextUI（点击打开主界面）",
            os.path.join(BASE, "app.ico"),
            on_open=open_or_focus_window,
            on_quit=do_quit,
            on_show_obs=obs_control.show_obs_window,
            class_name=TRAY_CLASS_NAME,
        )
        tray_icon.start()
        tray_icon._ready.wait(2.0)
        if not tray_icon.ok:
            backend.log("⚠ 系统托盘图标创建失败，关闭窗口将直接退出程序")
    except Exception as exc:
        tray_icon = None
        backend.log(f"⚠ 系统托盘图标初始化异常：{exc}")

    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    if not start_in_tray:
        open_or_focus_window()
    else:
        backend.log("已按静默托盘模式启动，点击任务栏系统托盘图标可打开主界面")

    try:
        while not quit_ev.is_set():
            if edge:
                should_quit = False
                with win_lock:
                    if win_state["was_open"] and not win_state["switching_theme"]:
                        proc = win_state["proc"]
                        hwnd = _find_app_window(proc.pid if proc is not None else None)
                        if hwnd:
                            win_state["seen_hwnd"] = True
                        proc_alive = proc is not None and proc.poll() is None
                        age = time.time() - win_state["launched_at"]
                        # 窗口已经关闭的判定：无可见窗口，且(进程已退出 或 已出现过窗口后被关闭)且过了启动缓冲期
                        window_closed = (hwnd is None) and (
                            (not proc_alive and age >= 0.8) or (win_state["seen_hwnd"] and age >= 1.2)
                        )
                        if window_closed:
                            win_state["was_open"] = False
                            win_state["seen_hwnd"] = False
                            win_state["proc"] = None
                            keep_in_tray = bool(backend.cfg.get("close_to_tray", True)) and (tray_icon is not None and tray_icon.ok)
                            if keep_in_tray:
                                backend.log("主窗口已关闭，程序保留在任务栏系统托盘后台运行（点击托盘图标可重新打开）")
                            else:
                                backend.log("主窗口已关闭，正在退出程序…")
                                should_quit = True
                if should_quit:
                    quit_ev.set()
                    break
            quit_ev.wait(0.35)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            hwnd = _find_app_window()
            if hwnd:
                _close_app_window(hwnd)
            with win_lock:
                proc = win_state["proc"]
            if proc is not None and proc.poll() is None:
                try:
                    proc.wait(timeout=1.2)
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
        except Exception:
            pass
        if tray_icon is not None:
            try:
                tray_icon.stop()
            except Exception:
                pass
        backend.shutdown()
        try:
            httpd.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    main()
