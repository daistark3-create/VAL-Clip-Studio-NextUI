# -*- coding: utf-8 -*-
"""sound_cue.py —— 轻柔双音录制提示音模块（纯标准库，零额外依赖）。

特性：
- 实时合成 44.1kHz / 16-bit 柔和正弦+微泛音风铃音色，起止平滑包络无爆音：
  * start（开始录制）：轻柔上行五度双音（F5 → C6），清澈上扬，一听即知已开录；
  * stop （结束录制）：柔和下行四度双音（G5 → D5），沉静收尾，一听即知已结束。
- 支持 0–100 精细感知音量曲线（默认 55%，耳机高音量下也不刺耳）。
- 使用 winsound SND_MEMORY | SND_ASYNC | SND_NODEFAULT 内存异步播放，绝不阻塞游戏或录制线程。
"""
from __future__ import annotations

import io
import math
import queue
import struct
import threading
import wave

try:
    import winsound
except Exception:
    winsound = None

SAMPLE_RATE = 44100


def _synth_soft_chime(notes: list[tuple[float, float, float, float]], duration: float, volume: int) -> bytes:
    """合成轻柔双音 WAV 字节流。

    notes: [(start_sec, freq_hz, decay_tau_sec, rel_amp), ...]
    volume: 0..100
    """
    vol = max(0, min(100, int(volume)))
    if vol <= 0:
        return b""

    # 感知音量曲线：峰值保守控制在 0.34 (-9.4 dBFS) 以内，始终保持轻柔不刺耳
    master_gain = 0.34 * ((vol / 100.0) ** 1.55)
    n_samples = max(1, int(SAMPLE_RATE * duration))
    tail_fade = int(SAMPLE_RATE * 0.025)
    attack_len = int(SAMPLE_RATE * 0.012)  # 12ms 柔和起音

    # 预计算音符参数
    prepped = []
    for t0, freq, tau, rel_amp in notes:
        s0 = int(t0 * SAMPLE_RATE)
        w1 = 2.0 * math.pi * freq / SAMPLE_RATE
        w2 = 2.0 * w1
        inv_tau = 1.0 / max(0.01, tau * SAMPLE_RATE)
        prepped.append((s0, w1, w2, inv_tau, rel_amp))

    samples = [0.0] * n_samples
    for s0, w1, w2, inv_tau, rel_amp in prepped:
        if s0 >= n_samples:
            continue
        for i in range(s0, n_samples):
            dt = i - s0
            # 平滑 sin^2 起音 + 指数自然衰减
            if dt < attack_len:
                a = math.sin(0.5 * math.pi * (dt / attack_len))
                env = (a * a) * math.exp(-dt * inv_tau)
            else:
                env = math.exp(-dt * inv_tau)
                if env < 1e-4:
                    break
            # 基音 + 极轻柔二次泛音（带更快衰减，营造通透风铃质感）
            tone = math.sin(w1 * dt) + 0.09 * math.exp(-dt * inv_tau * 1.8) * math.sin(w2 * dt)
            samples[i] += tone * env * rel_amp

    # 归一化防叠音过载 + 尾部 25ms 柔出消爆音
    peak = max((abs(x) for x in samples), default=1.0)
    scale = (master_gain / peak) if peak > 1.0 else master_gain

    pcm = bytearray(n_samples * 2)
    tail_start = max(0, n_samples - tail_fade)
    for i, x in enumerate(samples):
        if i >= tail_start and tail_fade > 0:
            x *= (n_samples - i) / tail_fade
        v = int(round(max(-1.0, min(1.0, x * scale)) * 32767.0))
        struct.pack_into("<h", pcm, i * 2, v)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def build_chime_wav(kind: str, volume: int = 55) -> bytes:
    k = str(kind or "start").lower()
    if k == "stop":
        # 结束录制：柔和下行四度双音（G5 784Hz -> D5 587Hz）
        return _synth_soft_chime(
            notes=[
                (0.00, 783.99, 0.085, 0.88),
                (0.10, 587.33, 0.175, 1.00),
            ],
            duration=0.48,
            volume=volume,
        )
    # 开启录制：清澈上行五度双音（F5 698Hz -> C6 1046Hz）
    return _synth_soft_chime(
        notes=[
            (0.00, 698.46, 0.085, 0.85),
            (0.09, 1046.50, 0.145, 1.00),
        ],
        duration=0.42,
        volume=volume,
    )


class SoundCuePlayer:
    """线程安全、零阻塞的内存轻柔提示音播放器（后台独立线程播放，不卡顿游戏与热键）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, int], bytes] = {}
        self._q: queue.Queue = queue.Queue()
        self._worker_started = False

    def _ensure_worker(self):
        if self._worker_started:
            return
        with self._lock:
            if self._worker_started:
                return
            self._worker_started = True
            t = threading.Thread(target=self._loop, daemon=True, name="SoundCuePlayer")
            t.start()

    def _loop(self):
        while True:
            wav = self._q.get()
            if wav is None:
                break
            # 连续触发时只保留最新一条，避免排长队
            while True:
                try:
                    nxt = self._q.get_nowait()
                    if nxt is None:
                        return
                    wav = nxt
                except queue.Empty:
                    break
            if wav and winsound is not None:
                try:
                    winsound.PlaySound(wav, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
                except Exception:
                    pass

    def _get_wav(self, kind: str, volume: int) -> bytes:
        k = "stop" if str(kind or "").lower() == "stop" else "start"
        v = max(0, min(100, int(volume)))
        if v <= 0:
            return b""
        key = (k, v)
        with self._lock:
            wav = self._cache.get(key)
        if wav is not None:
            return wav
        wav = build_chime_wav(k, v)
        with self._lock:
            if len(self._cache) >= 24:
                self._cache.clear()
            self._cache[key] = wav
        return wav

    def play(self, kind: str = "start", volume: int = 55) -> bool:
        if winsound is None:
            return False
        wav = self._get_wav(kind, volume)
        if not wav:
            return False
        self._ensure_worker()
        self._q.put(wav)
        return True
