# -*- coding: utf-8 -*-
"""wegame_client.py —— 国服 WeGame 战绩接口（扫码登录 + 对局数据读取）。

数据流（和 VALOSCOPE 一致）：
  1. 微信扫码  → uuid + 二维码图
  2. 轮询      → 扫码确认后拿到 wx_code
  3. 换票      → login_by_wechat 换回 tgp_ticket 等 cookie
  4. 调用      → wegame.pallas.game.ValBattle/* 读取对局与逐回合数据

只读你自己的战绩，票据只存本机。
"""
from __future__ import annotations

import json
import os
import random
import re
import time
from urllib.parse import quote, unquote

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUTH_PATH = os.path.join(BASE_DIR, "_wegame_auth.json")

WEGAME_HOME = "https://www.wegame.com.cn/"
QR_CONNECT = "https://open.weixin.qq.com/connect/qrconnect"
QR_IMAGE = "https://open.weixin.qq.com/connect/qrcode/"
QR_POLL = "https://lp.open.weixin.qq.com/connect/l/qrconnect"
CALLBACK = "https://www.wegame.com.cn/login/callback.html"
LOGIN_BY_WECHAT = "https://www.wegame.com.cn/api/middle/clientapi/auth/login_by_wechat"
LOGIN_BY_QQ = "https://www.wegame.com.cn/api/middle/clientapi/auth/login_by_qq"
REFRESH_URL = "https://www.wegame.com.cn/api/middle/clientapi/auth/refresh_client_ticket"
API_BASE = "https://www.wegame.com.cn/api/v1/"

APP_ID = "wx911818d5d92affa8"
CALLBACK_URI = CALLBACK + "?t=wx&c=0&a=0"
QR_STYLE = "https://wegame.gtimg.com/g.55555-r.c4663/lib/login-sdk/qrcode.css"

# ---- QQ 扫码（ptlogin2）----
QQ_PT_APPID = "1600001063"
QQ_PT_DAID = "733"
QQ_CLIENT_TYPE = "1000005"
QQ_QR_SHOW = "https://ssl.ptlogin2.qq.com/ptqrshow"
QQ_QR_LOGIN = "https://ssl.ptlogin2.qq.com/ptqrlogin"
QQ_XLOGIN = "https://xui.ptlogin2.qq.com/cgi-bin/xlogin"
QQ_CALLBACK = (CALLBACK + "?t=qq&l=zh_CN&ct=" + QQ_CLIENT_TYPE +
               "&u=" + quote("https://www.wegame.com.cn/helper/valorant/", safe=""))
QQ_REFERER = (QQ_XLOGIN + "?appid=" + QQ_PT_APPID + "&daid=" + QQ_PT_DAID +
              "&s_url=" + quote(QQ_CALLBACK, safe="") +
              "&style=20&target=self&hide_close_icon=1&hide_border=1&lang=zh_CN")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

COOKIE_KEYS = ["tgp_id", "tgp_ticket", "tgp_env", "tgp_user_type",
               "tgp_third_openid", "_qimei_uuid42", "_qimei_fingerprint",
               "_qimei_q36", "_qimei_h38"]
TIMING_KEYS = ["ct", "refresh_wt_span", "refresh_ct_span", "expires", "server_time"]


class WegameError(Exception):
    pass


def _session():
    s = requests.Session()
    s.headers.update({"user-agent": UA})
    return s


def _new_state():
    return "%013d" % random.randrange(10 ** 12)


# ---------------- 扫码登录 ----------------
def create_qr(session=None):
    """返回 (session, state, uuid, png_bytes)。"""
    s = session or _session()
    state = _new_state()
    try:
        s.get(WEGAME_HOME, timeout=25)
        params = {
            "appid": APP_ID, "scope": "snsapi_login", "redirect_uri": CALLBACK_URI,
            "login_type": "jssdk", "self_redirect": "true", "state": state,
            "style": "black", "href": QR_STYLE,
        }
        page = s.get(QR_CONNECT, params=params, timeout=25,
                     headers={"accept": "text/html,application/xhtml+xml",
                              "referer": "https://www.wegame.com.cn/"})
    except requests.RequestException as exc:
        raise WegameError(f"连接微信登录失败：{exc}")
    import re
    m = re.search(r"/connect/qrcode/([A-Za-z0-9_-]+)", page.text or "") or \
        re.search(r"uuid\s*[:=]\s*['\"]([^'\"]+)['\"]", page.text or "")
    if not m:
        raise WegameError("二维码页面没有返回 uuid，请稍后重试")
    uuid = m.group(1)
    img = s.get(QR_IMAGE + uuid, timeout=25,
                headers={"accept": "image/*,*/*;q=0.8", "referer": page.url})
    if not img.content:
        raise WegameError("二维码内容为空，请重试")
    return s, state, uuid, img.content


