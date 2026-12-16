# -*- coding: utf-8 -*-
"""updater.py —— VAL Clip Studio NextUI 轻量在线热更新与补丁打包模块（纯标准库，零额外依赖）。

支持的线上更新源格式（任选其一，只需静态托管或 GitHub/Gitee Releases）：
1) 标准 manifest.json：
   {
     "version": "1.2.17",
     "published_at": "2026-12-20",
     "notes": "1. 更新说明...",
     "download_url": "https://.../VALClipStudio_NextUI_v1.2.17_patch.zip",
     "sha256": "可选64位SHA256校验值"
   }
2) GitHub Releases API（例如 https://api.github.com/repos/<owner>/<repo>/releases/latest）：
   自动识别 tag_name、body 与首个 .zip 附件下载地址。

作者一键生成更新补丁包用法：
   python\\python.exe updater.py pack --version 1.2.17 --url https://你的托管地址/VALClipStudio_NextUI_v1.2.17_patch.zip --notes "本次更新说明"
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
VERSION_PATH = os.path.join(BASE, "version.json")
BACKUP_ROOT = os.path.join(BASE, "_update_backup")

# 绝对受保护的用户数据与大型运行时（更新补丁绝不允许覆盖）
PROTECTED_TOP_NAMES = {
    "config.json",
    "stats.json",
    "_wegame_auth.json",
    "录像",
    "剪辑",
    "_logs",
    "_edge_profile",
    "_update_backup",
    "python",
    "tools",
    "ffmpeg.exe",
    "__pycache__",
    ".git",
}

USER_AGENT = "VALClipStudioNextUI-Updater/1.0"


def get_local_version_info(base_dir: str = BASE) -> dict:
    p = os.path.join(base_dir, "version.json")
    default = {"version": "1.2.16", "build_date": "2026-12-16", "channel": "stable"}
    try:
        if os.path.isfile(p):
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("version"):
                default.update(data)
    except Exception:
        pass
    return default


def parse_version(ver: str) -> tuple[int, ...]:
    s = str(ver or "").strip().lstrip("vV")
    nums = [int(x) for x in re.findall(r"\d+", s)]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_ver: str, local_ver: str) -> bool:
    rv = parse_version(remote_ver)
    lv = parse_version(local_ver)
    mlen = max(len(rv), len(lv))
    rv = rv + (0,) * (mlen - len(rv))
    lv = lv + (0,) * (mlen - len(lv))
    return rv > lv


def validate_http_url(url: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    parsed = urllib.parse.urlparse(u)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ValueError("更新地址必须是以 http:// 或 https:// 开头的有效网址")
    return u


def _http_get_bytes(url: str, timeout: float = 20.0, max_bytes: int = 120 * 1024 * 1024) -> bytes:
    u = validate_http_url(url)
    req = urllib.request.Request(u, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        chunks = []
        total = 0
        while True:
            buf = resp.read(65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError("更新包体积超过安全上限（120 MB），已中止下载")
            chunks.append(buf)
        return b"".join(chunks)


def _normalize_manifest(raw: dict, manifest_url: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("更新源返回的 JSON 格式无效")

    # 兼容 GitHub Releases API 返回格式
    if "tag_name" in raw and "download_url" not in raw:
        ver = str(raw.get("tag_name") or "").strip().lstrip("vV")
        notes = str(raw.get("body") or "").strip()
        pub = str(raw.get("published_at") or "")[:10]
        dl = ""
        assets = [a for a in (raw.get("assets") or []) if str(a.get("name") or "").lower().endswith(".zip") and a.get("browser_download_url")]
        # 优先选择轻量补丁包（文件名含 patch / update），避免误下完整整合包
        for asset in assets:
            name = str(asset.get("name") or "").lower()
            if "patch" in name or "update" in name:
                dl = str(asset["browser_download_url"])
                break
        if not dl and assets:
            dl = str(assets[0]["browser_download_url"])
        if not ver or not dl:
            raise ValueError("GitHub Release 缺少版本号或 .zip 更新包附件")
        return {
            "version": ver,
            "notes": notes or "包含功能优化与问题修复",
            "download_url": dl,
            "sha256": "",
            "published_at": pub,
        }

    ver = str(raw.get("version") or "").strip().lstrip("vV")
    dl = str(raw.get("download_url") or raw.get("url") or "").strip()
    if not ver:
        raise ValueError("更新清单缺少 version 字段")
    if not dl:
        raise ValueError("更新清单缺少 download_url 字段")
    # 支持相对 download_url（相对于 manifest.json 所在路径）
    if not re.match(r"^https?://", dl, re.I):
        dl = urllib.parse.urljoin(manifest_url, dl)
    validate_http_url(dl)
    return {
        "version": ver,
        "notes": str(raw.get("notes") or raw.get("changelog") or "").strip() or "包含功能优化与问题修复",
        "download_url": dl,
        "sha256": str(raw.get("sha256") or "").strip().lower(),
        "published_at": str(raw.get("published_at") or raw.get("build_date") or "").strip(),
    }


def check_update(manifest_url: str, base_dir: str = BASE, timeout: float = 12.0) -> dict:
    local = get_local_version_info(base_dir)
    local_ver = str(local.get("version") or "1.2.16")
    u = validate_http_url(manifest_url)
    if not u:
        return {"ok": False, "error": "请先填写线上更新源地址（manifest.json 或 GitHub Releases 链接）"}

    try:
        raw_bytes = _http_get_bytes(u, timeout=timeout, max_bytes=2 * 1024 * 1024)
    except urllib.error.HTTPError as exc:
        if exc.code == 404 and "api.github.com/repos/" in u.lower() and u.lower().rstrip("/").endswith("/releases/latest"):
            return {
                "ok": True,
                "current_version": local_ver,
                "latest_version": local_ver,
                "update_available": False,
                "notes": "仓库暂未发布 GitHub Release 版本",
                "download_url": "",
                "sha256": "",
                "published_at": "",
            }
        if exc.code == 403 and "api.github.com" in u.lower():
            raise ValueError("GitHub 接口访问频率暂时受限（每小时 60 次），请稍后再试") from exc
        raise
    try:
        raw_obj = json.loads(raw_bytes.decode("utf-8-sig"))
    except Exception as exc:
        raise ValueError(f"解析更新清单 JSON 失败：{exc}")

    manifest = _normalize_manifest(raw_obj, u)
    avail = is_newer_version(manifest["version"], local_ver)
    return {
        "ok": True,
        "current_version": local_ver,
        "latest_version": manifest["version"],
        "update_available": avail,
        "notes": manifest["notes"],
        "download_url": manifest["download_url"],
        "sha256": manifest["sha256"],
        "published_at": manifest["published_at"],
    }


def _safe_rel_path(member_name: str, strip_prefix: str = "") -> str | None:
    norm = member_name.replace("\\", "/")
    if strip_prefix and norm.startswith(strip_prefix):
        norm = norm[len(strip_prefix):]
    norm = norm.lstrip("/")
    if not norm or norm.endswith("/"):
        return None
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return None
    if any(p in (".", "..") or ":" in p for p in parts):
        raise ValueError(f"更新包包含不安全路径：{member_name}")
    if parts[0].lower() in {n.lower() for n in PROTECTED_TOP_NAMES}:
        return None
    return os.path.join(*parts)


def apply_update(
    download_url: str,
    target_version: str = "",
    expected_sha256: str = "",
    base_dir: str = BASE,
    timeout: float = 60.0,
) -> dict:
    """下载并安全热更新程序代码与前端资源，绝不覆盖用户录像/战绩/配置，失败自动回滚。"""
    data = _http_get_bytes(download_url, timeout=timeout)
    actual_sha = hashlib.sha256(data).hexdigest().lower()
    exp = str(expected_sha256 or "").strip().lower()
    if exp and actual_sha != exp:
        raise ValueError(f"更新包 SHA-256 校验失败（期望 {exp[:12]}…，实际 {actual_sha[:12]}…）")

    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("下载的文件不是有效的 .zip 更新包")

    with zf:
        names = [n.replace("\\", "/") for n in zf.namelist() if n and not n.endswith("/")]
        if not names:
            raise ValueError("更新包内容为空")

        # 如果所有文件都在同一个顶层包装文件夹内（例如 VALClipStudio_v1.2.17/），自动剥离该前缀
        top_dirs = {n.split("/")[0] for n in names if "/" in n}
        strip_prefix = ""
        if len(top_dirs) == 1 and all("/" in n for n in names):
            cand_top = next(iter(top_dirs))
            if cand_top.lower() not in ("web_ui", "assets"):
                strip_prefix = cand_top + "/"

        plan: list[tuple[str, str]] = []
        for raw_name in zf.namelist():
            rel = _safe_rel_path(raw_name, strip_prefix=strip_prefix)
            if rel:
                plan.append((raw_name, rel))

        if not plan:
            raise ValueError("更新包中没有可更新的程序文件（受保护的用户数据目录已被跳过）")

        local_ver = get_local_version_info(base_dir).get("version", "unknown")
        backup_dir = os.path.join(base_dir, "_update_backup", f"v{local_ver}_{time.strftime('%Y%m%d_%H%M%S')}")
        os.makedirs(backup_dir, exist_ok=True)

        backed_up: list[tuple[str, str]] = []
        created_new: list[str] = []
        updated_files: list[str] = []

        try:
            for raw_name, rel in plan:
                dst = os.path.join(base_dir, rel)
                abs_base = os.path.abspath(base_dir)
                abs_dst = os.path.abspath(dst)
                if not abs_dst.startswith(abs_base + os.sep):
                    raise ValueError(f"越界路径被拦截：{rel}")
                os.makedirs(os.path.dirname(abs_dst), exist_ok=True)
                if os.path.isfile(abs_dst):
                    bpath = os.path.join(backup_dir, rel)
                    os.makedirs(os.path.dirname(bpath), exist_ok=True)
                    shutil.copy2(abs_dst, bpath)
                    backed_up.append((bpath, abs_dst))
                else:
                    created_new.append(abs_dst)

                payload = zf.read(raw_name)
                tmp = abs_dst + ".upd_tmp"
                with open(tmp, "wb") as f:
                    f.write(payload)
                os.replace(tmp, abs_dst)
                updated_files.append(rel.replace("\\", "/"))
        except Exception as exc:
            # 发生任意写入异常时自动回滚到更新前状态
            for bpath, abs_dst in backed_up:
                try:
                    shutil.copy2(bpath, abs_dst)
                except Exception:
                    pass
            for new_f in created_new:
                try:
                    if os.path.exists(new_f):
                        os.remove(new_f)
                except Exception:
                    pass
            raise RuntimeError(f"应用更新失败，已自动回滚：{exc}") from exc

    # 写入/同步新 version.json
    new_ver = str(target_version or "").strip().lstrip("vV")
    if new_ver:
        vinfo = get_local_version_info(base_dir)
        vinfo["version"] = new_ver
        vinfo["build_date"] = time.strftime("%Y-%m-%d")
        with open(os.path.join(base_dir, "version.json"), "w", encoding="utf-8") as f:
            json.dump(vinfo, f, ensure_ascii=False, indent=2)

    return {
        "ok": True,
        "applied_version": new_ver or get_local_version_info(base_dir).get("version", ""),
        "files_updated": len(updated_files),
        "sha256": actual_sha,
        "backup_dir": backup_dir,
        "needs_restart": True,
    }


def build_patch_package(
    version: str,
    download_url: str,
    notes: str = "",
    out_dir: str | None = None,
    base_dir: str = BASE,
    include_assets: bool = False,
) -> dict:
    """作者发布工具：一键打包轻量增量更新 ZIP（默认仅含代码与前端，约百 KB；加 --include-assets 可含新地图/特工素材）并生成 manifest.json。"""
    ver = str(version or "").strip().lstrip("vV")
    if not ver:
        raise ValueError("版本号不能为空，例如 1.2.17")
    out_root = out_dir or os.path.join(base_dir, "_release_out")
    os.makedirs(out_root, exist_ok=True)

    zip_name = f"VALClipStudio_NextUI_v{ver}_patch.zip"
    zip_path = os.path.join(out_root, zip_name)

    include_exts = {".py", ".html", ".css", ".js", ".json", ".bat", ".ico", ".png", ".txt"}
    skip_dirs = {n.lower() for n in PROTECTED_TOP_NAMES} | {"_release_out", ".git"}
    if not include_assets:
        skip_dirs.add("assets")
    skip_files = {"config.json", "stats.json", "_wegame_auth.json"}

    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for root, dirs, files in os.walk(base_dir):
            rel_root = os.path.relpath(root, base_dir)
            if rel_root == ".":
                dirs[:] = [d for d in dirs if d.lower() not in skip_dirs]
            else:
                dirs[:] = [d for d in dirs if d.lower() not in ("__pycache__",)]
            for fn in sorted(files):
                if rel_root == "." and fn.lower() in skip_files:
                    continue
                if os.path.splitext(fn)[1].lower() not in include_exts:
                    continue
                full = os.path.join(root, fn)
                arc = fn if rel_root == "." else os.path.join(rel_root, fn).replace("\\", "/")
                if arc == "version.json":
                    vdata = {"version": ver, "build_date": time.strftime("%Y-%m-%d"), "channel": "stable"}
                    zf.writestr("version.json", json.dumps(vdata, ensure_ascii=False, indent=2))
                else:
                    zf.write(full, arc)
                file_count += 1

    with open(zip_path, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest().lower()

    manifest = {
        "version": ver,
        "published_at": time.strftime("%Y-%m-%d"),
        "notes": notes or f"VAL Clip Studio NextUI v{ver} 更新",
        "download_url": download_url or zip_name,
        "sha256": sha,
    }
    manifest_path = os.path.join(out_root, "manifest.json")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    return {
        "zip_path": zip_path,
        "manifest_path": manifest_path,
        "sha256": sha,
        "files": file_count,
        "size_kb": round(os.path.getsize(zip_path) / 1024, 1),
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="VAL Clip Studio NextUI 补丁打包工具")
    sub = ap.add_subparsers(dest="cmd")
    pk = sub.add_parser("pack", help="生成轻量更新包 ZIP 与 manifest.json")
    pk.add_argument("--version", required=True, help="新版本号，例如 1.2.17")
    pk.add_argument("--url", default="", help="上传后的 ZIP 下载直链（可留空后续在 manifest.json 填入）")
    pk.add_argument("--notes", default="", help="更新说明")
    pk.add_argument("--out", default="", help="输出目录（默认为 _release_out）")
    pk.add_argument("--include-assets", action="store_true", help="一并打包 assets 地图/特工素材（默认跳过以保持补丁轻量）")
    args = ap.parse_args()
    if args.cmd == "pack":
        res = build_patch_package(args.version, args.url, args.notes, args.out or None, include_assets=args.include_assets)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        ap.print_help()
