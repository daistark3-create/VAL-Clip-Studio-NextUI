# -*- coding: utf-8 -*-
"""ocr_engine.py —— RapidOCR 封装（PP-OCRv6 small，模型随包离线）。

设计参考 EVO 的 code/ocr.py：
  * 引擎懒加载，闲置 120 秒释放（模型约占 40MB）
  * 单线程推理，尽量不和游戏抢 CPU
  * 只在需要时识别，识别结果带置信度，供上层做"待确认"判断
"""
from __future__ import annotations

import gc
import threading
import time

_engine = None
_last_used = 0.0
IDLE_SECONDS = 120
_ocr_lock = threading.Lock()

_cam = None
_cam_tried = False
_cam_lock = threading.Lock()


def _create():
    from rapidocr import RapidOCR
    return RapidOCR(params={
        "Global.use_cls": False,          # 游戏界面文字不会倒置
        "Global.log_level": "error",
        # 关键：细长条（如顶部 HUD 1229x91）默认会被放大到短边 736，宽度上万，慢到几十秒
        "Det.limit_type": "max",
        "Det.limit_side_len": 960,
        "EngineConfig.onnxruntime.intra_op_num_threads": 1,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })


def _get_engine_locked():
    global _engine, _last_used
    if _engine is None:
        _engine = _create()
    _last_used = time.monotonic()
    return _engine


def engine():
    with _ocr_lock:
        return _get_engine_locked()


def release_if_idle():
    global _engine
    with _ocr_lock:
        if _engine is not None and time.monotonic() - _last_used > IDLE_SECONDS:
            _engine = None
            gc.collect()


def grab_region(box):
    """共享单实例 DXGI（dxcam）区域截屏，带锁防多线程冲突；不可用时退回 ImageGrab。"""
    global _cam, _cam_tried
    import cv2
    import numpy as np
    with _cam_lock:
        if not _cam_tried:
            _cam_tried = True
            try:
                import dxcam
                _cam = dxcam.create(output_idx=0)
            except Exception:
                _cam = None
        if _cam is not None:
            try:
                frame = _cam.grab(region=box)
                if frame is not None:
                    return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)
            except Exception:
                pass
    try:
        from PIL import ImageGrab
        img = ImageGrab.grab(bbox=box)
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
    except Exception:
        return None


def read(img):
    """识别 numpy BGR 图，返回 [(文字, 置信度), ...]（线程安全）。"""
    with _ocr_lock:
        res = _get_engine_locked()(img)
        return list(zip(res.txts or (), res.scores or ()))


def read_boxes(img):
    """识别并返回带坐标的结果：[{text, score, x, y, w, h}, ...]（坐标相对传入图片，线程安全）。"""
    with _ocr_lock:
        res = _get_engine_locked()(img)
        out = []
        boxes = res.boxes if res.boxes is not None else []
        for text, score, box in zip(res.txts or (), res.scores or (), boxes):
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            out.append({
                "text": text,
                "score": float(score),
                "x": float(min(xs)), "y": float(min(ys)),
                "w": float(max(xs) - min(xs)), "h": float(max(ys) - min(ys)),
            })
        return out
