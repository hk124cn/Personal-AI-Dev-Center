# -*- coding: utf-8 -*-
"""阈值告警回归（v1.4.45）。

覆盖：
  1. 纯函数 evaluate_alerts：连续 N 次才触发（warn 3 / bad 2）、info 不告警
  2. 恢复判定（连续中断后进入 recovered）、持续时长与 since 沿用
  3. 每条告警继承 explain 的 why / advice / basis
  4. 接口：GET /api/alerts、/api/monitor-all 附带 alerts、状态落盘 alerts.json
  5. 前端：侧栏告警区接入 state.monAlerts、局部更新、级别映射
  6. 版本号 1.4.45

接口测试用临时目录 monkeypatch CONFIG_PATH，不碰真实配置。
用法：python tools/test_alerts.py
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
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def finding(level, title, why="原因", advice="建议", basis=None):
    return {"level": level, "title": title, "why": why, "advice": advice,
            "basis": basis or [{"label": "内存", "text": "79.0%"}]}


def snaps(now, title, level, n):
    return [{"ts": (now - timedelta(seconds=10 * (n - i))).isoformat(timespec="seconds"),
             "findings": [finding(level, title)]} for i in range(n)]


def main():
    from backend.alert import evaluate_alerts, DEFAULT_RULES
    from backend.explain import explain_metrics
    from backend import app as A

    now = datetime(2026, 12, 22, 0, 10, 0)

    # ---------- 1) 连续判定 ----------
    check("warn 连续 2 次不告警", not evaluate_alerts({"s1": snaps(now, "内存偏高", "warn", 2)}, now=now)["active"])
    r3 = evaluate_alerts({"s1": snaps(now, "内存偏高", "warn", 3)}, now=now, server_names={"s1": "测试机"})
    check("warn 连续 3 次触发", len(r3["active"]) == 1 and r3["active"][0]["title"] == "内存偏高")
    check("告警带服务器显示名", r3["active"][0]["server_name"] == "测试机")
    check("告警继承 why / advice / basis",
          r3["active"][0]["why"] == "原因" and r3["active"][0]["advice"] == "建议" and
          bool(r3["active"][0]["basis"]))
    check("告警带 since 与 samples", r3["active"][0]["samples"] == 3 and bool(r3["active"][0]["since"]))

    check("bad 连续 1 次不告警", not evaluate_alerts({"s1": snaps(now, "内存紧张", "bad", 1)}, now=now)["active"])
    rb = evaluate_alerts({"s1": snaps(now, "内存紧张", "bad", 2)}, now=now)
    check("bad 连续 2 次触发", len(rb["active"]) == 1 and rb["active"][0]["level"] == "bad")

    # info 永不告警（即使连续很多次）
    check("info 不产生告警", not evaluate_alerts({"s1": snaps(now, "内存看着高", "info", 10)}, now=now)["active"])
    check("ok 不产生告警", not evaluate_alerts({"s1": snaps(now, "没事，不用管", "ok", 10)}, now=now)["active"])

    # ---------- 2) 持续时长与恢复 ----------
    later = now + timedelta(minutes=5)
    w = snaps(later, "内存偏高", "warn", 4)
    w[0]["ts"] = (later - timedelta(minutes=6)).isoformat(timespec="seconds")
    r_dur = evaluate_alerts({"s1": w}, now=later)
    check("持续时长按 since 计算", r_dur["active"][0]["duration_min"] >= 5, str(r_dur["active"][0]["duration_min"]))
    r_rec = evaluate_alerts({"s1": snaps(later, "内存偏高", "warn", 1)}, now=later, active=r_dur["state"])
    check("连续中断后进入 recovered", len(r_rec["active"]) == 0 and len(r_rec["recovered"]) == 1,
          str([x["title"] for x in r_rec["recovered"]]))
    check("recovered 带 resolved_at", bool(r_rec["recovered"][0].get("resolved_at")))

    # since 沿用：老状态不因重启归零
    r_keep = evaluate_alerts({"s1": snaps(later, "内存偏高", "warn", 4)}, now=later,
                             active={"s1::内存偏高": {"since": (later - timedelta(minutes=9)).isoformat(timespec="seconds")}})
    check("since 沿用旧状态", r_keep["active"][0]["duration_min"] >= 9, str(r_keep["active"][0]["duration_min"]))

    # 严重度排序：bad 在前
    mix = {"s1": snaps(now, "内存偏高", "warn", 5), "s2": snaps(now, "内存紧张", "bad", 3)}
    r_mix = evaluate_alerts(mix, now=now)
    check("告警按严重度排序", r_mix["active"][0]["level"] == "bad", str([a["level"] for a in r_mix["active"]]))

    # 自定义规则
    r_custom = evaluate_alerts({"s1": snaps(now, "内存偏高", "warn", 2)}, now=now, rules={"warn": 2})
    check("自定义连续阈值生效", len(r_custom["active"]) == 1)

    # 和 explain 串起来：真实 79% + swap 没涨 → 连续 3 次告警
    m = {"status": "ok", "cpu_percent": 10, "mem_percent": 79.1, "disk_percent": 50, "swap_used_mb": 1533}
    ex = explain_metrics(m, [])
    w_real = [{"ts": (now - timedelta(seconds=10 * (3 - i))).isoformat(timespec="seconds"),
               "findings": ex["findings"]} for i in range(3)]
    r_real = evaluate_alerts({"s1": w_real}, now=now)
    check("真实 explain findings 能触发告警", len(r_real["active"]) == 1 and r_real["active"][0]["title"] == "内存偏高",
          str([a["title"] for a in r_real["active"]]))

    # ---------- 3) 接口与持久化 ----------
    tdir = tempfile.mkdtemp(prefix="_dc_alerts_")
    tmp = os.path.join(tdir, "config.json")
    cfg = {"servers": [{"id": "s1", "name": "测试机", "ip": "127.0.0.1", "sshPort": 22,
                        "sshUser": "u", "sshKey": "k", "cpu": 2, "ram": 2, "disk": "20G",
                        "region": "test", "status": "online", "provider": "t", "providerHue": 200,
                        "tools": [], "projects": [], "expiry": ""}], "projects": []}
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    orig_cfg, orig_samples = A.CONFIG_PATH, A._ALERT_SAMPLES
    A.CONFIG_PATH = Path(tmp)
    A._ALERT_SAMPLES = {}
    orig_monitor = A._monitor_one
    A._monitor_one = lambda s: {"status": "ok", "cpu_percent": 10, "mem_percent": 79.1,
                                "disk_percent": 50, "iowait_percent": 0, "steal_percent": 0,
                                "load1": 0.2, "cpu_cores": 2, "swap_used_mb": 1533}
    from fastapi.testclient import TestClient
    tc = TestClient(A.app)
    try:
        for _ in range(3):
            d = tc.get("/api/monitor-all").json()
        check("monitor-all 附带 alerts", "alerts" in d and isinstance(d["alerts"].get("active"), list))
        check("连续 3 次后 monitor-all 出告警", len(d["alerts"]["active"]) == 1,
              str([a["title"] for a in d["alerts"]["active"]]))
        check("alerts.json 已落盘", (Path(tdir) / "alerts.json").exists())
        r = tc.get("/api/alerts")
        check("GET /api/alerts 200", r.status_code == 200)
        check("GET /api/alerts 返回活跃告警", len(r.json()["active"]) == 1)
        check("GET /api/alerts 返回规则配置", "rules" in r.json() and "warn" in r.json()["rules"])

        # 恢复：改成健康指标连续 3 次
        A._monitor_one = lambda s: {"status": "ok", "cpu_percent": 10, "mem_percent": 30,
                                    "disk_percent": 40, "iowait_percent": 0, "steal_percent": 0,
                                    "load1": 0.2, "cpu_cores": 2, "swap_used_mb": 0}
        for _ in range(3):
            d = tc.get("/api/monitor-all").json()
        check("恢复后 active 清空", len(d["alerts"]["active"]) == 0)
        check("恢复进入 recovered", len(d["alerts"]["recovered"]) >= 1)
    finally:
        A.CONFIG_PATH = orig_cfg
        A._ALERT_SAMPLES = orig_samples
        A._monitor_one = orig_monitor

    # ---------- 4) 前端接入 ----------
    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    check("state 有 monAlerts", "monAlerts:[]" in html)
    check("侧栏有告警占位容器", 'id="sidebar-alerts-wrap"' in html)
    check("computeAlerts 并入监控告警", "(state.monAlerts||[]).forEach" in html)
    check("bad 映射 high / warn 映射 medium", "x.level==='bad'?'high':'medium'" in html)
    check("点击跳到服务器监控弹窗", "openServerMonitor('${x.server_id}')" in html)
    check("局部更新侧栏告警", "function updateSidebarAlerts()" in html and "updateSidebarAlerts();" in html)
    check("monitor-all 同步告警", "state.monAlerts=(d&&d.alerts&&d.alerts.active)||[]" in html)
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
