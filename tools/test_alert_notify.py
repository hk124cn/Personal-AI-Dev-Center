# -*- coding: utf-8 -*-
"""告警外发通知回归（v1.4.50）。

覆盖：
  1. normalize_config / validate_config：默认值、范围钳制、id 自动生成与去重、URL 校验
  2. format_message：触发 / 恢复文案、恢复时长、空输入
  3. build_request：企微 / 钉钉（含加签）/ 飞书 / 自定义 Webhook 的 URL 与 body、截断
  4. dispatch_events：开关、级别过滤、notify_recovered、冷却去重、成功才记台账、日志
  5. send_test：测试消息、非法 URL
  6. 接口：GET/POST /api/alerts/notify、POST /api/alerts/notify/test（临时 CONFIG_PATH）
  7. 链路：/api/monitor-all 连续 3 次触发告警 → 外发通知被调用（事件字段完整）
  8. 前端：铃铛入口 / 弹窗函数 / i18n key / 版本号一致

用假 sender 注入，不发起真实网络请求；接口测试用临时目录，不碰真实配置。
用法：python tools/test_alert_notify.py
"""
import base64
import hashlib
import hmac
import io
import json
import os
import sys
import tempfile
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


TRIG = {
    "key": "s1::内存偏高", "ts": "2026-12-27T10:05:00", "kind": "triggered",
    "server_id": "s1", "server_name": "测试机", "level": "warn",
    "title": "内存偏高", "why": "内存使用 79.1% 且 swap 增长", "since": "2026-12-27T10:00:00",
}
REC = {
    "key": "s1::内存偏高", "ts": "2026-12-27T10:25:00", "kind": "recovered",
    "server_id": "s1", "server_name": "测试机", "level": "warn",
    "title": "内存偏高", "why": "内存使用 79.1% 且 swap 增长", "since": "2026-12-27T10:00:00",
    "resolved_at": "2026-12-27T10:25:00",
}
BAD = dict(TRIG, key="s1::磁盘将满", level="bad", title="磁盘将满")


