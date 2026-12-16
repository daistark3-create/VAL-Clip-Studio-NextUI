# -*- coding: utf-8 -*-
"""wegame_ui.py —— 战绩页前置引导界面 + 微信/QQ 扫码登录弹窗（本插件配色）。"""
from __future__ import annotations

import io
import os
import queue
import threading
import time
import tkinter as tk

from PIL import Image, ImageTk

import wegame_client as W

BG = "#F6F6F3"
CARD = "#FFFFFF"
TEXT = "#17191E"
MUTED = "#5F6670"
ACCENT = "#E5484D"
BORDER = "#E4E6E9"
CHIP = "#EEF0F3"
FONT = "Microsoft YaHei UI"
BASE = os.path.dirname(os.path.abspath(__file__))


def _log(text):
    """把登录失败/异常写到 _logs/wegame.log，方便排查。"""
    try:
        import traceback
        d = os.path.join(BASE, "_logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "wegame.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + text + "\n")
    except Exception:
        pass


class LoginDialog(tk.Toplevel):
    """微信 / QQ 扫码登录弹窗（无系统标题栏）。成功后回调 on_success(credential)。"""

    def __init__(self, master, on_success=None, anchor=None):
        super().__init__(master)
        self.withdraw()                      # 先藏起来，布局算完再显示，避免白色大窗口闪一下
        self.overrideredirect(True)          # 去掉系统标题栏（那条带羽毛笔的框）
        self.configure(bg=BORDER)            # 1px 边框
        self.resizable(False, False)
        self.transient(master)
        self.on_success = on_success
        self.anchor = anchor or master       # 以这个控件为准居中（战绩页白卡）
        self.provider = "wx"
        self.session = None
        self.state_obj = None
        self.uuid = None
        self.running = True
        self.q = queue.Queue()
        self._drag_handles = []

        body = tk.Frame(self, bg=CARD)
        body.pack(fill="both", expand=True, padx=1, pady=1)
        self._drag_handles += [self, body]

        head = tk.Frame(body, bg=CARD)
        head.pack(fill="x", padx=22, pady=(16, 4))
        self._title = tk.Label(head, text="扫码连接 WeGame", bg=CARD, fg=TEXT,
                               font=(FONT, 13, "bold"))
        self._title.pack(side="left")
        close = tk.Label(head, text="✕", bg=CARD, fg=MUTED, font=(FONT, 11), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._close())
        self._drag_handles += [head, self._title]

        sub = tk.Label(body, text="扫码后在手机上确认，票据只保存在本机",
                       bg=CARD, fg=MUTED, font=(FONT, 9))
        sub.pack(anchor="w", padx=22)
        self._drag_handles.append(sub)

        tabs = tk.Frame(body, bg=CARD)
        tabs.pack(fill="x", padx=22, pady=(12, 8))
        self.tab_wx = self._tab(tabs, "微信扫码", "wx")
        self.tab_wx.pack(side="left")
        self.tab_qq = self._tab(tabs, "QQ 扫码", "qq")
        self.tab_qq.pack(side="left", padx=(10, 0))

        # 固定 240×240 的二维码区域（Label 不设 width/height，避免被当成字符数撑成巨窗）
        qr_box = tk.Frame(body, bg=CARD, width=240, height=240)
        qr_box.pack(anchor="center", padx=22, pady=(4, 6))
        qr_box.pack_propagate(False)
        self._placeholder = ImageTk.PhotoImage(Image.new("RGB", (240, 240), "#FFFFFF"))
        self.qr = tk.Label(qr_box, bg=CARD, image=self._placeholder, bd=0)
        self.qr.pack(expand=True)
        self._drag_handles += [qr_box, self.qr]

        self.status = tk.Label(body, text="正在获取二维码…", bg=CARD, fg=MUTED,
                               font=(FONT, 9), wraplength=300, justify="center")
        self.status.pack(anchor="center", pady=(0, 12))
        self._drag_handles.append(self.status)

        tk.Button(body, text="取消", command=self._close, bg=CHIP, fg=TEXT,
                  activebackground=BORDER, relief="flat", bd=0,
                  font=(FONT, 10), padx=18, pady=6).pack(pady=(0, 18))

        # 整块面板都能拖着走（按钮、标签页除外）
        for w in self._drag_handles:
            try:
                w.bind("<Button-1>", self._drag_start, add="+")
                w.bind("<B1-Motion>", self._drag, add="+")
            except Exception:
                pass

        self._set_tab("wx")
        self.after(80, self._drain)
        try:
            self.attributes("-topmost", True)     # 置顶代替 grab，避免抢占输入导致整程序像卡死
        except Exception:
            pass
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.update_idletasks()
        self._center(self.anchor)
        self.deiconify()                          # 尺寸和位置都定了再显示

    def _center(self, anchor):
        """居中到指定控件（战绩页的白色卡片）正中。"""
        try:
            self.update_idletasks()
            w = self.winfo_reqwidth()
            h = self.winfo_reqheight()
            ax, ay = anchor.winfo_rootx(), anchor.winfo_rooty()
            aw, ah = anchor.winfo_width(), anchor.winfo_height()
            x = ax + (aw - w) // 2
            y = ay + (ah - h) // 2
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

    def _drag_start(self, event):
        self._dx = event.x_root - self.winfo_x()
        self._dy = event.y_root - self.winfo_y()

    def _drag(self, event):
        try:
            self.geometry(f"+{event.x_root - self._dx}+{event.y_root - self._dy}")
        except Exception:
            pass

    # ---- 小部件 ----
    def _tab(self, parent, text, key):
        lbl = tk.Label(parent, text=f"● {text}", bg=CARD, fg=MUTED, font=(FONT, 10),
                       padx=14, pady=6, cursor="hand2")
        lbl.bind("<Button-1>", lambda e, k=key: self._set_tab(k))
        return lbl

    def _set_tab(self, key):
        self.provider = key
        self.tab_wx.config(fg=ACCENT if key == "wx" else MUTED)
        self.tab_qq.config(fg=ACCENT if key == "qq" else MUTED)
        self._restart()

    # ---- 流程 ----
    def _restart(self):
        self._stop()
        self.running = True
        self.session, self.state_obj, self.uuid = None, None, None
        self.status.config(text="正在获取二维码…")
        threading.Thread(target=self._fetch, daemon=True).start()

    def _stop(self):
        self.running = False

    def _fetch(self):
        try:
            if self.provider == "wx":
                s, state, uuid, png = W.create_qr()
                self.session, self.state_obj, self.uuid = s, state, uuid
            else:
                s, state, png = W.create_qr_qq()
                self.session, self.state_obj = s, state
        except Exception as exc:
            self.q.put(("status", f"二维码获取失败：{exc}"))
            return
        self.q.put(("qr", png))
        self.q.put(("status", "请用微信扫一扫" if self.provider == "wx" else "请用 QQ 扫一扫"))
        self._poll(None)

    def _poll(self, last):
        while self.running and self.session is not None:
            try:
                if self.provider == "wx":
                    res = W.poll_qr(self.session, self.uuid, last)
                else:
                    res = W.poll_qr_qq(self.session, self.state_obj)
            except Exception as exc:
                self.q.put(("status", str(exc)))
                return
            st = res.get("status")
            last = res.get("last", last)
            if st == "scanned":
                self.q.put(("status", "已扫码，请在手机上点「确认」"))
            elif st == "confirmed":
                self.q.put(("status", "授权成功，正在换票…"))
                self._exchange(res)
                return
            elif st == "expired":
                self.q.put(("status", "二维码已过期，请点上方「重新获取」或切换标签"))
                return
            elif st == "cancelled":
                self.q.put(("status", "你已取消授权"))
                return
            time.sleep(1.4)

    def _exchange(self, res):
        try:
            if self.provider == "wx":
                cred = W.exchange_ticket(self.session, self.state_obj, res["code"])
            else:
                cred = W.exchange_ticket_qq(self.session, res["redirect"])
            W.save_credential(cred)
        except Exception as exc:
            import traceback
            _log(f"[{self.provider}] 换票失败: {exc}\n{traceback.format_exc()}")
            self.q.put(("status", f"换票失败：{exc}"))
            return
        _log(f"[{self.provider}] 登录成功 tgp_id={cred.get('tgp_id')}")
        self.q.put(("done", cred))

    def _drain(self):
        if not self.winfo_exists():
            return
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "status":
                    self.status.config(text=payload)
                elif kind == "qr":
                    img = Image.open(io.BytesIO(payload)).convert("RGB")
                    img = img.resize((240, 240), Image.NEAREST)
                    self._photo = ImageTk.PhotoImage(img)
                    self.qr.configure(image=self._photo, width=240, height=240)
                elif kind == "done":
                    self.status.config(text="登录成功")
                    if self.on_success:
                        self.on_success(payload)
                    self.after(400, self._close)
                    return
        except queue.Empty:
            pass
        if self.running and self.winfo_exists():
            self.after(120, self._drain)

    def _close(self):
        self.running = False
        try:
            self.grab_release()
        except Exception:
            pass
        try:
            if self.winfo_exists():
                self.destroy()
        except Exception:
            pass


