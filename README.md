# VAL Clip Studio NextUI

<p align="center">
  <img src="icon.png" alt="VAL Clip Studio NextUI" width="88" />
</p>

<p align="center">
  <strong>轻量、本地优先的无畏契约 / 全游戏后台录制、无损剪辑与战绩复盘工作台</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?style=flat-square" alt="Windows" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square" alt="Python" />
  <img src="https://img.shields.io/badge/Version-v1.2.18-E63946?style=flat-square" alt="Version" />
  <img src="https://img.shields.io/badge/License-MIT-22C55E?style=flat-square" alt="MIT License" />
</p>

---

## ✨ 核心特性

### 🎥 后台录制与全局快捷键
- **双引擎可靠捕获**：默认通过便携版 OBS（独立 `obs-websocket` 端口 `4465`，不与本机 OBS `4455` 冲突）后台静默录制；OBS 不可用时自动回退至 FFmpeg。
- **全游戏适用**：不仅支持无畏契约（4:3 拉伸自动铺满无黑边），同样支持任意全屏/无边框游戏。
- **全局热键 + 右上角 HUD 悬浮提示 + 轻柔双音提示音**：
  - 双引擎监听（`RegisterHotKey` + 无注入 `GetAsyncKeyState` 硬件兜底轮询）+ 一键「以管理员重启」，高权限游戏（如国服无畏契约）内稳定触发 `F8` 开/停录与 `F9` 打点。
  - 鼠标穿透、不抢占游戏焦点的原生 Win32 右上角状态弹窗；同时内置**轻柔上行/下行双音提示音**与 `0–100%` 音量滑动条，4:3 独占全屏下也能听声确认开停录状态。
- **离线 OCR 自动化**：支持 RapidOCR 离线识别无畏契约进局/结束自动开停录，以及击杀播报自动多杀打点。
- **音视频精细控制**：支持 1080p / 4:3 / 2K / 4K / 原生分辨率、30–120 fps、NVENC（无 N 卡自动回退 x264）、双轨防削波限幅混音。

### ✂️ 录像库与无损剪辑
- **可视化时间轴打点与片段管理**：
  - 支持在主视频进度条上直接标记「入点」「出点」并实时显示高亮区间与可点击定位标记。
  - 剪辑出的多段高光会以归属子条目（`片段1`、`片段2`…）嵌套展示在对应主录像下方，支持独立选择、重命名与一键删除。
- **极速无损切片导出**：基于 FFmpeg 关键帧对齐 `-c copy` 零画质损失导出至 `剪辑/` 目录。
- **全屏与剧场模式**：支持双击进入真正铺满屏幕的原生全屏预览与剧场大屏模式。

### 📊 WeGame 战绩复盘（本地优先）
- 支持微信 / QQ 扫码登录 WeGame，自动同步近期对局、特工头像、高清地图与 10 人计分板，也支持手动录入战绩。
- 所有录像、战绩与登录凭证仅保存在程序本机目录，绝不上传第三方服务器。

### 🎨 原生级外观与系统托盘
- **纯白浅色 / 深邃暗黑双主题 & 3D 品牌开场动画**：连同 Windows 原生窗口标题栏一起无闪烁同步切换；首次启动呈现 Arachne 阿拉克涅路径追踪 3D 徽章与「始于玩家」极简开场动画。
- **关闭最小化至系统托盘**：可在「偏好与外观」随时切换关闭窗口行为（隐藏到托盘后台待命 vs 直接退出）。

### 🚀 在线热更新端口（OTA）
- 内置轻量热更新引擎（`updater.py`），默认对接本仓库 **GitHub Releases**。
- 仅增量覆盖代码与前端（补丁仅约 300–400 KB），**严格保护**用户录像、剪辑、战绩、配置与大体积运行时不被覆盖，更新异常自动回滚。

---

## 📦 快速开始