def main():
    from backend import alert_notify as BN
    from backend import app as A

    # ---------- 1) normalize / validate ----------
    d = BN.normalize_config(None)
    check("默认关闭 / 默认等级 warn", d["enabled"] is False and d["min_level"] == "warn")
    check("默认恢复也通知 / 冷却 300", d["notify_recovered"] is True and d["cooldown_sec"] == 300)
    check("空输入渠道为空列表", d["channels"] == [])

    c1 = BN.normalize_config({"enabled": 1, "min_level": "oops", "cooldown_sec": 9999999,
                              "channels": [{"type": "wecom", "url": " https://a/b "}]})
    check("无效 min_level 落回 warn", c1["min_level"] == "warn")
    check("cooldown 上限钳制到 86400", c1["cooldown_sec"] == 86400, str(c1["cooldown_sec"]))
    check("URL 去首尾空格", c1["channels"][0]["url"] == "https://a/b")
    check("缺省 name 用类型中文名", c1["channels"][0]["name"] == "企业微信机器人")
    check("缺 id 自动生成 ch- 前缀", str(c1["channels"][0]["id"]).startswith("ch-"))
    check("enabled 归一成布尔", c1["enabled"] is True)

    dup = BN.normalize_config({"channels": [
        {"id": "a", "type": "webhook", "url": "https://x/1"},
        {"id": "a", "type": "webhook", "url": "https://x/2"},
        {"id": "b", "type": "nope", "url": "https://x/3"},
    ]})
    check("重复 id 去重", len(dup["channels"]) == 2, str([x["id"] for x in dup["channels"]]))
    check("未知类型落回 webhook", dup["channels"][1]["type"] == "webhook")

    many = BN.normalize_config({"channels": [{"id": f"c{i}", "url": "https://x"} for i in range(30)]})
    check("渠道最多 10 个", len(many["channels"]) == 10, str(len(many["channels"])))

    _, errs = BN.validate_config({"enabled": True, "channels": []})
    check("启用但无渠道 → 校验报错", any("至少添加一个" in e for e in errs), str(errs))
    _, errs = BN.validate_config({"enabled": True, "channels": [{"id": "a", "url": "ftp://x"}]})
    check("非 http(s) URL → 校验报错", any("http" in e for e in errs), str(errs))
    _, errs = BN.validate_config({"enabled": True, "channels": [{"id": "a", "name": "群", "url": "https://qyapi.weixin.qq.com/x"}]})
    check("合法配置无错误", errs == [], str(errs))
    _, errs = BN.validate_config({"enabled": False, "channels": [{"id": "a", "url": ""}]})
    check("未启用也要检查渠道 URL", any("Webhook URL" in e for e in errs), str(errs))

    # ---------- 2) format_message ----------
    t_txt = BN.format_message([TRIG])
    check("触发文案含标题与服务器", "🔴 触发告警｜测试机 · 内存偏高（警告）" in t_txt, t_txt)
    check("触发文案含原因行", "原因：内存使用 79.1%" in t_txt)
    check("触发文案含时间与起始", "时间：12-27 10:05" in t_txt and "自 12-27 10:00 起" in t_txt, t_txt)
    r_txt = BN.format_message([REC])
    check("恢复文案含已恢复与时长", "✅ 已恢复｜测试机 · 内存偏高" in r_txt and "持续 25 分钟" in r_txt, r_txt)
    check("空事件返回空串", BN.format_message([]) == "" and BN.format_message(None) == "")
    two = BN.format_message([TRIG, BAD])
    check("多条事件合并成一条", two.count("触发告警") == 2 and "严重" in two)

    check("时长 <1 分钟", BN._duration_text("2026-01-01T00:00:00", "2026-01-01T00:00:30") == "不到 1 分钟")
    check("时长按小时", BN._duration_text("2026-01-01T00:00:00", "2026-01-01T02:00:00") == "2 小时")
    check("时长按天", BN._duration_text("2026-01-01T00:00:00", "2026-01-03T00:00:00") == "2 天")
    long_txt = "汉" * 2000
    cut = BN._truncate_bytes(long_txt, 1900)
    check("按字节截断后不超过上限且以 … 结尾", len(cut.encode("utf-8")) <= 1900 and cut.endswith("…"),
          str(len(cut.encode("utf-8"))))

    # ---------- 3) build_request ----------
    now = datetime(2026, 12, 27, 11, 0, 0)
    u, b = BN.build_request({"type": "wecom", "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=K"}, [TRIG], t_txt, now=now)
    check("企微 URL 原样", u.endswith("key=K"))
    check("企微 body 为 msgtype=text", b["msgtype"] == "text" and "触发告警" in b["text"]["content"])

    sec = "SECabc123"
    u, b = BN.build_request({"type": "dingtalk", "url": "https://oapi.dingtalk.com/robot/send?access_token=T", "secret": sec}, [TRIG], t_txt, now=now)
    ts_ms = int(now.timestamp() * 1000)
    sign = base64.b64encode(hmac.new(sec.encode("utf-8"), f"{ts_ms}\n{sec}".encode("utf-8"), hashlib.sha256).digest()).decode()
    check("钉钉 URL 带 timestamp 与 sign", f"timestamp={ts_ms}" in u and "&sign=" in u and "access_token=T" in u, u[:120])
    check("钉钉签名与官方算法一致", f"sign={urllib.parse.quote_plus(sign)}" in u)
    check("钉钉 body msgtype=text", b["msgtype"] == "text" and "内存偏高" in b["text"]["content"])

    u2, b2 = BN.build_request({"type": "dingtalk", "url": "https://oapi.dingtalk.com/robot/send?access_token=T", "secret": ""}, [TRIG], t_txt, now=now)
    check("钉钉无 secret 不加签", "timestamp=" not in u2 and u2.endswith("access_token=T"))
    u3, _ = BN.build_request({"type": "dingtalk", "url": "https://oapi.dingtalk.com/robot/send", "secret": sec}, [TRIG], t_txt, now=now)
    check("钉钉 URL 无 ? 时用 ? 拼接", "?timestamp=" in u3 and u3.count("?") == 1, u3[:80])

    u, b = BN.build_request({"type": "feishu", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/x"}, [TRIG], t_txt, now=now)
    check("飞书 body 为 msg_type=text", b["msg_type"] == "text" and "触发告警" in b["content"]["text"])

    u, b = BN.build_request({"type": "webhook", "url": "https://example.com/hook"}, [TRIG], t_txt, now=now)
    check("自定义 Webhook 带 source / type / text / events",
          b["source"] == "personal-ai-dev-center" and b["type"] == "alert" and b["text"] == t_txt and len(b["events"]) == 1)
    check("Webhook 事件字段白名单", set(b["events"][0].keys()) <= set(BN._EVENT_KEEP) and b["events"][0]["kind"] == "triggered")
    check("Webhook 事件剔除未知字段", "url" not in b["events"][0])

    # ---------- 4) dispatch_events（注入假 sender） ----------
    calls = []

    def ok_sender(url, body, timeout):
        calls.append((url, body, timeout))
        return {"ok": True, "status": 200, "detail": ""}

    def bad_sender(url, body, timeout):
        calls.append((url, body, timeout))
        return {"ok": False, "status": 500, "detail": "boom"}

    cfg_on = {"enabled": True, "cooldown_sec": 300, "channels": [
        {"id": "w1", "name": "运维群", "type": "webhook", "url": "https://example.com/hook", "enabled": True},
        {"id": "q1", "name": "停用渠道", "type": "webhook", "url": "https://example.com/off", "enabled": False},
    ]}
    out = BN.dispatch_events([TRIG], {"enabled": False, "channels": cfg_on["channels"]}, sender=ok_sender)
    check("通知关闭 → skipped disabled", out["skipped"] == ["disabled"] and out["sent"] == 0 and not calls)
    out = BN.dispatch_events([TRIG], {"enabled": True, "channels": [{"id": "x", "url": "https://e/x", "enabled": False}]}, sender=ok_sender)
    check("没有启用渠道 → skipped no_channels", out["skipped"] == ["no_channels"] and not calls)

    calls.clear()
    out = BN.dispatch_events([TRIG], cfg_on, sender=ok_sender)
    check("只发启用的渠道", out["sent"] == 1 and len(calls) == 1 and calls[0][0] == "https://example.com/hook")
    check("dispatch 返回 events 计数", out["events"] == 1 and out["failed"] == 0)
    check("结果条目含渠道与正文", out["results"][0]["channel"] == "运维群" and "内存偏高" in out["results"][0]["text"])

    # 级别过滤
    calls.clear()
    out = BN.dispatch_events([TRIG], dict(cfg_on, min_level="bad"), sender=ok_sender)
    check("min_level=bad 时 warn 被跳过", out["skipped"] == ["level"] and not calls)
    out = BN.dispatch_events([BAD], dict(cfg_on, min_level="bad"), sender=ok_sender)
    check("min_level=bad 时 bad 正常发", out["sent"] == 1)

    # notify_recovered
    calls.clear()
    out = BN.dispatch_events([REC], dict(cfg_on, notify_recovered=False), sender=ok_sender)
    check("notify_recovered=False 跳过恢复消息", not calls and out["events"] == 0)
    out = BN.dispatch_events([REC], dict(cfg_on, notify_recovered=True), sender=ok_sender)
    check("notify_recovered=True 发送恢复消息", out["sent"] == 1 and "已恢复" in calls[-1][1]["text"])

    # 冷却去重 + 台账落盘
    sdir = tempfile.mkdtemp(prefix="_dc_notify_")
    sp = Path(sdir) / "alert-notify-state.json"
    calls.clear()
    t0 = datetime(2026, 12, 27, 12, 0, 0)
    o1 = BN.dispatch_events([TRIG], cfg_on, now=t0, sender=ok_sender, state_path=sp)
    check("首次发送成功且写台账", o1["sent"] == 1 and sp.exists())
    st = BN.load_state(sp)
    check("台账记下冷却键", st["cooldown"].get("s1::内存偏高|triggered") == t0.timestamp())
    check("日志记下发送记录", len(st["log"]) == 1 and st["log"][0]["ok"] is True)
    o2 = BN.dispatch_events([TRIG], cfg_on, now=t0 + timedelta(seconds=60), sender=ok_sender, state_path=sp)
    check("冷却期内重复事件被跳过", "cooldown" in o2["skipped"] and o2["sent"] == 0)
    o3 = BN.dispatch_events([TRIG], cfg_on, now=t0 + timedelta(seconds=301), sender=ok_sender, state_path=sp)
    check("超过冷却期重新发送", o3["sent"] == 1 and len(calls) // 1 >= 2)
    # 冷却时间 0 = 不去重
    o4 = BN.dispatch_events([TRIG], dict(cfg_on, cooldown_sec=0), now=t0, sender=ok_sender, state_path=sp)
    o5 = BN.dispatch_events([TRIG], dict(cfg_on, cooldown_sec=0), now=t0, sender=ok_sender, state_path=sp)
    check("cooldown_sec=0 不去重", o4["sent"] == 1 and o5["sent"] == 1)

    # 全部失败不记冷却
    sp2 = Path(sdir) / "fail-state.json"
    of = BN.dispatch_events([TRIG], cfg_on, now=t0, sender=bad_sender, state_path=sp2)
    check("全部失败 failed 计数正确", of["failed"] == 1 and of["sent"] == 0)
    check("全部失败不写冷却键", BN.load_state(sp2)["cooldown"] == {})
    check("失败仍写日志", len(BN.load_state(sp2)["log"]) == 1)
    check("sender 抛异常被吞掉", BN.dispatch_events([TRIG], cfg_on, now=t0,
          sender=lambda *a: (_ for _ in ()).throw(RuntimeError("net down")))["failed"] == 1)

    # 非事件项 / 未知 kind 被忽略
    o = BN.dispatch_events([{"kind": "other"}, "x", {"kind": "triggered", "level": "info"}], cfg_on, sender=ok_sender)
    check("未知 kind 与非字典被忽略", o["events"] == 0)

    check("不存在的台账文件返回空结构",
          BN.load_state(Path(sdir) / "nope.json") == {"cooldown": {}, "log": []})
    (Path(sdir) / "broken.json").write_text("{not json", encoding="utf-8")
    check("损坏台账不抛异常", BN.load_state(Path(sdir) / "broken.json")["log"] == [])

    # ---------- 5) send_test ----------
    calls.clear()
    r = BN.send_test({"name": "运维群", "type": "webhook", "url": "https://example.com/hook"}, sender=ok_sender, now=now)
    check("send_test 成功", r["ok"] is True and len(calls) == 1)
    check("测试消息带【测试】与渠道名", "【Personal AI Dev Center · 测试】" in calls[0][1]["text"] and "运维群" in calls[0][1]["text"])
    r = BN.send_test({"name": "x", "type": "webhook", "url": "not-a-url"}, sender=ok_sender)
    check("send_test URL 非法返回失败", r["ok"] is False and "http" in r["detail"])
    r = BN.send_test({"name": "x", "type": "webhook", "url": "https://e/x"}, sender=bad_sender)
    check("send_test 发送失败如实返回", r["ok"] is False and r["status"] == 500)

    # ---------- 6) 接口（临时 CONFIG_PATH） ----------
    tdir = tempfile.mkdtemp(prefix="_dc_notify_api_")
    tmp = os.path.join(tdir, "config.json")
    cfg = {"servers": [{"id": "s1", "name": "测试机", "ip": "127.0.0.1", "sshPort": 22,
                        "sshUser": "u", "sshKey": "k", "cpu": 2, "ram": 2, "disk": "20G",
                        "region": "test", "status": "online", "provider": "t", "providerHue": 200,
                        "tools": [], "projects": [], "expiry": ""}], "projects": []}
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    orig_cfg = A.CONFIG_PATH
    orig_samples = A._ALERT_SAMPLES
    orig_monitor = A._monitor_one
    orig_post = BN.http_post
    A.CONFIG_PATH = Path(tmp)
    A._ALERT_SAMPLES = {}
    from fastapi.testclient import TestClient
    tc = TestClient(A.app)
    try:
        r = tc.get("/api/alerts/notify")
        j = r.json()
        check("GET /api/alerts/notify 200 默认配置", r.status_code == 200 and j["config"]["enabled"] is False)
        check("GET 返回渠道类型列表（4 种）", len(j["types"]) == 4 and {x["key"] for x in j["types"]} == {"wecom", "dingtalk", "feishu", "webhook"})
        check("GET 返回发送记录（初始为空）", j["log"] == [])

        r = tc.post("/api/alerts/notify", json={"config": {"enabled": True, "channels": []}})
        check("启用但无渠道 → 400", r.status_code == 400 and "至少添加一个" in r.json().get("detail", ""), r.text[:120])
        r = tc.post("/api/alerts/notify", json={"config": {"enabled": True, "channels": [{"id": "a", "url": "abc"}]}})
        check("非法 URL → 400", r.status_code == 400 and "http" in r.json().get("detail", ""), r.text[:120])

        good = {"enabled": True, "notify_recovered": True, "min_level": "warn", "cooldown_sec": 120,
                "channels": [{"id": "w1", "name": "运维群", "type": "webhook", "url": "https://example.com/hook", "enabled": True}]}
        r = tc.post("/api/alerts/notify", json={"config": good})
        check("合法配置保存成功", r.status_code == 200 and r.json().get("success") is True, r.text[:120])
        saved = json.loads(Path(tmp).read_text(encoding="utf-8"))
        check("配置写入 config.json.alert_notify", saved.get("alert_notify", {}).get("cooldown_sec") == 120
              and saved["alert_notify"]["channels"][0]["url"] == "https://example.com/hook")
        check("保存不破坏原有 servers", len(saved.get("servers", [])) == 1)
        j = tc.get("/api/alerts/notify").json()
        check("GET 回读已保存配置", j["config"]["enabled"] is True and len(j["config"]["channels"]) == 1)

        # 测试发送：替换模块级 http_post 避免真实网络
        sent = []

        def fake_post(url, body, timeout=8):
            sent.append((url, body))
            return {"ok": True, "status": 200, "detail": ""}

        BN.http_post = fake_post
        r = tc.post("/api/alerts/notify/test", json={"channel": {"name": "临时", "type": "webhook", "url": "https://example.com/t"}})
        check("测试单个渠道成功", r.status_code == 200 and r.json().get("success") is True and len(sent) == 1, r.text[:120])
        r = tc.post("/api/alerts/notify/test", json={})
        check("测试已保存全部启用渠道", r.status_code == 200 and r.json().get("success") is True
              and len(r.json().get("results", [])) == 1 and len(sent) == 2, r.text[:160])
        r = tc.post("/api/alerts/notify/test", json={"channel": {"name": "坏", "type": "webhook", "url": "bad"}})
        check("测试非法渠道返回 success=False", r.status_code == 200 and r.json().get("success") is False)

        # 没启用渠道时测全部 → 400
        tc.post("/api/alerts/notify", json={"config": {"enabled": False, "channels": [
            {"id": "w1", "name": "运维群", "type": "webhook", "url": "https://example.com/hook", "enabled": False}]}})
        r = tc.post("/api/alerts/notify/test", json={})
        check("无启用渠道测全部 → 400", r.status_code == 400 and "没有启用" in r.json().get("detail", ""), r.text[:120])

        # ---------- 7) 链路：告警触发 → _dispatch_alert_notifications ----------
        tc.post("/api/alerts/notify", json={"config": good})
        captured = []
        orig_dispatch = A._dispatch_alert_notifications
        A._dispatch_alert_notifications = lambda events, sync=False: captured.append(list(events))
        A._monitor_one = lambda s: {"status": "ok", "cpu_percent": 10, "mem_percent": 79.1,
                                    "disk_percent": 50, "iowait_percent": 0, "steal_percent": 0,
                                    "load1": 0.2, "cpu_cores": 2, "swap_used_mb": 1533}
        for _ in range(3):
            tc.get("/api/monitor-all")
        trig_events = [e for batch in captured for e in batch if e.get("kind") == "triggered"]
        check("连续 3 次监控后触发外发事件", len(trig_events) >= 1, str(len(trig_events)))
        if trig_events:
            ev = trig_events[0]
            check("外发事件字段完整（key/kind/level/why/since/server）",
                  all(ev.get(k) for k in ("key", "kind", "level", "title", "why", "since", "server_id", "ts")),
                  str(sorted(ev.keys())))
            check("事件带服务器显示名", ev.get("server_name") == "测试机")
        # 恢复也触发外发
        A._monitor_one = lambda s: {"status": "ok", "cpu_percent": 10, "mem_percent": 30,
                                    "disk_percent": 40, "iowait_percent": 0, "steal_percent": 0,
                                    "load1": 0.2, "cpu_cores": 2, "swap_used_mb": 0}
        for _ in range(3):
            tc.get("/api/monitor-all")
        rec_events = [e for batch in captured for e in batch if e.get("kind") == "recovered"]
        check("恢复后也触发外发事件", len(rec_events) >= 1, str(len(rec_events)))

        # _dispatch_alert_notifications 本身：未启用 → None；启用 + sync → 交给 dispatch_events
        A._dispatch_alert_notifications = orig_dispatch
        cfg_off = json.loads(Path(tmp).read_text(encoding="utf-8"))
        cfg_off["alert_notify"]["enabled"] = False
        Path(tmp).write_text(json.dumps(cfg_off), encoding="utf-8")
        check("未启用时 _dispatch 是空操作", A._dispatch_alert_notifications([TRIG], sync=True) is None)
        cfg_off["alert_notify"]["enabled"] = True
        Path(tmp).write_text(json.dumps(cfg_off), encoding="utf-8")
        orig_de = BN.dispatch_events
        seen_sync = {}

        def fake_de(events, cfg, state_path=None, **kw):
            seen_sync["events"] = list(events)
            seen_sync["state_path"] = str(state_path)
            return {"sent": 1, "failed": 0, "events": len(events), "results": [], "skipped": []}

        BN.dispatch_events = fake_de
        try:
            res = A._dispatch_alert_notifications([TRIG], sync=True)
        finally:
            BN.dispatch_events = orig_de
        check("启用 + sync 调用 dispatch_events", res and res.get("sent") == 1 and len(seen_sync.get("events", [])) == 1)
        check("状态文件落在配置目录旁", seen_sync.get("state_path", "").endswith("alert-notify-state.json")
              and Path(seen_sync["state_path"]).parent == Path(tdir))
        orig_lj = A.load_json
        A.load_json = lambda p: (_ for _ in ()).throw(RuntimeError("config gone"))
        try:
            check("配置读取异常不外抛", A._dispatch_alert_notifications([TRIG]) is None)
        finally:
            A.load_json = orig_lj
        check("未传事件直接返回 None", A._dispatch_alert_notifications([]) is None)
    finally:
        A.CONFIG_PATH = orig_cfg
        A._ALERT_SAMPLES = orig_samples
        A._monitor_one = orig_monitor
        BN.http_post = orig_post

    # ---------- 8) 前端静态断言 ----------
    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    check("顶栏有铃铛入口", "openAlertNotifyModal()" in html)
    check("有告警通知弹窗函数", "function openAlertNotifyModal" in html)
    check("调用 GET /api/alerts/notify", "api/alerts/notify" in html)
    check("调用发送测试接口", "api/alerts/notify/test" in html)
    check("前端支持 4 种渠道类型", all(t in html for t in ("wecom", "dingtalk", "feishu", "webhook")))
    pkg = json.loads(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8").read())
    _ver = str(pkg.get("version") or "")
    check("APP_VERSION 与 package.json 一致", f"const APP_VERSION = '{_ver}';" in html, _ver)
    check("package 版本号为三段式", _ver.count(".") == 2 and all(p.isdigit() for p in _ver.split(".")), _ver)

    ok_n = sum(1 for o, _ in results if o)
    print("\n".join(f"{'PASS' if o else 'FAIL'}  {m}" for o, m in results))
    print(f"\n合计 {len(results)} 项，通过 {ok_n} 项，失败 {len(results) - ok_n} 项")
    return 0 if ok_n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
