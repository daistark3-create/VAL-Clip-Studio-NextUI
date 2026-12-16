# -*- coding: utf-8 -*-
"""stats_ui.py —— 战绩页（仿 VALOSCOPE 布局，配色沿用本插件）。

包含：
  · 总览：核心指标卡 + 表现分趋势折线
  · 对局记录：分页表格（结果/地图/特工/模式/KDA/KD/KDA/表现分/爆头/ADR）
  · 地图分析：每张地图的场次、胜率、表现分、ADR、爆头率
  · 侧边抽屉：单场详情 + 十人计分板（横向滚动）
数据全部来自 WeGame 同步结果（app.stats）。
"""
from __future__ import annotations

import os
import tkinter as tk

from PIL import Image, ImageDraw, ImageFont, ImageTk

import agent_icons

BASE = os.path.dirname(os.path.abspath(__file__))
BG = "#F6F6F3"
CARD = "#FFFFFF"
TEXT = "#17191E"
MUTED = "#5F6670"
ACCENT = "#E5484D"
GOOD = "#1E7A52"
BORDER = "#E4E6E9"
CHIP = "#EEF0F3"
FONT = "Microsoft YaHei UI"
MONO = "Consolas"
# 胜率只统计这些模式（死斗/团队乱斗没有胜负概念，不参与）
RATED_MODES = ("普通", "竞技", "极速", "快速")


def _num(v, default=0):
    try:
        return float(v)
    except Exception:
        return default


def _set_text(lbl, text):
    """只有内容变化时才 config，减少重绘开销。"""
    try:
        if str(lbl.cget("text")) != str(text):
            lbl.config(text=text)
    except Exception:
        pass


def _fmt(v, suffix=""):
    if v in (None, "", 0, 0.0):
        return "—"
    if isinstance(v, float):
        return f"{v:.1f}{suffix}"
    return f"{v}{suffix}"


