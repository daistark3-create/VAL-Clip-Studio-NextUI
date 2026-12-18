/* ============================================================
   Valorant Clip Studio Next-UI — Live Frontend Controller
   ============================================================ */
const RATED_MODES = new Set(["普通", "竞技", "极速", "快速"]);

let stateData = null;
let cfgDraft = {};
let cfgDirty = false;
let stateEpoch = 0;
let lastHotkeyPresetsKey = "";
let soundVolDragging = false;
let splashTimer = null;
let splashCleanTimer = null;
let lastLogKey = "";
let currentPage = "rec";
let themeBootSynced = false;
let videos = [];
let activeVideo = null;
let activeSegIdx = -1; // -1 = 全部内容
let markIn = null;
let markOut = null;
let lastVolume = 0.8;
let exportBusy = false;
let pollTimer = null;

let statsRows = [];
let tdmMapIds = new Set();
let statsModeFilter = "all";
let statsPage = 0;
let statsPerPage = 10;
let activeDrawerIdx = -1;

let qrKind = "wechat";
let qrSid = null;
let qrPollTimer = null;
let dialogResolve = null;
let capturingHotkey = false;

// ---- Helpers ----
function fmtTime(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  return String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0");
}
function fmtVal(v, suffix = "") {
  if (v === null || v === undefined || v === "" || v === 0 || v === 0.0) return "—";
  if (typeof v === "number" && !Number.isInteger(v)) return v.toFixed(1) + suffix;
  return String(v) + suffix;
}
function agentUrl(name) {
  if (!name) return "";
  return "/assets/agents/" + encodeURIComponent(name.trim().replace(/[\\/:*?"<>|]/g, "_")) + ".png";
}
function mapUrl(mapId) {
  if (!mapId) return "";
  return "/assets/maps_hd/" + encodeURIComponent(mapId) + ".png";
}
function escHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function api(url, method = "GET", body = null) {
  const opts = { method, headers: {} };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  try {
    const r = await fetch(url, opts);
    const text = await r.text();
    try {
      const data = text ? JSON.parse(text) : {};
      if (!r.ok && data.ok === undefined) data.ok = false;
      return data;
    } catch {
      return { ok: false, error: `服务响应异常 (HTTP ${r.status})` };
    }
  } catch (err) {
    return { ok: false, error: "无法连接本机后端服务" };
  }
}

let toastTimer = null;
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2200);
}

// ---- Theme & Font Scale ----
function safeGet(k, def) { try { return localStorage.getItem(k) || def; } catch { return def; } }
function safeSet(k, v) { try { localStorage.setItem(k, v); } catch {} }

function setTheme(mode, syncBackend = true) {
  const prev = document.documentElement.getAttribute("data-theme") || "light";
  document.documentElement.setAttribute("data-theme", mode);
  const metaTheme = document.getElementById("metaThemeColor");
  if (metaTheme) metaTheme.setAttribute("content", mode === "dark" ? "#0b1018" : "#ffffff");
  safeSet("vcs_next_theme", mode);
  const isDark = mode === "dark";
  document.getElementById("themeLabel").textContent = isDark ? "深色战术" : "浅色默认";
  document.getElementById("themeIcon").innerHTML = isDark
    ? '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/>'
    : '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.41 1.41m11.32 11.32l1.41 1.41M2 12h2m16 0h2M4.93 19.07l1.41-1.41m11.32-11.32l1.41-1.41"/>';
  const segBtns = document.querySelectorAll("#themeSeg button");
  if (segBtns.length === 2) {
    segBtns[0].classList.toggle("active", !isDark);
    segBtns[1].classList.toggle("active", isDark);
  }
  if (syncBackend) {
    api("/api/theme", "POST", { theme: mode, page: currentPage, changed: prev !== mode }).catch(() => {});
  }
  renderOverviewCharts();
}

function setFontScale(mode, btn) {
  document.body.classList.remove("font-compact", "font-large");
  if (mode === "compact") document.body.classList.add("font-compact");
  if (mode === "large") document.body.classList.add("font-large");
  safeSet("vcs_next_font", mode);
  const seg = document.getElementById("fontSeg");
  if (seg) {
    seg.querySelectorAll("button").forEach(b => {
      b.classList.toggle("active", btn ? b === btn : b.dataset.font === mode);
    });
  }
}

document.getElementById("themeBtn").onclick = () => {
  setTheme(document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark");
};

// ---- Navigation ----
function switchPage(id) {
  const prevPage = currentPage;
  currentPage = id || "rec";
  document.querySelectorAll(".nav-item[data-page]").forEach(b => b.classList.toggle("active", b.dataset.page === currentPage));
  document.querySelectorAll(".page").forEach(p => p.classList.toggle("active", p.id === "page-" + currentPage));
  if (prevPage === "lib" && currentPage !== "lib") {
    try { if (!videoEl.paused) videoEl.pause(); } catch {}
  }
  if (currentPage === "lib") loadVideos();
  if (currentPage === "stats") loadStats();
  if (currentPage === "settings") loadUpdateStatus();
}
document.querySelectorAll(".nav-item[data-page]").forEach(b => {
  b.onclick = () => switchPage(b.dataset.page);
});

// ---- Modal Dialog Helper ----
function openDialog({ title, msg, input = false, initial = "", okText = "确定" }) {
  return new Promise(resolve => {
    dialogResolve = resolve;
    document.getElementById("dlgTitle").textContent = title;
    document.getElementById("dlgMsg").textContent = msg || "";
    const inp = document.getElementById("dlgInput");
    inp.style.display = input ? "block" : "none";
    inp.value = initial;
    document.getElementById("dlgOkBtn").textContent = okText;
    document.getElementById("dialogModal").classList.add("open");
    if (input) { inp.focus(); inp.select(); }
  });
}
function closeDialog(val) {
  document.getElementById("dialogModal").classList.remove("open");
  if (dialogResolve) { const r = dialogResolve; dialogResolve = null; r(val); }
}
function confirmDialog() {
  const inp = document.getElementById("dlgInput");
  closeDialog(inp.style.display === "block" ? inp.value.trim() : true);
}

// ---- Recording & Live State Sync ----
let controlsBuilt = false;

function markCfgDirty(dirty = true) {
  cfgDirty = !!dirty;
  const btn = document.getElementById("btnSaveCfg");
  if (btn) {
    btn.classList.toggle("dirty", cfgDirty);
    btn.textContent = cfgDirty ? "保存设置 *" : "保存设置";
  }
}

function onResolutionChange(val) {
  cfgDraft.resolution = Number(val);
  markCfgDirty(true);
  updateSpecSummary();
}

function onBitrateInput(val) {
  cfgDraft.bitrate_mbps = Number(val);
  document.getElementById("bitrateVal").textContent = val;
  markCfgDirty(true);
  updateSpecSummary();
}

function buildStaticControls(st) {
  if (controlsBuilt) return;
  controlsBuilt = true;
  const selRes = document.getElementById("selRes");
  selRes.innerHTML = st.resolutions.map(r => `<option value="${r.index}">${escHtml(r.label)}</option>`).join("");

  const segFps = document.getElementById("segFps");
  segFps.innerHTML = st.fps_choices.map(f => `<button data-val="${f}">${f}</button>`).join("");
  segFps.querySelectorAll("button").forEach(b => {
    b.onclick = () => {
      cfgDraft.fps = Number(b.dataset.val);
      markCfgDirty(true);
      segFps.querySelectorAll("button").forEach(x => x.classList.toggle("active", x === b));
      updateSpecSummary();
    };
  });

  document.querySelectorAll("#segEnc button").forEach(b => {
    b.onclick = () => {
      cfgDraft.encoder = b.dataset.val;
      markCfgDirty(true);
      document.querySelectorAll("#segEnc button").forEach(x => x.classList.toggle("active", x === b));
    };
  });

  const segAudio = document.getElementById("segAudio");
  segAudio.innerHTML = st.audio_modes.map(m => `<button data-val="${m.value}">${escHtml(m.label)}</button>`).join("");
  segAudio.querySelectorAll("button").forEach(b => {
    b.onclick = () => saveAudioMode(b.dataset.val, b.textContent);
  });

  const mfAgent = document.getElementById("mfAgent");
  mfAgent.innerHTML = ['<option value="">选择特工</option>'].concat(
    (st.agents || []).map(a => `<option value="${escHtml(a === "K_O" ? "K/O" : a)}">${escHtml(a === "K_O" ? "K/O" : a)}</option>`)
  ).join("");
}

function updateSpecSummary() {
  if (!stateData) return;
  const res = stateData.resolutions[cfgDraft.resolution] || stateData.resolutions[0];
  const dim = res && res.w ? `${res.w}×${res.h}` : "原生分辨率";
  document.getElementById("specSummary").textContent = `${dim} · ${cfgDraft.fps || 60}fps · ${cfgDraft.bitrate_mbps || 20} Mbps`;
}

function applyState(st) {
  stateData = st;
  if (!themeBootSynced && st.config && st.config.ui_theme) {
    themeBootSynced = true;
    const curTheme = document.documentElement.getAttribute("data-theme") || "light";
    if (st.config.ui_theme !== curTheme) {
      setTheme(st.config.ui_theme, false);
    }
  }
  buildStaticControls(st);
  if (!cfgDirty) {
    cfgDraft = Object.assign({}, st.config);
    const selRes = document.getElementById("selRes");
    const targetRes = String(cfgDraft.resolution ?? 0);
    if (document.activeElement !== selRes && selRes.value !== targetRes) {
      selRes.value = targetRes;
    }
    document.querySelectorAll("#segFps button").forEach(b => b.classList.toggle("active", Number(b.dataset.val) === Number(cfgDraft.fps)));
    document.querySelectorAll("#segEnc button").forEach(b => b.classList.toggle("active", b.dataset.val === cfgDraft.encoder));
    const rngBitrate = document.getElementById("rngBitrate");
    const targetBitrate = String(cfgDraft.bitrate_mbps || 20);
    if (document.activeElement !== rngBitrate && rngBitrate.value !== targetBitrate) {
      rngBitrate.value = targetBitrate;
    }
    document.getElementById("bitrateVal").textContent = targetBitrate;
    updateSpecSummary();
  }
  const pn = document.getElementById("playerNameInput");
  if (document.activeElement !== pn) pn.value = st.config.player_name || "";

  document.querySelectorAll("#segAudio button").forEach(b => b.classList.toggle("active", b.dataset.val === st.config.audio_mode));
  document.getElementById("swAutoRec").classList.toggle("on", !!st.config.auto_record);
  document.getElementById("swAutoKill").classList.toggle("on", !!st.config.auto_killfeed);
  document.getElementById("swAutostart").classList.toggle("on", !!st.autostart);
  const asDesc = document.getElementById("autostartDesc");
  if (asDesc) {
    if (st.autostart && st.autostart_admin) {
      asDesc.textContent = "已启用：开机最高权限静默进托盘（免弹 UAC，游戏内热键直接生效）";
    } else if (st.autostart) {
      asDesc.textContent = "当前为普通权限自启；点击上方「以管理员重启」后将自动升级为最高权限计划任务";
    } else {
      asDesc.textContent = "开启后将以最高权限计划任务随系统静默启动进托盘（免弹 UAC）";
    }
  }
  document.getElementById("swOverlay").classList.toggle("on", st.config.overlay_enabled !== false);
  const soundOn = st.config.sound_cue_enabled !== false;
  const swSoundCue = document.getElementById("swSoundCue");
  if (swSoundCue) swSoundCue.classList.toggle("on", soundOn);
  const soundBlock = document.getElementById("soundCueBlock");
  if (soundBlock) soundBlock.classList.toggle("muted", !soundOn);
  if (!soundVolDragging) {
    const vol = (typeof st.config.sound_cue_volume === "number") ? st.config.sound_cue_volume : 55;
    const rngVol = document.getElementById("rngSoundVol");
    const lblVol = document.getElementById("soundVolVal");
    if (rngVol) rngVol.value = vol;
    if (lblVol) lblVol.textContent = vol + "%";
  }
  const swCloseToTray = document.getElementById("swCloseToTray");
  if (swCloseToTray) swCloseToTray.classList.toggle("on", st.config.close_to_tray !== false);
  const swAutoUpdate = document.getElementById("swAutoUpdate");
  if (swAutoUpdate) swAutoUpdate.classList.toggle("on", st.config.auto_check_update !== false);
  const verChip = document.getElementById("appVersionChip");
  if (verChip && st.app_version) verChip.textContent = "v" + st.app_version;
  const updBadge = document.getElementById("navUpdateBadge");
  if (updBadge) {
    const showBadge = !!(st.update_available || st.update_needs_restart);
    updBadge.style.display = showBadge ? "inline-flex" : "none";
    updBadge.textContent = st.update_needs_restart ? "待重启" : "新版本";
  }

  const recHk = st.config.record_hotkey || "F8";
  const mkHk = st.config.marker_hotkey || "F9";
  const rec = !!st.recording;
  const dot = document.getElementById("topDot");
  dot.classList.toggle("recording", rec);
  document.getElementById("topStatus").textContent = rec
    ? `正在录制中 (${st.backend.toUpperCase()}) · ${fmtTime(st.elapsed)}`
    : (st.obs_ready ? "OBS 33.0.0 后台就绪 · 数据仅保存于本机" : (st.obs_available ? "OBS 启动中 / 待机 · 数据仅保存于本机" : "内置 ffmpeg 待机 · 数据仅保存于本机"));

  document.getElementById("btnRecText").textContent = rec ? `停止录制 (${recHk})` : `开始录制 (${recHk})`;
  document.getElementById("btnMarkerText").textContent = `手动打点 (${mkHk})`;
  renderHotkeyBar(st);
  const chip = document.getElementById("recStatusChip");
  chip.className = rec ? "chip accent" : (st.obs_ready ? "chip cyan" : "chip");
  chip.textContent = rec ? "● 正在录制中" : (st.obs_ready ? "● OBS 33.0.0 就绪" : "● 待机中");

  const nv = document.getElementById("nvencChip");
  nv.className = st.has_nvenc ? "chip good" : "chip";
  nv.textContent = st.has_nvenc ? "NVIDIA NVENC 可用" : "x264 自动回退";

  const navRec = document.getElementById("navRecBadge");
  navRec.className = rec ? "nav-pill accent" : "nav-pill";
  navRec.textContent = rec ? "REC" : "待机";
  document.getElementById("navLibCount").textContent = st.videos_count ?? 0;
  document.getElementById("navStatsCount").textContent = st.stats_count ?? 0;

  document.getElementById("mDur").textContent = rec ? fmtTime(st.elapsed) : "00:00";
  document.getElementById("mMarks").textContent = rec ? String(st.markers.length) : "0";
  document.getElementById("mSize").textContent = rec ? (st.size_mb > 0 ? `${st.size_mb} MB` : "录制中") : "--";
  document.getElementById("gameProcTag").textContent = st.game_running ? "● 已检测到无畏契约运行" : "等待游戏启动";

  // Account card
  const logged = !!st.wegame_logged_in;
  document.getElementById("accAvatar").textContent = logged ? "WG" : "未";
  document.getElementById("accTitle").textContent = logged ? `WeGame #${(st.wegame_id || "").slice(-6) || "已连接"}` : "未连接 WeGame";
  document.getElementById("accDot").className = "rank-dot" + (logged ? "" : " off");
  document.getElementById("accSub").textContent = logged ? `已同步 ${st.stats_count} 场战绩` : "点击扫码同步战绩";
  document.getElementById("btnLogout").style.display = logged || st.stats_count > 0 ? "inline-flex" : "none";

  // Logs (only re-render when log entries change to preserve selection/scroll)
  const logs = st.logs || [];
  const lastEntry = logs.length ? logs[logs.length - 1] : null;
  const logKey = `${logs.length}|${lastEntry ? lastEntry.time + "|" + lastEntry.msg : ""}`;
  if (logKey !== lastLogKey) {
    lastLogKey = logKey;
    const logEl = document.getElementById("recLog");
    const atBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 30;
    logEl.innerHTML = logs.map(l => `<div><span class="log-time">[${escHtml(l.time)}]</span>${escHtml(l.msg)}</div>`).join("");
    if (atBottom) logEl.scrollTop = logEl.scrollHeight;
  }
}

let pollInFlight = false;
function scheduleNextPoll() {
  if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  if (document.hidden) return;
  const interval = (stateData && stateData.recording) ? 1000 : 2200;
  pollTimer = setTimeout(() => pollState(), interval);
}

async function pollState(force = false) {
  if (document.hidden && !force) return;
  if (pollInFlight && !force) return;
  pollInFlight = true;
  const reqEpoch = stateEpoch;
  try {
    const st = await api("/api/state");
    if (!st || st.ok === false || !st.config) return;
    if (reqEpoch !== stateEpoch) return;
    applyState(st);
  } catch {}
  finally {
    pollInFlight = false;
    scheduleNextPoll();
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
  } else {
    pollState(true);
  }
});

async function saveConfig() {
  stateEpoch++;
  const payload = {
    resolution: Number(cfgDraft.resolution ?? 0),
    fps: Number(cfgDraft.fps || 60),
    encoder: cfgDraft.encoder || "nvenc",
    bitrate_mbps: Number(cfgDraft.bitrate_mbps || 20),
  };
  const res = await api("/api/config", "POST", payload);
  if (res.ok) {
    if (res.config) {
      if (stateData) stateData.config = Object.assign({}, res.config);
      cfgDraft = Object.assign({}, res.config);
    }
    markCfgDirty(false);
    toast("录制设置已保存");
  } else {
    toast(res.error || "保存失败");
  }
  pollState();
}

async function saveAudioMode(val, label) {
  stateEpoch++;
  const prev = (stateData && stateData.config && stateData.config.audio_mode) || cfgDraft.audio_mode || "both";
  cfgDraft.audio_mode = val;
  if (stateData && stateData.config) stateData.config.audio_mode = val;
  document.querySelectorAll("#segAudio button").forEach(b => b.classList.toggle("active", b.dataset.val === val));
  try {
    const res = await api("/api/config", "POST", { audio_mode: val });
    if (res.ok) {
      if (res.config && stateData) stateData.config = Object.assign({}, res.config);
      toast(`采集音源已切换为：${label || val}`);
    } else {
      cfgDraft.audio_mode = prev;
      if (stateData && stateData.config) stateData.config.audio_mode = prev;
      document.querySelectorAll("#segAudio button").forEach(b => b.classList.toggle("active", b.dataset.val === prev));
      toast(res.error || "音源设置保存失败");
    }
  } catch {
    cfgDraft.audio_mode = prev;
    if (stateData && stateData.config) stateData.config.audio_mode = prev;
    document.querySelectorAll("#segAudio button").forEach(b => b.classList.toggle("active", b.dataset.val === prev));
  }
  pollState();
}

async function toggleBoolCfg(key) {
  stateEpoch++;
  const swMap = {
    auto_record: "swAutoRec",
    auto_killfeed: "swAutoKill",
    overlay_enabled: "swOverlay",
    sound_cue_enabled: "swSoundCue",
    close_to_tray: "swCloseToTray",
    auto_check_update: "swAutoUpdate",
  };
  const baseCfg = (stateData && stateData.config) ? stateData.config : cfgDraft;
  const cur = (key === "overlay_enabled" || key === "sound_cue_enabled" || key === "close_to_tray" || key === "auto_check_update") ? (baseCfg[key] !== false) : !!baseCfg[key];
  const next = !cur;
  cfgDraft[key] = next;
  if (stateData && stateData.config) stateData.config[key] = next;
  const swEl = swMap[key] && document.getElementById(swMap[key]);
  if (swEl) swEl.classList.toggle("on", next);
  if (key === "sound_cue_enabled") {
    const sb = document.getElementById("soundCueBlock");
    if (sb) sb.classList.toggle("muted", !next);
  }

  try {
    const res = await api("/api/config", "POST", { [key]: next });
    if (res.ok) {
      if (res.config && stateData) stateData.config = Object.assign({}, res.config);
      if (key === "overlay_enabled") {
        toast(next ? "已开启屏幕右上角提示弹窗" : "已关闭屏幕右上角提示弹窗");
      } else if (key === "sound_cue_enabled") {
        toast(next ? "已开启开/停录轻柔提示音" : "已关闭开/停录提示音");
        if (next) previewSoundCue("start", true);
      } else if (key === "close_to_tray") {
        toast(next ? "已开启：关闭窗口时保留在任务栏托盘后台运行" : "已关闭：点击窗口右上角 × 将直接退出程序");
      } else if (key === "auto_check_update") {
        toast(next ? "已开启启动时自动检查更新" : "已关闭启动时自动检查更新");
      } else {
        toast("已更新自动化开关");
      }
    } else {
      cfgDraft[key] = cur;
      if (stateData && stateData.config) stateData.config[key] = cur;
      if (swEl) swEl.classList.toggle("on", cur);
      toast(res.error || "更新开关失败");
    }
  } catch {
    cfgDraft[key] = cur;
    if (stateData && stateData.config) stateData.config[key] = cur;
    if (swEl) swEl.classList.toggle("on", cur);
  }
  pollState();
}

async function savePlayerName() {
  stateEpoch++;
  const val = document.getElementById("playerNameInput").value.trim();
  const res = await api("/api/player-name", "POST", { player_name: val });
  if (res.ok) {
    cfgDraft.player_name = val;
    cfgDraft.auto_killfeed = true;
    if (stateData && stateData.config) {
      stateData.config.player_name = val;
      stateData.config.auto_killfeed = true;
    }
    document.getElementById("swAutoKill").classList.add("on");
    toast(`游戏名已保存：${val}（自动侦测多杀已开启）`);
  } else {
    toast(res.error || "保存游戏名失败");
  }
  pollState();
}

async function toggleAutostart() {
  stateEpoch++;
  const cur = !!(stateData && stateData.autostart);
  const next = !cur;
  const swEl = document.getElementById("swAutostart");
  if (swEl) swEl.classList.toggle("on", next);
  if (stateData) stateData.autostart = next;
  try {
    const res = await api("/api/autostart", "POST", { enabled: next });
    if (res.ok) {
      if (stateData) {
        stateData.autostart = !!res.autostart;
        stateData.autostart_admin = !!res.autostart_admin;
      }
      if (next) {
        toast(res.autostart_admin
          ? "已开启最高权限开机自启（重启自动管理员运行，免弹 UAC）"
          : "已开启开机自启（以管理员重启后将自动升级为最高权限计划任务）");
      } else {
        toast("已关闭开机自启");
      }
    } else {
      if (swEl) swEl.classList.toggle("on", cur);
      if (stateData) stateData.autostart = cur;
      toast(res.error || "设置开机自启失败");
    }
  } catch {
    if (swEl) swEl.classList.toggle("on", cur);
    if (stateData) stateData.autostart = cur;
  }
  pollState();
}

async function toggleRecord() {
  stateEpoch++;
  const btn = document.getElementById("btnRecToggle");
  btn.disabled = true;
  try {
    const res = await api("/api/record/toggle", "POST");
    if (res.ok) {
      toast(res.recording ? "开始录制" : "录制已停止并保存");
      if (!res.recording && currentPage === "lib") loadVideos();
    } else {
      toast(res.error || "录制操作失败");
    }
  } finally {
    btn.disabled = false;
    pollState();
  }
}

async function addLiveMarker() {
  const res = await api("/api/record/marker", "POST");
  toast(res.ok ? `已在 ${fmtTime(res.time)} 打点（共 ${res.count} 个）` : (res.error || "当前未在录制"));
  pollState();
}

async function showObsWindow() {
  await api("/api/obs/show", "POST");
  toast("已呼出 OBS 窗口");
}

// ---- Global Record Hotkey Binding & Top-Right HUD Overlay Preview ----
function renderHotkeyBar(st) {
  const recHk = (st.config && st.config.record_hotkey) || "F8";
  const hkSt = (st.hotkey_status && st.hotkey_status.record_toggle) || { spec: recHk, ok: true, error: "" };
  const cap = document.getElementById("recHotkeyCap");
  const btn = document.getElementById("btnBindHotkey");
  if (!capturingHotkey) {
    cap.textContent = recHk;
    cap.classList.remove("capturing");
    btn.textContent = "点击改键";
  }
  const chip = document.getElementById("hkStatusChip");
  if (hkSt.ok) {
    chip.className = "chip cyan";
    chip.textContent = `● ${hkSt.spec || recHk} 全局已就绪`;
  } else {
    chip.className = "chip accent";
    chip.textContent = `⚠ ${hkSt.error || "热键占用"}`;
  }
  const adminChip = document.getElementById("adminModeChip");
  const elevBtn = document.getElementById("btnElevateAdmin");
  if (adminChip && elevBtn && typeof st.is_admin === "boolean") {
    adminChip.style.display = st.is_admin ? "" : "none";
    elevBtn.style.display = st.is_admin ? "none" : "";
  }
  const presets = (st.hotkey_presets || ["F8", "F7", "F10", "Alt+F8", "Ctrl+Shift+R"]).slice(0, 5);
  const presetsKey = presets.join("|");
  const box = document.getElementById("hotkeyPresets");
  if (presetsKey !== lastHotkeyPresetsKey) {
    lastHotkeyPresetsKey = presetsKey;
    box.innerHTML = presets.map(p =>
      `<button class="hk-pill mono" data-hk="${escHtml(p)}" onclick="bindRecordHotkey('${escHtml(p)}')">${escHtml(p)}</button>`
    ).join("");
  }
  box.querySelectorAll(".hk-pill").forEach(btnEl => {
    btnEl.classList.toggle("active", btnEl.dataset.hk === recHk);
  });
}

async function relaunchAsAdmin() {
  const btn = document.getElementById("btnElevateAdmin");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "等待授权…";
  }
  const res = await api("/api/app/relaunch_admin", "POST", {});
  if (res.ok) {
    toast(res.already_admin ? "当前已是管理员模式" : "正在以管理员身份重启，请稍候…");
  } else {
    toast(res.error || "管理员提权失败");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "以管理员重启";
    }
  }
}

