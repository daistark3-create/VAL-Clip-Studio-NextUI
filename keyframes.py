# -*- coding: utf-8 -*-
"""keyframes.py —— 直接读 MP4 的关键帧时间表（不用解码整段视频）。

参考 EVO 的 code/highlights.py：剪辑时把起止点对齐到最近的关键帧，
用 `ffmpeg -ss ... -c copy` 才能不花屏、不重编码，而且误差在 0.1 秒内。

解析路径：moov → trak → mdia → mdhd(timescale) / minf → stbl → stss + stts
"""
from __future__ import annotations

import struct


def _boxes(data, start, end):
    pos = start
    while pos + 8 <= end:
        size = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, pos + 8)[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            break
        yield kind, pos + header, pos + size
        pos += size


def _child(data, start, end, *path):
    """按 box 路径找第一个匹配的子 box 内容范围。"""
    for kind, s, e in _boxes(data, start, end):
        if kind == path[0]:
            if len(path) == 1:
                return s, e
            found = _child(data, s, e, *path[1:])
            if found:
                return found
    return None


def _timescale(data, start, end):
    version = data[start]
    if version == 1:
        return struct.unpack_from(">I", data, start + 20)[0]
    return struct.unpack_from(">I", data, start + 12)[0]


def _stts(data, start, end):
    """返回每个 sample 的显示时长（秒）。"""
    count = struct.unpack_from(">I", data, start + 4)[0]
    out = []
    for i in range(count):
        off = start + 8 + i * 8
        n, delta = struct.unpack_from(">II", data, off)
        out.extend([delta] * n)
    return out


def _stss(data, start, end):
    """返回关键帧的 sample 序号（从 1 开始）。"""
    count = struct.unpack_from(">I", data, start + 4)[0]
    return list(struct.unpack_from(">%dI" % count, data, start + 8))


def keyframe_times(path):
    """返回关键帧时间（秒）列表；解析不了返回 []。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    moov = _child(data, 0, len(data), b"moov")
    if not moov:
        return []
    for kind, s, e in _boxes(data, moov[0], moov[1]):
        if kind != b"trak":
            continue
        mdhd = _child(data, s, e, b"mdia", b"mdhd")
        stbl = _child(data, s, e, b"mdia", b"minf", b"stbl")
        if not mdhd or not stbl:
            continue
        scale = _timescale(data, mdhd[0], mdhd[1])
        if not scale:
            continue
        stts = _child(data, stbl[0], stbl[1], b"stts")
        stss = _child(data, stbl[0], stbl[1], b"stss")
        if not stts:
            continue
        deltas = _stts(data, stts[0], stts[1])
        if not stss:                     # 没有 stss：全部是关键帧
            times, t = [], 0.0
            for d in deltas:
                times.append(t)
                t += d / scale
            return times
        sync = _stss(data, stss[0], stss[1])
        cum, t = [], 0.0
        for d in deltas:
            cum.append(t)
            t += d / scale
        return [cum[n - 1] for n in sync if 0 < n <= len(cum)]
    return []


def snap(times, t):
    """把 t 对齐到不超过它的最近关键帧；t 早于第一个关键帧就返回 0。"""
    if not times:
        return 0.0
    best = 0.0
    for k in times:
        if k <= t + 0.001:
            best = k
        else:
            break
    return best
