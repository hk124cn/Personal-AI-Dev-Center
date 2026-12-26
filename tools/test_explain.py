# -*- coding: utf-8 -*-
"""可解释状态回归（v1.4.43）。

覆盖：
  1. 规则层纯函数：正常 / 内存消歧 / swap 真紧张 / iowait / steal / 磁盘涨 / 失联
  2. 每条结论带 basis（有据可查），不凭感觉下判断
  3. 磁盘增速预测（从 history 估算）
  4. 采集端 parse_swap 解析 /proc/meminfo
  5. 两个监控接口（单台 / 批量）都下发 explain 字段
  6. 前端：环形卡/列表行摘要、详情弹窗 basis、局部更新、颜色走变量
  7. v1.4.43 文案分层：不同内存区间不再压成同一句「内存紧张」
  8. 版本号 1.4.43

接口测试用临时目录 monkeypatch CONFIG_PATH，不碰真实配置。
用法：python tools/test_explain.py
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


def main():
    from backend.explain import explain_metrics, parse_swap, LEVEL_ORDER
    from backend import app as A

    # ---------- 1) 规则层 ----------
    ok = explain_metrics({"status": "ok", "cpu_percent": 20, "mem_percent": 45,
                          "disk_percent": 40, "load1": 0.5, "cpu_cores": 4, "swap_used_mb": 0})
    check("正常 -> ok / 没事不用管", ok["level"] == "ok" and "不用管" in ok["title"], str(ok["title"]))
    check("正常也有 basis", bool(ok["basis"]), str(ok["basis"]))

    # 内存 67% + swap 没动 —— 新加坡服务器真实场景
    sing = explain_metrics({"status": "ok", "cpu_percent": 13, "iowait_percent": 8.6,
                            "steal_percent": 0, "mem_percent": 67, "disk_percent": 59,
                            "load1": 0.08, "cpu_cores": 2, "swap_used_mb": 0})
    check("内存高但 swap 没动 -> info 消歧", sing["level"] == "info", sing["level"])
    check("消歧说明 swap 没动", "swap 没动" in sing["why"], sing["why"])
    check("消歧结论不是缓存误报", "缓存" in sing["why"], sing["why"])

    # swap 动了 + 内存很高 -> 真紧张（v1.4.43：低内存+swap 不再一律叫紧张）
    swap = explain_metrics({"status": "ok", "mem_percent": 92, "swap_used_mb": 256,
                            "cpu_percent": 10, "disk_percent": 50})
    check("swap 动了+内存高 -> warn/bad", swap["level"] in ("warn", "bad"), swap["level"])
    check("swap 结论说明真紧张", "真紧张" in swap["why"], swap["why"])

    # v1.4.43 新规则：截图里三台 swap 占用的卡，必须分层，不能再同一句「内存紧张」
    mid = explain_metrics({"status": "ok", "mem_percent": 79.1, "swap_used_mb": 1533,
                           "cpu_percent": 10, "disk_percent": 50})
    check("79%+swap没涨 -> warn 内存偏高", mid["level"] == "warn" and mid["title"] == "内存偏高",
          f'{mid["level"]}/{mid["title"]}')
    check("内存偏高文案点明不是正在交换", "不是正在交换" in mid["why"], mid["why"])

    low = explain_metrics({"status": "ok", "mem_percent": 61, "swap_used_mb": 1900,
                           "cpu_percent": 10, "disk_percent": 50})
    check("60~75%+swap没涨 -> info 内存看着高", low["level"] == "info" and low["title"] == "内存看着高",
          f'{low["level"]}/{low["title"]}')
    check("低档文案点明历史换出的页", "历史换出的页" in low["why"], low["why"])
    check("三档标题不重复", len({swap["title"], mid["title"], low["title"]}) == 3,
          str([swap["title"], mid["title"], low["title"]]))
    check("低档不带『内存紧张』字眼", "内存紧张" not in low["why"] and "内存紧张" not in low["title"],
          low["title"])

    # 极高内存 / swap 正在涨 -> bad 红色
    crit = explain_metrics({"status": "ok", "mem_percent": 96, "swap_used_mb": 0,
                            "cpu_percent": 10, "disk_percent": 50})
    check("96% -> bad 内存紧张", crit["level"] == "bad" and crit["title"] == "内存紧张", crit["level"])
    now_b = datetime.now()
    hist_b = [{"swap_used_mb": 100 + i * 20, "ts": (now_b - timedelta(hours=3 - i)).isoformat()} for i in range(4)]
    swap_bad = explain_metrics({"status": "ok", "mem_percent": 88, "swap_used_mb": 200,
                                "cpu_percent": 10, "disk_percent": 50}, history=hist_b)
    check("swap涨+内存高 -> bad", swap_bad["level"] == "bad", swap_bad["level"])

    # 真实数据暴露的误判：内存不高 + swap 有占用 = 历史残留，不该报"紧张"
    stale = explain_metrics({"status": "ok", "mem_percent": 28, "swap_used_mb": 150,
                             "cpu_percent": 10, "disk_percent": 40, "load1": 0.3, "cpu_cores": 2})
    check("内存低+swap 残留 -> info 不误报", stale["level"] == "info", stale["level"])
    check("残留结论说明历史占用", "历史" in stale["why"] or "以前换出去" in stale["why"], stale["why"])

    # swap 还在涨 -> 即使内存不高也要 warn（正在交换）
    now0 = datetime.now()
    swap_hist = [{"swap_used_mb": 100 + i * 20,
                  "ts": (now0 - timedelta(hours=3 - i)).isoformat()} for i in range(4)]
    rising = explain_metrics({"status": "ok", "mem_percent": 35, "swap_used_mb": 160,
                              "cpu_percent": 10, "disk_percent": 40, "load1": 0.3,
                              "cpu_cores": 2}, history=swap_hist)
    check("swap 还在涨 -> warn", rising["level"] == "warn", rising["level"])
    check("上涨结论说明真紧张", "真紧张" in rising["why"], rising["why"])

    # iowait / steal
    io_res = explain_metrics({"status": "ok", "cpu_percent": 5, "iowait_percent": 45,
                              "mem_percent": 50, "disk_percent": 50, "cpu_cores": 2})
    check("iowait 高 -> bad", io_res["level"] == "bad" and "等磁盘" in io_res["why"], io_res["why"])
    st = explain_metrics({"status": "ok", "steal_percent": 30, "cpu_percent": 20,
                          "mem_percent": 50, "disk_percent": 50})
    check("steal 高 -> bad", st["level"] == "bad" and "宿主机" in st["why"], st["why"])

    # 磁盘高 / 增速
    dh = explain_metrics({"status": "ok", "cpu_percent": 10, "mem_percent": 50, "disk_percent": 92})
    check("磁盘 92% -> bad", dh["level"] == "bad", dh["level"])
    now = datetime.now()
    hist = [{"disk_percent": 60 + i * 2, "ts": (now - timedelta(hours=6 - i)).isoformat()} for i in range(7)]
    grow = explain_metrics({"status": "ok", "cpu_percent": 10, "mem_percent": 50,
                            "disk_percent": 72, "load1": 0.5, "cpu_cores": 2}, history=hist)
    check("磁盘增速 -> 有预测结论", any("涨" in f["title"] for f in grow["findings"]),
          str([f["title"] for f in grow["findings"]]))

    # 失联
    err = explain_metrics({"status": "error", "error": "SSH 超时"})
    check("采集失败 -> bad / 联系不上", err["level"] == "bad" and err["title"] == "联系不上", err["title"])

    # 分级取最高
    multi = explain_metrics({"status": "ok", "cpu_percent": 95, "mem_percent": 67,
                             "disk_percent": 50, "iowait_percent": 45, "swap_used_mb": 0})
    check("多异常取最高级", multi["level"] == "bad", multi["level"])
    check("findings 保留多条", len(multi["findings"]) >= 2, str(len(multi["findings"])))

    # 每条 finding 都有 basis
    check("所有 finding 带 basis", all(f.get("basis") for f in multi["findings"]))

    # ---------- 2) parse_swap ----------
    check("parse_swap 无 swap -> 0", parse_swap("SwapTotal: 1024000 kB\nSwapFree: 1024000 kB") == 0.0)
    check("parse_swap 用了 100MB", parse_swap("SwapTotal: 1024000 kB\nSwapFree: 922400 kB") == 99)
    check("parse_swap 空输入 -> 0", parse_swap("") == 0.0)

    # ---------- 3) 接口下发 explain ----------
    tdir = tempfile.mkdtemp(prefix="_dc_explain_")
    tmp = os.path.join(tdir, "config.json")
    cfg = {"servers": [{"id": "s1", "name": "测试机", "ip": "127.0.0.1", "sshPort": 22,
                        "sshUser": "u", "sshKey": "k", "cpu": 2, "ram": 2, "disk": "20G",
                        "region": "test", "status": "online", "provider": "t", "providerHue": 200,
                        "tools": [], "projects": [], "expiry": ""}], "projects": []}
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    orig = A.CONFIG_PATH
    A.CONFIG_PATH = Path(tmp)
    # monkeypatch 采集：不真的 SSH
    orig_monitor = A._monitor_one
    A._monitor_one = lambda s: {"status": "ok", "cpu_percent": 13, "mem_percent": 67,
                                "disk_percent": 59, "iowait_percent": 8.6, "steal_percent": 0,
                                "load1": 0.08, "cpu_cores": 2, "swap_used_mb": 0}
    from fastapi.testclient import TestClient
    tc = TestClient(A.app)
    try:
        r1 = tc.get("/api/monitor/s1")
        check("单台接口 200", r1.status_code == 200, str(r1.status_code))
        d1 = r1.json()
        check("单台接口下发 explain", "explain" in d1 and d1["explain"]["level"] == "info", str(d1.get("explain")))
        check("单台接口下发 swap_used_mb", d1.get("swap_used_mb") == 0)

        r2 = tc.get("/api/monitor-all")
        check("批量接口 200", r2.status_code == 200, str(r2.status_code))
        d2 = r2.json()
        check("批量接口下发 explain", "explain" in d2["servers"]["s1"], str(d2["servers"]["s1"].keys()))
    finally:
        A.CONFIG_PATH = orig
        A._monitor_one = orig_monitor

    # ---------- 4) 前端接入点 ----------
    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    check("前端有 explainChipHTML", "function explainChipHTML" in html)
    check("环形卡插入摘要", "explainChipHTML(d.explain,'dm-'+s.id)" in html)
    check("列表行插入摘要", "grid-column:1/-1" in html and "explainChipHTML(d.explain" in html)
    check("局部更新摘要", "explainChipUpdate('dm-'+id,d.explain)" in html)
    check("详情弹窗 basis 区", 'id="mon-explain"' in html and "function renderMonExplain" in html)
    check("详情轮询填充 explain", "renderMonExplain(d.explain)" in html)
    check("颜色走 CSS 变量", ".explain-chip.ex-warn{background:var(--amber-muted)" in html)
    check("有 EXPLAIN_LABEL", "const EXPLAIN_LABEL" in html)
    # 真机截图发现的 bug：首屏 state._mon 为空时若 explainChipHTML 返回空串，
    # DOM 里没有占位节点，后续 updateDashMonDOM 就找不到 id 更新 → 摘要永远不显示。
    check("首屏无数据也留占位节点",
          'if(!ex||!ex.level) return `<div class="explain-chip ex-ok" id="explain-' in html)
    pkg = json.loads(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8").read())
    _ver = str(pkg.get("version") or "")
    check("APP_VERSION 与 package.json 一致", f"const APP_VERSION = '{_ver}';" in html, _ver)
    check("级别徽章可辨（边框）", "border:1px solid currentColor" in html)
    check("package 版本号为三段式", _ver.count(".") == 2 and all(p.isdigit() for p in _ver.split(".")), _ver)

    ok_n = sum(1 for o, _ in results if o)
    print("\n".join(f"{'PASS' if o else 'FAIL'}  {m}" for o, m in results))
    print(f"\n合计 {len(results)} 项，通过 {ok_n} 项，失败 {len(results) - ok_n} 项")
    return 0 if ok_n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