function startHotkeyCapture() {
  if (capturingHotkey) {
    cancelHotkeyCapture();
    return;
  }
  capturingHotkey = true;
  const cap = document.getElementById("recHotkeyCap");
  cap.textContent = "请按键…";
  cap.classList.add("capturing");
  document.getElementById("btnBindHotkey").textContent = "取消 (Esc)";
  toast("请直接按下目标按键（如 F7 / F10 / Alt+F8 / Ctrl+Shift+R），按 Esc 取消");
}

function cancelHotkeyCapture() {
  capturingHotkey = false;
  if (stateData) renderHotkeyBar(stateData);
}

async function bindRecordHotkey(spec) {
  stateEpoch++;
  capturingHotkey = false;
  const res = await api("/api/hotkey", "POST", { record_hotkey: spec });
  if (res.ok) {
    const bound = (res.config && res.config.record_hotkey) || spec;
    cfgDraft.record_hotkey = bound;
    if (stateData && stateData.config) stateData.config.record_hotkey = bound;
    toast(`录制快捷键已绑定为 ${bound}${bound === "F8" ? "（支持 Fn+8）" : ""}`);
  } else {
    toast(res.error || "快捷键绑定失败");
  }
  pollState();
}

function keyEventToSpec(e) {
  const code = e.code || "";
  if (["ControlLeft", "ControlRight", "AltLeft", "AltRight", "ShiftLeft", "ShiftRight", "MetaLeft", "MetaRight"].includes(code)) {
    return null;
  }
  let main = "";
  if (/^F([1-9]|1[0-2])$/.test(code)) main = code;
  else if (/^Key[A-Z]$/.test(code)) main = code.slice(3);
  else if (/^Digit[0-9]$/.test(code)) main = code.slice(5);
  else if (/^Numpad[0-9]$/.test(code)) main = "Num" + code.slice(6);
  else if (["Insert", "Delete", "Home", "End", "PageUp", "PageDown", "Pause", "ScrollLock"].includes(code)) main = code;
  else return "";

  const parts = [];
  if (e.ctrlKey) parts.push("Ctrl");
  if (e.altKey) parts.push("Alt");
  if (e.shiftKey) parts.push("Shift");
  parts.push(main);
  return parts.join("+");
}

