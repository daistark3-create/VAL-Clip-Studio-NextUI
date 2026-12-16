# -*- coding: utf-8 -*-
"""obs_control.py —— 控制插件目录自带的便携版 OBS（obs-websocket v5）。

用途：录制交给 OBS（游戏捕获 / 窗口捕获 + NVENC），
参数（分辨率 / 帧率 / 码率 / 编码器 / 音源 / 输出目录）由本程序统一下发。
OBS 不可用或出错时，由调用方回退到内置 ffmpeg 录制。
"""
from __future__ import annotations

import json
import os
import subprocess
import time

import websocket

BASE = os.path.dirname(os.path.abspath(__file__))
OBS_DIR = os.path.join(BASE, "tools", "obs")
OBS_EXE = os.path.join(OBS_DIR, "bin", "64bit", "obs64.exe")
OBS_PORT = 4465
CREATE_NO_WINDOW = 0x08000000
_NVENC_AVAILABLE = None

SCENE_NAME = "VAL 录制"
SRC_GAME = "VAL 游戏画面"
SRC_MONITOR = "VAL 桌面画面"
SRC_DESKTOP_AUDIO = "VAL 桌面音频"
SRC_MIC = "VAL 麦克风"


def available():
    return os.path.exists(OBS_EXE)


def has_nvenc():
    """探测本机是否具备 NVIDIA NVENC 运行库（非 N 卡机自动回退 x264）。"""
    global _NVENC_AVAILABLE
    if _NVENC_AVAILABLE is None:
        try:
            import ctypes
            ctypes.WinDLL("nvEncodeAPI64.dll")
            _NVENC_AVAILABLE = True
        except Exception:
            _NVENC_AVAILABLE = False
    return _NVENC_AVAILABLE