class StatsView(tk.Frame):
    def __init__(self, master, app, scroll_cls=None):
        super().__init__(master, bg=BG)
        self.app = app
        self._ScrollArea = scroll_cls or tk.Frame
        self.rows = []
        self.page = 0
        self.per_page = 10
        self.tab = "overview"
        self._imgs = {}
        self._drawer = None

        strip = tk.Frame(self, bg=BG)
        strip.pack(fill="x", pady=(0, 8))
        self.tab_labels = {}
        for key, text in (("overview", "总览"), ("records", "对局记录"), ("maps", "地图分析")):
            lbl = tk.Label(strip, text=text, bg=BG, fg=MUTED, font=(FONT, 10),
                           padx=14, pady=6, cursor="hand2")
            lbl.pack(side="left", padx=(0, 6))
            lbl.bind("<Button-1>", lambda e, k=key: self.show_tab(k))
            self.tab_labels[key] = lbl

        self.body = tk.Frame(self, bg=BG)
        self.body.pack(fill="both", expand=True)
        self.after(1, self._prewarm_drawer)
        # 主窗口最小化 / 收进托盘时，一并收起侧边抽屉
        try:
            self.winfo_toplevel().bind("<Unmap>", self._on_app_hidden, add="+")
        except Exception:
            pass

    def _on_app_hidden(self, event=None):
        try:
            if event is not None and event.widget is not self.winfo_toplevel():
                return
            if self._drawer is not None and self._drawer.winfo_exists():
                self._drawer.withdraw()
        except Exception:
            pass

    # ---------- 对外 ----------
    def refresh(self, rows=None):
        if rows is not None:
            self.rows = rows
        self._data_version = getattr(self, "_data_version", 0) + 1
        self._records_key = None
        self.show_tab(self.tab)
        if not getattr(self, "_prewarmed", False) and self.rows:
            self._prewarmed = True
            self.prewarm_thumbs()
            self.after(1, self._prewarm_drawer)
        # 主窗口最小化 / 收进托盘时，一并收起侧边抽屉
        try:
            self.winfo_toplevel().bind("<Unmap>", self._on_app_hidden, add="+")
        except Exception:
            pass

    def _on_app_hidden(self, event=None):
        try:
            if event is not None and event.widget is not self.winfo_toplevel():
                return
            if self._drawer is not None and self._drawer.winfo_exists():
                self._drawer.withdraw()
        except Exception:
            pass

    def show_tab(self, key):
        self.tab = key
        for k, lbl in self.tab_labels.items():
            lbl.config(fg=ACCENT if k == key else MUTED,
                       font=(FONT, 10, "bold") if k == key else (FONT, 10))
        keep = getattr(self, "_records_frame", None)
        for w in self.body.winfo_children():
            if keep is not None and w is keep:
                w.pack_forget()
            else:
                w.destroy()

        if key == "records":
            if keep is None or not keep.winfo_exists():
                keep = tk.Frame(self.body, bg=BG)
                self._records_frame = keep
                self._build_records()
            keep.pack(fill="both", expand=True)
            self._fill_records_page()
        elif key == "overview":
            self._build_overview()
        else:
            self._build_maps()

    # ---------- 小工具 ----------
    def _card(self, parent, **kw):
        return tk.Frame(parent, bg=CARD, highlightthickness=1,
                        highlightbackground=BORDER, **kw)

    def _map_image(self, map_id, size=(96, 54)):
        """地图图：大尺寸用高清 splash，小尺寸用缩略图；都走磁盘缓存，缺失时后台生成。"""
        if not map_id:
            return None
        key = (map_id, size)
        if key in self._imgs:
            return self._imgs[key]
        w, h = size
        big = max(w, h) >= 200
        hd = os.path.join(BASE, "assets", "maps_hd", f"{map_id}.png")
        sd = os.path.join(BASE, "assets", "maps", f"{map_id}.png")
        if big and not os.path.exists(hd):
            self._queue_hd(map_id, hd)
        src_path = hd if (big and os.path.exists(hd)) else sd
        if not os.path.exists(src_path):
            return None
        thumb_dir = os.path.join(BASE, "assets", "thumbs")
        thumb = os.path.join(thumb_dir, f"{map_id}_{w}x{h}{'_hd' if src_path is hd else ''}.png")
        if not os.path.exists(thumb):
            self._queue_thumb(src_path, thumb, size)
            return None
        try:
            photo = ImageTk.PhotoImage(Image.open(thumb).convert("RGB"))
            self._imgs[key] = photo
            return photo
        except Exception:
            return None

    def _queue_hd(self, map_id, path):
        """后台下载官方高清地图图（splash，1920 级别）。"""
        import threading
        import urllib.request
        pending = getattr(self, "_hd_pending", None)
        if pending is None:
            pending = self._hd_pending = set()
        if map_id in pending:
            return
        pending.add(map_id)

        def work():
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                url = f"https://media.valorant-api.com/maps/{map_id}/splash.png"
                tmp = path + ".part"
                urllib.request.urlretrieve(url, tmp)
                if os.path.getsize(tmp) > 20000:
                    os.replace(tmp, path)
                else:
                    try:
                        os.remove(tmp)
                    except Exception:
                        pass
            except Exception:
                pass
            finally:
                pending.discard(map_id)
                try:
                    self.after(200, self._refresh_active_tab)
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _queue_thumb(self, src_path, thumb, size):
        import threading
        pending = getattr(self, "_thumb_pending", None)
        if pending is None:
            pending = self._thumb_pending = set()
        if thumb in pending:
            return
        pending.add(thumb)
        w, h = size

        def work():
            try:
                os.makedirs(os.path.dirname(thumb), exist_ok=True)
                img = Image.open(src_path).convert("RGB")
                scale = max(w / img.width, h / img.height)
                img = img.resize((max(w, int(img.width * scale) + 1),
                                  max(h, int(img.height * scale) + 1)), Image.LANCZOS)
                left = (img.width - w) // 2
                top = (img.height - h) // 2
                img.crop((left, top, left + w, top + h)).save(thumb, "PNG")
            except Exception:
                pass
            finally:
                pending.discard(thumb)
                try:
                    self.after(250, self._refresh_active_tab)
                except Exception:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _refresh_active_tab(self):
        try:
            if self._drawer is not None and self._drawer.winfo_exists() and self._drawer.winfo_ismapped():
                return
        except Exception:
            pass
        self.show_tab(self.tab)

    def prewarm_thumbs(self):
        """后台预热地图缩略图与特工头像，避免第一次切页/点开抽屉时卡顿。"""
        import threading

        def work():
            seen = set()
            for r in list(self.rows):
                mid = r.get("map_id")
                if mid and mid not in seen:
                    seen.add(mid)
                    for size in ((520, 120), (150, 84), (52, 30)):
                        try:
                            src = os.path.join(BASE, "assets", "maps", f"{mid}.png")
                            if not os.path.exists(src):
                                continue
                            thumb_dir = os.path.join(BASE, "assets", "thumbs")
                            os.makedirs(thumb_dir, exist_ok=True)
                            thumb = os.path.join(thumb_dir, f"{mid}_{size[0]}x{size[1]}.png")
                            if os.path.exists(thumb):
                                continue
                            w, h = size
                            img = Image.open(src).convert("RGB")
                            scale = max(w / img.width, h / img.height)
                            img = img.resize((max(w, int(img.width * scale) + 1),
                                              max(h, int(img.height * scale) + 1)), Image.LANCZOS)
                            left = (img.width - w) // 2
                            top = (img.height - h) // 2
                            img.crop((left, top, left + w, top + h)).save(thumb, "PNG")
                        except Exception:
                            pass

        threading.Thread(target=work, daemon=True).start()

    def _agent_photo(self, name, size=28):
        path = agent_icons.icon_path(name)
        if not path:
            return None
        key = ("agent", name, size)
        if key in self._imgs:
            return self._imgs[key]
        try:
            img = Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img)
            self._imgs[key] = photo
            return photo
        except Exception:
            return None

    # ---------- 总览 ----------
    def _build_overview(self):
        rows = self.rows
        match_rows = [r for r in rows if r.get("result") and r.get("mode") in RATED_MODES]
        wins = sum(1 for r in match_rows if r.get("result") == "胜利")
        scores = [int(r["score"]) for r in rows if str(r.get("score", "")).isdigit()]
        hs_vals = [_num(r.get("hs")) for r in rows if _num(r.get("hs")) > 0]
        adr_vals = [_num(r.get("adr")) for r in rows if _num(r.get("adr")) > 0]
        k = sum(int(_num(r.get("k"))) for r in rows)
        d = sum(int(_num(r.get("d"))) for r in rows)

        cards = tk.Frame(self.body, bg=BG)
        cards.pack(fill="x")
        metrics = [
            ("场次", f"{len(rows)}", "近 50 场"),
            ("胜率", f"{wins / len(match_rows) * 100:.1f}%" if match_rows else "—", f"{wins}胜{len(match_rows)-wins}负"),
            ("平均表现分", f"{sum(scores)/len(scores):.0f}" if scores else "—", "0-500"),
            ("平均爆头率", f"{sum(hs_vals)/len(hs_vals):.1f}%" if hs_vals else "—", "头/总命中"),
            ("平均回合伤害", f"{sum(adr_vals)/len(adr_vals):.0f}" if adr_vals else "—", "ADR"),
            ("K/D", f"{k / max(1, d):.2f}", f"{k}/{d}"),
        ]
        for i, (label, value, sub) in enumerate(metrics):
            box = self._card(cards)
            box.pack(side="left", fill="both", expand=True, padx=(0, 8) if i < len(metrics) - 1 else 0)
            tk.Label(box, text=label, bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w", padx=14, pady=(10, 0))
            tk.Label(box, text=value, bg=CARD, fg=TEXT, font=("Consolas", 18, "bold")).pack(anchor="w", padx=14)
            tk.Label(box, text=sub, bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="w", padx=14, pady=(0, 10))

        # 表现分趋势
        trend = self._card(self.body)
        trend.pack(fill="both", expand=True, pady=(10, 0))
        tk.Label(trend, text="表现分趋势", bg=CARD, fg=TEXT, font=(FONT, 11, "bold")).pack(anchor="w", padx=16, pady=(12, 0))
        tk.Label(trend, text="仅统计有表现分的对局（0–500）", bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="w", padx=16)
        canvas = tk.Canvas(trend, bg=CARD, highlightthickness=0, height=220)
        canvas.pack(fill="both", expand=True, padx=16, pady=(8, 14))
        canvas.bind("<Configure>", lambda e: self._draw_trend(canvas, rows))

    def _draw_trend(self, canvas, rows):
        canvas.delete("all")
        w = max(canvas.winfo_width(), 300)
        h = max(canvas.winfo_height(), 120)
        left, right, top, bottom = 44, 16, 22, 26
        plot_w, plot_h = w - left - right, h - top - bottom

        data = [(r, int(r["score"])) for r in rows if str(r.get("score", "")).isdigit()]

        # 用 PIL 以 2 倍分辨率绘制再缩小 → 线条抗锯齿，不会有像素台阶
        scale = 2
        img = Image.new("RGB", (w * scale, h * scale), "#FFFFFF")
        d = ImageDraw.Draw(img)
        try:
            import os as _os
            fdir = _os.path.join(_os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
            f_tiny = ImageFont.truetype(_os.path.join(fdir, "msyh.ttc"), int(8 * scale))
            f_val = ImageFont.truetype(_os.path.join(fdir, "msyh.ttc"), int(9 * scale))
        except Exception:
            f_tiny = f_val = ImageFont.load_default()

        def S(v):
            return int(round(v * scale))

        for value in (0, 125, 250, 375, 500):
            y = top + plot_h * (1 - value / 500)
            d.line([(S(left), S(y)), (S(w - right), S(y))], fill="#F0F1F3", width=scale)
            d.text((S(left - 8), S(y)), str(value), font=f_tiny, fill=MUTED, anchor="rm")

        if len(data) < 2:
            d.text((S(w / 2), S(h / 2)), "表现分样本不足（≥2 场后显示）",
                   font=f_val, fill=MUTED, anchor="mm")
            self._trend_photo = ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))
            canvas.create_image(0, 0, anchor="nw", image=self._trend_photo)
            return

        n = len(data)
        step = plot_w / max(1, n - 1)
        pts = []
        for idx, (row, value) in enumerate(data):
            x = left + idx * step
            y = top + plot_h * (1 - value / 500)
            pts.append((x, y, row, value))
        canvas._trend_pts = pts

        # 折线（width 2、圆角连接，配合超采样=平滑）
        line_w = max(2, int(1.8 * scale))
        xy = [(S(x), S(y)) for x, y, _, _ in pts]
        d.line(xy, fill=ACCENT, width=line_w, joint="curve")

        # 每个折点画小圆点（抗锯齿由超采样保证）
        for x, y, row, value in pts:
            r = 3.4
            d.ellipse([S(x - r), S(y - r), S(x + r), S(y + r)], fill="#FFFFFF")
            d.ellipse([S(x - r + 1), S(y - r + 1), S(x + r - 1), S(y + r - 1)], fill=ACCENT)

        d.text((S(left), S(top + plot_h + 12)), "最近 →", font=f_tiny, fill=MUTED, anchor="lm")
        d.text((S(w - right), S(top + plot_h + 12)),
               f"{n} 场 · 均值 {sum(v for _, v in data)/n:.1f}",
               font=f_tiny, fill=MUTED, anchor="rm")

        self._trend_photo = ImageTk.PhotoImage(img.resize((w, h), Image.LANCZOS))
        canvas.create_image(0, 0, anchor="nw", image=self._trend_photo)

        # 悬浮：显示该场完整信息
        state = {"cur": None}

        def on_move(event):
            best = None
            best_dist = 18.0
            for x, y, row, value in pts:
                dist = ((event.x - x) ** 2 + (event.y - y) ** 2) ** 0.5
                if dist < best_dist:
                    best, best_dist = (x, y, row, value), dist
            if best is None:
                if state["cur"] is not None:
                    canvas.delete("hover")
                    state["cur"] = None
                return
            if state["cur"] is not None and state["cur"][2] is best[2]:
                return
            canvas.delete("hover")
            state["cur"] = best
            x, y, row, value = best
            canvas.create_oval(x - 3.5, y - 3.5, x + 3.5, y + 3.5, fill="#FFFFFF",
                               outline=ACCENT, width=2, tags="hover")
            text = f"{row.get('time','')}  {row.get('agent') or '—'}  {value} 分"
            tw = len(text) * 7 + 16
            tx = min(max(x - tw / 2, left), w - right - tw)
            ty = y - 40 if y - 40 > 4 else y + 14
            canvas.create_rectangle(tx, ty, tx + tw, ty + 22, fill="#17191E",
                                    outline="#17191E", tags="hover")
            canvas.create_text(tx + tw / 2, ty + 11, text=text, fill="#FFFFFF",
                               font=(FONT, 8), tags="hover")

        def on_leave(_event):
            canvas.delete("hover")
            state["cur"] = None

        canvas.bind("<Motion>", on_move)
        canvas.bind("<Leave>", on_leave)
    # ---------- 对局记录 ----------
    COLS = [("结果", 56), ("地图 / 时间", 196), ("特工", 132), ("模式", 84),
            ("K/D/A", 86), ("KD", 54), ("KDA", 54), ("表现分", 66), ("爆头", 60), ("ADR", 54)]

    def _build_records(self):
        parent = self._records_frame
        table = self._card(parent)
        table.pack(fill="both", expand=True)
        self._rec_grid = tk.Frame(table, bg=CARD)
        self._rec_grid.pack(fill="x", padx=14, pady=(10, 6))
        for i, (name, width) in enumerate(self.COLS):
            self._rec_grid.grid_columnconfigure(i, minsize=width,
                                                weight=1 if i in (1, 2) else 0)
            tk.Label(self._rec_grid, text=name, bg=CARD, fg=MUTED, font=(FONT, 8),
                     anchor="w").grid(row=0, column=i, sticky="w", padx=(0, 8), pady=(0, 6))

        self._slots = []
        self._build_row_slots(self._rec_grid)
        self._rec_grid.bind("<Button-1>", self._on_table_click)

        self._rec_foot = tk.Frame(parent, bg=BG)
        self._rec_foot.pack(fill="x", pady=(8, 0))
        self._rec_count = tk.Label(self._rec_foot, text="", bg=BG, fg=MUTED, font=(FONT, 9))
        self._rec_count.pack(side="left")
        self._rec_nav = tk.Frame(self._rec_foot, bg=BG)
        self._rec_nav.pack(side="right")

    def _fill_records_page(self):
        rows = self.rows
        key = (self.page, len(rows), getattr(self, "_data_version", 0))
        if getattr(self, "_records_key", None) == key and getattr(self, "_slots", None):
            return
        self._records_key = key
        pages = max(1, (len(rows) + self.per_page - 1) // self.per_page)
        self.page = min(self.page, pages - 1)
        start = self.page * self.per_page
        page_rows = rows[start:start + self.per_page]
        self._fill_rows(page_rows)
        self._rec_count.config(text=f"共 {len(rows)} 场 · 第 {start + 1}-{start + len(page_rows)} 场")

        nav = self._rec_nav
        for w in nav.winfo_children():
            w.destroy()

        def go(delta):
            self.page = max(0, min(pages - 1, self.page + delta))
            self._fill_records_page()

        for text, cmd in (("‹", lambda: go(-1)), ("›", lambda: go(1))):
            lbl = tk.Label(nav, text=text, bg=CARD, fg=MUTED, font=(FONT, 11), padx=10, pady=2,
                           cursor="hand2", highlightthickness=1, highlightbackground=BORDER)
            lbl.pack(side="left", padx=3)
            lbl.bind("<Button-1>", lambda e, c=cmd: c())
        for p in range(max(0, self.page - 2), min(pages, self.page + 3)):
            lbl = tk.Label(nav, text=str(p + 1), bg=ACCENT if p == self.page else CARD,
                           fg="#FFFFFF" if p == self.page else TEXT, font=(FONT, 9),
                           padx=9, pady=3, cursor="hand2", highlightthickness=1,
                           highlightbackground=BORDER)
            lbl.pack(side="left", padx=3)
            lbl.bind("<Button-1>", lambda e, pp=p: self._goto_page(pp))

    def _goto_page(self, page):
        self.page = page
        self._fill_records_page()

    def _build_row_slots(self, gridf):
        """一次性建好 10 行控件，翻页时只改内容，避免每页重建造成卡顿。"""
        for idx in range(self.per_page):
            r = idx + 1
            slot = {}
            slot["badge"] = tk.Label(gridf, width=4, font=(FONT, 8, "bold"), pady=3)
            slot["badge"].grid(row=r, column=0, sticky="w", padx=(0, 8), pady=4)

            mapframe = tk.Frame(gridf, bg=CARD)
            mapframe.grid(row=r, column=1, sticky="w", padx=(0, 8), pady=3)
            mapbox = tk.Frame(mapframe, bg=CARD, width=52, height=30)
            mapbox.pack(side="left", padx=(0, 8))
            mapbox.pack_propagate(False)
            slot["mapimg"] = tk.Label(mapbox, bg=CARD)
            slot["mapimg"].pack(fill="both", expand=True)
            mapinfo = tk.Frame(mapframe, bg=CARD)
            mapinfo.pack(side="left")
            slot["mapname"] = tk.Label(mapinfo, bg=CARD, fg=TEXT, font=(FONT, 9, "bold"), anchor="w")
            slot["mapname"].pack(anchor="w")
            slot["maptime"] = tk.Label(mapinfo, bg=CARD, fg=MUTED, font=(MONO, 8), anchor="w")
            slot["maptime"].pack(anchor="w")
            slot["mapframe"] = mapframe

            agentframe = tk.Frame(gridf, bg=CARD)
            agentframe.grid(row=r, column=2, sticky="w", padx=(0, 8))
            agbox = tk.Frame(agentframe, bg=CARD, width=24, height=24)
            agbox.pack(side="left", padx=(0, 6))
            agbox.pack_propagate(False)
            slot["agentimg"] = tk.Label(agbox, bg=CARD)
            slot["agentimg"].pack(fill="both", expand=True)
            slot["agent"] = tk.Label(agentframe, bg=CARD, fg=TEXT, font=(FONT, 9), anchor="w")
            slot["agent"].pack(side="left")
            slot["agentframe"] = agentframe

            for col, key in ((3, "mode"), (4, "kda"), (5, "kd"), (6, "kda2"),
                             (7, "score"), (8, "hs"), (9, "adr")):
                bold = key in ("kda", "score")
                lbl = tk.Label(gridf, bg=CARD, fg=TEXT,
                               font=(MONO, 9, "bold") if bold else (FONT, 9), anchor="w")
                lbl.grid(row=r, column=col, sticky="w", padx=(0, 8))
                slot[key] = lbl

            slot["_cells"] = [slot["badge"], slot["mapframe"], slot["agentframe"],
                              slot["mode"], slot["kda"], slot["kd"], slot["kda2"],
                              slot["score"], slot["hs"], slot["adr"]]
            for w in slot.values():
                if isinstance(w, tk.Label):
                    w.bind("<Button-1>", lambda e, i=idx: self._open_slot(i))
                elif isinstance(w, tk.Frame):
                    w.bind("<Button-1>", lambda e, i=idx: self._open_slot(i))
            self._slots.append(slot)

    def _open_slot(self, idx):
        rows = getattr(self, "_slot_rows", [])
        if idx < len(rows):
            self.open_drawer(rows[idx])

    def _fill_rows(self, page_rows):
        self._slot_rows = list(page_rows)
        self._row_anchors = []
        for idx, slot in enumerate(self._slots):
            if idx >= len(page_rows):
                for w in slot["_cells"]:
                    try:
                        w.grid_remove()
                    except Exception:
                        pass
                continue
            r = page_rows[idx]
            for w in slot["_cells"]:
                try:
                    w.grid()
                except Exception:
                    pass

            result = r.get("result") or ""
            badge_bg = "#FBE9E9" if result == "失败" else ("#E9F4EE" if result == "胜利" else CHIP)
            badge_fg = ACCENT if result == "失败" else (GOOD if result == "胜利" else MUTED)
            slot["badge"].config(text=result or "—", bg=badge_bg, fg=badge_fg)

            photo = self._map_image(r.get("map_id"), (52, 30))
            if photo:
                slot["mapimg"].config(image=photo)
                slot["mapimg"].image = photo
            else:
                slot["mapimg"].config(image="")
            slot["mapname"].config(text=r.get("map") or "—")
            slot["maptime"].config(text=r.get("time") or "")

            ap = self._agent_photo(r.get("agent"), 24)
            if ap:
                slot["agentimg"].config(image=ap)
                slot["agentimg"].image = ap
            else:
                slot["agentimg"].config(image="")
            slot["agent"].config(text=r.get("agent") or "—")

            slot["mode"].config(text=r.get("mode") or "—")
            slot["kda"].config(text=f"{r.get('k', 0)}/{r.get('d', 0)}/{r.get('a', 0)}")
            slot["kd"].config(text=f"{_num(r.get('kd')):.2f}" if r.get("kd") else "—")
            slot["kda2"].config(text=f"{_num(r.get('kda')):.2f}" if r.get("kda") else "—")
            slot["score"].config(text=str(r.get("score") or "—"),
                                 fg=ACCENT if str(r.get("score") or "").isdigit() else TEXT)
            slot["hs"].config(text=f"{r.get('hs')}%" if r.get("hs") not in ("", None) else "—")
            slot["adr"].config(text=str(r.get("adr") or "—"))
            self._row_anchors.append((slot["mapframe"], r))

    def _on_table_click(self, event):
        """整张表任意位置都能点：按 y 坐标找所属行。"""
        for widget, row in getattr(self, "_row_anchors", []):
            try:
                y1 = widget.winfo_y()
                y2 = y1 + widget.winfo_height()
            except Exception:
                continue
            if y1 <= event.y < y2:
                self.open_drawer(row)
                return
    # ---------- 地图分析 ----------
    def _build_maps(self):
        groups = {}
        for r in self.rows:
            name = r.get("map") or "未知地图"
            groups.setdefault(name, []).append(r)
        # 团队乱斗专用地图整块不显示
        groups = {k: v for k, v in groups.items()
                  if not all(r.get("mode") == "团队乱斗" for r in v)}

        holder = self._ScrollArea(self.body, bg=BG, accent=ACCENT)
        holder.pack(fill="both", expand=True)
        wrap = tk.Frame(holder.body, bg=BG)
        wrap.pack(fill="both", expand=True)

        head = tk.Frame(wrap, bg=BG)
        head.pack(fill="x", pady=(2, 12))
        tk.Label(head, text="每张地图，都有你的主场", bg=BG, fg=TEXT,
                 font=(FONT, 15, "bold")).pack(anchor="w")
        tk.Label(head, text="按场次排序 · 只统计普通 / 竞技 / 极速等有胜负的模式", bg=BG,
                 fg=MUTED, font=(FONT, 9)).pack(anchor="w", pady=(2, 0))

        if not groups:
            tk.Label(wrap, text="还没有地图数据", bg=BG, fg=MUTED, font=(FONT, 10)).pack(pady=40)
            return

        grid = tk.Frame(wrap, bg=BG)
        grid.pack(fill="both", expand=True)

        # 按画布实际宽度决定列数与缩略图尺寸，避免出现横向滚动条
        holder.update_idletasks()
        canvas_w = holder.canvas.winfo_width()
        if canvas_w < 200:
            canvas_w = (self.body.winfo_width() or 900)
        avail = max(320, canvas_w - 16)
        cols = 3 if avail >= 840 else (2 if avail >= 560 else 1)
        gap = 10
        card_w = max(240, (avail - gap * (cols - 1)) // cols - 6)
        img_size = (card_w, int(card_w * 0.5))
        for c in range(cols):
            grid.grid_columnconfigure(c, weight=1, uniform="mapcard")

        items = sorted(groups.items(), key=lambda kv: -len(kv[1]))
        for idx, (name, rs) in enumerate(items):
            self._map_card(grid, name, rs, idx // cols, idx % cols,
                           cols=cols, img_size=img_size, card_w=card_w)

        try:
            holder.refresh()
        except Exception:
            pass

    def _map_card(self, grid, name, rs, row, col, cols=3, img_size=(330, 165), card_w=330):
        card = tk.Frame(grid, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        card.grid(row=row, column=col, sticky="nsew",
                  padx=(0, 10) if col < cols - 1 else 0, pady=(0, 10))

        photo = self._map_image(rs[0].get("map_id"), img_size)
        if photo:
            lbl = tk.Label(card, image=photo, bg=CARD)
            lbl.image = photo
            lbl.pack(fill="x")

        info = tk.Frame(card, bg=CARD)
        info.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(info, text=name, bg=CARD, fg=TEXT, font=(FONT, 12, "bold")).pack(anchor="w")

        played = [r for r in rs if r.get("result") and r.get("mode") in RATED_MODES]
        wins = sum(1 for r in played if r.get("result") == "胜利")
        losses = len(played) - wins
        rate = wins / len(played) * 100 if played else None
        tk.Label(info, text=(f"{len(rs)} 场 · {wins} 胜 {losses} 负" if played
                             else f"{len(rs)} 场 · 无胜负数据"),
                 bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="w", pady=(2, 0))

        # 胜率 + 表现分
        big = tk.Frame(card, bg=CARD)
        big.pack(fill="x", padx=14, pady=(8, 6))
        rate_txt = f"{rate:.0f}%" if rate is not None else "—"
        left = tk.Frame(big, bg=CARD)
        left.pack(side="left")
        tk.Label(left, text=rate_txt, bg=CARD, fg=ACCENT,
                 font=("Consolas", 20, "bold")).pack(anchor="w")
        tk.Label(left, text="胜率", bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="w")

        scores = [int(r["score"]) for r in rs if str(r.get("score", "")).isdigit()]
        right = tk.Frame(big, bg=CARD)
        right.pack(side="right")
        tk.Label(right, text=(f"{sum(scores)/len(scores):.0f}" if scores else "—"),
                 bg=CARD, fg=TEXT, font=("Consolas", 20, "bold")).pack(anchor="e")
        tk.Label(right, text="表现分", bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="e")

        sep = tk.Frame(card, bg=BORDER, height=1)
        sep.pack(fill="x", padx=14)

        # 两行三列的小指标
        kd = [r for r in rs if r.get("kd")]
        kda = [r for r in rs if r.get("kda")]
        adrs = [_num(r.get("adr")) for r in rs if _num(r.get("adr")) > 0]
        hss = [_num(r.get("hs")) for r in rs if _num(r.get("hs")) > 0]
        fbs = [_num(r.get("fb")) for r in rs if r.get("fb") not in ("", None)]
        rounds = [_num(r.get("rounds")) for r in rs if _num(r.get("rounds")) > 0]

        metrics = [
            ("KD", f"{sum(_num(r.get('kd')) for r in kd)/len(kd):.2f}" if kd else "—"),
            ("KDA", f"{sum(_num(r.get('kda')) for r in kda)/len(kda):.2f}" if kda else "—"),
            ("ADR", f"{sum(adrs)/len(adrs):.0f}" if adrs else "—"),
            ("爆头率", f"{sum(hss)/len(hss):.1f}%" if hss else "—"),
            ("首杀/场", f"{sum(fbs)/len(fbs):.1f}" if fbs else "—"),
            ("场均回合", f"{sum(rounds)/len(rounds):.0f}" if rounds else "—"),
        ]
        cells = tk.Frame(card, bg=CARD)
        cells.pack(fill="x", padx=14, pady=(8, 12))
        for i, (label, value) in enumerate(metrics):
            box = tk.Frame(cells, bg=CHIP)
            box.grid(row=i // 3, column=i % 3, sticky="nsew", padx=(0, 6), pady=(0, 6))
            cells.grid_columnconfigure(i % 3, weight=1, uniform="m")
            tk.Label(box, text=value, bg=CHIP, fg=TEXT,
                     font=("Consolas", 11, "bold")).pack(anchor="w", padx=10, pady=(5, 0))
            tk.Label(box, text=label, bg=CHIP, fg=MUTED,
                     font=(FONT, 8)).pack(anchor="w", padx=10, pady=(0, 5))

    def _win_bar(self, canvas, value):
        canvas.delete("all")
        w = max(canvas.winfo_width(), 60)
        h = max(canvas.winfo_height(), 6)
        canvas.create_rectangle(0, 0, w, h, fill=CHIP, outline=CHIP)
        canvas.create_rectangle(0, 0, int(w * value / 100), h, fill=GOOD, outline=GOOD)

    def _prebuild_records(self):
        """后台先把对局记录页建好（隐藏），第一次点进去就很快。"""
        try:
            if getattr(self, "_records_frame", None) is None or not self._records_frame.winfo_exists():
                self._records_frame = tk.Frame(self.body, bg=BG)
                self._build_records()
            self._records_frame.pack_forget()
        except Exception:
            pass

    def _prewarm_drawer(self):
        """空闲时把抽屉控件先建好（隐藏），第一次点击就不会卡。"""
        try:
            self._ensure_drawer()
            if self._drawer is not None and self._drawer.winfo_exists():
                self._drawer.withdraw()
        except Exception:
            pass

    # ---------- 侧边抽屉（一次建好，之后只改文字，点开即显） ----------
    def _ensure_drawer(self):
        if self._drawer is not None and self._drawer.winfo_exists():
            return
        top = tk.Toplevel(self)
        self._drawer = top
        top.overrideredirect(True)
        top.configure(bg=BORDER)
        try:
            top.attributes("-topmost", True)
        except Exception:
            pass
        root = self.winfo_toplevel()
        dw, dh = 560, min(860, root.winfo_height() - 40)
        top.geometry(f"{dw}x{dh}+{root.winfo_rootx() + root.winfo_width() - dw - 18}+{root.winfo_rooty() + 30}")
        top.withdraw()

        body = tk.Frame(top, bg=BG)
        body.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(body, bg=BG)
        head.pack(fill="x", padx=16, pady=(12, 6))
        self.dr_title = tk.Label(head, text="", bg=BG, fg=TEXT, font=(FONT, 14, "bold"))
        self.dr_title.pack(side="left")
        close = tk.Label(head, text="✕", bg=BG, fg=MUTED, font=(FONT, 11), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: top.withdraw())

        hero = self._card(body)
        hero.pack(fill="x", padx=16, pady=(0, 10))
        self.dr_map = tk.Label(hero, bg=CARD)
        self.dr_map.pack(fill="x")
        info = tk.Frame(hero, bg=CARD)
        info.pack(fill="x", padx=14, pady=10)
        self.dr_mapname = tk.Label(info, text="", bg=CARD, fg=TEXT, font=(FONT, 13, "bold"))
        self.dr_mapname.pack(side="left")
        self.dr_meta = tk.Label(info, text="", bg=CARD, fg=MUTED, font=(FONT, 9))
        self.dr_meta.pack(side="left", padx=(10, 0))
        self.dr_result = tk.Label(info, text="", bg=CARD, fg=GOOD, font=(FONT, 9, "bold"),
                                  padx=10, pady=2)
        self.dr_result.pack(side="right")

        mine = self._card(body)
        mine.pack(fill="x", padx=16, pady=(0, 10))
        row1 = tk.Frame(mine, bg=CARD)
        row1.pack(fill="x", padx=16, pady=(12, 6))
        self.dr_agent_img = tk.Label(row1, bg=CARD)
        self.dr_agent_img.pack(side="left", padx=(0, 10))
        box = tk.Frame(row1, bg=CARD)
        box.pack(side="left")
        self.dr_agent = tk.Label(box, text="", bg=CARD, fg=TEXT, font=(FONT, 12, "bold"))
        self.dr_agent.pack(anchor="w")
        self.dr_kda = tk.Label(box, text="", bg=CARD, fg=TEXT, font=("Consolas", 20, "bold"))
        self.dr_kda.pack(anchor="w")

        chips = tk.Frame(mine, bg=CARD)
        chips.pack(fill="x", padx=16, pady=(0, 14))
        self.dr_chips = {}
        for key, label in (("kd", "KD"), ("kda", "KDA"), ("score", "表现分"),
                           ("hs", "爆头率"), ("adr", "ADR"), ("fb", "首杀")):
            cell = tk.Frame(chips, bg=CHIP)
            cell.pack(side="left", padx=(0, 8))
            val = tk.Label(cell, text="—", bg=CHIP, fg=TEXT, font=("Consolas", 11, "bold"))
            val.pack(padx=10, pady=(6, 0))
            tk.Label(cell, text=label, bg=CHIP, fg=MUTED, font=(FONT, 8)).pack(padx=10, pady=(0, 6))
            self.dr_chips[key] = val

        board = self._card(body)
        board.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        tk.Label(board, text="全体参赛者", bg=CARD, fg=TEXT,
                 font=(FONT, 11, "bold")).pack(anchor="w", padx=16, pady=(12, 4))
        outer = tk.Frame(board, bg=CARD)
        outer.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        canvas = tk.Canvas(outer, bg=CARD, highlightthickness=0, height=150)
        hbar = tk.Canvas(outer, bg=CARD, height=16, highlightthickness=0, cursor="hand2")
        canvas.pack(fill="both", expand=True)
        hbar.pack(fill="x", pady=(4, 0))
        inner = tk.Frame(canvas, bg=CARD)
        canvas.create_window((0, 0), window=inner, anchor="nw")

        cols = [("玩家", 190), ("UID", 96), ("特工", 110), ("队伍", 56),
                ("K/D/A", 84), ("KD", 52), ("ADR", 56), ("爆头率", 64), ("表现分", 64)]
        for i, (name, width) in enumerate(cols):
            tk.Label(inner, text=name, bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w").grid(
                row=0, column=i, sticky="w", padx=(0, 10), pady=(0, 4))
            inner.grid_columnconfigure(i, minsize=width)

        self.dr_rows = []
        for idx in range(1, 11):
            cells = {}
            cells["name"] = tk.Label(inner, text="", bg=CARD, fg=TEXT, font=(FONT, 8), anchor="w")
            cells["name"].grid(row=idx, column=0, sticky="w", padx=(0, 10), pady=3)
            cells["uid"] = tk.Label(inner, text="", bg=CARD, fg=MUTED, font=(MONO, 8))
            cells["uid"].grid(row=idx, column=1, sticky="w", padx=(0, 10))
            cellf = tk.Frame(inner, bg=CARD)
            cellf.grid(row=idx, column=2, sticky="w", padx=(0, 10))
            cells["agent_img"] = tk.Label(cellf, bg=CARD)
            cells["agent_img"].pack(side="left", padx=(0, 5))
            cells["agent"] = tk.Label(cellf, text="", bg=CARD, fg=TEXT, font=(FONT, 8))
            cells["agent"].pack(side="left")
            cells["team"] = tk.Label(inner, text="", bg=CARD, fg=MUTED, font=(FONT, 8))
            cells["team"].grid(row=idx, column=3, sticky="w")
            for col, key in ((4, "kda"), (5, "kd"), (6, "adr"), (7, "hs"), (8, "score")):
                lbl = tk.Label(inner, text="", bg=CARD, fg=TEXT, font=(MONO, 8))
                lbl.grid(row=idx, column=col, sticky="w", padx=(0, 10))
                cells[key] = lbl
            self.dr_rows.append(cells)

        def _scroll_region(_=None):
            canvas.configure(scrollregion=(0, 0, inner.winfo_reqwidth(), inner.winfo_reqheight()))
            canvas.configure(xscrollcommand=lambda a, b: self._hthumb(hbar, a, b))
            self._hthumb(hbar, 0, 1)

        inner.bind("<Configure>", _scroll_region)

        drag = {"x": None, "start": 0.0}
        def press(e):
            x1 = canvas.xview()[0] * max(1, hbar.winfo_width())
            x2 = canvas.xview()[1] * max(1, hbar.winfo_width())
            if not (x1 - 6 <= e.x <= x2 + 6):
                span = max(0.0001, canvas.xview()[1] - canvas.xview()[0])
                canvas.xview_moveto(max(0.0, min(1.0, e.x / max(1, hbar.winfo_width()) - span / 2)))
                drag["x"] = e.x
                drag["start"] = canvas.xview()[0]
                return
            drag["x"] = e.x
            drag["start"] = canvas.xview()[0]
        def move(e):
            if drag["x"] is None:
                return
            w_bar = max(1, hbar.winfo_width())
            canvas.xview_moveto(max(0.0, min(1.0, drag["start"] + (e.x - drag["x"]) / w_bar)))
        hbar.bind("<Button-1>", press)
        hbar.bind("<B1-Motion>", move)
        hbar.bind("<ButtonRelease-1>", lambda e: drag.update(x=None))
        canvas.bind("<MouseWheel>", lambda e: canvas.xview_scroll(-1 if e.delta > 0 else 1, "units"))
        canvas.bind("<Shift-MouseWheel>", lambda e: canvas.xview_scroll(-1 if e.delta > 0 else 1, "units"))

    def open_drawer(self, r):
        self._ensure_drawer()
        top = self._drawer
        # 每次打开都按主窗口当前位置重新定位（预建时主窗口还没定位好）
        root = self.winfo_toplevel()
        dw, dh = 560, min(860, root.winfo_height() - 40)
        x = root.winfo_rootx() + root.winfo_width() - dw - 18
        y = root.winfo_rooty() + 30
        top.geometry(f"{dw}x{dh}+{x}+{y}")
        top.deiconify()          # 先显示旧内容，再刷新文字，点开几乎无等待
        top.lift()
        self.dr_title.config(text=r.get("map") or "对局详情")
        self.dr_mapname.config(text=r.get("map") or "—")
        meta = f"{r.get('time','')} · {r.get('mode','')}"
        if r.get("score_line"):
            meta += f" · {r['score_line']}"
        self.dr_meta.config(text=meta)

        result = r.get("result") or ""
        if result:
            good = result == "胜利"
            self.dr_result.config(text=result, bg="#E9F4EE" if good else "#FBE9E9",
                                  fg=GOOD if good else ACCENT)
        else:
            self.dr_result.config(text="", bg=CARD)

        photo = self._map_image(r.get("map_id"), (520, 120))
        if photo:
            self.dr_map.config(image=photo)
            self.dr_map.image = photo
        else:
            self.dr_map.config(image="")

        ap = self._agent_photo(r.get("agent"), 40)
        if ap:
            self.dr_agent_img.config(image=ap)
            self.dr_agent_img.image = ap
        else:
            self.dr_agent_img.config(image="")
        self.dr_agent.config(text=r.get("agent") or "—")
        self.dr_kda.config(text=f"{r.get('k',0)} / {r.get('d',0)} / {r.get('a',0)}")

        self.dr_chips["kd"].config(text=f"{_num(r.get('kd')):.2f}" if r.get("kd") else "—")
        self.dr_chips["kda"].config(text=f"{_num(r.get('kda')):.2f}" if r.get("kda") else "—")
        self.dr_chips["score"].config(text=f"{r.get('score')}/500" if r.get("score") else "—")
        self.dr_chips["hs"].config(text=f"{r.get('hs')}%" if r.get("hs") not in ("", None) else "—")
        self.dr_chips["adr"].config(text=str(r.get("adr") or "—"))
        self.dr_chips["fb"].config(text=str(r.get("fb") if r.get("fb") not in ("", None) else "—"))

        if not r.get("players"):
            start = getattr(self.app, "_ensure_players_async", None)
            if start:
                try:
                    start(r, lambda: self.open_drawer(r))
                except Exception:
                    pass
        players = r.get("players") or []
        my_team = next((p.get("team") for p in players if p.get("is_me")), None)
        players = sorted(players, key=lambda p: (0 if p.get("is_me") else 1, -_num(p.get("score"))))
        for idx, cells in enumerate(self.dr_rows):
            if idx < len(players):
                p = players[idx]
                name = p.get("name") or "—"
                cells["name"].config(text=f"{name}{'  · 你' if p.get('is_me') else ''}",
                                     fg=ACCENT if p.get("is_me") else TEXT,
                                     font=(FONT, 8, "bold" if p.get("is_me") else "normal"))
                _set_text(cells["uid"], (p.get("uid") or "")[:8])
                ap = self._agent_photo(p.get("agent"), 20)
                if ap:
                    cells["agent_img"].config(image=ap)
                    cells["agent_img"].image = ap
                else:
                    cells["agent_img"].config(image="")
                _set_text(cells["agent"], p.get("agent") or "—")
                _set_text(cells["team"], "我方" if (my_team and p.get("team") == my_team) else "敌方")
                _set_text(cells["kda"], f"{p.get('k',0)}/{p.get('d',0)}/{p.get('a',0)}")
                _set_text(cells["kd"], f"{p.get('k',0)/max(1,p.get('d',1)):.2f}")
                _set_text(cells["adr"], str(p.get("adr") or "—"))
                _set_text(cells["hs"], f"{p.get('hs')}%" if p.get("hs") not in ("", None) else "—")
                _set_text(cells["score"], str(p.get("score") or "—"))
            else:
                for key, lbl in cells.items():
                    if key == "agent_img":
                        lbl.config(image="")
                    else:
                        lbl.config(text="")

    def _hthumb(self, canvas, first, last):
        canvas.delete("all")
        w = max(canvas.winfo_width(), 60)
        h = max(canvas.winfo_height(), 10)
        try:
            a, b = float(first), float(last)
        except Exception:
            a, b = 0.0, 1.0
        if b - a < 0.999:
            x1, x2 = a * w + 2, b * w - 2
            canvas.create_line(x1, h / 2, x2, h / 2, fill=ACCENT, width=6, capstyle="round")