async function previewOverlay(kind) {
  const theme = document.documentElement.getAttribute("data-theme") || "light";
  const res = await api("/api/overlay/preview", "POST", { kind, theme });
  if (res.ok) {
    toast(kind === "start" ? "已在屏幕右上角弹出「开始录制」提示" : "已在屏幕右上角弹出「关闭录制」提示");
  }
}

function onSoundVolInput(val) {
  soundVolDragging = true;
  const v = Math.max(0, Math.min(100, parseInt(val, 10) || 0));
  const lbl = document.getElementById("soundVolVal");
  if (lbl) lbl.textContent = v + "%";
}

async function onSoundVolCommit(val) {
  soundVolDragging = false;
  stateEpoch++;
  const v = Math.max(0, Math.min(100, parseInt(val, 10) || 0));
  const lbl = document.getElementById("soundVolVal");
  if (lbl) lbl.textContent = v + "%";
  cfgDraft.sound_cue_volume = v;
  if (stateData && stateData.config) stateData.config.sound_cue_volume = v;
  const res = await api("/api/config", "POST", { sound_cue_volume: v });
  if (res.ok) {
    if (res.config && stateData) stateData.config = Object.assign({}, res.config);
    if (v > 0) {
      await api("/api/sound/preview", "POST", { kind: "start", volume: v });
    }
    toast(v > 0 ? `提示音音量已调至 ${v}%` : "提示音音量已调至 0%（静音）");
  } else {
    toast(res.error || "保存提示音音量失败");
  }
}

async function previewSoundCue(kind, silentToast = false) {
  const rng = document.getElementById("rngSoundVol");
  const vol = rng ? Math.max(0, Math.min(100, parseInt(rng.value, 10) || 0)) : 55;
  if (vol <= 0) {
    if (!silentToast) toast("当前音量为 0%，请先调高音量滑块");
    return;
  }
  const res = await api("/api/sound/preview", "POST", { kind, volume: vol });
  if (res.ok && !silentToast) {
    toast(kind === "stop" ? `正在试听「结束录制」提示音（${vol}%）` : `正在试听「开始录制」提示音（${vol}%）`);
  }
}

async function confirmQuit() {
  const ok = await openDialog({ title: "退出程序", msg: "确定要彻底退出 Next-UI 并关闭后台随包 OBS 吗？", okText: "退出" });
  if (ok) {
    await api("/api/app/quit", "POST");
    window.close();
  }
}

// ---- Online Hot-Update Channel ----
function renderUpdateStatus(st) {
  if (!st) return;
  const verChip = document.getElementById("appVersionChip");
  if (verChip && st.version) verChip.textContent = "v" + st.version;
  const inp = document.getElementById("updateUrlInput");
  if (inp && document.activeElement !== inp && st.update_url !== undefined) {
    inp.value = st.update_url || "";
  }
  const sw = document.getElementById("swAutoUpdate");
  if (sw && st.auto_check_update !== undefined) sw.classList.toggle("on", !!st.auto_check_update);

  const statusEl = document.getElementById("updateStatusText");
  const btnCheck = document.getElementById("btnCheckUpdate");
  const btnApply = document.getElementById("btnApplyUpdate");
  const btnRestart = document.getElementById("btnRestartUpdate");
  const notesBox = document.getElementById("updateNotesBox");

  if (btnCheck) btnCheck.disabled = !!(st.checking || st.updating);
  if (btnApply) btnApply.disabled = !!st.updating;

  if (st.needs_restart) {
    statusEl.textContent = `已安装更新至 v${st.applied_version || st.version}，请点击「立即重启生效」`;
    btnApply.style.display = "none";
    btnRestart.style.display = "inline-flex";
    notesBox.style.display = "none";
  } else if (st.updating) {
    statusEl.textContent = `正在下载并安装 v${st.latest_version || ""} 更新包，请稍候…`;
    btnApply.style.display = "inline-flex";
    btnApply.textContent = "更新中…";
    btnRestart.style.display = "none";
  } else if (st.checking) {
    statusEl.textContent = "正在连接更新源检查版本…";
    btnApply.style.display = "none";
    btnRestart.style.display = "none";
  } else if (st.error) {
    statusEl.textContent = st.error;
    btnApply.style.display = "none";
    btnRestart.style.display = "none";
    notesBox.style.display = "none";
  } else if (st.update_available && st.latest_version) {
    statusEl.textContent = `发现新版本 v${st.latest_version}（当前 v${st.version}）`;
    btnApply.style.display = "inline-flex";
    btnApply.textContent = `立即更新到 v${st.latest_version}`;
    btnRestart.style.display = "none";
    notesBox.style.display = "block";
    document.getElementById("updateNotesTitle").textContent = `发现新版本：v${st.version} → v${st.latest_version}`;
    document.getElementById("updateNotesDate").textContent = st.published_at ? `发布于 ${st.published_at}` : "";
    document.getElementById("updateNotesBody").textContent = st.notes || "包含功能优化与问题修复";
  } else if (st.checked_at && st.latest_version) {
    statusEl.textContent = `当前 v${st.version} 已是最新版本（上次检查 ${st.checked_at}）`;
    btnApply.style.display = "none";
    btnRestart.style.display = "none";
    notesBox.style.display = "none";
  } else if (st.update_url) {
    statusEl.textContent = `已配置更新源（当前 v${st.version}），点击右侧「检查更新」即可检测`;
    btnApply.style.display = "none";
    btnRestart.style.display = "none";
    notesBox.style.display = "none";
  } else {
    statusEl.textContent = `当前版本 v${st.version} · 暂未配置线上更新源地址`;
    btnApply.style.display = "none";
    btnRestart.style.display = "none";
    notesBox.style.display = "none";
  }
}

