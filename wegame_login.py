# -*- coding: utf-8 -*-
"""wegame_login.py —— 扫码登录 WeGame 并读取战绩（测试窗口）。

流程：弹出二维码 → 用微信扫码确认 → 自动换票 → 拉取最近对局并显示。
网络操作都在后台线程，UI 只通过队列更新，避免 Tk 跨线程出错。
"""
from __future__ import annotations

import io
import os
import queue
import threading
import time
import tkinter as tk

from PIL import Image, ImageTk

import wegame_client as W

FONT = "Microsoft YaHei UI"


class LoginWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("WeGame 扫码登录 —— 战绩读取测试")
        self.geometry("440x600")
        self.configure(bg="#F6F6F3")

        self.status = tk.Label(self, text="正在准备…", bg="#F6F6F3", fg="#5F6670",
                               font=(FONT, 10), wraplength=400, justify="left")
        self.status.pack(pady=(14, 6), padx=18, anchor="w")

        self.qr = tk.Label(self, bg="#FFFFFF", bd=0)
        self.qr.pack(pady=4)

        self.info = tk.Text(self, height=14, bg="#FFFFFF", fg="#17191E", bd=0,
                            font=("Consolas", 9), wrap="word")
        self.info.pack(fill="both", expand=True, padx=16, pady=(6, 14))

        self.q = queue.Queue()
        self.session = None
        self.state = None
        self.uuid = None
        self.cred = W.load_credential()
        self.after(100, self._drain)
        self.after(300, self._start)

    # ---- UI 队列 ----
    def put(self, kind, payload=None):
        self.q.put((kind, payload))

    def _drain(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "status":
                    self.status.config(text=payload)
                elif kind == "log":
                    self.info.insert("end", str(payload) + "\n")
                    self.info.see("end")
                elif kind == "qr":
                    img = Image.open(io.BytesIO(payload)).resize((240, 240), Image.LANCZOS)
                    self._photo = ImageTk.PhotoImage(img)
                    self.qr.configure(image=self._photo)
        except queue.Empty:
            pass
        self.after(120, self._drain)

    # ---- 流程 ----
    def _start(self):
        if self.cred:
            self.status.config(text="发现已保存的票据，正在校验…")
            threading.Thread(target=self._try_saved, daemon=True).start()
        else:
            threading.Thread(target=self._make_qr, daemon=True).start()

    def _try_saved(self):
        try:
            cred = W.refresh_credential(self.cred)
            battles = W.get_battle_list(cred, size=5)
            W.save_credential(cred)
            self.put("status", f"票据有效，最近 {len(battles)} 场")
            self._show_battles(cred, battles)
        except Exception:
            self.put("status", "票据已失效，请重新扫码")
            self.cred = None
            self._make_qr()

    def _make_qr(self):
        try:
            self.session, self.state, self.uuid, png = W.create_qr()
        except Exception as exc:
            self.put("status", f"二维码获取失败：{exc}")
            return
        self.put("qr", png)
        self.put("status", "请用【微信】扫码，并在手机上确认授权")
        self._poll_loop(None)

    def _poll_loop(self, last):
        while True:
            try:
                res = W.poll_qr(self.session, self.uuid, last)
            except Exception as exc:
                self.put("status", f"轮询失败：{exc}")
                return
            st, last = res.get("status"), res.get("last")
            if st == "scanned":
                self.put("status", "已扫码，请在手机上点「确认授权」")
            elif st == "confirmed":
                self.put("status", "授权成功，正在换票…")
                self._exchange(res["code"])
                return
            elif st in ("expired", "cancelled"):
                self.put("status", "二维码已失效，请重新打开本程序")
                return
            time.sleep(1.5)

    def _exchange(self, wx_code):
        try:
            cred = W.exchange_ticket(self.session, self.state, wx_code)
            W.save_credential(cred)
            self.put("status", "登录成功，正在读取战绩…")
            battles = W.get_battle_list(cred, size=5)
            self._show_battles(cred, battles)
        except Exception as exc:
            self.put("status", f"登录失败：{exc}")

    def _show_battles(self, cred, battles):
        self.put("status", f"读取成功，最近 {len(battles)} 场")
        for b in battles:
            self.put("log", f"{b.get('gameStartTime', '')} {b.get('mapName', '')} "
                            f"KDA={b.get('kda', '')} 表现分={b.get('performanceScore', '-')} "
                            f"胜={b.get('isWin')}")
        if not battles:
            return
        try:
            d = W.get_battle_detail(cred, battles[0].get("apEventId"))
            self.put("log", "\n=== 最近一场关键字段 ===")
            keys = ["performanceScore", "statsScore", "kills", "deaths", "assists",
                    "totalDamage", "totalHeadshots", "totalBodyshots", "totalLegshots",
                    "firstKillCount", "plantCount", "defuseCount", "clutchCount",
                    "kast", "economyScore", "rank", "rankScore", "winRounds", "loseRounds"]
            for k in keys:
                if k in (d or {}):
                    self.put("log", f"  {k}: {d.get(k)}")
            self.put("log", f"\n字段总数: {len(d or {})}")
            self.put("log", "全部字段名: " + ", ".join(list(d or {})[:60]))
        except Exception as exc:
            self.put("log", f"详情读取失败：{exc}")


if __name__ == "__main__":
    LoginWindow().mainloop()