def poll_qr(session, uuid, last=None):
    """返回 {'status': waiting|scanned|confirmed|expired|cancelled, 'code': wx_code, 'last': int}"""
    import re
    params = {"uuid": uuid}
    if last is not None:
        params["last"] = str(last)
    try:
        r = session.get(QR_POLL, params=params, timeout=35,
                        headers={"accept": "*/*", "referer": "https://open.weixin.qq.com/"})
    except requests.RequestException:
        return {"status": "waiting", "code": None, "last": last}
    text = r.text or ""
    m_code = re.search(r"wx_errcode\s*=\s*(\d+)", text)
    m_wx = re.search(r"wx_code\s*=\s*['\"]([^'\"]*)['\"]", text)
    if not m_code:
        return {"status": "waiting", "code": None, "last": last}
    code = int(m_code.group(1))
    if code in (0, 405) and m_wx and m_wx.group(1):
        return {"status": "confirmed", "code": m_wx.group(1), "last": code}
    if code == 402:
        return {"status": "expired", "code": None, "last": code}
    if code == 403:
        return {"status": "cancelled", "code": None, "last": code}
    return {"status": "scanned" if code == 404 else "waiting", "code": None, "last": code}


def exchange_ticket(session, state, wx_code):
    """用 wx_code 换 tgp_ticket，返回 credential dict。"""
    params = {"t": "wx", "c": "0", "a": "0", "code": wx_code, "state": state}
    try:
        cb = session.get(CALLBACK, params=params, timeout=25,
                         headers={"referer": "https://open.weixin.qq.com/"})
        payload = {
            "clienttype": "1000005", "mappid": "10001", "mcode": "",
            "config_params": {"lang_type": 0},
            "login_info": {"wx_info_type": 1, "appid": APP_ID, "code": wx_code},
        }
        r = session.post(LOGIN_BY_WECHAT, json=payload, timeout=25,
                         headers={"origin": "https://www.wegame.com.cn", "referer": cb.url})
    except requests.RequestException as exc:
        raise WegameError(f"换票请求失败：{exc}")
    try:
        body = r.json()
    except ValueError:
        raise WegameError("登录返回内容无法识别")
    if str(body.get("code")) != "0":
        raise WegameError(f"WeGame 登录失败（code={body.get('code')}），请重新扫码")
    data = body.get("data") or {}
    if str(data.get("error_code", 0)) not in ("0", "None") or str(data.get("result", 0)) not in ("0", "None"):
        raise WegameError("登录票据无效，请重新扫码")

    cred = {}
    for key in COOKIE_KEYS:
        val = session.cookies.get(key) or data.get(key)
        if val not in (None, ""):
            cred[key] = str(val)
    fallback = {"tgp_id": data.get("user_id"), "tgp_ticket": data.get("wt"),
                "tgp_env": data.get("env"), "tgp_user_type": data.get("third_type"),
                "tgp_third_openid": data.get("third_openid")}
    for k, v in fallback.items():
        if not cred.get(k) and v not in (None, ""):
            cred[k] = str(v)
    for key in TIMING_KEYS:
        if data.get(key) not in (None, ""):
            cred[key] = data[key]
    if not cred.get("tgp_ticket") or not cred.get("tgp_id"):
        raise WegameError("登录成功但没有拿到有效票据，请重试")
    now = int(time.time())
    cred["savedAt"] = now * 1000
    cred["authRefreshedAt"] = now
    return cred


# ---------------- QQ 扫码 ----------------
def _ptqrtoken(qrsig):
    token = 0
    for ch in str(qrsig or ""):
        token = (token << 5) + ord(ch) + token
        token &= 0x7FFFFFFF
    return token & 0x7FFFFFFF


def _parse_ptui(text):
    m = re.search(r"ptuiCB\(\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'\s*,\s*'([^']*)'", text or "")
    if not m:
        return None
    return {"code": m.group(1), "redirect": m.group(3).replace("\\/", "/").replace("\\x26", "&"),
            "message": m.group(5)}