def _obs_pids():
    """返回可执行路径精确匹配本目录便携 OBS 的进程 PID 列表。"""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    pids = []
    snap = k32.CreateToolhelp32Snapshot(2, 0)
    if not snap or snap == -1:
        return pids
    try:
        class PE32(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                        ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                        ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                        ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
        pe = PE32()
        pe.dwSize = ctypes.sizeof(PE32)
        target = os.path.normcase(OBS_EXE)
        ok = k32.Process32First(snap, ctypes.byref(pe))
        while ok:
            name = pe.szExeFile.decode("mbcs", errors="ignore").lower()
            if name == "obs64.exe":
                pid = int(pe.th32ProcessID)
                h = k32.OpenProcess(0x1000, False, pid)
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(1024)
                        size = wintypes.DWORD(1024)
                        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            if os.path.normcase(buf.value) == target:
                                pids.append(pid)
                    finally:
                        k32.CloseHandle(h)
            ok = k32.Process32Next(snap, ctypes.byref(pe))
    except Exception:
        pass
    finally:
        k32.CloseHandle(snap)
    return pids


def stop_obs(timeout=1.5):
    """优雅关闭本目录启动的便携版 OBS（不影响用户自行安装的其他 OBS）。"""
    pids = _obs_pids()
    if not pids:
        return True
    try:
        import ctypes
        u = ctypes.windll.user32
        WM_CLOSE = 0x0010
        for h in _obs_windows():
            u.PostMessageW(h, WM_CLOSE, 0, 0)
    except Exception:
        pass
    deadline = time.time() + max(0.3, float(timeout))
    while time.time() < deadline:
        if not _obs_pids():
            break
        time.sleep(0.15)
    # 超时仍未退出时仅结束属于本目录 OBS_EXE 的进程
    if _obs_pids():
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            for pid in _obs_pids():
                h = k32.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
                if h:
                    try:
                        k32.TerminateProcess(h, 0)
                    finally:
                        k32.CloseHandle(h)
        except Exception:
            pass
        time.sleep(0.2)
    # 清理 .sentinel，避免下次启动弹安全模式提示
    try:
        import shutil
        sentinel = os.path.join(OBS_DIR, "config", "obs-studio", ".sentinel")
        if os.path.isdir(sentinel):
            shutil.rmtree(sentinel, ignore_errors=True)
        elif os.path.exists(sentinel):
            os.chmod(sentinel, 0o666)
            os.remove(sentinel)
    except Exception:
        pass
    return not _obs_pids()


def _port_open(port=OBS_PORT):
    import socket

    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _obs_ini_path():
    return os.path.join(OBS_DIR, "config", "obs-studio", "user.ini")


def disable_obs_tray():
    """让 OBS 不往系统通知区域挂图标（改它的 user.ini）。"""
    try:
        p = _obs_ini_path()
        if not os.path.exists(p):
            return
        lines = open(p, "r", encoding="utf-8").read().splitlines()
        out = []
        in_basic = False
        seen_section = False
        seen_key = False
        for line in lines:
            s = line.strip()
            if s.startswith("[") and s.endswith("]"):
                if in_basic and not seen_key:
                    out.append("SysTrayEnabled=false")
                    seen_key = True
                in_basic = (s == "[BasicWindow]")
                seen_section = seen_section or in_basic
                out.append(line)
                continue
            if in_basic and s.startswith("SysTrayEnabled"):
                out.append("SysTrayEnabled=false")
                seen_key = True
                continue
            out.append(line)
        if in_basic and not seen_key:
            out.append("SysTrayEnabled=false")
        if not seen_section:
            out += ["[BasicWindow]", "SysTrayEnabled=false"]
        open(p, "w", encoding="utf-8", newline="\n").write("\n".join(out) + "\n")
    except Exception:
        pass


def _obs_windows():
    """返回属于 OBS 进程的顶层窗口句柄。"""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    out = []

    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        try:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
                k32.CloseHandle(h)
                if ok and os.path.normcase(buf.value) == os.path.normcase(OBS_EXE):
                    # 只收 OBS 主窗口（标题 "OBS x.y.z ..."）；Qt 还有一堆 _q_titlebar 内部窗口
                    n = user32.GetWindowTextLengthW(hwnd)
                    if n > 0 and not user32.GetWindow(hwnd, 4):
                        tb = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(hwnd, tb, n + 1)
                        if tb.value.upper().startswith("OBS"):
                            out.append(hwnd)
        except Exception:
            pass
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return out


def hide_obs_window():
    import ctypes
    for h in _obs_windows():
        ctypes.windll.user32.ShowWindow(h, 0)     # SW_HIDE


def show_obs_window():
    import ctypes
    u = ctypes.windll.user32
    for h in _obs_windows():
        u.ShowWindow(h, 9)                       # SW_RESTORE
        u.SetForegroundWindow(h)


def _hide_watcher(seconds=14.0):
    """OBS 主窗口常比端口晚出现：后台多压一会儿，保证不弹到桌面。"""
    import threading
    import time

    def work():
        t0 = time.time()
        while time.time() - t0 < seconds:
            try:
                if _obs_windows():
                    hide_obs_window()
            except Exception:
                pass
            time.sleep(0.2)

    threading.Thread(target=work, daemon=True).start()


def wait_ready(timeout=20):
    """等 OBS websocket 能真正应答（刚启动时会回 207 OBS is not ready）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _port_open():
            try:
                c = OBSClient()
                try:
                    r = c.call("GetSceneList")
                    if r.get("requestStatus", {}).get("result"):
                        return True
                finally:
                    c.close()
            except Exception:
                pass
        time.sleep(0.4)
    return False


def ensure_obs_ws_port(port=OBS_PORT):
    """确保随包 OBS 使用独立 WebSocket 端口，避免与用户自行安装的 OBS (4455) 冲突。"""
    try:
        p = os.path.join(OBS_DIR, "config", "obs-studio", "plugin_config", "obs-websocket", "config.json")
        if not os.path.exists(p):
            return
        with open(p, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if cfg.get("server_port") != port or not cfg.get("server_enabled", True) or cfg.get("auth_required", False):
            cfg["server_port"] = int(port)
            cfg["server_enabled"] = True
            cfg["auth_required"] = False
            with open(p, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def start_obs(timeout=40):
    """确保 OBS 正在运行且 websocket 就绪，返回 True/False。"""
    if _port_open():
        try:
            hide_obs_window()      # 之前被「显示 OBS 窗口」叫出来过，这里再收起
        except Exception:
            pass
        _hide_watcher(3.0)
        return wait_ready(10)
    if not available():
        return False
    disable_obs_tray()
    ensure_obs_ws_port(OBS_PORT)
    try:
        # 上次异常退出会留 .sentinel，OBS 会弹安全模式框挡住启动
        try:
            import shutil
            sentinel = os.path.join(OBS_DIR, "config", "obs-studio", ".sentinel")
            if os.path.isdir(sentinel):
                shutil.rmtree(sentinel, ignore_errors=True)
            elif os.path.exists(sentinel):
                os.chmod(sentinel, 0o666)
                os.remove(sentinel)
        except Exception:
            pass
        subprocess.Popen([OBS_EXE, "--portable", "--minimize-to-tray",
                          "--disable-shutdown-check"],
                         cwd=os.path.dirname(OBS_EXE),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    except Exception:
        return False
    t0 = time.time()
    hidden = False
    while time.time() - t0 < timeout:
        if not hidden:
            try:
                if _obs_windows():
                    hide_obs_window()
                    hidden = True
            except Exception:
                pass
        if _port_open():
            # OBS 主窗口可能在端口就绪后才出现，多压两次
            for _ in range(4):
                try:
                    hide_obs_window()
                except Exception:
                    pass
                time.sleep(0.35)
                if not _obs_windows():
                    break
            try:
                hide_obs_window()
            except Exception:
                pass
            if wait_ready(max(3, timeout - (time.time() - t0))):
                try:
                    hide_obs_window()
                except Exception:
                    pass
                _hide_watcher()
                return True
            return False
        time.sleep(0.3)
    return False


class OBSClient:
    def __init__(self, port=OBS_PORT, timeout=10):
        self.ws = websocket.create_connection(f"ws://127.0.0.1:{port}", timeout=timeout)
        self._seq = 0
        try:
            hello = json.loads(self.ws.recv())
        except Exception:
            hello = {}
        self.hello = hello
        self.ws.send(json.dumps({"op": 1, "d": {"rpcVersion": 1}}))
        r = json.loads(self.ws.recv())
        self.identified = bool(r.get("d", {}).get("negotiatedRpcVersion"))

    def call(self, request_type, **data):
        self._seq += 1
        rid = str(self._seq)
        self.ws.send(json.dumps({"op": 6, "d": {
            "requestType": request_type, "requestId": rid, "requestData": data}}))
        deadline = time.time() + 12
        while time.time() < deadline:
            msg = json.loads(self.ws.recv())
            if msg.get("op") == 7 and msg.get("d", {}).get("requestId") == rid:
                return msg["d"]
        raise TimeoutError(f"OBS 无响应：{request_type}")

    def ok(self, request_type, **data):
        r = self.call(request_type, **data)
        st = r.get("requestStatus", {})
        return bool(st.get("result"))

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def configure(client, cfg, out_dir, audio_mode="both"):
    """把本程序的录制参数下发到 OBS：分辨率 / 帧率 / 码率 / 编码器 / 音源 / 输出目录。"""
    from_ui = cfg.get("resolution", 0)
    try:
        from_ui = int(from_ui)
    except Exception:
        from_ui = 0
    size = None
    try:
        import ValorantClipStudio as _v
        presets = getattr(_v, "RESOLUTIONS", None)
        if presets and 0 <= from_ui < len(presets):
            _, w, h = presets[from_ui]
            if w and h:
                size = (w, h)
    except Exception:
        size = None
    if size is None:
        try:
            import ctypes
            u = ctypes.windll.user32
            sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            size = (sw, sh) if sw and sh else (1920, 1080)
        except Exception:
            size = (1920, 1080)
    fps = int(cfg.get("fps", 60) or 60)
    bitrate = int(cfg.get("bitrate_mbps", 30) or 30)
    encoder = "obs_nvenc_h264_tex"
    nvenc_fallback = False
    try:
        if cfg.get("encoder") == "x264":
            encoder = "obs_x264"
        elif not has_nvenc():
            encoder = "obs_x264"
            nvenc_fallback = True
    except Exception:
        pass

    client.call("SetVideoSettings", fpsNumerator=fps, fpsDenominator=1,
                baseWidth=size[0], baseHeight=size[1],
                outputWidth=size[0], outputHeight=size[1])
    for k, v in (("FilePath", out_dir), ("RecFormat2", "mp4"),
                 ("RecEncoder", encoder), ("VBitrate", bitrate * 1000),
                 ("ABitrate", 192), ("UseAdvanced", "false")):
        client.call("SetProfileParameter", parameterCategory="SimpleOutput",
                    parameterName=k, parameterValue=str(v))
    for k, v in (("SampleRate", "48000"), ("ChannelSetup", "Stereo")):
        client.call("SetProfileParameter", parameterCategory="Audio",
                    parameterName=k, parameterValue=str(v))

    _ensure_scene(client, audio_mode, canvas_size=size)
    return {"encoder": encoder, "nvenc_fallback": nvenc_fallback}


def _ensure_scene(client, audio_mode, canvas_size=(1920, 1080)):
    scenes = [s["sceneName"] for s in client.call("GetSceneList")["responseData"]["scenes"]]
    if SCENE_NAME not in scenes:
        client.call("CreateScene", sceneName=SCENE_NAME)
    items = client.call("GetSceneItemList", sceneName=SCENE_NAME)["responseData"]["sceneItems"]
    have = {it["sourceName"] for it in items}
    inputs = [i["inputName"] for i in client.call("GetInputList")["responseData"]["inputs"]]

    def add_input(name, kind, settings=None):
        if name not in inputs:
            # CreateInput 带 sceneName 时 OBS 会自动把源加进场景，不要再 CreateSceneItem
            client.call("CreateInput", sceneName=SCENE_NAME, inputName=name,
                        inputKind=kind, inputSettings=settings or {})
            inputs.append(name)

    add_input(SRC_MONITOR, "monitor_capture", {"capture_cursor": True})
    add_input(SRC_GAME, "game_capture", {"capture_mode": "any_fullscreen"})
    add_input(SRC_DESKTOP_AUDIO, "wasapi_output_capture",
              {"device_id": "default", "use_device_timing": False})
    add_input(SRC_MIC, "wasapi_input_capture",
              {"device_id": "default", "use_device_timing": False})

    # 清理历史遗留的重复项（同名场景项只保留第一个）
    items2 = client.call("GetSceneItemList", sceneName=SCENE_NAME)["responseData"]["sceneItems"]
    seen = set()
    for it in items2:
        if it["sourceName"] in seen:
            try:
                client.call("RemoveSceneItem", sceneName=SCENE_NAME,
                            sceneItemId=it["sceneItemId"])
            except Exception:
                pass
        else:
            seen.add(it["sourceName"])
    # 源存在但不在场景里时补回来
    for name in (SRC_MONITOR, SRC_GAME, SRC_DESKTOP_AUDIO, SRC_MIC):
        if name not in seen:
            try:
                client.call("CreateSceneItem", sceneName=SCENE_NAME, sourceName=name,
                            sceneItemEnabled=True)
            except Exception:
                pass

    # 桌面捕获源必须指定 monitor_id，否则 OBS 默认不抓任何显示器
    try:
        props = client.call("GetInputPropertiesListPropertyItems",
                            inputName=SRC_MONITOR, propertyName="monitor_id")
        pitems = props.get("responseData", {}).get("propertyItems") or []
        mval = next((it.get("itemValue") for it in pitems
                     if it.get("itemEnabled") and it.get("itemValue") not in ("DUMMY", "")), None)
        if mval:
            cur = client.call("GetInputSettings", inputName=SRC_MONITOR)
            st = dict(cur.get("responseData", {}).get("inputSettings", {}))
            if st.get("monitor_id") != mval or not st.get("capture_cursor"):
                st["monitor_id"] = mval
                st["capture_cursor"] = True
                client.call("SetInputSettings", inputName=SRC_MONITOR,
                            inputSettings=st, overlay=True)
    except Exception:
        pass

    # 图层顺序：桌面垫底，游戏画面覆盖在上面（游戏没开/没抓到 → 回退显示桌面，而不是黑屏）
    # 同时给两个视频源设置 OBS_BOUNDS_STRETCH 铺满画布，避免 4:3 拉伸游戏在 16:9 画布上出现左右黑边
    try:
        its = client.call("GetSceneItemList", sceneName=SCENE_NAME)["responseData"]["sceneItems"]
        by_name = {it["sourceName"]: it for it in its}
        order = [SRC_MONITOR, SRC_GAME]
        cw = float(canvas_size[0] if canvas_size and canvas_size[0] else 1920)
        ch = float(canvas_size[1] if canvas_size and canvas_size[1] else 1080)
        transform = {
            "positionX": 0.0,
            "positionY": 0.0,
            "alignment": 5,                  # 左上角对齐 (OBS_ALIGN_TOP | OBS_ALIGN_LEFT)
            "boundsType": "OBS_BOUNDS_STRETCH",
            "boundsAlignment": 0,            # 边界框内居中
            "boundsWidth": cw,
            "boundsHeight": ch,
            "cropLeft": 0,
            "cropRight": 0,
            "cropTop": 0,
            "cropBottom": 0,
        }
        for idx, nm in enumerate(order):
            it = by_name.get(nm)
            if it is not None:
                client.call("SetSceneItemIndex", sceneName=SCENE_NAME,
                            sceneItemId=it["sceneItemId"], sceneItemIndex=idx)
                try:
                    client.call("SetSceneItemTransform", sceneName=SCENE_NAME,
                                sceneItemId=it["sceneItemId"], sceneItemTransform=transform)
                except Exception:
                    pass
    except Exception:
        pass

    # 限幅器：麦克风 + 系统声叠加时防削波（炸麦）
    for nm in (SRC_DESKTOP_AUDIO, SRC_MIC):
        try:
            fl = client.call("GetSourceFilterList", sourceName=nm)["responseData"]["filters"]
            if not any(x.get("filterKind") == "limiter_filter" for x in fl):
                client.call("CreateSourceFilter", sourceName=nm, filterName="防削波限幅",
                            filterKind="limiter_filter",
                            filterSettings={"limit": -1.0, "release_time": 60})
        except Exception:
            pass

    # 关掉 OBS 自带的全局音频设备（通过 GetSpecialInputs 动态获取，兼容中英文系统与多路设备）：
    # 它们会不管场景一直混进输出，和我们的 VAL 音源重复，等于每路抓两遍 → 炸麦
    special_names = []
    try:
        sp = client.call("GetSpecialInputs").get("responseData") or {}
        for key in ("desktop1", "desktop2", "mic1", "mic2", "mic3", "mic4"):
            val = sp.get(key)
            if isinstance(val, str) and val and val not in special_names:
                special_names.append(val)
    except Exception:
        pass
    if not special_names:
        special_names = ["桌面音频", "麦克风/辅助音频", "Desktop Audio", "Mic/Aux"]
    for gname in special_names:
        try:
            client.call("SetInputMute", inputName=gname, inputMuted=True)
        except Exception:
            pass
    # 两路源各降 6 dB，避免两路相加再顶到 0 dBFS
    for nm in (SRC_DESKTOP_AUDIO, SRC_MIC):
        try:
            client.call("SetInputVolume", inputName=nm, inputVolumeDb=-6.0)
        except Exception:
            pass

    # 按音源模式静音
    mute = {
        SRC_DESKTOP_AUDIO: audio_mode in ("off", "mic"),
        SRC_MIC: audio_mode in ("off", "system"),
    }
    for name, m in mute.items():
        try:
            client.call("SetInputMute", inputName=name, inputMuted=m)
        except Exception:
            pass
    client.call("SetCurrentProgramScene", sceneName=SCENE_NAME)


def record_state():
    """True=正在录, False=OBS 活着但没在录, None=连不上 OBS。"""
    if not _port_open():
        return None
    try:
        c = OBSClient()
        try:
            d = c.call("GetRecordStatus").get("responseData", {})
            return bool(d.get("outputActive"))
        finally:
            c.close()
    except Exception:
        return None


def start_record(client):
    st = client.call("GetRecordStatus").get("responseData", {})
    if st.get("outputActive"):
        return True
    return client.ok("StartRecord")


def stop_record(client):
    return client.call("StopRecord")