async function loadUpdateStatus() {
  const res = await api("/api/update/status");
  if (res && res.ok) renderUpdateStatus(res);
}

async function saveUpdateUrl() {
  stateEpoch++;
  const url = (document.getElementById("updateUrlInput").value || "").trim();
  const res = await api("/api/update/config", "POST", { update_url: url });
  if (res.ok) {
    renderUpdateStatus(res);
    toast(url ? "在线更新源地址已保存" : "已清空更新源地址");
  } else {
    toast(res.error || "保存更新地址失败");
  }
  pollState(true);
}

async function checkUpdateNow() {
  const url = (document.getElementById("updateUrlInput").value || "").trim();
  if (!url) {
    toast("请先填写线上更新源地址（manifest.json 或 GitHub Releases 链接）");
    document.getElementById("updateUrlInput").focus();
    return;
  }
  const btn = document.getElementById("btnCheckUpdate");
  btn.disabled = true;
  document.getElementById("updateStatusText").textContent = "正在连接更新源检查版本…";
  try {
    const res = await api("/api/update/check", "POST", { update_url: url });
    renderUpdateStatus(res);
    if (res.ok) {
      toast(res.update_available ? `发现新版本 v${res.latest_version}！` : `当前 v${res.version} 已是最新版本`);
    } else {
      toast(res.error || "检查更新失败");
    }
  } finally {
    btn.disabled = false;
    pollState(true);
  }
}

async function applyUpdateNow() {
  const ok = await openDialog({
    title: "确认在线更新",
    msg: "将下载并应用新版本代码与界面文件（自动备份旧文件，绝不影响录像、战绩与登录凭据），更新完成后需重启程序生效。确定继续吗？",
    okText: "立即更新",
  });
  if (!ok) return;
  const btn = document.getElementById("btnApplyUpdate");
  btn.disabled = true;
  btn.textContent = "正在下载更新…";
  document.getElementById("updateStatusText").textContent = "正在下载并校验更新包，请稍候…";
  try {
    const res = await api("/api/update/apply", "POST", {});
    renderUpdateStatus(res);
    if (res.ok) {
      toast(`已更新至 v${res.applied_version || res.version}（共 ${res.files_updated || 0} 个文件），请重启生效`);
    } else {
      toast(res.error || "在线更新失败");
    }
  } finally {
    btn.disabled = false;
    pollState(true);
  }
}

async function restartAfterUpdate() {
  toast("正在重启 VAL Clip Studio NextUI 以应用新版本…");
  await api("/api/app/restart", "POST", {});
  setTimeout(() => window.close(), 300);
}

// ---- Clip Library & Real HTML5 Video Editor (Theater / Fullscreen / Volume / Keyframe Copy) ----
const videoEl = document.getElementById("videoEl");

function setVolume(pct) {
  const v = Math.max(0, Math.min(1, Number(pct) / 100));
  videoEl.volume = v;
  videoEl.muted = v === 0;
  if (v > 0) lastVolume = v;
  document.getElementById("volSlider").value = Math.round(v * 100);
  document.getElementById("volPct").textContent = Math.round(v * 100) + "%";
  safeSet("vcs_next_vol", String(v));
  updateVolIcon();
}

function toggleMute() {
  if (videoEl.muted || videoEl.volume === 0) {
    videoEl.muted = false;
    setVolume(Math.round((lastVolume || 0.8) * 100));
  } else {
    lastVolume = videoEl.volume;
    videoEl.muted = true;
    document.getElementById("volSlider").value = 0;
    document.getElementById("volPct").textContent = "0%";
    updateVolIcon();
  }
}

function updateVolIcon() {
  const muted = videoEl.muted || videoEl.volume === 0;
  document.getElementById("volIcon").innerHTML = muted
    ? '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/>'
    : '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/>';
}

function toggleTheater() {
  const card = document.getElementById("editorCard");
  const on = card.classList.toggle("theater");
  document.getElementById("theaterLabel").textContent = on ? "退出大屏" : "大屏预览";
}

function toggleFullscreen() {
  if (!activeVideo) { toast("请先选择一条录像"); return; }
  const stage = document.getElementById("videoStage");
  if (!document.fullscreenElement) {
    const req = stage.requestFullscreen || stage.webkitRequestFullscreen || videoEl.requestFullscreen;
    if (req) req.call(stage).catch(() => toggleTheater());
    else toggleTheater();
  } else {
    (document.exitFullscreen || document.webkitExitFullscreen).call(document);
  }
}

document.addEventListener("fullscreenchange", () => {
  const isFs = !!document.fullscreenElement;
  videoEl.controls = isFs;
  const lbl = document.getElementById("fsLabel");
  if (lbl) lbl.textContent = isFs ? "退出全屏" : "全屏";
});

videoEl.addEventListener("dblclick", () => toggleFullscreen());
videoEl.addEventListener("click", () => {
  if (!document.fullscreenElement) togglePlay();
});

async function loadVideos() {
  try {
    const res = await api("/api/videos");
    videos = res.videos || [];
    if (activeVideo) {
      const updated = videos.find(v => v.name === activeVideo.name);
      activeVideo = updated || (videos[0] || null);
      if (!updated || !activeVideo || activeSegIdx >= (activeVideo.segments || []).length) {
        activeSegIdx = -1;
      }
    } else if (videos.length) {
      activeVideo = videos[0];
      activeSegIdx = -1;
    }
    renderVideoList();
    syncEditorVideo();
  } catch {}
}

function updateEditorActionLabels() {
  const btnExp = document.getElementById("btnExportSelected");
  const btnFolder = document.getElementById("btnOpenFolder");
  const seg = (activeVideo && activeSegIdx >= 0 && activeVideo.segments) ? activeVideo.segments[activeSegIdx] : null;
  if (btnExp && !exportBusy) {
    btnExp.textContent = seg ? "导出当前片段" : "导出完整副本";
  }
  if (btnFolder) {
    if (seg && seg.exported) {
      btnFolder.title = `打开剪辑文件夹并定位：${seg.exported_file || seg.name}`;
    } else if (seg) {
      btnFolder.title = "当前片段尚未导出，点击将打开总录像所在文件夹";
    } else if (activeVideo) {
      btnFolder.title = `打开总录像所在文件夹并定位：${activeVideo.name}`;
    } else {
      btnFolder.title = "打开录像文件夹";
    }
  }
}

function renderVideoList() {
  const q = (document.getElementById("clipSearch").value || "").trim().toLowerCase();
  const box = document.getElementById("clipList");
  const filtered = videos.filter(v => {
    if (!q) return true;
    const segNames = (v.segments || []).map(s => s.name || "").join(" ");
    return (v.name + " " + v.started + " " + segNames).toLowerCase().includes(q);
  });
  if (!filtered.length) {
    box.innerHTML = '<div style="padding:26px 12px;text-align:center;color:var(--muted);font-size:12px;">录像库暂无文件<br/>去「录制控制台」录一段即可在此预览剪辑</div>';
    return;
  }
  box.innerHTML = "";
  filtered.forEach(v => {
    const isThisVideo = !!(activeVideo && activeVideo.name === v.name);
    const segs = v.segments || [];
    const group = document.createElement("div");
    group.className = "clip-group";

    const b = document.createElement("button");
    b.className = "clip-item" + (isThisVideo ? (activeSegIdx === -1 ? " active" : " parent-active") : "");
    const segBadge = segs.length ? `<span class="chip good" style="padding:2px 6px;font-size:10px;">${segs.length} 片段</span>` : "";
    b.innerHTML = `
      <div class="clip-item-top">
        <span class="clip-name" title="${escHtml(v.name)}">${escHtml(v.name)}</span>
        <div style="display:flex;align-items:center;gap:4px;flex-shrink:0;">
          ${segBadge}
          <span class="chip blue" style="padding:2px 6px;font-size:10px;">${(v.markers || []).length} 打点</span>
        </div>
      </div>
      <div class="clip-meta mono">
        <span>${escHtml(v.started)}</span>
        <span>${fmtTime(v.duration)}</span>
        <span>${v.size_mb} MB</span>
      </div>`;
    b.onclick = () => {
      activeVideo = v;
      activeSegIdx = -1;
      markIn = null;
      markOut = null;
      renderVideoList();
      syncEditorVideo(true);
    };
    b.ondblclick = () => api("/api/videos/open-system", "POST", { name: v.name });
    group.appendChild(b);

    // Nested child segment cards belonging to this parent video
    if (segs.length) {
      const subList = document.createElement("div");
      subList.className = "clip-sublist";
      segs.forEach((s, idx) => {
        const isSubActive = isThisVideo && activeSegIdx === idx;
        const durSec = Math.max(0, Math.round((Number(s.end) || 0) - (Number(s.start) || 0)));
        const row = document.createElement("div");
        row.className = "clip-sub-item" + (isSubActive ? " active" : "");
        row.dataset.segIdx = String(idx);
        row.innerHTML = `
          <span class="clip-sub-ico" title="子片段">
            <svg viewBox="0 0 24 24"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/><line x1="8.12" y1="8.12" x2="12" y2="12"/></svg>
          </span>
          <div class="clip-sub-body">
            <div class="clip-sub-name-row">
              <span class="clip-sub-name" title="${escHtml(s.name || `片段${idx + 1}`)}">${escHtml(s.name || `片段${idx + 1}`)}</span>
              ${s.exported ? `<span class="clip-sub-exported" title="已导出至 剪辑\\${escHtml(s.exported_file || "")}">已导出</span>` : ""}
            </div>
            <span class="clip-sub-time mono">${fmtTime(s.start)} – ${fmtTime(s.end)} · ${durSec}s</span>
          </div>
          <button class="clip-sub-del" title="删除此片段" type="button">×</button>`;
        row.onclick = () => {
          const changedVideo = !activeVideo || activeVideo.name !== v.name;
          activeVideo = v;
          activeSegIdx = idx;
          markIn = Number(s.start);
          markOut = Number(s.end);
          if (changedVideo) {
            syncEditorVideo(true);
            videoEl.addEventListener("loadedmetadata", () => { videoEl.currentTime = s.start; renderTimeline(); }, { once: true });
          } else {
            videoEl.currentTime = s.start;
            renderSegments();
            renderTimeline();
          }
          renderVideoList();
          updateEditorActionLabels();
        };
        row.querySelector(".clip-sub-del").onclick = e => {
          e.stopPropagation();
          deleteSegmentByIndex(v, idx);
        };
        subList.appendChild(row);
      });
      group.appendChild(subList);
    }

    box.appendChild(group);
  });
}

let loadedSrcName = "";
function syncEditorVideo(forceReload = false) {
  if (!activeVideo) {
    loadedSrcName = "";
    videoEl.pause();
    videoEl.removeAttribute("src");
    videoEl.style.display = "none";
    document.getElementById("videoEmpty").style.display = "flex";
    document.getElementById("edTitle").textContent = "未选择录像";
    document.getElementById("edPos").textContent = "00:00 / 00:00";
    document.getElementById("segPills").innerHTML = "";
    return;
  }
  document.getElementById("edTitle").textContent = activeVideo.name;
  document.getElementById("videoEmpty").style.display = "none";
  videoEl.style.display = "block";
  if (forceReload || loadedSrcName !== activeVideo.name) {
    loadedSrcName = activeVideo.name;
    videoEl.src = activeVideo.url;
    videoEl.load();
  }
  renderSegments();
  renderTimeline();
  updateEditorActionLabels();
}