class LandingPanel(tk.Frame):
    """战绩页的门面：没有数据时展示。"""

    def __init__(self, master, on_connect=None, on_demo=None):
        super().__init__(master, bg=CARD)
        wrap = tk.Frame(self, bg=CARD)
        wrap.place(relx=0.5, rely=0.46, anchor="center")

        icon = tk.Label(wrap, bg=CARD)
        try:
            im = Image.open(os.path.join(BASE, "app.ico")).convert("RGBA").resize((96, 96), Image.LANCZOS)
            self._icon = ImageTk.PhotoImage(im)
            icon.configure(image=self._icon)
        except Exception:
            icon.configure(text="V", fg=ACCENT, font=(FONT, 40, "bold"))
        icon.pack(pady=(0, 18))

        tk.Label(wrap, text="记录你的战绩", bg=CARD, fg=TEXT,
                 font=(FONT, 17, "bold")).pack()
        tk.Label(wrap, text="用微信或 QQ 扫码连接 WeGame，自动建立你的战斗档案",
                 bg=CARD, fg=MUTED, font=(FONT, 10)).pack(pady=(8, 22))

        connect = tk.Button(wrap, text="扫码连接 WeGame", command=on_connect,
                            bg=ACCENT, fg="#FFFFFF", activebackground="#C93A3F",
                            activeforeground="#FFFFFF", relief="flat", bd=0,
                            font=(FONT, 10, "bold"), padx=26, pady=9, cursor="hand2")
        connect.pack()