def create_qr_qq(session=None):
    """QQ 扫码：返回 (session, state, png_bytes)。"""
    s = session or _session()
    try:
        boot = s.get(QQ_REFERER, timeout=25,
                     headers={"accept": "text/html,application/xhtml+xml,*/*"})
        page = boot.text or ""
        m = re.search(r'g_login_sig=encodeURIComponent\(\s*"([^"]+)"\s*\)', page)
        login_sig = unquote(m.group(1)) if m else (s.cookies.get("pt_login_sig") or "")
        js = re.search(r"/monorepo/([0-9A-Za-z]+)/ptlogin/js/", page)
        params = {
            "appid": QQ_PT_APPID, "daid": QQ_PT_DAID, "s_url": QQ_CALLBACK,
            "e": "2", "l": "M", "s": "3", "d": "72", "v": "4",
            "t": str(int(time.time() * 1000)), "pt_3rd_aid": "0",
        }
        r = s.get(QQ_QR_SHOW, params=params, timeout=25,
                  headers={"accept": "image/*,*/*;q=0.8", "referer": QQ_REFERER})
    except requests.RequestException as exc:
        raise WegameError(f"连接 QQ 登录失败：{exc}")
    if not r.content:
        raise WegameError("QQ 二维码内容为空，请重试")
    qrsig = s.cookies.get("qrsig")
    if not qrsig:
        raise WegameError("QQ 登录会话未返回有效标识，请重试")
    state = {
        "token": _ptqrtoken(qrsig),
        "login_sig": login_sig,
        "jsver": js.group(1) if js else "20231217",
        "aegis": s.cookies.get("__aegis_uid") or "",
    }
    return s, state, r.content


def poll_qr_qq(session, state):
    """QQ 扫码状态：waiting / scanned / confirmed(redirect) / expired / cancelled。"""
    params = {
        "u1": QQ_CALLBACK, "from_ui": "1", "type": "1", "ptlang": "2052",
        "ptqrtoken": str(state.get("token", "")), "daid": QQ_PT_DAID, "aid": QQ_PT_APPID,
        "pt_uistyle": "40", "jsver": state.get("jsver") or "20231217",
        "r": str(random.random()), "ptredirect": "0", "h": "1", "t": "1", "g": "1",
        "pt_3rd_aid": "0", "action": f"0-0-{int(time.time()*1000)}",
        "device": "2", "ptopt": "1",
    }
    if state.get("login_sig"):
        params["login_sig"] = state["login_sig"]
    if state.get("aegis"):
        params["aegis_uid"] = state["aegis"]
    try:
        r = session.get(QQ_QR_LOGIN, params=params, timeout=25,
                        headers={"accept": "*/*", "referer": QQ_REFERER})
    except requests.RequestException:
        return {"status": "waiting"}
    parsed = _parse_ptui(r.text)
    if not parsed:
        return {"status": "waiting"}
    code = parsed["code"]
    if code == "65":
        return {"status": "expired"}
    if code == "67":
        return {"status": "scanned"}
    if code == "0":
        if not parsed["redirect"]:
            raise WegameError("QQ 登录成功但未返回票据地址，请重试")
        return {"status": "confirmed", "redirect": parsed["redirect"]}
    if code == "66":
        return {"status": "waiting"}
    return {"status": "scanned"}


def _follow_chain(session, url, max_hops=12):
    """逐跳跟随，返回 (最终URL, 经过的URL列表, 文本)。"""
    hops, text = [], ""
    try:
        r = session.get(url, timeout=25, allow_redirects=True,
                        headers={"referer": QQ_REFERER})
        hops.append(url)
        text = r.text or ""
        return r.url, hops, text
    except requests.RequestException as exc:
        raise WegameError(f"QQ 回调失败：{exc}")


