# -*- coding: utf-8 -*-
"""keyframes.py —— 直接寻址读 MP4 的关键帧时间表（不把整段视频读进内存、不解码）。

参考 EVO 的 code/highlights.py：剪辑时把起止点对齐到最近的关键帧，
用 `ffmpeg -ss ... -c copy` 才能不花屏、不重编码，而且误差在 0.1 秒内。

优化要点（适配 10GB+ 长时间 60fps 录像）：
- 只按顶层 box 头顺序 seek 跳过巨大的 `mdat`，仅读取通常几 MB 的 `moov` 元数据；
  避免把 13GB 视频整文件读入内存导致系统内存耗尽 / 桌面与其他软件卡死。
- `stts` 按行程长度直接推算 `stss` 关键帧时间，不展开几十万帧的 Python 列表。
- 按 `(路径, 大小, mtime_ns)` 做线程安全 LRU 缓存，批量导出多片段零重复解析。
"""
from __future__ import annotations

import bisect
import os
import struct
import threading
from collections import OrderedDict

_MAX_MOOV_BYTES = 128 * 1024 * 1024  # 防异常/损坏文件导致过大内存分配
_CACHE_MAX = 16
_CACHE_LOCK = threading.Lock()
_CACHE: OrderedDict[tuple[str, int, int], list[float]] = OrderedDict()


