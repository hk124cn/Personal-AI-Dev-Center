# -*- coding: utf-8 -*-
"""页面不再用缓存里的旧版 + 历史接口带齐画结果要的字段（v1.4.39）。

起因（2026-12-12 真实事故）：后端换成 v1.4.38 重启后，窗口没向后端要页面（日志里一条 GET / 都没有），
Chromium 按 Last-Modified 估的保质期，直接用了缓存里 v1.4.37 的页面 —— 新功能全没生效。

覆盖：
  · GET / 带 Cache-Control: no-cache（还带 ETag），每次打开都会先问后端
  · /manifest.webmanifest 同样 no-cache
  · electron/main.js 加载页面时带 pragma: no-cache（升级前缓存的旧页面不带上面那个头，靠它绕过去）
  · /api/bench/{id}/history 每条带 preflight / notes / agents，分段带 elapsed_sec
    （进度流断了以后，前端拿最新一条直接画结果，要和收到 done 时画的一样全）
临时用户目录 + 假配置（bench_fake_ssh.prepare_fake_env），不读写真实配置，不连任何服务器。

    python tools/test_page_cache.py
"""
import io
import json
import os
import re
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from bench_fake_ssh import prepare_fake_env  # noqa: E402

TMP = prepare_fake_env()          # 必须在 import backend 之前：后端 import 时就定下配置 / 数据目录

results = []


def check(name, cond, extra=""):
    results.append(bool(cond))
    print("  %-5s %s%s" % ("PASS" if cond else "FAIL", name, ("  <- " + str(extra)) if extra and not cond else ""))


def main():
    from fastapi.testclient import TestClient
    from backend import app as A

    tc = TestClient(A.app)

    # ---- 1) 页面 ----
    r = tc.get("/")
    cc = r.headers.get("cache-control", "")
    check("GET / 200 且是 HTML", r.status_code == 200 and "text/html" in r.headers.get("content-type", ""),
          "%s %s" % (r.status_code, r.headers.get("content-type")))
    check("GET / 带 Cache-Control: no-cache", "no-cache" in cc, cc or "(没有)")
    check("GET / 还带 ETag（以后能做 304）", bool(r.headers.get("etag")))
    check("页面不是从缓存里拿旧的：版本号和 package.json 一致",
          re.search(r"const APP_VERSION\s*=\s*'([^']+)'", r.text).group(1)
          == json.load(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8"))["version"])

    r = tc.get("/manifest.webmanifest")
    check("manifest 也 no-cache", r.status_code == 200 and "no-cache" in r.headers.get("cache-control", ""),
          r.headers.get("cache-control"))

    # ---- 2) Electron 加载页面强制重新取 ----
    main_js = io.open(os.path.join(ROOT, "electron", "main.js"), encoding="utf-8").read()
    loads = re.findall(r"mainWindow\.loadURL\(([^)]*)\)", main_js)
    check("main.js 只有一处 loadURL（都要带 no-cache）", len(loads) == 1, loads)
    check("main.js 加载页面带 pragma: no-cache",
          bool(loads) and re.search(r"BACKEND_URL\s*,\s*\{\s*extraHeaders:\s*'pragma: no-cache\\n'\s*\}", loads[0]),
          loads[:1])

    # ---- 3) 历史接口带齐画结果要的字段 ----
    bdir = os.path.join(os.environ["DEV_CENTER_DATA_DIR"], "benchmarks")
    os.makedirs(bdir, exist_ok=True)
    now = time.time()
    payload = {
        "server_id": "fake-big", "profile": "full", "low_priority": True, "status": "complete",
        "collected_at": now, "saved_at": now,
        "raw": {"cpu_cores": 2, "virt_type": "kvm"}, "yabs": None, "latency_groups": {},
        "segments": [
            {"key": "base", "label": "基础体检", "status": "ok", "reason": None, "elapsed_sec": 77.9},
            {"key": "yabs_net", "label": "带宽压测", "status": "skipped", "reason": "低优先级模式不压带宽"},
        ],
        "preflight": {"mem_avail_mb": 334, "cores": 2, "arch": "x86_64"},
        "notes": ["测试备注"],
        "agents": {"enabled": False, "applies": True, "pending": False, "detected": [], "paused": [], "resumed": []},
    }
    fn = "fake-big_%s-000.json" % time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    with io.open(os.path.join(bdir, fn), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)

    r = tc.get("/api/bench/fake-big/history?limit=1")
    h = r.json() if r.status_code == 200 else {}
    it = (h.get("items") or [{}])[0]
    check("历史接口 200、这台没在跑", r.status_code == 200 and h.get("running") is None, r.status_code)
    check("历史每条带 preflight", (it.get("preflight") or {}).get("mem_avail_mb") == 334, it.get("preflight"))
    check("历史每条带 notes", it.get("notes") == ["测试备注"], it.get("notes"))
    check("历史每条带 agents（常驻助手恢复了没有）", (it.get("agents") or {}).get("pending") is False, it.get("agents"))
    segs = {s.get("key"): s for s in it.get("segments") or []}
    check("分段带用时 elapsed_sec", (segs.get("base") or {}).get("elapsed_sec") == 77.9, segs.get("base"))
    check("跳过的段照旧带原因", (segs.get("yabs_net") or {}).get("reason") == "低优先级模式不压带宽", segs.get("yabs_net"))
    check("saved_at / collected_at 都在（前端靠它认出刚跑完的那条）",
          abs((it.get("saved_at") or 0) - now) < 5 and abs((it.get("collected_at") or 0) - now) < 5)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        print("  FAIL  测试本身出错：%s: %s" % (type(e).__name__, e))
        results.append(False)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    ok = sum(results)
    print("\n结果: %d/%d 通过" % (ok, len(results)))
    sys.exit(0 if results and ok == len(results) else 1)