function togglePlay() {
  if (!activeVideo) return;
  if (videoEl.paused) videoEl.play().catch(() => {});
  else videoEl.pause();
}

videoEl.addEventListener("play", () => { document.getElementById("btnPlay").textContent = "⏸ 暂停"; });
videoEl.addEventListener("pause", () => { document.getElementById("btnPlay").textContent = "▶ 播放"; });
videoEl.addEventListener("timeupdate", () => {
  if (tlDragging) return;
  if (activeSegIdx >= 0 && activeVideo && activeVideo.segments[activeSegIdx]) {
    const seg = activeVideo.segments[activeSegIdx];
    if (!videoEl.paused && videoEl.currentTime >= seg.end) {
      videoEl.pause();
    }
  }
  renderTimelinePlayhead();
});
videoEl.addEventListener("loadedmetadata", () => {
  if (activeVideo && (!activeVideo.duration || activeVideo.duration <= 0)) {
    activeVideo.duration = videoEl.duration;
  }
  renderTimeline();
});

function currentDuration() {
  return (videoEl.duration && isFinite(videoEl.duration)) ? videoEl.duration : (activeVideo ? activeVideo.duration : 0);
}

function stepVideo(delta) {
  if (!activeVideo) return;
  const dur = currentDuration();
  videoEl.currentTime = Math.max(0, Math.min(dur, (videoEl.currentTime || 0) + delta));
  renderTimelinePlayhead();
}

function jumpMarker(dir) {
  if (!activeVideo || !(activeVideo.markers || []).length) { toast("当前录像没有打点"); return; }
  const cur = videoEl.currentTime || 0;
  const ms = [...activeVideo.markers].sort((a, b) => a - b);
  const target = dir < 0 ? ms.filter(t => t < cur - 1).pop() : ms.find(t => t > cur + 1);
  if (target === undefined) { toast(dir < 0 ? "前面没有更多打点" : "后面没有更多打点"); return; }
  videoEl.currentTime = target;
  renderTimelinePlayhead();
}

function markInOut(which) {
  if (!activeVideo) return;
  const cur = videoEl.currentTime || 0;
  if (which === "in") { markIn = cur; toast("已标记入点：" + fmtTime(cur)); }
  else { markOut = cur; toast("已标记出点：" + fmtTime(cur)); }
  renderTimeline();
}

function jumpToMark(which) {
  if (!activeVideo) return;
  const t = which === "in" ? markIn : markOut;
  if (t === null || t === undefined) return;
  videoEl.currentTime = t;
  renderTimelinePlayhead();
}

function nextSegmentDefaultName(existing) {
  const used = new Set((existing || []).map(s => String(s.name || "").trim()));
  let n = 1;
  while (used.has(`片段${n}`)) n++;
  return `片段${n}`;
}

async function addSegment() {
  if (!activeVideo) return;
  const dur = currentDuration();
  const s = markIn !== null ? markIn : Math.max(0, (videoEl.currentTime || 0) - 5);
  const e = markOut !== null ? markOut : Math.min(dur, s + 10);
  if (e <= s + 0.3) { toast("出点必须大于入点"); return; }
  const curSegs = activeVideo.segments || [];
  const segName = nextSegmentDefaultName(curSegs);
  const segs = [...curSegs, { start: Number(s.toFixed(2)), end: Number(e.toFixed(2)), name: segName }];
  const res = await api("/api/videos/segments", "POST", { name: activeVideo.name, segments: segs });
  if (res.ok) {
    activeVideo.segments = res.segments;
    activeSegIdx = activeVideo.segments.length - 1;
    markIn = Number(s.toFixed(2));
    markOut = Number(e.toFixed(2));
    renderVideoList();
    renderSegments();
    renderTimeline();
    updateEditorActionLabels();
    toast(`已添加「${segName}」至左侧列表与进度条`);
  }
}

function renderSegments() {
  const box = document.getElementById("segPills");
  if (!activeVideo) { box.innerHTML = ""; return; }
  const segs = activeVideo.segments || [];
  let html = `<button class="seg-chip ${activeSegIdx === -1 ? "active" : ""}" onclick="selectSegment(-1)">全部内容</button>`;
  segs.forEach((s, i) => {
    html += `<button class="seg-chip ${activeSegIdx === i ? "active" : ""}" onclick="selectSegment(${i})">${escHtml(s.name)} <span class="mono" style="opacity:.7;">${fmtTime(s.start)}-${fmtTime(s.end)}</span></button>`;
  });
  box.innerHTML = html;
}

function selectSegment(idx) {
  activeSegIdx = idx;
  if (idx >= 0 && activeVideo && activeVideo.segments[idx]) {
    const s = activeVideo.segments[idx];
    markIn = s.start; markOut = s.end;
    videoEl.currentTime = s.start;
  } else {
    markIn = null;
    markOut = null;
  }
  renderVideoList();
  renderSegments();
  renderTimeline();
  updateEditorActionLabels();
}

async function renameSelectedSegment() {
  if (!activeVideo || activeSegIdx < 0) { toast("请先选中一个自定义片段"); return; }
  const cur = activeVideo.segments[activeSegIdx];
  const name = await openDialog({ title: "重命名片段", msg: "请输入新的片段名称：", input: true, initial: cur.name });
  if (!name) return;
  activeVideo.segments[activeSegIdx].name = name;
  const res = await api("/api/videos/segments", "POST", { name: activeVideo.name, segments: activeVideo.segments });
  if (res.ok) {
    activeVideo.segments = res.segments;
    renderVideoList();
    renderSegments();
    renderTimeline();
    toast("片段已重命名");
  }
}

async function deleteSegmentByIndex(targetVideo, idx) {
  if (!targetVideo || !targetVideo.segments || idx < 0 || idx >= targetVideo.segments.length) return;
  const cur = targetVideo.segments[idx];
  const ok = await openDialog({ title: "删除片段", msg: `删除片段「${cur.name}」？（不影响原录像文件）`, okText: "删除" });
  if (!ok) return;
  const nextSegs = targetVideo.segments.filter((_, i) => i !== idx);
  const res = await api("/api/videos/segments", "POST", { name: targetVideo.name, segments: nextSegs });
  if (res.ok) {
    targetVideo.segments = res.segments;
    if (activeVideo && activeVideo.name === targetVideo.name) {
      if (activeSegIdx === idx) {
        activeSegIdx = -1;
        markIn = null;
        markOut = null;
      } else if (activeSegIdx > idx) {
        activeSegIdx -= 1;
      }
      if (markIn !== null && markOut !== null &&
          Math.abs(markIn - cur.start) < 0.05 && Math.abs(markOut - cur.end) < 0.05) {
        markIn = null;
        markOut = null;
      }
    }
    renderVideoList();
    renderSegments();
    renderTimeline();
    updateEditorActionLabels();
    toast(`已删除片段「${cur.name}」`);
  } else {
    toast(res.error || "删除片段失败");
  }
}

async function deleteSelectedSegment() {
  if (!activeVideo) return;
  if (activeSegIdx < 0) { return confirmDeleteVideo(); }
  return deleteSegmentByIndex(activeVideo, activeSegIdx);
}

function flashExportDone() {
  const b = document.getElementById("exportDoneBanner");
  b.classList.add("show");
  setTimeout(() => b.classList.remove("show"), 1800);
}

function setExportButtonsBusy(busy, label = "导出中…") {
  exportBusy = !!busy;
  const b1 = document.getElementById("btnExportSelected");
  const b2 = document.getElementById("btnExportAll");
  if (b1) b1.disabled = exportBusy;
  if (b2) b2.disabled = exportBusy;
  if (exportBusy) {
    if (b1 && label) b1.textContent = label;
  } else {
    updateEditorActionLabels();
  }
}

async function exportSelected() {
  if (!activeVideo) { toast("请先选择录像"); return; }
  if (exportBusy) { toast("正在导出中，请稍候…"); return; }
  const targetVideo = activeVideo;
  const payload = activeSegIdx < 0
    ? { name: targetVideo.name, mode: "full" }
    : { name: targetVideo.name, mode: "selected", index: activeSegIdx };
  setExportButtonsBusy(true, activeSegIdx < 0 ? "正在复制完整录像…" : "导出片段中…");
  toast(activeSegIdx < 0 ? "正在后台低负载复制完整录像…" : "正在毫秒级关键帧无损导出…");
  try {
    const res = await api("/api/videos/export", "POST", payload);
    if (res.ok) {
      if (Array.isArray(res.segments)) {
        targetVideo.segments = res.segments;
        renderVideoList();
        renderSegments();
      }
      flashExportDone();
      const secTxt = typeof res.elapsed_ms === "number" ? `（${(res.elapsed_ms / 1000).toFixed(2)}s）` : "";
      toast("已导出到 剪辑\\ ：" + (res.files || []).join(", ") + secTxt);
    } else {
      toast(res.error || "导出失败");
    }
  } finally {
    setExportButtonsBusy(false);
  }
}

async function exportAllSegments() {
  if (!activeVideo) { toast("请先选择录像"); return; }
  if (exportBusy) { toast("正在导出中，请稍候…"); return; }
  const targetVideo = activeVideo;
  setExportButtonsBusy(true, "批量导出中…");
  toast("正在批量无损导出全部片段…");
  try {
    const res = await api("/api/videos/export", "POST", { name: targetVideo.name, mode: "all" });
    if (res.ok) {
      if (Array.isArray(res.segments)) {
        targetVideo.segments = res.segments;
        renderVideoList();
        renderSegments();
      }
      flashExportDone();
      const secTxt = typeof res.elapsed_ms === "number" ? `（${(res.elapsed_ms / 1000).toFixed(2)}s）` : "";
      toast(`已批量导出 ${(res.files || []).length} 个片段${secTxt}`);
    } else {
      toast(res.error || "导出失败");
    }
  } finally {
    setExportButtonsBusy(false);
  }
}

async function confirmDeleteVideo() {
  if (!activeVideo) return;
  const target = activeVideo;
  const ok = await openDialog({ title: "移入回收站", msg: `确定将「${target.name}」及附属打点文件移入回收站吗？`, okText: "移入回收站" });
  if (!ok) return;
  // 先释放 <video> 流式句柄，避免 Windows 锁定文件导致移入回收站失败
  videoEl.pause();
  videoEl.removeAttribute("src");
  videoEl.load();
  loadedSrcName = "";
  await new Promise(r => setTimeout(r, 60));
  const res = await api("/api/videos/delete", "POST", { name: target.name });
  if (res.ok) {
    activeVideo = null;
    toast("已移入回收站");
    loadVideos();
    pollState(true);
  } else {
    toast(res.error || "删除失败");
    syncEditorVideo(true);
  }
}
async function openSelectedFolder() {
  const payload = { name: activeVideo ? activeVideo.name : "", seg_index: activeSegIdx };
  const res = await api("/api/videos/open-folder", "POST", payload);
  if (res && res.ok) {
    if (res.target === "clip") {
      toast(`已打开剪辑文件夹并定位：${res.file}`);
    } else if (res.clip_not_exported) {
      toast("该片段尚未导出，已打开总录像所在文件夹");
    }
  } else if (res && res.error) {
    toast(res.error);
  }
}
function openSelectedSystem() { if (activeVideo) api("/api/videos/open-system", "POST", { name: activeVideo.name }); }

