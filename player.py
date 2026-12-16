# -*- coding: utf-8 -*-
"""player.py —— 内置播放器：左侧片段列表 + 自适应画面 + 时间轴 + 片段导出。

工作方式：
  1. 播放/拖动时间轴浏览录像；「标记入点 / 标记出点」划定一段
  2. 「添加为片段」把它加进左侧列表（保存在 <视频>.clips.json，关掉再开还在）
  3. 点列表里的片段 → 画面跳到该段起点，时间轴显示这一段的入出点
  4. 「导出选中 / 全部导出」按关键帧对齐切片，输出到 剪辑 目录

支持画面与音频预览；导出的片段保留原声。
"""
from __future__ import annotations

import io
import json
import os
import queue
import re
import subprocess
import threading
import time
import tkinter as tk
from tkinter import simpledialog

import keyframes

try:
    from PIL import Image, ImageTk
except Exception:                       # 没有 PIL 时退化为原来的按字节解码
    Image = ImageTk = None

PREVIEW_FPS = 60
MAX_PREVIEW_HEIGHT = 1080
JPEG_QUALITY = 3
CREATE_NO_WINDOW = 0x08000000


def probe_duration(ffmpeg, path):
    try:
        p = subprocess.run([ffmpeg, "-hide_banner", "-i", path],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=CREATE_NO_WINDOW)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", p.stderr)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def probe_size(ffmpeg, path):
    try:
        p = subprocess.run([ffmpeg, "-hide_banner", "-i", path],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=CREATE_NO_WINDOW)
        m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", p.stderr)
        if m:
            return int(m.group(1)), int(m.group(2))
    except Exception:
        pass
    return 1920, 1080


class Decoder(threading.Thread):
    def __init__(self, ffmpeg, path, start, out_queue, size):
        super().__init__(daemon=True)
        self.ffmpeg, self.path, self.start_at = ffmpeg, path, start
        self.q, self.size = out_queue, size
        self.proc = None
        self.stop_flag = threading.Event()

    def run(self):
        w, h = self.size
        args = [self.ffmpeg, "-hide_banner", "-loglevel", "error",
                "-ss", f"{self.start_at:.3f}", "-i", self.path,
                "-vf", f"scale={w}:{h}:flags=fast_bilinear,fps={PREVIEW_FPS}",
                "-f", "image2pipe", "-vcodec", "mjpeg",
                "-q:v", str(JPEG_QUALITY), "-"]
        try:
            self.proc = subprocess.Popen(args, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL,
                                         creationflags=CREATE_NO_WINDOW)
        except Exception:
            return
        buf = b""
        next_due = time.monotonic()
        while not self.stop_flag.is_set():
            chunk = self.proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                s = buf.find(b"\xff\xd8")
                e = buf.find(b"\xff\xd9", s + 2) if s >= 0 else -1
                if s < 0 or e < 0:
                    if len(buf) > 4 * 1024 * 1024:
                        buf = buf[-1024 * 1024:]
                    break
                frame = buf[s:e + 2]
                buf = buf[e + 2:]
                try:
                    img = Image.open(io.BytesIO(frame))     # 在解码线程里做 JPEG 解码
                    img.load()
                    self.q.put_nowait(img)
                except queue.Full:
                    pass
                except Exception:
                    pass
                next_due += 1.0 / PREVIEW_FPS
                delay = next_due - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                else:
                    next_due = time.monotonic()
        self._kill()

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
            except Exception:
                pass

    def stop(self):
        self.stop_flag.set()
        self._kill()