def exchange_ticket_qq(session, redirect_url):
    """用 QQ 登录回调换 tgp_ticket（多路兜底拿 uin / p_skey）。"""
    from urllib.parse import parse_qs, urlparse

    try:
        r = session.get(redirect_url, timeout=25, allow_redirects=True,
                        headers={"referer": QQ_REFERER})
    except requests.RequestException as exc:
        raise WegameError(f"QQ 回调失败：{exc}")
    hops = [h.url for h in (r.history or [])] + [r.url]
    cookies = session.cookies.get_dict()

    def pick_uin():
        for key in ("p_uin", "puin", "uin", "clientuin", "pt2gguin"):
            v = cookies.get(key)
            if v:
                return re.sub(r"^o0*", "", str(v))
        return ""

    def pick_sig():
        for key in ("p_skey", "pskey", "skey", "sig"):
            v = cookies.get(key)
            if v:
                return str(v)
        return ""

    uin, sig = pick_uin(), pick_sig()
    for u in hops:                       # 跳转链里也带着 uin / p_skey
        qs = parse_qs(urlparse(u).query)
        if not uin:
            for key in ("p_uin", "uin", "clientuin"):
                if qs.get(key):
                    uin = re.sub(r"^o0*", "", qs[key][0])
                    break
        if not sig and qs.get("p_skey"):
            sig = qs["p_skey"][0]

    if not uin or not sig:               # 用 ptsigx 再走一次 check_sig
        ptsigx_q = ""
        for u in hops:
            if "ptsigx=" in u:
                ptsigx_q = urlparse(u).query
                break
        if ptsigx_q:
            try:
                session.get("https://ptlogin2.qq.com/check_sig?" + ptsigx_q, timeout=25,
                            headers={"referer": QQ_REFERER})
                cookies = session.cookies.get_dict()
                uin = uin or pick_uin()
                sig = sig or pick_sig()
            except Exception:
                pass

    if not uin or not sig:
        raise WegameError("QQ 已确认授权，但没拿到 uin / p_skey（已尝试 cookie、跳转链、check_sig），请改用微信扫码")

    wegame = _session()
    try:
        wegame.get(WEGAME_HOME, timeout=25)
        login_info = {"qq_info_type": 6, "uin": uin, "sig": sig}
        skey = cookies.get("skey") or ""
        if skey and skey != sig:
            login_info["qqinfo_ext"] = [{"qq_info_type": 3, "sig": skey}]
        payload = {"clienttype": QQ_CLIENT_TYPE, "mappid": "10001", "mcode": "",
                   "config_params": {"lang_type": 0}, "login_info": login_info}
        r = wegame.post(LOGIN_BY_QQ, json=payload, timeout=25,
                        headers={"origin": "https://www.wegame.com.cn", "referer": CALLBACK})
    except requests.RequestException as exc:
        raise WegameError(f"QQ 换票请求失败：{exc}")
    try:
        body = r.json()
    except ValueError:
        raise WegameError("QQ 登录返回内容无法识别")
    if str(body.get("code")) != "0":
        raise WegameError(f"WeGame QQ 登录失败（code={body.get('code')}）")
    data = body.get("data") or {}
    cred = {}
    for key in COOKIE_KEYS:
        val = wegame.cookies.get(key) or data.get(key)
        if val not in (None, ""):
            cred[key] = str(val)
    fallback = {"tgp_id": data.get("user_id"), "tgp_ticket": data.get("wt"),
                "tgp_env": data.get("env"), "tgp_user_type": data.get("third_type"),
                "tgp_third_openid": data.get("third_openid")}
    for k, v in fallback.items():
        if not cred.get(k) and v not in (None, ""):
            cred[k] = str(v)
    for key in TIMING_KEYS:
        if data.get(key) not in (None, ""):
            cred[key] = data[key]
    if not cred.get("tgp_ticket") or not cred.get("tgp_id"):
        raise WegameError("QQ 登录成功但没有拿到有效票据，请重试")
    now = int(time.time())
    cred["savedAt"] = now * 1000
    cred["authRefreshedAt"] = now
    return cred


# ---------------- 票据 ----------------
def load_credential():
    if not os.path.exists(AUTH_PATH):
        return None
    try:
        with open(AUTH_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_credential(cred):
    """先写临时文件再原子替换；被占用/只读时重试，避免刷新因写文件失败而中断。"""
    import os as _os
    import stat as _stat
    import time as _time

    data = json.dumps(cred, ensure_ascii=False, indent=2)
    tmp = AUTH_PATH + ".tmp"
    for attempt in range(4):
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data)
            _os.replace(tmp, AUTH_PATH)
            break
        except PermissionError:
            try:
                _os.chmod(AUTH_PATH, _stat.S_IWRITE)
            except Exception:
                pass
            _time.sleep(0.2)
        except Exception:
            _time.sleep(0.2)
    try:
        import fileutil
        fileutil.hide(AUTH_PATH)
    except Exception:
        pass


