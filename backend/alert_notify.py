# -*- coding: utf-8 -*-
"""告警外发通知（v1.4.50）。

在告警「触发 / 恢复」状态迁移时，把消息推给外部渠道：
  - wecom    企业微信群机器人
  - dingtalk 钉钉群机器人（可选「加签」secret）
  - feishu   飞书群机器人
  - webhook  自定义 Webhook（POST JSON：text + events）

设计：
  - 配置存 config.json["alert_notify"]；发送状态（冷却台账 + 最近发送记录）单独落
    <配置目录>/alert-notify-state.json（不往大配置里高频写）。
  - 纯函数 normalize_config / validate_config / format_message / build_request 便于测试；
    dispatch_events 可注入 sender；HTTP 失败绝不抛给监控主流程。
  - 实际发送放在后台 daemon 线程（dispatch_events_async），不阻塞 /api/monitor-all 轮询。
  - 日志只记渠道名/id/状态，不记完整 Webhook URL（里面有 key/token）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

DEFAULT_CONFIG = {
    "enabled": False,
    "notify_recovered": True,
    "min_level": "warn",
    "cooldown_sec": 300,
    "channels": [],
}

CHANNEL_TYPES = {
    "wecom": "企业微信机器人",
    "dingtalk": "钉钉机器人",
    "feishu": "飞书机器人",
    "webhook": "自定义 Webhook",
}

LEVEL_ORDER = {"info": 1, "warn": 2, "bad": 3}
_LEVEL_LABEL = {"warn": "警告", "bad": "严重", "info": "提示"}
_MAX_CHANNELS = 10
_LOG_KEEP = 50
_TIMEOUT = 8


def _clamp_int(v, lo, hi, default):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _valid_url(u):
    u = str(u or "").strip()
    return u.startswith("http://") or u.startswith("https://")


def normalize_config(cfg):
    """把任意输入整理成结构完整的配置（不校验 URL，不做 IO）。"""
    raw = cfg if isinstance(cfg, dict) else {}
    out = {
        "enabled": bool(raw.get("enabled", False)),
        "notify_recovered": bool(raw.get("notify_recovered", True)),
        "min_level": raw.get("min_level") if raw.get("min_level") in ("warn", "bad") else "warn",
        "cooldown_sec": _clamp_int(raw.get("cooldown_sec", 300), 0, 86400, 300),
        "channels": [],
    }
    seen = set()
    for c in (raw.get("channels") or [])[:_MAX_CHANNELS * 2]:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        if not cid:
            seed = "%s|%s|%s" % (c.get("type"), c.get("url"), c.get("name"))
            cid = "ch-" + hashlib.md5(seed.encode("utf-8", "ignore")).hexdigest()[:10]
        if cid in seen:
            continue
        seen.add(cid)
        typ = str(c.get("type") or "webhook")
        if typ not in CHANNEL_TYPES:
            typ = "webhook"
        out["channels"].append({
            "id": cid,
            "name": str(c.get("name") or "").strip() or CHANNEL_TYPES[typ],
            "type": typ,
            "url": str(c.get("url") or "").strip(),
            "secret": str(c.get("secret") or "").strip(),
            "enabled": bool(c.get("enabled", True)),
        })
        if len(out["channels"]) >= _MAX_CHANNELS:
            break
    return out


def validate_config(cfg):
    """校验并返回 (normalized_config, errors)。errors 为空才允许保存。"""
    out = normalize_config(cfg)
    errs = []
    if out["enabled"] and not any(c["enabled"] for c in out["channels"]):
        errs.append("启用通知前请至少添加一个启用的渠道")
    for i, c in enumerate(out["channels"], 1):
        label = c["name"] or ("渠道 %d" % i)
        if not c["url"]:
            errs.append("%s：请填写 Webhook URL" % label)
        elif not _valid_url(c["url"]):
            errs.append("%s：URL 需以 http:// 或 https:// 开头" % label)
        if c["type"] == "dingtalk" and len(c.get("secret") or "") > 200:
            errs.append("%s：加签 Secret 过长" % label)
    return out, errs


def _fmt_time(iso):
    try:
        return datetime.fromisoformat(str(iso)).strftime("%m-%d %H:%M")
    except Exception:
        return str(iso or "")


def _duration_text(since, until):
    try:
        sec = (datetime.fromisoformat(str(until)) - datetime.fromisoformat(str(since))).total_seconds()
    except Exception:
        return ""
    if sec < 0:
        sec = 0
    m = int(sec // 60)
    if m < 1:
        return "不到 1 分钟"
    if m < 60:
        return "%d 分钟" % m
    h, mm = divmod(m, 60)
    if h < 24:
        return ("%d 小时 %d 分钟" % (h, mm)) if mm else ("%d 小时" % h)
    d, hh = divmod(h, 24)
    return ("%d 天 %d 小时" % (d, hh)) if hh else ("%d 天" % d)


def format_message(events):
    """把一批触发 / 恢复事件拼成一条纯文本通知。"""
    evs = [e for e in (events or []) if isinstance(e, dict)]
    if not evs:
        return ""
    lines = ["【Personal AI Dev Center · 告警通知】"]
    for ev in evs:
        kind = ev.get("kind")
        server = ev.get("server_name") or ev.get("server_id") or "未知服务器"
        title = ev.get("title") or "未知告警"
        lv = _LEVEL_LABEL.get(ev.get("level"), str(ev.get("level") or ""))
        if kind == "recovered":
            dur = _duration_text(ev.get("since"), ev.get("ts"))
            tail = ("（持续 %s）" % dur) if dur else ""
            lines.append("✅ 已恢复｜%s · %s%s　%s" % (server, title, tail, _fmt_time(ev.get("ts"))))
        else:
            lines.append("🔴 触发告警｜%s · %s（%s）" % (server, title, lv))
            why = str(ev.get("why") or "").strip()
            if why:
                lines.append("   原因：%s" % why)
            lines.append("   时间：%s（自 %s 起）" % (_fmt_time(ev.get("ts")), _fmt_time(ev.get("since"))))
    return "\n".join(lines)


def _truncate_bytes(text, max_bytes):
    b = text.encode("utf-8")
    if len(b) <= max_bytes:
        return text
    cut = b[: max(0, max_bytes - 3)]
    while cut:
        try:
            return cut.decode("utf-8") + "…"
        except UnicodeDecodeError:
            cut = cut[:-1]
    return "…"


def _dingtalk_signed_url(url, secret, ts_ms):
    """钉钉机器人加签：URL 追加 timestamp 与 HMAC-SHA256 签名。"""
    string_to_sign = "%s\n%s" % (ts_ms, secret)
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in url else "?"
    return "%s%stimestamp=%s&sign=%s" % (url, sep, ts_ms, sign)


_EVENT_KEEP = ("ts", "kind", "server_id", "server_name", "level", "title", "why", "since", "resolved_at")


def _clean_events(events):
    out = []
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        out.append({k: ev.get(k) for k in _EVENT_KEEP if ev.get(k) is not None})
    return out


def build_request(channel, events, text, now=None):
    """按渠道类型组装请求，返回 (url, json_body)。"""
    ch = channel or {}
    typ = ch.get("type") or "webhook"
    url = str(ch.get("url") or "").strip()
    if typ == "wecom":
        # 企微 text 上限 2048 字节
        return url, {"msgtype": "text", "text": {"content": _truncate_bytes(text, 1900)}}
    if typ == "dingtalk":
        ts_ms = int((now.timestamp() if now else time.time()) * 1000)
        if ch.get("secret"):
            url = _dingtalk_signed_url(url, str(ch["secret"]), ts_ms)
        return url, {"msgtype": "text", "text": {"content": _truncate_bytes(text, 1800)}}
    if typ == "feishu":
        return url, {"msg_type": "text", "content": {"text": _truncate_bytes(text, 2500)}}
    return url, {
        "source": "personal-ai-dev-center",
        "type": "alert",
        "text": text,
        "events": _clean_events(events),
    }


def http_post(url, json_body, timeout=_TIMEOUT):
    """真实发送；返回 {ok, status, detail}。任何异常都转成 ok=False，绝不抛出。"""
    try:
        import requests
        r = requests.post(url, json=json_body, timeout=timeout)
    except Exception as e:
        return {"ok": False, "status": 0, "detail": ("请求失败: " + str(e))[:200]}
    ok = 200 <= r.status_code < 300
    detail = ""
    try:
        data = r.json()
        if isinstance(data, dict):
            # 企微/钉钉 errcode、飞书 code / StatusCode：HTTP 200 也可能是业务失败
            code = data.get("errcode", data.get("code", data.get("StatusCode", 0)))
            if code not in (0, None, "0"):
                ok = False
                detail = str(data.get("errmsg") or data.get("msg") or data.get("StatusMessage") or code)[:200]
    except Exception:
        if not ok:
            detail = (r.text or "")[:160]
    return {"ok": ok, "status": r.status_code, "detail": detail}


def load_state(state_path):
    """读取冷却台账与发送日志；文件缺失/损坏返回空结构。"""
    empty = {"cooldown": {}, "log": []}
    if not state_path:
        return empty
    try:
        p = Path(state_path)
        if not p.exists():
            return empty
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return empty
        cd = d.get("cooldown") if isinstance(d.get("cooldown"), dict) else {}
        log = d.get("log") if isinstance(d.get("log"), list) else []
        return {"cooldown": cd, "log": log[-_LOG_KEEP:]}
    except Exception:
        return empty


def _atomic_write_json(path, data):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".alert-notify-", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def load_log(state_path, limit=20):
    st = load_state(state_path)
    try:
        return st["log"][-int(limit):]
    except Exception:
        return []


def _ledger_key(ev):
    return "%s|%s" % (
        ev.get("key") or (str(ev.get("server_id") or "") + "::" + str(ev.get("title") or "")),
        ev.get("kind"),
    )


def dispatch_events(events, cfg, now=None, sender=None, state_path=None):
    """按配置把事件发给启用的渠道。

    sender(url, json_body, timeout) 可注入（测试用）；失败不抛出。
    返回 {"sent": 成功条数, "failed": 失败条数, "events": 本批事件数, "results": [...], "skipped": [...]}
    """
    cfg = normalize_config(cfg)
    out = {"sent": 0, "failed": 0, "events": 0, "results": [], "skipped": []}
    if not cfg["enabled"]:
        out["skipped"].append("disabled")
        return out
    channels = [c for c in cfg["channels"] if c["enabled"] and _valid_url(c["url"])]
    if not channels:
        out["skipped"].append("no_channels")
        return out

    now = now or datetime.now()
    now_epoch = now.timestamp()
    state = load_state(state_path) if state_path else {"cooldown": {}, "log": []}
    cooldown = cfg["cooldown_sec"]
    picked = []
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        kind = ev.get("kind")
        if kind not in ("triggered", "recovered"):
            continue
        if kind == "recovered" and not cfg["notify_recovered"]:
            continue
        if LEVEL_ORDER.get(ev.get("level"), 2) < LEVEL_ORDER.get(cfg["min_level"], 2):
            out["skipped"].append("level")
            continue
        lk = _ledger_key(ev)
        try:
            last = float(state["cooldown"].get(lk) or 0)
        except (TypeError, ValueError):
            last = 0.0
        if cooldown > 0 and now_epoch - last < cooldown:
            out["skipped"].append("cooldown")
            continue
        picked.append((ev, lk))
    if not picked:
        return out

    evs = [p[0] for p in picked]
    text = format_message(evs)
    send = sender or http_post
    ok_any = False
    for ch in channels:
        url, body = build_request(ch, evs, text, now=now)
        try:
            r = send(url, body, _TIMEOUT) or {}
        except Exception as e:
            r = {"ok": False, "status": 0, "detail": str(e)[:160]}
        ok = bool(r.get("ok"))
        ok_any = ok_any or ok
        entry = {
            "ts": now.isoformat(timespec="seconds"),
            "channel_id": ch["id"],
            "channel": ch["name"],
            "type": ch["type"],
            "ok": ok,
            "status": r.get("status", 0),
            "detail": str(r.get("detail") or "")[:160],
            "events": len(evs),
            "text": text[:240],
        }
        out["results"].append(entry)
        out["sent" if ok else "failed"] += 1
        if state_path:
            state["log"].append(entry)

    out["events"] = len(evs)
    if state_path:
        state["log"] = state["log"][-_LOG_KEEP:]
        if ok_any:
            for _ev, lk in picked:
                state["cooldown"][lk] = now_epoch
            cutoff = now_epoch - 7 * 86400
            state["cooldown"] = {
                k: v for k, v in state["cooldown"].items()
                if isinstance(v, (int, float)) and v >= cutoff
            }
        _atomic_write_json(state_path, state)
    return out


def dispatch_events_async(events, cfg, state_path=None):
    """后台线程发送，监控轮询不被 HTTP 阻塞。"""
    def _run():
        try:
            dispatch_events(events, cfg, state_path=state_path)
        except Exception:
            pass

    t = threading.Thread(target=_run, name="alert-notify", daemon=True)
    t.start()
    return t


def send_test(channel, sender=None, now=None):
    """给单个渠道发一条测试消息。返回 {ok, status, detail}。"""
    cfg = normalize_config({"channels": [channel]})
    if not cfg["channels"]:
        return {"ok": False, "status": 0, "detail": "渠道配置为空"}
    ch = cfg["channels"][0]
    if not _valid_url(ch["url"]):
        return {"ok": False, "status": 0, "detail": "URL 需以 http:// 或 https:// 开头"}
    ts_txt = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    text = (
        "【Personal AI Dev Center · 测试】\n"
        "如果你看到这条消息，说明「%s」告警通知渠道配置成功。\n"
        "时间：%s" % (ch["name"], ts_txt)
    )
    url, body = build_request(ch, [], text, now=now)
    send = sender or http_post
    try:
        r = send(url, body, _TIMEOUT) or {}
    except Exception as e:
        r = {"ok": False, "status": 0, "detail": str(e)[:160]}
    return {"ok": bool(r.get("ok")), "status": r.get("status", 0), "detail": str(r.get("detail") or "")[:160]}