def _boxes(data, start, end):
    pos = start
    while pos + 8 <= end:
        size = struct.unpack_from(">I", data, pos)[0]
        kind = data[pos + 4:pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > end:
                break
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


def _read_moov_bytes(path: str) -> bytes | None:
    """只通过 seek 跳过 mdat 等大块，精确读取顶层 moov box 的负载字节。"""
    try:
        file_size = os.path.getsize(path)
        if file_size < 8:
            return None
        with open(path, "rb") as f:
            pos = 0
            while pos + 8 <= file_size:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                size = struct.unpack_from(">I", hdr, 0)[0]
                kind = hdr[4:8]
                header = 8
                if size == 1:
                    if len(hdr) < 16:
                        break
                    size = struct.unpack_from(">Q", hdr, 8)[0]
                    header = 16
                elif size == 0:
                    size = file_size - pos
                if size < header or pos + size > file_size:
                    break
                if kind == b"moov":
                    payload_len = size - header
                    if payload_len <= 0 or payload_len > _MAX_MOOV_BYTES:
                        return None
                    f.seek(pos + header)
                    return f.read(payload_len)
                pos += size
    except OSError:
        return None
    return None


def _is_video_trak(data: bytes, s: int, e: int) -> bool:
    hdlr = _child(data, s, e, b"mdia", b"hdlr")
    if not hdlr or hdlr[1] - hdlr[0] < 12:
        return True  # 无 hdlr 时兼容旧逻辑
    return data[hdlr[0] + 8:hdlr[0] + 12] == b"vide"


def _timescale(data: bytes, start: int, end: int) -> int:
    if end - start < 16:
        return 0
    version = data[start]
    if version == 1:
        if end - start < 24:
            return 0
        return struct.unpack_from(">I", data, start + 20)[0]
    return struct.unpack_from(">I", data, start + 12)[0]


def _stts_runs(data: bytes, start: int, end: int) -> list[tuple[int, int]]:
    """返回 stts 行程列表 [(sample_count, sample_delta), ...]。"""
    if end - start < 8:
        return []
    count = struct.unpack_from(">I", data, start + 4)[0]
    max_entries = (end - start - 8) // 8
    count = min(count, max_entries)
    runs: list[tuple[int, int]] = []
    off = start + 8
    for _ in range(count):
        n, delta = struct.unpack_from(">II", data, off)
        runs.append((n, delta))
        off += 8
    return runs


def _stss(data: bytes, start: int, end: int) -> list[int]:
    """返回关键帧的 sample 序号（从 1 开始）。"""
    if end - start < 8:
        return []
    count = struct.unpack_from(">I", data, start + 4)[0]
    max_entries = (end - start - 8) // 4
    count = min(count, max_entries)
    if count <= 0:
        return []
    return list(struct.unpack_from(f">{count}I", data, start + 8))


def _sync_times_from_runs(runs: list[tuple[int, int]], sync: list[int], scale: int) -> list[float]:
    """直接按 stts 行程推进计算有序 stss 关键帧时间戳，零全量帧列表分配。"""
    if not runs or not sync or scale <= 0:
        return []
    sync_sorted = sorted(n for n in sync if n > 0)
    if not sync_sorted:
        return []
    out: list[float] = []
    s_idx = 0
    s_len = len(sync_sorted)
    sample_base = 1       # 当前行程首帧的 1-based sample 序号
    ticks_base = 0        # 当前行程首帧对应的累计 timescale ticks
    inv_scale = 1.0 / float(scale)

    for n, delta in runs:
        if n <= 0:
            continue
        run_end = sample_base + n  # 不含
        while s_idx < s_len and sync_sorted[s_idx] < run_end:
            offset = sync_sorted[s_idx] - sample_base
            out.append((ticks_base + offset * delta) * inv_scale)
            s_idx += 1
        if s_idx >= s_len:
            break
        sample_base = run_end
        ticks_base += n * delta
    return out


def _parse_moov_keyframes(moov_data: bytes) -> list[float]:
    mv = memoryview(moov_data)
    end_all = len(moov_data)
    fallback_times: list[float] | None = None

    for kind, s, e in _boxes(mv, 0, end_all):
        if kind != b"trak":
            continue
        is_vid = _is_video_trak(moov_data, s, e)
        mdhd = _child(mv, s, e, b"mdia", b"mdhd")
        stbl = _child(mv, s, e, b"mdia", b"minf", b"stbl")
        if not mdhd or not stbl:
            continue
        scale = _timescale(moov_data, mdhd[0], mdhd[1])
        if not scale:
            continue
        stts = _child(mv, stbl[0], stbl[1], b"stts")
        if not stts:
            continue
        runs = _stts_runs(moov_data, stts[0], stts[1])
        stss = _child(mv, stbl[0], stbl[1], b"stss")
        if not stss:
            # 没有 stss：所有帧都是关键帧（仅对视频轨在合理帧数内展开）
            total_samples = sum(n for n, _ in runs)
            if total_samples > 600_000:
                continue
            times: list[float] = []
            ticks = 0
            inv_scale = 1.0 / float(scale)
            for n, delta in runs:
                for _ in range(n):
                    times.append(ticks * inv_scale)
                    ticks += delta
            if is_vid:
                return times
            if fallback_times is None:
                fallback_times = times
            continue
        sync = _stss(moov_data, stss[0], stss[1])
        times = _sync_times_from_runs(runs, sync, scale)
        if is_vid:
            return times
        if fallback_times is None:
            fallback_times = times
    return fallback_times or []


def keyframe_times(path: str) -> list[float]:
    """返回关键帧时间（秒）列表；解析不了返回 []。"""
    try:
        st = os.stat(path)
        cache_key = (os.path.normcase(os.path.abspath(path)), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        return []

    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached is not None:
            _CACHE.move_to_end(cache_key)
            return list(cached)

    moov_data = _read_moov_bytes(path)
    if not moov_data:
        return []
    try:
        times = _parse_moov_keyframes(moov_data)
    except Exception:
        return []

    with _CACHE_LOCK:
        _CACHE[cache_key] = list(times)
        _CACHE.move_to_end(cache_key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return times


def snap(times, t: float) -> float:
    """把 t 对齐到不超过它的最近关键帧；t 早于第一个关键帧就返回 0。"""
    if not times:
        return 0.0
    idx = bisect.bisect_right(times, float(t) + 0.001) - 1
    if idx < 0:
        return 0.0
    return float(times[idx])