def grab_still(ffmpeg, path, t, size):
    w, h = size
    args = [ffmpeg, "-hide_banner", "-loglevel", "error",
            "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1",
            "-vf", f"scale={w}:{h}",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", str(JPEG_QUALITY), "-"]
    try:
        p = subprocess.run(args, capture_output=True, timeout=30,
                           creationflags=CREATE_NO_WINDOW)
        data = p.stdout or b""
        return data if data.startswith(b"\xff\xd8") else None
    except Exception:
        return None


def fmt(sec):
    sec = max(0, int(sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"



def ask_text(parent, title, prompt, initial="", icon_path=None):
    """自定义输入框：居中、带插件图标（避免 Tk 默认的羽毛笔窗口）。"""
    top = tk.Toplevel(parent)
    top.withdraw()
    top.title(title)
    top.configure(bg="#FFFFFF")
    top.resizable(False, False)
    try:
        top.transient(parent)
    except Exception:
        pass
    if icon_path and os.path.exists(icon_path):
        try:
            top.iconbitmap(icon_path)
        except Exception:
            pass
    body = tk.Frame(top, bg="#FFFFFF")
    body.pack(fill="both", expand=True, padx=22, pady=16)
    tk.Label(body, text=prompt, bg="#FFFFFF", fg="#17191E",
             font=("Microsoft YaHei UI", 11)).pack(anchor="w")
    var = tk.StringVar(value=initial or "")
    ent = tk.Entry(body, textvariable=var, width=32, font=("Microsoft YaHei UI", 11),
                   relief="flat", highlightthickness=1, highlightbackground="#E4E6E9")
    ent.pack(fill="x", pady=(10, 0))
    ent.focus_set()
    ent.select_range(0, "end")
    state = {"ok": False}

    def ok(_=None):
        state["ok"] = True
        top.destroy()

    def cancel(_=None):
        top.destroy()

    btns = tk.Frame(top, bg="#FFFFFF")
    btns.pack(fill="x", padx=22, pady=(0, 16))
    tk.Button(btns, text="取消", command=cancel, relief="flat", bd=0, cursor="hand2",
              bg="#FFFFFF", fg="#17191E", activebackground="#EEF0F3",
              highlightthickness=1, highlightbackground="#E4E6E9",
              font=("Microsoft YaHei UI", 10), padx=26, pady=6).pack(side="right")
    tk.Button(btns, text="确定", command=ok, relief="flat", bd=0, cursor="hand2",
              bg="#E5484D", fg="#FFFFFF", activebackground="#D93636", activeforeground="#FFFFFF",
              font=("Microsoft YaHei UI", 10, "bold"), padx=26, pady=7).pack(side="right", padx=(0, 10))
    top.bind("<Return>", ok)
    top.bind("<Escape>", cancel)
    top.protocol("WM_DELETE_WINDOW", cancel)
    top.update_idletasks()
    w, h = max(top.winfo_reqwidth(), 360), max(top.winfo_reqheight(), 150)
    try:
        root = parent.winfo_toplevel()
        x = root.winfo_rootx() + max(0, (root.winfo_width() - w) // 2)
        y = root.winfo_rooty() + max(0, (root.winfo_height() - h) // 2)
    except Exception:
        x = y = 100
    top.geometry(f"{w}x{h}+{x}+{y}")
    top.deiconify()
    try:
        top.grab_set()
        top.focus_force()
    except Exception:
        pass
    top.wait_window()
    return var.get().strip() if state["ok"] else None


class ConfirmDialog(tk.Toplevel):
    """自定义确认框：居中于父窗口、带插件图标、比系统 messagebox 稍大。"""

    def __init__(self, parent, title, message, icon_path=None,
                 ok_text="确定", cancel_text="取消",
                 bg="#F6F6F3", card="#FFFFFF", text="#17191E", muted="#5F6670",
                 accent="#E5484D", border="#E4E6E9", font="Microsoft YaHei UI"):
        super().__init__(parent)
        self.result = False
        self.withdraw()
        self.title(title)
        self.configure(bg=card)
        self.resizable(False, False)
        self.transient(parent)
        self._photo = None

        if icon_path and os.path.exists(icon_path):
            try:
                from PIL import Image, ImageTk
                im = Image.open(icon_path).convert("RGBA")
                im = im.resize((40, 40), Image.LANCZOS)
                self._photo = ImageTk.PhotoImage(im)
                big = ImageTk.PhotoImage(im.resize((64, 64), Image.LANCZOS))
                self._big_icon = big
                try:
                    self.iconphoto(True, big)
                except Exception:
                    pass
            except Exception:
                self._photo = None

        body = tk.Frame(self, bg=card)
        body.pack(fill="both", expand=True, padx=22, pady=18)

        if self._photo is not None:
            tk.Label(body, image=self._photo, bg=card).pack(side="left", padx=(0, 16))
        tk.Label(body, text=message, bg=card, fg=text, font=(font, 11),
                 wraplength=300, justify="left").pack(side="left", anchor="w", expand=True)

        btns = tk.Frame(self, bg=card)
        btns.pack(fill="x", padx=22, pady=(0, 18))
        # 先 pack 的靠最右：取消在最右，确定在它左边（与系统弹窗顺序一致）
        self._cancel_btn = tk.Button(btns, text=cancel_text, command=self._cancel, relief="flat",
                                     bd=0, cursor="hand2", bg=card, fg=text,
                                     activebackground="#EEF0F3", highlightthickness=1,
                                     highlightbackground=border, font=(font, 10),
                                     padx=26, pady=6)
        self._cancel_btn.pack(side="right")
        tk.Button(btns, text=ok_text, command=self._ok, relief="flat", bd=0, cursor="hand2",
                  bg=accent, fg="#FFFFFF", activebackground="#D93636", activeforeground="#FFFFFF",
                  font=(font, 10, "bold"), padx=26, pady=7).pack(side="right", padx=(0, 10))

        self.bind("<Return>", lambda e: self._cancel())   # 回车=取消，防误删
        self.bind("<Escape>", lambda e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self._center(parent)
        self.deiconify()
        self.grab_set()
        self.focus_force()

    def _center(self, parent):
        self.update_idletasks()
        w = max(self.winfo_reqwidth(), 420)
        h = max(self.winfo_reqheight(), 170)
        try:
            top = parent.winfo_toplevel()
            px, py = top.winfo_rootx(), top.winfo_rooty()
            pw, ph = top.winfo_width(), top.winfo_height()
        except Exception:
            px = py = 0
            pw, ph = self.winfo_screenwidth(), self.winfo_screenheight()
        x = px + max(0, (pw - w) // 2)
        y = py + max(0, (ph - h) // 2)
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _ok(self):
        self.result = True
        self.destroy()

    def _cancel(self):
        self.result = False
        self.destroy()

    def show(self):
        self.wait_window()
        return self.result


class VideoPlayer(tk.Frame):
    def __init__(self, master, ffmpeg, path, clip_dir, markers=None,
                 on_clip=None, on_delete=None, bg="#F6F6F3", card="#FFFFFF", text="#17191E",
                 muted="#5F6670", accent="#E5484D", border="#E4E6E9", font="Microsoft YaHei UI"):
        super().__init__(master, bg=bg)
        self.ffmpeg = ffmpeg
        self.path = path
        self.clip_dir = clip_dir
        self.markers = list(markers or [])
        self.on_clip = on_clip
        self.on_delete = on_delete
        self.C = dict(bg=bg, card=card, text=text, muted=muted, accent=accent, border=border, font=font)
        self.duration = probe_duration(ffmpeg, path)
        self.video_w, self.video_h = probe_size(ffmpeg, path)
        self.position = 0.0
        self.playing = False
        self.decoder = None
        self.audio = None
        self.volume = 0.8
        self.frames = queue.Queue(maxsize=8)
        self._photo = None
        self._in = None
        self._out = None
        self.preview_size = (960, 540)
        self._resize_job = None
        self._still_job = 0
        self._still_cache = {}
        self._still_busy = False
        self._dragging = False
        self._drag_was_playing = False
        self._last_drag_req = 0.0
        self._play_t0 = 0.0
        self._play_pos0 = 0.0
        self._stop_at = None
        self.segments = self._load_clips()

        self._build()
        try:
            import ctypes
            ctypes.windll.winmm.timeBeginPeriod(1)
            self._timer_raised = True
        except Exception:
            self._timer_raised = False
        self.after(30, self._pump)
        self.after(120, self._on_resize)
        self.after(300, lambda: self.seek(0))

    # ---------- 片段存取 ----------
    def _clips_path(self):
        return self.path + ".clips.json"

    def _load_clips(self):
        try:
            with open(self._clips_path(), "r", encoding="utf-8-sig") as f:
                data = json.load(f)
            return [c for c in data if isinstance(c, dict) and "start" in c and "end" in c]
        except Exception:
            return []

    def _save_clips(self):
        try:
            path = self._clips_path()
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.segments, f, ensure_ascii=False, indent=2)
            os.replace(tmp, path)       # 隐藏属性文件不能用 "w" 直接覆盖
            try:
                import fileutil
                fileutil.hide_sidecar(path)
            except Exception:
                pass
        except Exception:
            pass

    # ---------- UI ----------
    def _build(self):
        C = self.C
        wrap = tk.Frame(self, bg=C["card"], highlightbackground=C["border"], highlightthickness=1)
        wrap.pack(fill="both", expand=True, padx=10, pady=10)

        body = tk.Frame(wrap, bg=C["card"])
        body.pack(fill="both", expand=True)

        # 左侧片段列表
        side = tk.Frame(body, bg=C["card"], width=250)
        side.pack(side="left", fill="y", padx=(10, 6), pady=8)
        side.pack_propagate(False)
        tk.Label(side, text="片段", bg=C["card"], fg=C["text"],
                 font=(C["font"], 11, "bold")).pack(anchor="w")
        self.lbl_side_hint = tk.Label(side, text="标记入点/出点后点「添加为片段」",
                                      bg=C["card"], fg=C["muted"], font=(C["font"], 8),
                                      wraplength=230, justify="left")
        self.lbl_side_hint.pack(anchor="w", pady=(2, 6))
        self.lst = tk.Listbox(side, bg="#EEF0F3", fg=C["text"], relief="flat", bd=0,
                              highlightthickness=0, font=(C["font"], 9),
                              selectbackground=C["accent"], selectforeground="#FFFFFF",
                              activestyle="none")
        self.lst.pack(fill="both", expand=True)
        self.lst.bind("<<ListboxSelect>>", self._on_seg_select)
        self.lst.bind("<Double-Button-1>", lambda e: self.play_segment())

        sbtns = tk.Frame(side, bg=C["card"])
        sbtns.pack(fill="x", pady=(6, 0))
        self._btn(sbtns, "重命名", self.rename_segment).pack(side="left", padx=(0, 4))
        self._btn(sbtns, "删除", self.delete_segment).pack(side="left")
        sbtns2 = tk.Frame(side, bg=C["card"])
        sbtns2.pack(fill="x", pady=(4, 0))
        self._btn(sbtns2, "导出选中", self.export_selected, primary=True).pack(side="left")
        self._btn(sbtns2, "全部导出", self.export_all).pack(side="left", padx=4)

        # 右侧播放区
        right = tk.Frame(body, bg=C["card"])
        right.pack(side="left", fill="both", expand=True, padx=(0, 10), pady=8)
        self.screen = tk.Label(right, bg="#101216", fg=C["muted"], text="正在载入…",
                               font=(C["font"], 11))
        self.screen.pack(fill="both", expand=True)
        self.screen.bind("<Configure>", self._on_resize)

        self.timeline = tk.Canvas(right, height=34, bg=C["card"], highlightthickness=0)
        self.timeline.pack(fill="x", pady=(6, 0))
        self.timeline.bind("<Button-1>", self._on_timeline_press)
        self.timeline.bind("<B1-Motion>", self._on_timeline_drag)
        self.timeline.bind("<ButtonRelease-1>", self._on_timeline_release)

        bar = tk.Frame(right, bg=C["card"])
        bar.pack(fill="x", pady=(2, 0))
        self.lbl_pos = tk.Label(bar, text="00:00 / 00:00", bg=C["card"], fg=C["muted"],
                                font=("Consolas", 10))
        self.lbl_pos.pack(side="left")
        self.lbl_res = tk.Label(bar, text="", bg=C["card"], fg=C["muted"], font=("Consolas", 9))
        self.lbl_res.pack(side="left", padx=10)

        # 预览音量：红色竖条 + 扬声器图标，越高越响；只影响试听，不影响导出
        self.vol_canvas = tk.Canvas(bar, width=12, height=32, bg=C["card"],
                                    highlightthickness=0, cursor="hand2")
        self.vol_canvas.pack(side="left", padx=(6, 3))
        self.vol_canvas.bind("<Button-1>", self._on_volume)
        self.vol_canvas.bind("<B1-Motion>", self._on_volume)
        self._draw_volume()

        self.spk_canvas = tk.Canvas(bar, width=15, height=16, bg=C["card"],
                                    highlightthickness=0)
        self.spk_canvas.pack(side="left", padx=(0, 4))
        self._draw_speaker()
        self.lbl_vol = tk.Label(bar, text="80%", bg=C["card"], fg=C["muted"],
                                font=("Consolas", 9))
        self.lbl_vol.pack(side="left", padx=(0, 10))
        self.lbl_marks = tk.Label(bar, text=f"打点 {len(self.markers)}", bg=C["card"],
                                  fg=C["muted"], font=(C["font"], 9))
        self.lbl_marks.pack(side="right")

        # 底部控制
        btns = tk.Frame(wrap, bg=C["card"])
        btns.pack(fill="x", padx=10, pady=(4, 10))
        self.btn_play = self._btn(btns, "▶ 播放", self.toggle, primary=True)
        self.btn_play.pack(side="left")
        self._btn(btns, "⏮ -5s", lambda: self.seek(self.position - 5)).pack(side="left", padx=6)
        self._btn(btns, "+5s ⏭", lambda: self.seek(self.position + 5)).pack(side="left")
        self._btn(btns, "上一个打点", self.prev_marker).pack(side="left", padx=6)
        self._btn(btns, "下一个打点", self.next_marker).pack(side="left")
        self._btn(btns, "标记入点", self.set_in).pack(side="left", padx=6)
        self._btn(btns, "标记出点", self.set_out).pack(side="left")
        self._btn(btns, "添加为片段", self.add_segment, primary=True).pack(side="left", padx=6)
        self.lbl_clip = tk.Label(wrap, text="", bg=C["card"], fg=C["muted"], font=(C["font"], 9))
        self.lbl_clip.pack(anchor="w", padx=12, pady=(0, 8))

        self._refresh_list()

    def _btn(self, parent, text, cmd, primary=False):
        C = self.C
        if primary:
            return tk.Button(parent, text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                             bg=C["accent"], fg="#FFFFFF", activebackground="#D93636",
                             activeforeground="#FFFFFF", font=(C["font"], 9, "bold"),
                             padx=10, pady=6)
        return tk.Button(parent, text=text, command=cmd, relief="flat", bd=0, cursor="hand2",
                         bg=C["card"], fg=C["text"], activebackground="#EEF0F3",
                         highlightthickness=1, highlightbackground=C["border"],
                         font=(C["font"], 9), padx=9, pady=5)

    # ---------- 片段列表 ----------
    def _refresh_list(self):
        self.lst.delete(0, "end")
        # 第 0 项固定是「全部内容」，不写进 clips.json，永远显示在最上面
        self.lst.insert("end", f"全部内容   00:00–{fmt(self.duration)}  ({int(self.duration)}s)")
        for i, s in enumerate(self.segments):
            name = s.get("name") or f"片段{i + 1}"
            self.lst.insert("end", f"{name}   {fmt(s['start'])}–{fmt(s['end'])}  ({int(s['end'] - s['start'])}s)")
        self.lbl_side_hint.config(text=f"共 {len(self.segments)} 段（含全部）" if False else
                                  (f"共 {len(self.segments)} 段 + 全部内容" if self.segments else "标记入点/出点后点「添加为片段」"))

    def _sel_index(self):
        """返回片段下标；选中「全部内容」或未选中时返回 None。"""
        sel = self.lst.curselection()
        if not sel:
            return None
        i = sel[0] - 1          # 第 0 项是「全部内容」
        return i if 0 <= i < len(self.segments) else None

    def _is_all_selected(self):
        sel = self.lst.curselection()
        return bool(sel) and sel[0] == 0

    def _on_seg_select(self, event=None):
        sel = self.lst.curselection()
        if not sel:
            return
        if sel[0] == 0:                      # 全部内容
            self._in, self._out = 0.0, self.duration
            self.seek(0)
            self._draw_timeline()
            self.lbl_clip.config(text=f"已选中全部内容（{fmt(self.duration)}）")
            return
        i = self._sel_index()
        if i is None:
            return
        s = self.segments[i]
        self._in, self._out = s["start"], s["end"]
        self.seek(s["start"])
        self._draw_timeline()

    def add_segment(self):
        if self._in is None or self._out is None:
            start = max(0.0, self.position - 5)
            end = min(self.duration, start + 10)
        else:
            start, end = self._in, self._out
        if end <= start:
            self.lbl_clip.config(text="出点必须在入点之后")
            return
        self.segments.append({"start": round(start, 2), "end": round(end, 2),
                              "name": f"片段{len(self.segments) + 1}"})
        self._save_clips()
        self._refresh_list()
        self.lst.selection_clear(0, "end")
        self.lst.selection_set(len(self.segments))   # 第 0 项是「全部内容」
        self.lbl_clip.config(text=f"已添加片段 {fmt(start)}–{fmt(end)}（共 {len(self.segments)} 段）")

    def rename_segment(self):
        if self._is_all_selected():
            self.lbl_clip.config(text="「全部内容」是默认项，不能重命名")
            return
        i = self._sel_index()
        if i is None:
            return
        icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico")
        new = ask_text(self, "重命名片段", "片段名称：",
                       self.segments[i].get("name", ""), icon_path=icon)
        if new:
            self.segments[i]["name"] = new.strip()
            self._save_clips()
            self._refresh_list()
            self.lst.selection_set(i + 1)

    def delete_segment(self):
        if self._is_all_selected():
            self._delete_whole_video()
            return
        i = self._sel_index()
        if i is None:
            return
        seg = self.segments.pop(i)
        self._save_clips()
        self._refresh_list()
        self.lbl_clip.config(text=f"已删除 {fmt(seg['start'])}–{fmt(seg['end'])}（剩 {len(self.segments)} 段）")

    def _delete_whole_video(self):
        """删除「全部内容」= 删除这段录制的源文件（含片段索引与打点）。"""
        from tkinter import messagebox
        icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.ico")
        dlg = ConfirmDialog(self, "删除确认", "正要删除该段整体视频，请确认", icon_path=icon,
                            bg=self.C["bg"], card=self.C["card"], text=self.C["text"],
                            muted=self.C["muted"], accent=self.C["accent"],
                            border=self.C["border"], font=self.C["font"])
        if not dlg.show():
            self.lbl_clip.config(text="已取消删除")
            return
        self.pause()
        if self.decoder:
            self.decoder.stop()
            self.decoder = None
        time.sleep(0.15)                      # 等 ffmpeg 释放文件句柄
        removed, failed = [], []
        for p in (self.path, self._clips_path(), self.path + ".json"):
            if not p or not os.path.exists(p):
                continue
            try:
                os.remove(p)
                removed.append(os.path.basename(p))
            except Exception:
                failed.append(os.path.basename(p))
        if self.on_delete:
            try:
                self.on_delete(self.path)
            except Exception:
                pass
        top = self.winfo_toplevel()          # 先记下窗口句柄，destroy 之后就取不到了
        if failed:
            messagebox.showerror("删除失败", "以下文件无法删除（可能正被占用）：\n" + "\n".join(failed),
                                 parent=top)
            self.lbl_clip.config(text="部分文件删除失败")
            return
        # 删除成功：直接关闭内置播放窗口，不再弹提示（主界面日志会记录）
        self.destroy()
        try:
            top.destroy()
        except Exception:
            pass

    def play_segment(self):
        sel = self.lst.curselection()
        if not sel:
            return
        if sel[0] == 0:                       # 全部内容
            self._stop_at = None
            self._in, self._out = 0.0, self.duration
            self.seek(0)
            self.play()
            return
        i = self._sel_index()
        if i is None:
            return
        s = self.segments[i]
        self._in, self._out = s["start"], s["end"]
        self.seek(s["start"])
        self._stop_at = s["end"]
        self.play()

    # ---------- 导出 ----------
    def _export_done_popup(self):
        """导出完成：播放器正中弹出红色「导出成功」，1.8 秒后自动消失。"""
        try:
            top = tk.Toplevel(self)
        except Exception:
            return
        top.overrideredirect(True)
        top.configure(bg=self.C["border"])
        card = tk.Frame(top, bg=self.C["card"])
        card.pack(padx=1, pady=1)
        tk.Label(card, text="导出成功", bg=self.C["card"], fg=self.C["accent"],
                 font=(self.C["font"], 14)).pack(padx=36, pady=18)
        top.withdraw()
        top.update_idletasks()
        w, h = top.winfo_reqwidth(), top.winfo_reqheight()
        root = self.winfo_toplevel()
        x = root.winfo_rootx() + max(0, (root.winfo_width() - w) // 2)
        y = root.winfo_rooty() + max(0, (root.winfo_height() - h) // 2)
        top.geometry(f"{w}x{h}+{x}+{y}")
        top.deiconify()
        top.lift()
        try:
            top.attributes("-topmost", True)
        except Exception:
            pass
        self.after(1800, lambda: top.destroy() if top.winfo_exists() else None)

    def _export_one(self, seg, tag):
        start, end = seg["start"], seg["end"]
        kf = keyframes.keyframe_times(self.path)
        ss = keyframes.snap(kf, start) if kf else start
        dur = max(0.5, end - ss)
        os.makedirs(self.clip_dir, exist_ok=True)
        base = os.path.splitext(os.path.basename(self.path))[0]
        safe = re.sub(r'[\\/:*?"<>|]', "_", seg.get("name") or tag)
        out = os.path.join(self.clip_dir, f"{base}_{safe}.mp4")
        part = out + ".tmp.mp4"
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                        "-ss", f"{ss:.3f}", "-i", self.path,
                        "-t", f"{dur:.3f}", "-c", "copy", part], timeout=300, check=True,
                       creationflags=CREATE_NO_WINDOW)
        os.replace(part, out)
        return out

    def export_selected(self):
        if self._is_all_selected():
            try:
                os.makedirs(self.clip_dir, exist_ok=True)
                base = os.path.splitext(os.path.basename(self.path))[0]
                out = os.path.join(self.clip_dir, f"{base}_完整.mp4")
                part = out + ".tmp.mp4"
                subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                                "-i", self.path, "-c", "copy", part], timeout=600, check=True,
                               creationflags=CREATE_NO_WINDOW)
                os.replace(part, out)
                self.lbl_clip.config(text=f"已导出全部内容 → {os.path.basename(out)}")
                if self.on_clip:
                    self.on_clip(out)
                self._export_done_popup()
            except Exception as exc:
                self.lbl_clip.config(text=f"导出失败：{exc}")
            return
        i = self._sel_index()
        if i is None:
            self.lbl_clip.config(text="先在左侧选中一个片段")
            return
        try:
            out = self._export_one(self.segments[i], f"片段{i+1}")
            self.lbl_clip.config(text=f"已导出 → {os.path.basename(out)}")
            if self.on_clip:
                self.on_clip(out)
            self._export_done_popup()
        except Exception as exc:
            self.lbl_clip.config(text=f"导出失败：{exc}")

    def export_all(self):
        if not self.segments:
            self.lbl_clip.config(text="还没有片段")
            return
        done = 0
        try:
            for i, s in enumerate(self.segments):
                out = self._export_one(s, f"片段{i+1}")
                done += 1
                if self.on_clip:
                    self.on_clip(out)
            self.lbl_clip.config(text=f"已导出 {done} 个片段到 剪辑 目录")
            self._export_done_popup()
        except Exception as exc:
            self.lbl_clip.config(text=f"导出第 {done+1} 段失败：{exc}")

    # ---------- 尺寸 ----------
    def _target_size(self):
        aw = self.screen.winfo_width() - 6
        ah = self.screen.winfo_height() - 6
        if aw < 80 or ah < 80:
            aw = max(self.winfo_width() - 320, 640)
            ah = max(self.winfo_height() - 150, 360)
        scale = min(aw / self.video_w, ah / self.video_h, 1.0)
        w = max(320, int(self.video_w * scale) // 2 * 2)
        h = max(180, int(self.video_h * scale) // 2 * 2)
        if h > MAX_PREVIEW_HEIGHT:
            h = MAX_PREVIEW_HEIGHT
            w = int(self.video_w * h / self.video_h) // 2 * 2
        return w, h

    def _on_resize(self, event=None):
        if self._resize_job:
            try:
                self.after_cancel(self._resize_job)
            except Exception:
                pass
        self._resize_job = self.after(450, self._apply_resize)

    def _apply_resize(self):
        self._resize_job = None
        new = self._target_size()
        if abs(new[0] - self.preview_size[0]) < 8 and abs(new[1] - self.preview_size[1]) < 8:
            return
        self.preview_size = new
        self.lbl_res.config(text=f"预览 {new[0]}x{new[1]}")
        if self.playing:
            self._restart_decoder()
        else:
            self._show_still(self.position)

    # ---------- 播放 ----------
    def seek(self, t):
        t = max(0.0, min(float(t), max(0.0, self.duration - 0.05)))
        self.position = t
        if self.playing:
            self._play_pos0 = t
            self._play_t0 = time.monotonic()
            self._restart_decoder()
        else:
            self._show_still(t)
        self._draw_timeline()
        self._update_labels()

    def _show_still(self, t, lowres=False):
        """取一帧静态图。lowres=True 用于拖动进度条时快速预览（半分辨率后放大）。"""
        size = self.preview_size
        if lowres:
            size = (max(320, size[0] // 2 // 2 * 2), max(180, size[1] // 2 // 2 * 2))
        key = (round(t * 2) / 2.0, size[0])
        cached = self._still_cache.get(key)
        if cached:
            self._draw_frame(cached, target=self.preview_size)
            return
        if lowres and self._still_busy:      # 拖动时同一时刻只跑一个解码，避免进程堆积
            return
        self._still_busy = True
        self._still_job += 1
        job = self._still_job

        def work():
            try:
                data = grab_still(self.ffmpeg, self.path, t, size)
                if not data:
                    return
                if len(self._still_cache) > 120:
                    self._still_cache.clear()
                self._still_cache[key] = data
                if job == self._still_job:
                    try:
                        self.after(0, lambda d=data: self._draw_frame(d, target=self.preview_size))
                    except Exception:
                        pass
            finally:
                self._still_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _draw_frame(self, data, target=None):
        """data 可以是 JPEG 字节，也可以是已经解码好的 PIL Image。"""
        try:
            img = data if hasattr(data, "paste") else Image.open(io.BytesIO(data))
            if target and (img.width, img.height) != target:
                img = img.resize(target, Image.BILINEAR)
            if self._photo is None or self._photo.width() != img.width or self._photo.height() != img.height:
                self._photo = ImageTk.PhotoImage(img)
                self.screen.configure(image=self._photo, text="")
            else:
                self._photo.paste(img)
        except Exception:
            pass

    def _draw_volume(self):
        c = self.vol_canvas
        c.delete("all")
        h = int(c.cget("height"))
        x1, x2 = 4, 8               # 4px 宽的竖条，整数坐标，边缘清晰
        top, bot = 3, h - 3
        c.create_rectangle(x1, top, x2, bot, fill="#E4E6E9", outline="#E4E6E9")
        level = bot - int((bot - top) * self.volume)
        if self.volume > 0.005:
            c.create_rectangle(x1, level, x2, bot, fill=self.C["accent"],
                               outline=self.C["accent"])
        # 顶部小帽，标记当前音量位置
        c.create_rectangle(x1 - 2, level - 2, x2 + 2, level, fill=self.C["accent"],
                           outline=self.C["accent"])

    def _draw_speaker(self):
        c = self.spk_canvas
        c.delete("all")
        col = self.C["muted"]
        # 喇叭主体
        c.create_polygon(2, 6, 5, 6, 9, 2, 9, 14, 5, 10, 2, 10,
                         fill=col, outline=col)
        # 两道声波
        c.create_arc(7, 3, 15, 13, start=-55, extent=110, style="arc",
                     outline=col, width=1.4)
        c.create_arc(6, 1, 18, 15, start=-55, extent=110, style="arc",
                     outline=col, width=1.2)

    def _on_volume(self, event):
        h = int(self.vol_canvas.cget("height"))
        v = 1.0 - (event.y - 3) / max(1, h - 6)
        self.volume = max(0.0, min(1.0, v))
        self._draw_volume()
        try:
            self.lbl_vol.config(text=f"{int(round(self.volume * 100))}%")
        except Exception:
            pass
        if self.audio is not None:
            self.audio.set_volume(self.volume)

    def _start_audio(self):
        self._stop_audio()
        try:
            import audio_play
            if self.audio is None:
                self.audio = audio_play.PCMPlayer()
            self.audio.set_volume(self.volume)
            self.audio.play(self.ffmpeg, self.path, self.position)
        except Exception:
            pass

    def _stop_audio(self):
        try:
            if self.audio is not None:
                self.audio.stop()
        except Exception:
            pass

    def _restart_decoder(self):
        if self.decoder:
            self.decoder.stop()
            self.decoder = None
        while not self.frames.empty():
            try:
                self.frames.get_nowait()
            except queue.Empty:
                break
        if self.playing:
            self.decoder = Decoder(self.ffmpeg, self.path, self.position,
                                   self.frames, self.preview_size)
            self.decoder.start()
            self._start_audio()

    def toggle(self):
        if self.playing:
            self.pause()
        else:
            self._stop_at = None
            self.play()

    def play(self):
        if self.position >= self.duration - 0.2:
            self.position = 0.0
        self.playing = True
        self._play_t0 = time.monotonic()
        self._play_pos0 = self.position
        self.btn_play.config(text="⏸ 暂停")
        self._restart_decoder()

    def pause(self):
        self.playing = False
        self.btn_play.config(text="▶ 播放")
        if self.decoder:
            self.decoder.stop()
            self.decoder = None
        self._stop_audio()

    def _pump(self):
        if not getattr(self, "_alive", True):
            return
        got = False
        if self.playing:
            try:
                data = self.frames.get_nowait()
                # 队列里堆了多帧就跳到最新的，避免画面落后
                while True:
                    try:
                        data = self.frames.get_nowait()
                    except queue.Empty:
                        break
                self._draw_frame(data)
                self.position = min(self.duration,
                                    self._play_pos0 + (time.monotonic() - self._play_t0))
                self._tick_draw = getattr(self, "_tick_draw", 0) + 1
                if self._tick_draw % 6 == 0:
                    self._draw_timeline()
                    self._update_labels()
                got = True
            except queue.Empty:
                pass
            except Exception:
                pass
            if self._stop_at is not None and self.position >= self._stop_at:
                self._stop_at = None
                self.pause()
                self.seek(self.position)
            elif self.position >= self.duration - 0.05:
                self.pause()
        if self.playing:
            now = time.monotonic()
            if not hasattr(self, "_next_tick"):
                self._next_tick = now
            delay = self._next_tick - now
            self._next_tick += 1.0 / PREVIEW_FPS
            if delay < 0:
                self._next_tick = now + 1.0 / PREVIEW_FPS
                delay = 0
            self.after(max(1, int(delay * 1000)), self._pump)
        else:
            self._next_tick = time.monotonic()
            self.after(40, self._pump)

    # ---------- 时间轴 ----------
    def _draw_timeline(self):
        c = self.timeline
        c.delete("all")
        w = max(c.winfo_width(), 200)
        y = 18
        c.create_line(10, y, w - 10, y, fill="#C9CDD4", width=3)
        if self.duration > 0:
            x = 10 + (w - 20) * self.position / self.duration
            c.create_line(10, y, x, y, fill=self.C["accent"], width=3)
            c.create_oval(x - 6, y - 6, x + 6, y + 6, fill=self.C["accent"], outline="")
        for t in self.markers:
            mx = 10 + (w - 20) * min(1.0, t / self.duration) if self.duration else 0
            c.create_line(mx, y - 13, mx, y + 13, fill="#4C9AFF", width=2)
        if self.duration:
            for s in self.segments:
                a = 10 + (w - 20) * min(1.0, s["start"] / self.duration)
                b = 10 + (w - 20) * min(1.0, s["end"] / self.duration)
                c.create_line(a, y + 10, b, y + 10, fill="#1E7A52", width=3)
        if self._in is not None:
            x1 = 10 + (w - 20) * min(1.0, self._in / self.duration) if self.duration else 0
            c.create_line(x1, y - 9, x1, y + 9, fill="#1E7A52", width=2)
        if self._out is not None:
            x2 = 10 + (w - 20) * min(1.0, self._out / self.duration) if self.duration else 0
            c.create_line(x2, y - 9, x2, y + 9, fill="#1E7A52", width=2)

    def _timeline_to_time(self, event):
        w = max(self.timeline.winfo_width(), 200)
        ratio = min(1.0, max(0.0, (event.x - 10) / (w - 20)))
        return ratio * self.duration

    def _on_timeline_press(self, event):
        """按下进度条：先停掉播放（记下原本是否在播），只更新画面指针。"""
        self._dragging = True
        self._drag_was_playing = self.playing
        if self.playing:
            self.pause()
        t = self._timeline_to_time(event)
        self.position = t
        self._draw_timeline()
        self._update_labels()
        self._show_still(t, lowres=True)
        self._last_drag_req = time.monotonic()

    def _on_timeline_drag(self, event):
        """拖动中：只移动指针 + 低分辨率快照，节流 100ms，保证跟手。"""
        if not self._dragging:
            return
        t = self._timeline_to_time(event)
        self.position = t
        self._draw_timeline()
        self._update_labels()
        now = time.monotonic()
        if now - self._last_drag_req >= 0.10:
            self._last_drag_req = now
            self._show_still(t, lowres=True)

    def _on_timeline_release(self, event):
        """松手：做一次完整定位（高清帧），若原本在播则从新位置继续播放。"""
        if not self._dragging:
            return
        self._dragging = False
        t = self._timeline_to_time(event)
        self.position = t
        self._draw_timeline()
        self._update_labels()
        self._show_still(t, lowres=False)
        if self._drag_was_playing:
            self._drag_was_playing = False
            self.play()

    def _update_labels(self):
        self.lbl_pos.config(text=f"{fmt(self.position)} / {fmt(self.duration)}")

    def prev_marker(self):
        before = [t for t in self.markers if t < self.position - 1]
        if before:
            self.seek(max(before))

    def next_marker(self):
        after = [t for t in self.markers if t > self.position + 1]
        if after:
            self.seek(min(after))

    def set_in(self):
        self._in = self.position
        self.lbl_clip.config(text=f"入点 {fmt(self._in)}")
        self._draw_timeline()

    def set_out(self):
        self._out = self.position
        self.lbl_clip.config(text=f"入点 {fmt(self._in or 0)}  出点 {fmt(self._out)}")
        self._draw_timeline()

    def destroy(self):
        self._alive = False
        self.pause()
        if getattr(self, "_timer_raised", False):
            try:
                import ctypes
                ctypes.windll.winmm.timeEndPeriod(1)
            except Exception:
                pass
        super().destroy()