function renderTimelinePlayhead(overrideTime = null) {
  const dur = currentDuration();
  const cur = (overrideTime !== null && isFinite(overrideTime)) ? overrideTime : (videoEl.currentTime || 0);
  const pct = dur > 0 ? Math.min(100, Math.max(0, (cur / dur) * 100)) : 0;
  document.getElementById("tlProgress").style.width = pct.toFixed(2) + "%";
  document.getElementById("tlHead").style.left = pct.toFixed(2) + "%";
  document.getElementById("edPos").textContent = `${fmtTime(cur)} / ${fmtTime(dur)}`;
}

function renderTimeline() {
  const dur = currentDuration();
  renderTimelinePlayhead();

  const rangeEl = document.getElementById("tlRange");
  const inPin = document.getElementById("tlMarkIn");
  const outPin = document.getElementById("tlMarkOut");

  if (dur > 0 && markIn !== null) {
    const inPct = Math.min(100, Math.max(0, (markIn / dur) * 100));
    inPin.style.display = "flex";
    inPin.style.left = inPct.toFixed(2) + "%";
    inPin.title = `入点 ${fmtTime(markIn)}（点击跳转）`;
  } else {
    inPin.style.display = "none";
  }

  if (dur > 0 && markOut !== null) {
    const outPct = Math.min(100, Math.max(0, (markOut / dur) * 100));
    outPin.style.display = "flex";
    outPin.style.left = outPct.toFixed(2) + "%";
    outPin.title = `出点 ${fmtTime(markOut)}（点击跳转）`;
  } else {
    outPin.style.display = "none";
  }

  if (dur > 0 && markIn !== null && markOut !== null && markOut > markIn) {
    rangeEl.style.display = "block";
    rangeEl.style.left = (markIn / dur * 100).toFixed(2) + "%";
    rangeEl.style.width = ((markOut - markIn) / dur * 100).toFixed(2) + "%";
    document.getElementById("edInOut").textContent = `入点 ${fmtTime(markIn)} · 出点 ${fmtTime(markOut)}`;
  } else {
    rangeEl.style.display = "none";
    const parts = [];
    if (markIn !== null) parts.push(`入点 ${fmtTime(markIn)}`);
    if (markOut !== null) parts.push(`出点 ${fmtTime(markOut)}`);
    document.getElementById("edInOut").textContent = parts.join(" · ");
  }

  const mLayer = document.getElementById("tlMarkersLayer");
  const sLayer = document.getElementById("tlSegsLayer");
  if (!activeVideo || dur <= 0) { mLayer.innerHTML = ""; sLayer.innerHTML = ""; return; }
  mLayer.innerHTML = (activeVideo.markers || []).map(t => {
    const l = Math.min(100, Math.max(0, t / dur * 100)).toFixed(2);
    return `<div class="tl-marker" style="left:${l}%" title="打点 ${fmtTime(t)}" onclick="event.stopPropagation();videoEl.currentTime=${t};renderTimelinePlayhead()"></div>`;
  }).join("");
  sLayer.innerHTML = (activeVideo.segments || []).map((s, idx) => {
    const l = Math.min(100, Math.max(0, s.start / dur * 100)).toFixed(2);
    const w = Math.max(1.2, ((s.end - s.start) / dur * 100)).toFixed(2);
    const cls = idx === activeSegIdx ? "tl-seg-bar active" : "tl-seg-bar";
    const tip = `${s.name || `片段${idx + 1}`} (${fmtTime(s.start)} – ${fmtTime(s.end)})`;
    return `<div class="${cls}" style="left:${l}%;width:${w}%" title="${escHtml(tip)}" onclick="event.stopPropagation();selectSegment(${idx})"></div>`;
  }).join("");
}

// Timeline drag scrubbing (smooth 60fps UI playhead + throttled video seek to avoid Range request storms)
let tlDragging = false;
let tlPendingTime = null;
let tlLastSeekTs = 0;
let tlSeekRaf = 0;

function calcScrubTime(clientX) {
  const dur = currentDuration();
  if (!activeVideo || dur <= 0) return null;
  const rect = document.getElementById("timelineTrack").getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  return ratio * dur;
}

function flushScrubSeek(force = false) {
  tlSeekRaf = 0;
  if (tlPendingTime === null) return;
  renderTimelinePlayhead(tlPendingTime);
  const now = performance.now();
  if (force || (now - tlLastSeekTs) >= 95) {
    tlLastSeekTs = now;
    videoEl.currentTime = tlPendingTime;
  }
}

document.getElementById("timelineTrack").addEventListener("mousedown", e => {
  const t = calcScrubTime(e.clientX);
  if (t === null) return;
  tlDragging = true;
  tlPendingTime = t;
  flushScrubSeek(true);
});
window.addEventListener("mousemove", e => {
  if (!tlDragging) return;
  const t = calcScrubTime(e.clientX);
  if (t === null) return;
  tlPendingTime = t;
  if (!tlSeekRaf) tlSeekRaf = requestAnimationFrame(() => flushScrubSeek(false));
});
window.addEventListener("mouseup", () => {
  if (!tlDragging) return;
  tlDragging = false;
  if (tlSeekRaf) { cancelAnimationFrame(tlSeekRaf); tlSeekRaf = 0; }
  if (tlPendingTime !== null) {
    flushScrubSeek(true);
    tlPendingTime = null;
  }
});

// ---- Stats Views (Real Avatars + Real HD Maps + Right Slide-Over Drawer) ----
async function loadStats() {
  try {
    const res = await api("/api/stats");
    statsRows = res.rows || [];
    tdmMapIds = new Set(res.tdm_map_ids || []);
    const has = statsRows.length > 0;
    document.getElementById("statsLanding").style.display = has ? "none" : "block";
    document.getElementById("statsContent").style.display = has ? "block" : "none";
    if (has) renderAllStats();
  } catch {}
}

function filteredStats() {
  if (statsModeFilter === "all") return statsRows;
  return statsRows.filter(r => r.mode === statsModeFilter);
}

function renderAllStats() {
  renderOverviewKPIs();
  renderOverviewCharts();
  renderRecordsTable();
  renderMapsAnalysis();
}

function renderOverviewKPIs() {
  const rows = filteredStats();
  const rated = rows.filter(r => RATED_MODES.has(r.mode) && (r.result === "胜利" || r.result === "失败"));
  const wins = rated.filter(r => r.result === "胜利").length;
  const wr = rated.length ? (wins / rated.length * 100).toFixed(1) + "%" : "—";
  const scores = rows.map(r => Number(r.score)).filter(n => n > 0);
  const hss = rows.map(r => Number(r.hs)).filter(n => n > 0);
  const adrs = rows.map(r => Number(r.adr)).filter(n => n > 0);
  const ks = rows.reduce((s, r) => s + (Number(r.k) || 0), 0);
  const ds = rows.reduce((s, r) => s + (Number(r.d) || 0), 0);
  const avg = arr => arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0;

  const cards = [
    { l: "统计场次", v: String(rows.length), d: `计入胜率 ${rated.length} 场`, c: "" },
    { l: "综合胜率", v: wr, d: rated.length ? `${wins} 胜 ${rated.length - wins} 负` : "仅计常规团队模式", c: "var(--good)" },
    { l: "平均表现分", v: scores.length ? Math.round(avg(scores)) : "—", d: "满分 500", c: "var(--accent)" },
    { l: "平均爆头率", v: hss.length ? avg(hss).toFixed(1) + "%" : "—", d: `有效 ${hss.length} 场`, c: "" },
    { l: "回合均伤 ADR", v: adrs.length ? Math.round(avg(adrs)) : "—", d: `有效 ${adrs.length} 场`, c: "" },
    { l: "总 K / D", v: ds > 0 ? (ks / ds).toFixed(2) : "—", d: `${ks} 杀 / ${ds} 死`, c: "" },
  ];
  document.getElementById("kpiGrid").innerHTML = cards.map(c => `
    <div class="kpi">
      <div class="k-label"><span>${c.l}</span></div>
      <div class="k-val mono" ${c.c ? `style="color:${c.c}"` : ""}>${c.v}</div>
      <div class="k-delta">${c.d}</div>
    </div>`).join("");
}

