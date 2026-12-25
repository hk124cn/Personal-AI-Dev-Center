# -*- coding: utf-8 -*-
"""监控 / 告警历史落盘 + 按天回看回归（v1.4.48）。

覆盖：
  1. 监控历史落盘到 <配置目录>/history/monitor-history.json，重启（内存清空）后能读回
  2. 每日峰值汇总（CPU/内存/磁盘/swap 最大值 + 采样次数）累加与过期清理
  3. 告警状态变化生成事件（新触发 / 恢复），并落盘 alert-events.json
  4. GET /api/alerts/history?days=7 按天返回事件计数与服务器峰值
  5. 前端：事件历史弹窗入口 / 渲染函数

接口测试用临时目录 monkeypatch CONFIG_PATH，不碰真实配置。
用法：python tools/test_history.py
"""
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), name + ((" -> " + str(extra)) if extra else "")))


def main():
    from backend import app as A

    tdir = tempfile.mkdtemp(prefix="_dc_history_")
    cfg_path = Path(tdir) / "config.json"
    cfg = {"servers": [{"id": "s1", "name": "测试机"}], "projects": []}
    with io.open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    orig_cfg = A.CONFIG_PATH
    orig_hist, orig_daily, orig_loaded = A._MONITOR_HISTORY, A._DAILY_STATS, A._HISTORY_LOADED_PATH
    orig_samples = A._ALERT_SAMPLES
    A.CONFIG_PATH = cfg_path
    A._MONITOR_HISTORY = {}
    A._DAILY_STATS = {}
    A._HISTORY_LOADED_PATH = None
    A._ALERT_SAMPLES = {}
    today = datetime.now().strftime("%Y-%m-%d")

    try:
        # ---------- 1) 监控历史落盘 ----------
        A._record_monitor_history("s1", {"status": "ok", "cpu_percent": 12.5, "mem_percent": 55.0,
                                         "disk_percent": 40.0, "swap_used_mb": 100})
        A._record_monitor_history("s1", {"status": "ok", "cpu_percent": 88.0, "mem_percent": 60.0,
                                         "disk_percent": 41.0, "swap_used_mb": 300})
        # 非 ok / 缺 cpu 的样本不入历史
        A._record_monitor_history("s1", {"status": "error", "cpu_percent": 99, "mem_percent": 99})
        hfile = Path(tdir) / "history" / "monitor-history.json"
        check("监控历史落盘文件已生成", hfile.exists(), str(hfile))
        disk = json.load(io.open(hfile, encoding="utf-8"))
        check("落盘含历史采样（2 条）", len(disk.get("servers", {}).get("s1", [])) == 2,
              str(len(disk.get("servers", {}).get("s1", []))))
        check("采样带时间戳", bool(disk["servers"]["s1"][0].get("ts")))
        check("落盘含每日汇总", today in disk.get("daily", {}), str(list(disk.get("daily", {}).keys())))

        day = A._DAILY_STATS[today]["s1"]
        check("每日峰值取最大值", day["cpu_max"] == 88.0 and day["mem_max"] == 60.0
              and day["disk_max"] == 41.0 and day["swap_max"] == 300, str(day))
        check("每日采样次数累加", day["samples"] == 2, str(day["samples"]))

        # ---------- 2) 重启后读回 ----------
        A._MONITOR_HISTORY = {}
        A._DAILY_STATS = {}
        A._HISTORY_LOADED_PATH = None
        A._ensure_history_loaded()
        check("重启后历史读回", len(A._MONITOR_HISTORY.get("s1", [])) == 2)
        check("重启后每日汇总读回", today in A._DAILY_STATS and A._DAILY_STATS[today]["s1"]["samples"] == 2)
        A._record_monitor_history("s1", {"status": "ok", "cpu_percent": 5, "mem_percent": 30,
                                         "disk_percent": 30, "swap_used_mb": 50})
        check("读回后新样本继续累加", A._DAILY_STATS[today]["s1"]["samples"] == 3
              and A._DAILY_STATS[today]["s1"]["cpu_max"] == 88.0)

        # ---------- 3) 过期清理 ----------
        now = datetime(2026, 12, 24, 12, 0, 0)
        old_day = (now - timedelta(days=30)).strftime("%Y-%m-%d")
        yday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        pruned = A._prune_daily({old_day: {}, yday: {"x": 1}, now.strftime("%Y-%m-%d"): {"y": 2}}, now)
        check("每日汇总过期天数被清理", old_day not in pruned and yday in pruned)
        check("保留天数上限 14", A._DAILY_KEEP_DAYS == 14)

        # ---------- 4) 告警事件生成（纯函数） ----------
        item = {"server_id": "s1", "server_name": "测试机", "level": "bad", "title": "内存紧张",
                "why": "内存快满", "since": "2026-12-24T10:00:00"}
        res1 = {"state": {"s1::内存紧张": item}, "recovered": []}
        ev1 = A._alert_transition_events({}, res1, "2026-12-24T10:05:00")
        check("新触发告警生成 triggered 事件", len(ev1) == 1 and ev1[0]["kind"] == "triggered"
              and ev1[0]["title"] == "内存紧张" and ev1[0]["server_name"] == "测试机", str(ev1))
        ev2 = A._alert_transition_events({"s1::内存紧张": item}, res1, "2026-12-24T10:05:10")
        check("已存在告警不重复生成 triggered", len(ev2) == 0, str(ev2))
        rec_item = dict(item, resolved_at="2026-12-24T10:20:00")
        ev3 = A._alert_transition_events({"s1::内存紧张": item},
                                         {"state": {}, "recovered": [rec_item]},
                                         "2026-12-24T10:20:00")
        check("恢复生成 recovered 事件", len(ev3) == 1 and ev3[0]["kind"] == "recovered"
              and ev3[0]["ts"] == "2026-12-24T10:20:00", str(ev3))

        # ---------- 5) 经 _evaluate_alerts 全链路落盘 ----------
        def finding(level, title):
            return {"level": level, "title": title, "why": "原因", "advice": "建议", "basis": []}

        ts0 = datetime.now()
        A._ALERT_SAMPLES = {"s1": [{"ts": (ts0 - timedelta(seconds=10 * (3 - i))).isoformat(timespec="seconds"),
                                    "findings": [finding("warn", "内存偏高")]} for i in range(3)]}
        m = {"status": "ok", "cpu_percent": 10, "mem_percent": 79.1, "disk_percent": 50,
             "swap_used_mb": 1500, "explain": {"findings": [finding("warn", "内存偏高")]}}
        A._evaluate_alerts({"s1": m}, cfg)
        evfile = Path(tdir) / "history" / "alert-events.json"
        check("告警事件落盘文件已生成", evfile.exists(), str(evfile))
        events = A._load_alert_events()
        check("全链路产生 triggered 事件", any(e.get("kind") == "triggered" and e.get("title") == "内存偏高"
                                           for e in events), str(events))
        # 恢复：清空采样窗口再评估（active 里有告警，本轮无 findings → recovered）
        A._ALERT_SAMPLES = {"s1": []}
        A._evaluate_alerts({"s1": {"status": "ok", "cpu_percent": 10, "mem_percent": 50,
                                   "disk_percent": 50, "swap_used_mb": 100}}, cfg)
        events = A._load_alert_events()
        check("全链路产生 recovered 事件", any(e.get("kind") == "recovered" and e.get("title") == "内存偏高"
                                           for e in events), str(events))
        # ---------- 6) API ----------
        from fastapi.testclient import TestClient
        tc = TestClient(A.app)
        r = tc.get("/api/alerts/history?days=7")
        check("GET /api/alerts/history 200", r.status_code == 200, str(r.status_code))
        data = r.json()
        check("返回 7 天列表", len(data.get("days", [])) == 7, str(len(data.get("days", []))))
        check("今天在第一位", data["days"][0]["date"] == today, str(data["days"][0].get("date")))
        check("返回 keep_days", data.get("keep_days") == 14, str(data.get("keep_days")))
        tday = data["days"][0]
        check("今天汇总含服务器峰值", "s1" in tday.get("servers", {}),
              str(list(tday.get("servers", {}).keys())))
        check("今天汇总含触发次数", tday.get("triggered", 0) >= 1 and tday.get("warn", 0) >= 1,
              str((tday.get("triggered"), tday.get("warn"))))
        r2 = tc.get("/api/alerts/history?days=999")
        check("days 上限收窄到 14", len(r2.json().get("days", [])) == 14, str(len(r2.json().get("days", []))))
        r3 = tc.get("/api/monitor/s1/history")
        check("监控历史接口带落盘数据", len(r3.json().get("history", [])) >= 1, str(len(r3.json().get("history", []))))

        # 事件流水有上限（放到 API 校验之后，避免测试数据把当天事件挤掉）
        A._append_alert_events([{"ts": "2026-12-24T00:00:00", "kind": "triggered", "title": "x"}] * 600)
        check("事件流水上限 500", len(A._load_alert_events()) <= 500, str(len(A._load_alert_events())))

        # ---------- 7) 前端接入 ----------
        html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
        for needle in ("function openHistoryModal", "function alertHistoryHTML", "/api/alerts/history",
                       "openHistoryModal()", 'icon(\'history\')', "hist-day"):
            check("前端: " + needle, needle in html)
    finally:
        A.CONFIG_PATH = orig_cfg
        A._MONITOR_HISTORY = orig_hist
        A._DAILY_STATS = orig_daily
        A._HISTORY_LOADED_PATH = orig_loaded
        A._ALERT_SAMPLES = orig_samples

    passed = sum(1 for ok, _ in results if ok)
    for ok, name in results:
        if not ok:
            print("FAIL  " + name)
    print("结果: %d/%d 通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