def refresh_credential(cred):
    """用 ct 续期，成功后返回新 credential。"""
    if not cred or not cred.get("ct"):
        return cred
    payload = {"config_params": {"lang_type": 0}, "ct": cred["ct"],
               "local_is_new_user": 0, "user_id": str(cred.get("tgp_id", ""))}
    cookies = {k: str(cred[k]) for k in COOKIE_KEYS if cred.get(k)}
    try:
        r = requests.post(REFRESH_URL, json=payload, timeout=25,
                          headers={"user-agent": UA,
                                   "origin": "https://www.wegame.com.cn",
                                   "referer": "https://www.wegame.com.cn/helper/valorant/",
                                   "cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())})
        if r.status_code != 200:
            return cred
        body = r.json()
    except Exception:
        return cred
    if str(body.get("code")) not in ("0", "None"):
        return cred
    data = body.get("data") or {}
    for key in COOKIE_KEYS:
        if data.get(key) not in (None, ""):
            cred[key] = str(data[key])
    for key in TIMING_KEYS:
        if data.get(key) not in (None, ""):
            cred[key] = data[key]
    for k in ("tgp_ticket", "tgp_id"):
        if data.get(k):
            cred[k] = str(data[k])
    cred["authRefreshedAt"] = int(time.time())
    return cred


def _cookie_header(cred):
    parts = [f"{k}={cred[k]}" for k in COOKIE_KEYS if cred.get(k)]
    if not any(p.startswith("tgp_ticket=") for p in parts):
        raise WegameError("WeGame 授权已失效，请重新扫码")
    return "; ".join(parts)


def api_post(cred, endpoint, body=None):
    """调用 ValBattle 等接口，返回 data 字段。"""
    url = API_BASE + endpoint
    headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "origin": "https://www.wegame.com.cn",
        "referer": "https://www.wegame.com.cn/helper/valorant/",
        "trpc-caller": "wegame.pallas.web.Valorant",
        "cookie": _cookie_header(cred),
        "user-agent": UA,
    }
    try:
        r = requests.post(url, json=body or {}, headers=headers, timeout=30)
    except requests.RequestException as exc:
        raise WegameError(f"连接 WeGame 失败：{exc}")
    try:
        raw = r.json()
    except ValueError:
        raise WegameError("接口返回了无法识别的内容")
    result = raw.get("result") if isinstance(raw, dict) else None
    if isinstance(result, dict) and result.get("error_code") not in (None, 0, "0"):
        code = result.get("error_code")
        if code == 8000102:
            raise WegameError("未登录或票据已过期，请重新扫码")
        raise WegameError(f"接口返回错误 code={code}")
    return raw.get("data", raw)


# ---------------- 数据接口 ----------------
def get_role_info(cred, subject=""):
    return api_post(cred, "wegame.pallas.game.ValUser/GetRoleInfo", {"subject": subject})


def get_battle_list(cred, subject="", size=11, queue_id="255", after=""):
    body = {"subject": subject, "size": size, "queueID": queue_id}
    if after:
        body["after"] = after
    data = api_post(cred, "wegame.pallas.game.ValBattle/GetBattleList", body)
    battles = data.get("battles") if isinstance(data, dict) else None
    return [b for b in (battles or []) if b and str(b.get("isCompleted")) == "1" and b.get("apEventId")]


def battle_cursor(battle):
    """dtEventTime '2026-11-07 15:11:03' → '20261107151103'（WeGame 列表游标）。"""
    digits = "".join(ch for ch in str(battle.get("dtEventTime") or "") if ch.isdigit())
    return digits[:14] if len(digits) >= 14 else ""


def get_battle_list_paged(cred, subject="", limit=50, page_size=15, queue_id="255"):
    """按 after 游标翻页，最多取 limit 场（接口单页上限 15）。"""
    out, seen, after = [], set(), ""
    while len(out) < limit:
        batch = None
        for attempt in range(3):
            try:
                batch = get_battle_list(cred, subject=subject, size=page_size,
                                        queue_id=queue_id, after=after)
                break
            except Exception:
                batch = None
                if attempt < 2:
                    time.sleep(1.2)
        if batch is None:
            break
        if not batch:
            break
        fresh = 0
        for b in batch:
            key = b.get("apEventId")
            if key and key not in seen:
                seen.add(key)
                out.append(b)
                fresh += 1
        if fresh == 0:
            break
        after = battle_cursor(out[-1])
        if not after:
            break
    return out[:limit]


def get_battle_detail(cred, ap_event_id, subject=""):
    return api_post(cred, "wegame.pallas.game.ValBattle/GetBattleDetail",
                    {"apEventId": ap_event_id, "subject": subject})


def get_round_list(cred, ap_event_id, subject=""):
    return api_post(cred, "wegame.pallas.game.ValBattle/GetRoundList",
                    {"apEventId": ap_event_id, "subject": subject})


def get_round_detail(cred, ap_event_id, round_num, subject=""):
    return api_post(cred, "wegame.pallas.game.ValBattle/GetRoundDetail",
                    {"apEventId": ap_event_id, "roundNum": round_num, "subject": subject})


def get_battle_report(cred, sid="", subject="", queue_id="competitive"):
    return api_post(cred, "wegame.pallas.game.ValBattle/GetBattleReport",
                    {"sid": sid, "queueID": queue_id, "subject": subject})


def get_weapon(cred, subject=""):
    return api_post(cred, "wegame.pallas.game.ValBattle/GetWeapon", {"subject": subject})