function renderOverviewCharts() {
  const rows = filteredStats();
  const scored = rows.filter(r => Number(r.score) > 0).slice(0, 15).reverse();
  const st = getComputedStyle(document.documentElement);
  const accent = st.getPropertyValue("--accent").trim();
  const cyan = st.getPropertyValue("--cyan").trim();
  const grid = st.getPropertyValue("--chart-grid").trim();
  const muted = st.getPropertyValue("--muted").trim();
  const ring = st.getPropertyValue("--chart-dot-ring").trim();

  const svg = document.getElementById("trendSvg");
  if (!scored.length) {
    svg.innerHTML = `<text x="300" y="100" text-anchor="middle" fill="${muted}" font-size="13">当前筛选暂无含表现分的数据</text>`;
    document.getElementById("trendHoverInfo").textContent = "—";
  } else {
    const W = 600, H = 185, padL = 34, padR = 18, padT = 18, padB = 26;
    const minV = 100, maxV = 500;
    const pts = scored.map((r, i) => ({
      x: scored.length === 1 ? W / 2 : padL + (W - padL - padR) * (i / (scored.length - 1)),
      y: padT + (H - padT - padB) * (1 - (Math.min(500, Math.max(100, Number(r.score))) - minV) / (maxV - minV)),
      r,
    }));
    const last = pts[pts.length - 1].r;
    document.getElementById("trendHoverInfo").textContent = `最新：${last.map || "未知"} · ${last.agent || ""} · ${last.score} 分`;
    const pathD = pts.map((p, i) => (i ? "L" : "M") + p.x.toFixed(1) + " " + p.y.toFixed(1)).join(" ");
    const areaD = pathD + ` L ${pts[pts.length - 1].x} ${H - padB} L ${pts[0].x} ${H - padB} Z`;
    let h = `<defs><linearGradient id="tg" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${accent}" stop-opacity="0.24"/><stop offset="100%" stop-color="${accent}" stop-opacity="0"/></linearGradient></defs>`;
    [150, 300, 450].forEach(v => {
      const y = padT + (H - padT - padB) * (1 - (v - minV) / (maxV - minV));
      h += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="${grid}" stroke-dasharray="3 3"/>`;
      h += `<text x="0" y="${y + 4}" fill="${muted}" font-size="10" class="mono">${v}</text>`;
    });
    if (pts.length > 1) {
      h += `<path d="${areaD}" fill="url(#tg)"/>`;
      h += `<path d="${pathD}" fill="none" stroke="${accent}" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>`;
    }
    pts.forEach((p, idx) => {
      const tip = `${p.r.map || ""} · ${p.r.agent || ""} · ${p.r.score_line || ""} · ${p.r.score} 分`;
      h += `<circle cx="${p.x}" cy="${p.y}" r="4.5" fill="${accent}" stroke="${ring}" stroke-width="2" style="cursor:pointer;" data-tip="${escHtml(tip)}" onmouseenter="document.getElementById('trendHoverInfo').textContent=this.dataset.tip"/>`;
      if (idx === 0 || idx === pts.length - 1 || idx % 2 === 0) {
        h += `<text x="${p.x}" y="${H - 4}" text-anchor="middle" fill="${muted}" font-size="10">${escHtml((p.r.map || "").slice(0, 2))}</text>`;
      }
    });
    svg.innerHTML = h;
  }

  // 5-axis Radar based on real metrics
  const rsvg = document.getElementById("radarSvg");
  const avg = arr => arr.length ? arr.reduce((a, b) => a + b, 0) / arr.length : 0;
  const adrN = Math.min(1, avg(rows.map(r => Number(r.adr)).filter(n => n > 0)) / 210 || 0.5);
  const hsN = Math.min(1, avg(rows.map(r => Number(r.hs)).filter(n => n > 0)) / 38 || 0.5);
  const kdN = Math.min(1, avg(rows.map(r => Number(r.kd)).filter(n => n > 0)) / 1.7 || 0.5);
  const scN = Math.min(1, avg(rows.map(r => Number(r.score)).filter(n => n > 0)) / 420 || 0.5);
  const kdaN = Math.min(1, avg(rows.map(r => Number(r.kda)).filter(n => n > 0)) / 2.2 || 0.5);
  const axes = [
    { label: "输出 ADR", v: Math.max(0.2, adrN) },
    { label: "爆头准度", v: Math.max(0.2, hsN) },
    { label: "综合评分", v: Math.max(0.2, scN) },
    { label: "击杀效率", v: Math.max(0.2, kdN) },
    { label: "团队协同", v: Math.max(0.2, kdaN) },
  ];
  const cx = 130, cy = 106, R = 70;
  let rh = "";
  [0.33, 0.66, 1].forEach(k => {
    const poly = axes.map((_, i) => {
      const a = -Math.PI / 2 + i * (2 * Math.PI / 5);
      return `${(cx + Math.cos(a) * R * k).toFixed(1)},${(cy + Math.sin(a) * R * k).toFixed(1)}`;
    }).join(" ");
    rh += `<polygon points="${poly}" fill="none" stroke="${grid}" stroke-width="1"/>`;
  });
  const valPoly = axes.map((ax, i) => {
    const a = -Math.PI / 2 + i * (2 * Math.PI / 5);
    return `${(cx + Math.cos(a) * R * ax.v).toFixed(1)},${(cy + Math.sin(a) * R * ax.v).toFixed(1)}`;
  }).join(" ");
  axes.forEach((ax, i) => {
    const a = -Math.PI / 2 + i * (2 * Math.PI / 5);
    rh += `<line x1="${cx}" y1="${cy}" x2="${cx + Math.cos(a) * R}" y2="${cy + Math.sin(a) * R}" stroke="${grid}"/>`;
    rh += `<text x="${cx + Math.cos(a) * (R + 18)}" y="${cy + Math.sin(a) * (R + 14) + 3}" text-anchor="middle" fill="${muted}" font-size="10.5">${ax.label}</text>`;
  });
  rh += `<polygon points="${valPoly}" fill="${cyan}" fill-opacity="0.18" stroke="${cyan}" stroke-width="2"/>`;
  rsvg.innerHTML = rh;
}

function renderRecordsTable() {
  const rows = filteredStats();
  const totalPages = Math.max(1, Math.ceil(rows.length / statsPerPage));
  statsPage = Math.min(statsPage, totalPages - 1);
  const start = statsPage * statsPerPage;
  const pageRows = rows.slice(start, start + statsPerPage);

  document.getElementById("recordsBody").innerHTML = pageRows.map(r => {
    const origIdx = statsRows.indexOf(r);
    const cls = r.result === "胜利" ? "win" : (r.result === "失败" ? "loss" : "neutral");
    const resTxt = r.result ? `${r.result === "胜利" ? "胜" : "负"} ${r.score_line || ""}` : (r.mode || "—");
    const mImg = r.map_id ? `<img class="map-thumb" src="${mapUrl(r.map_id)}" alt="" onerror="this.style.visibility='hidden'" />` : `<div class="map-thumb"></div>`;
    const aImg = r.agent ? `<img class="agent-ava" src="${agentUrl(r.agent)}" alt="" onerror="this.style.visibility='hidden'" />` : "";
    return `
      <tr onclick="openDrawer(${origIdx})">
        <td><span class="res-badge ${cls}">${escHtml(resTxt)}</span></td>
        <td><div class="map-cell">${mImg}<div><strong>${escHtml(r.map || "未知地图")}</strong><div style="font-size:11px;color:var(--muted);" class="mono">${escHtml(r.time || "")}</div></div></div></td>
        <td><div class="agent-cell">${aImg}<span>${escHtml(r.agent || "—")}</span></div></td>
        <td><span class="chip">${escHtml(r.mode || "—")}</span></td>
        <td class="mono">${escHtml(r.k)}/${escHtml(r.d)}/${escHtml(r.a)}</td>
        <td class="mono">${fmtVal(r.kd)}</td>
        <td class="mono">${fmtVal(r.kda)}</td>
        <td class="mono" style="font-weight:700;color:var(--accent);">${fmtVal(r.score)}</td>
        <td class="mono">${fmtVal(r.hs, "%")}</td>
        <td class="mono">${fmtVal(r.adr)}</td>
      </tr>`;
  }).join("");

  document.getElementById("pageInfo").textContent = `共 ${rows.length} 场 · 第 ${statsPage + 1} / ${totalPages} 页`;
  let pHtml = `<button class="btn ghost xs" ${statsPage === 0 ? "disabled" : ""} onclick="gotoStatsPage(${statsPage - 1})">‹ 上一页</button>`;
  for (let i = 0; i < totalPages; i++) {
    pHtml += `<button class="btn ${i === statsPage ? "primary" : "ghost"} xs" onclick="gotoStatsPage(${i})">${i + 1}</button>`;
  }
  pHtml += `<button class="btn ghost xs" ${statsPage >= totalPages - 1 ? "disabled" : ""} onclick="gotoStatsPage(${statsPage + 1})">下一页 ›</button>`;
  document.getElementById("pageBtns").innerHTML = pHtml;
}

function gotoStatsPage(p) { statsPage = p; renderRecordsTable(); }

function renderMapsAnalysis() {
  const rows = filteredStats().filter(r => r.map && !tdmMapIds.has(r.map_id));
  const byMap = new Map();
  rows.forEach(r => {
    const key = r.map;
    if (!byMap.has(key)) byMap.set(key, { name: r.map, map_id: r.map_id, rows: [] });
    const g = byMap.get(key);
    if (!g.map_id && r.map_id) g.map_id = r.map_id;
    g.rows.push(r);
  });
  const list = [...byMap.values()].sort((a, b) => b.rows.length - a.rows.length);
  const avg = arr => arr.length ? arr.reduce((x, y) => x + y, 0) / arr.length : 0;

  document.getElementById("mapGrid").innerHTML = list.map(g => {
    const rated = g.rows.filter(r => RATED_MODES.has(r.mode) && (r.result === "胜利" || r.result === "失败"));
    const wins = rated.filter(r => r.result === "胜利").length;
    const wr = rated.length ? Math.round(wins / rated.length * 100) : 0;
    const scores = g.rows.map(r => Number(r.score)).filter(n => n > 0);
    const kdas = g.rows.map(r => Number(r.kda)).filter(n => n > 0);
    const adrs = g.rows.map(r => Number(r.adr)).filter(n => n > 0);
    const hss = g.rows.map(r => Number(r.hs)).filter(n => n > 0);
    const fbs = g.rows.filter(r => r.fb !== "" && r.fb !== null && r.fb !== undefined).map(r => Number(r.fb)).filter(n => !isNaN(n));
    const rds = g.rows.map(r => Number(r.rounds)).filter(n => n >= 5);
    const imgHtml = g.map_id ? `<img src="${mapUrl(g.map_id)}" alt="" onerror="this.remove()" />` : "";

    return `
      <div class="card map-card">
        <div class="map-banner">
          ${imgHtml}
          <div>
            <strong style="font-size:17px;">${escHtml(g.name)}</strong>
            <div style="font-size:11.5px;opacity:.85;">${g.rows.length} 场 · ${rated.length ? `${wins}胜 ${rated.length - wins}负` : "无胜负模式"}</div>
          </div>
          <div class="mono" style="font-size:22px;font-weight:750;">${rated.length ? wr + "%" : "—"}</div>
        </div>
        <div class="map-body">
          <div class="win-bar"><div style="width:${wr}%;"></div></div>
          <div class="map-metrics">
            <div class="map-m"><div class="v mono">${scores.length ? Math.round(avg(scores)) : "—"}</div><div class="l">平均表现分</div></div>
            <div class="map-m"><div class="v mono">${kdas.length ? avg(kdas).toFixed(2) : "—"}</div><div class="l">KDA</div></div>
            <div class="map-m"><div class="v mono">${adrs.length ? Math.round(avg(adrs)) : "—"}</div><div class="l">ADR</div></div>
            <div class="map-m"><div class="v mono">${hss.length ? avg(hss).toFixed(1) + "%" : "—"}</div><div class="l">爆头率</div></div>
            <div class="map-m"><div class="v mono">${fbs.length ? avg(fbs).toFixed(1) : "—"}</div><div class="l">首杀/场</div></div>
            <div class="map-m"><div class="v mono">${rds.length ? Math.round(avg(rds)) : "—"}</div><div class="l">场均回合</div></div>
          </div>
        </div>
      </div>`;
  }).join("");
}

// ---- Right Slide-Over Match Detail Drawer ----
function openDrawer(idx) {
  const r = statsRows[idx];
  if (!r) return;
  activeDrawerIdx = idx;

  // Top Map Photo Banner
  const mImg = document.getElementById("drMapImg");
  if (r.map_id) {
    mImg.src = mapUrl(r.map_id);
    mImg.style.display = "block";
  } else {
    mImg.style.display = "none";
  }
  document.getElementById("drModeChip").textContent = r.mode || "对局";
  document.getElementById("drMapName").textContent = r.map || "未知地图";
  document.getElementById("drMeta").textContent = `${r.time || ""} · ${r.rounds ? r.rounds + " 回合" : ""}`;

  const rb = document.getElementById("drResultBadge");
  rb.className = "res-badge " + (r.result === "胜利" ? "win" : (r.result === "失败" ? "loss" : "neutral"));
  rb.textContent = r.result ? `${r.result} ${r.score_line || ""}` : (r.mode || "已完成");

  // My Agent Avatar & Summary Chips
  const myAva = document.getElementById("drMyAgentImg");
  if (r.agent) {
    myAva.src = agentUrl(r.agent);
    myAva.style.display = "block";
  } else {
    myAva.style.display = "none";
  }
  document.getElementById("drMyAgentName").textContent = r.agent || "未记录特工";
  document.getElementById("drMyKda").textContent = `${r.k} / ${r.d} / ${r.a}`;
  document.getElementById("drDeleteBtn").onclick = () => deleteStatFromDrawer(idx);

  const myChips = [
    ["KD", fmtVal(r.kd)], ["KDA", fmtVal(r.kda)], ["表现分", fmtVal(r.score)],
    ["爆头率", fmtVal(r.hs, "%")], ["ADR", fmtVal(r.adr)], ["首杀", fmtVal(r.fb)],
  ];
  document.getElementById("drMyChips").innerHTML = myChips.map(([l, v]) => `
    <div class="my-chip"><div class="v mono">${v}</div><div class="l">${l}</div></div>`).join("");

  // 10-Player Scoreboard with Real Agent Avatars
  const players = r.players || [];
  document.getElementById("drPlayersCount").textContent = players.length ? `共 ${players.length} 人` : "暂无十人详情";
  const tb = document.getElementById("drRosterBody");
  if (!players.length) {
    tb.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:24px;">该场对局未包含十人详情数据（手动录入或旧记录）</td></tr>';
  } else {
    const sorted = [...players].sort((a, b) => (a.team === b.team ? (b.score || 0) - (a.score || 0) : String(a.team).localeCompare(String(b.team))));
    tb.innerHTML = sorted.map(p => {
      const kd = (Number(p.k || 0) / Math.max(1, Number(p.d || 0))).toFixed(2);
      const teamCls = String(p.team).toLowerCase().includes("red") ? "red" : "blue";
      const teamLabel = teamCls === "red" ? "红方" : "蓝方";
      const ava = p.agent ? `<img class="agent-ava sm" src="${agentUrl(p.agent)}" alt="" onerror="this.style.visibility='hidden'" />` : "";
      return `
        <tr style="${p.is_me ? "background:var(--accent-soft);font-weight:600;" : ""}">
          <td><span class="player-name" title="${escHtml(p.name || "—")}">${escHtml(p.name || "—")}</span>${p.is_me ? ' <span class="chip accent" style="padding:1px 6px;font-size:10px;">我</span>' : ""}</td>
          <td><div class="agent-cell">${ava}<span>${escHtml(p.agent || "—")}</span></div></td>
          <td><span class="team-dot ${teamCls}"></span>${teamLabel}</td>
          <td class="mono">${p.k}/${p.d}/${p.a}</td>
          <td class="mono">${kd}</td>
          <td class="mono">${fmtVal(p.adr)}</td>
          <td class="mono">${fmtVal(p.hs, "%")}</td>
          <td class="mono" style="font-weight:700;color:var(--accent);">${fmtVal(p.score)}</td>
        </tr>`;
    }).join("");
  }
  const sc = document.querySelector(".drawer-scroll");
  if (sc) sc.scrollTop = 0;
  document.getElementById("drawerBackdrop").classList.add("open");
}

function closeDrawer() { document.getElementById("drawerBackdrop").classList.remove("open"); }

async function deleteStatFromDrawer(idx) {
  const ok = await openDialog({ title: "删除战绩", msg: "确定删除这一局战绩记录吗？", okText: "删除" });
  if (!ok) return;
  const res = await api("/api/stats/delete", "POST", { index: idx });
  if (res.ok) { closeDrawer(); toast("已删除该局战绩"); loadStats(); pollState(); }
}

// Stats tabs & mode filters
document.querySelectorAll("#statsTabs button").forEach(btn => {
  btn.onclick = () => {
    document.querySelectorAll("#statsTabs button").forEach(b => b.classList.toggle("active", b === btn));
    ["overview", "records", "maps"].forEach(k => {
      document.getElementById("stab-" + k).style.display = (k === btn.dataset.stab) ? "block" : "none";
    });
  };
});
document.querySelectorAll("#modeFilterSeg button").forEach(btn => {
  btn.onclick = () => {
    statsModeFilter = btn.dataset.mode;
    statsPage = 0;
    document.querySelectorAll("#modeFilterSeg button").forEach(b => b.classList.toggle("active", b === btn));
    renderAllStats();
  };
});

// ---- WeGame QR & Manual Entry ----
function onAccountCardClick() {
  if (stateData && stateData.wegame_logged_in) {
    switchPage("stats");
    syncWeGame();
  } else {
    openQrModal("wechat");
  }
}

async function openQrModal(kind = "wechat") {
  qrKind = kind;
  clearInterval(qrPollTimer);
  document.getElementById("qrTabWx").classList.toggle("active", kind === "wechat");
  document.getElementById("qrTabQq").classList.toggle("active", kind === "qq");
  document.getElementById("qrBox").innerHTML = '<span style="color:var(--muted);font-size:12px;">正在拉取二维码…</span>';
  document.getElementById("qrStatus").textContent = "请稍候…";
  document.getElementById("qrModal").classList.add("open");

  const res = await api("/api/wegame/qr/start", "POST", { kind });
  if (!res.ok) {
    document.getElementById("qrBox").innerHTML = `<span style="color:var(--accent);font-size:12px;">${escHtml(res.error || "获取失败")}</span>`;
    document.getElementById("qrStatus").textContent = "点击下方刷新二维码重试";
    return;
  }
  qrSid = res.sid;
  document.getElementById("qrBox").innerHTML = `<img src="${res.qr}" alt="QR" />`;
  document.getElementById("qrStatus").textContent = kind === "qq" ? "请用手机 QQ 扫码登录" : "请用微信扫码确认登录";
  qrPollTimer = setInterval(async () => {
    if (!qrSid) return;
    const p = await api("/api/wegame/qr/poll?sid=" + encodeURIComponent(qrSid));
    if (p.status === "scanned") document.getElementById("qrStatus").textContent = "已扫描，请在手机上点击确认…";
    else if (p.status === "confirmed") {
      clearInterval(qrPollTimer);
      closeQrModal();
      toast("WeGame 登录成功，正在同步最近 50 场战绩…");
      setTimeout(() => { loadStats(); pollState(); }, 2500);
    } else if (p.status === "expired" || p.status === "cancelled" || !p.ok) {
      clearInterval(qrPollTimer);
      document.getElementById("qrStatus").textContent = p.error || "二维码已失效，请点击刷新";
    }
  }, 1800);
}

function closeQrModal() {
  clearInterval(qrPollTimer);
  qrSid = null;
  document.getElementById("qrModal").classList.remove("open");
}

async function syncWeGame() {
  const res = await api("/api/wegame/sync", "POST");
  if (res.need_login) { openQrModal("wechat"); return; }
  toast(res.busy ? "正在同步中，请稍候…" : "已开始同步 WeGame 最近 50 场战绩…");
  setTimeout(() => { loadStats(); pollState(); }, 2600);
  setTimeout(() => { loadStats(); pollState(); }, 6000);
}

async function loadDemoStats() {
  const res = await api("/api/stats/demo", "POST");
  if (res.ok) { toast("已载入演示战绩（含真实高清地图与特工头像）"); loadStats(); pollState(); }
}

async function confirmLogout() {
  const ok = await openDialog({ title: "退出 WeGame 登录", msg: "退出后将清除本机登录凭据与战绩缓存，确认继续吗？", okText: "退出登录" });
  if (!ok) return;
  await api("/api/wegame/logout", "POST");
  closeDrawer();
  toast("已退出登录并清空缓存");
  loadStats();
  pollState();
}

function openManualModal() { document.getElementById("manualModal").classList.add("open"); }
function closeManualModal() { document.getElementById("manualModal").classList.remove("open"); }
async function submitManualStat() {
  const payload = {
    agent: document.getElementById("mfAgent").value,
    map: document.getElementById("mfMap").value.trim(),
    mode: document.getElementById("mfMode").value,
    result: document.getElementById("mfResult").value,
    k: document.getElementById("mfK").value,
    d: document.getElementById("mfD").value,
    a: document.getElementById("mfA").value,
    hs: document.getElementById("mfHs").value,
    adr: document.getElementById("mfAdr").value,
    score: document.getElementById("mfScore").value,
    fb: document.getElementById("mfFb").value,
    fd: document.getElementById("mfFd").value,
  };
  const res = await api("/api/stats/manual", "POST", payload);
  if (res.ok) { closeManualModal(); toast("已保存本局战绩"); loadStats(); pollState(); }
  else toast(res.error || "保存失败");
}

// ---- First-Launch Brand Splash Intro (Arachne 3D Emblem + 始于玩家) ----
function dismissSplashIntro() {
  const el = document.getElementById("appSplash");
  if (!el) return;
  if (splashTimer) { clearTimeout(splashTimer); splashTimer = null; }
  if (el.classList.contains("leaving")) return;
  el.classList.add("leaving");
  if (splashCleanTimer) clearTimeout(splashCleanTimer);
  splashCleanTimer = setTimeout(() => {
    document.documentElement.classList.remove("splash-active");
    el.classList.remove("show", "leaving");
    splashCleanTimer = null;
  }, 480);
}

function initSplashIntro() {
  if (!document.documentElement.classList.contains("splash-active")) return;
  const el = document.getElementById("appSplash");
  if (!el) return;
  el.classList.add("show");
  el.classList.remove("leaving");
  if (splashTimer) clearTimeout(splashTimer);
  splashTimer = setTimeout(() => dismissSplashIntro(), 1850);
}

function replaySplashIntro() {
  const el = document.getElementById("appSplash");
  if (!el) return;
  if (splashTimer) { clearTimeout(splashTimer); splashTimer = null; }
  if (splashCleanTimer) { clearTimeout(splashCleanTimer); splashCleanTimer = null; }
  document.documentElement.classList.remove("splash-active");
  el.classList.remove("show", "leaving");
  const clone = el.cloneNode(true);
  el.parentNode.replaceChild(clone, el);
  document.documentElement.classList.add("splash-active");
  clone.classList.add("show");
  splashTimer = setTimeout(() => dismissSplashIntro(), 1850);
}

// ---- Keyboard Shortcuts (Hotkey Capture, Space play/pause on Clip page, Esc closes modals/drawer/theater) ----
window.addEventListener("keydown", e => {
  if (document.documentElement.classList.contains("splash-active")) {
    if (e.key === "Escape" || e.key === " " || e.key === "Enter") {
      e.preventDefault();
      dismissSplashIntro();
      return;
    }
  }
  if (capturingHotkey) {
    e.preventDefault();
    e.stopPropagation();
    if (e.key === "Escape") {
      cancelHotkeyCapture();
      toast("已取消改键");
      return;
    }
    const spec = keyEventToSpec(e);
    if (spec === null) return; // 仅按下了修饰键，继续等待主键
    if (!spec) {
      toast("暂不支持该按键，请按 F1–F12 或 Ctrl/Alt 组合键");
      return;
    }
    bindRecordHotkey(spec);
    return;
  }
  if (e.key === "Escape") {
    if (document.getElementById("dialogModal").classList.contains("open")) { closeDialog(null); return; }
    if (document.getElementById("qrModal").classList.contains("open")) { closeQrModal(); return; }
    if (document.getElementById("manualModal").classList.contains("open")) { closeManualModal(); return; }
    if (document.getElementById("drawerBackdrop").classList.contains("open")) { closeDrawer(); return; }
    if (document.getElementById("editorCard").classList.contains("theater")) { toggleTheater(); return; }
  }
  if (e.code === "Space" && document.getElementById("page-lib").classList.contains("active")) {
    const tag = (document.activeElement && document.activeElement.tagName) || "";
    if (tag !== "INPUT" && tag !== "TEXTAREA" && tag !== "SELECT") {
      e.preventDefault();
      togglePlay();
    }
  }
});

// ---- Boot ----
initSplashIntro();
setVolume(Math.round(Number(safeGet("vcs_next_vol", "0.8")) * 100));
const savedFont = safeGet("vcs_next_font", "normal");
if (savedFont !== "normal") setFontScale(savedFont, null);
setTheme(safeGet("vcs_next_theme", "light"), false);
const initHash = (window.location.hash || "").match(/page=(rec|lib|stats|settings)/);
if (initHash && initHash[1]) {
  switchPage(initHash[1]);
  try { history.replaceState(null, "", window.location.pathname); } catch {}
}
pollState();
// 仅在停留在录像库页时才按需加载视频流，避免刚打开程序就后台拉取 10GB+ 录像
if (currentPage === "lib") loadVideos();
if (currentPage === "stats") loadStats();