### 方式一：普通玩家（推荐，下载便携整合包）
1. 前往本仓库 [Releases](https://github.com/daistark3-create/VAL-Clip-Studio-NextUI/releases) 下载完整整合包并解压到**可写目录**（请勿放在 `Program Files` 下）。
2. 双击 `启动NextUI.bat` 即可直接运行，无需安装 Python 或 OBS。

### 方式二：开发者源码运行
> 系统要求：Windows 10 / 11、Python 3.10+、Microsoft Edge（系统自带）

```powershell
git clone https://github.com/daistark3-create/VAL-Clip-Studio-NextUI.git
cd VAL-Clip-Studio-NextUI
pip install -r requirements.txt
```

运行前准备外部二进制依赖：
- 将 `ffmpeg.exe` 放在项目根目录（或确保 `ffmpeg` 已加入系统 `PATH`）。
- （推荐）将便携版 OBS Studio 放置于 `tools/obs/` 目录下，程序会自动配置端口 `4465` 并后台静默拉起。

然后启动：
```powershell
python next_app.py
```
或直接双击 `启动NextUI.bat`（会自动优先使用便携 `python\pythonw.exe`，不存在时回退系统 `pythonw`）。

---

## 🔄 如何向朋友推送在线更新（作者发布指南）

本项目已在 `config.default.json` 中默认将更新源指向本仓库的 GitHub Releases API：
`https://api.github.com/repos/daistark3-create/VAL-Clip-Studio-NextUI/releases/latest`

每次修改代码后，只需 2 步即可让所有朋友在「偏好与外观 → 在线更新与推送端口」一键升级：

1. **生成轻量增量补丁包**（自动排除个人配置、录像、Python/OBS 等大文件，产物在 `_release_out/`，约 365 KB）：
   ```powershell
   .\python\python.exe updater.py pack --version 1.2.17 --notes "1. 新增功能说明..."
   ```
   *(若新增了 `assets/` 下的特工/地图图片，可追加 `--include-assets`)*
2. **发布 GitHub Release**：
   - 在 GitHub 仓库右侧点击 **Releases → Draft a new release**。
   - Tag 填写 `v1.2.17`，正文填写本次更新说明。
   - 将 `_release_out/VALClipStudio_NextUI_v1.2.17_patch.zip` 上传为附件并点击 **Publish release**。

朋友打开程序后，即可自动收到「新版本」角标提示，一键下载、覆盖并重启生效！

---

## 📁 项目结构

```text
VAL-Clip-Studio-NextUI/
├─ next_app.py              # 本地 HTTP 服务、业务控制器与 Edge App 窗口宿主
├─ updater.py               # 在线热更新引擎与补丁打包 CLI
├─ obs_control.py           # 便携版 OBS WebSocket（4465 端口）控制与场景管理
├─ hotkeys.py               # 全局 Win32 快捷键监听
├─ overlay_toast.py         # 屏幕右上角无焦点 HUD 悬浮提示
├─ tray.py                  # Windows 原生系统托盘管理
├─ ocr_engine.py            # RapidOCR 离线识别引擎（局内/多杀检测）
├─ match_watch.py           # 局内状态监测
├─ killfeed.py              # 击杀播报识别与自动打点
├─ wegame_client.py         # WeGame 扫码登录与对局同步
├─ ValorantClipStudio.py    # 录制/剪辑/音视频公共核心模块
├─ web_ui/                  # NextUI 前端页面、样式、脚本与原生标题栏主题扩展
├─ assets/                  # 特工头像与地图素材
├─ version.json             # 当前版本元数据
├─ config.default.json      # 默认配置模板（含默认 GitHub Releases 更新源）
└─ 启动NextUI.bat            # 一键启动脚本
```

---

## ⚠️ 隐私与免责声明

- 本工具为本地离线辅助工具，所有录像、战绩、配置与 WeGame 登录凭据（`_wegame_auth.json`）均仅保存在你的本机目录。
- 分享程序目录给他人前，请**务必不要包含** `config.json`、`stats.json`、`_wegame_auth.json`、`录像/`、`剪辑/`、`_edge_profile/` 等个人数据。
- Valorant（无畏契约）及其相关素材版权归 Riot Games 所有，本项目仅用于个人游戏录像管理与复盘学习。

## 📄 License

本项目基于 [MIT License](LICENSE) 开源。
