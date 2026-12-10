# -*- coding: utf-8 -*-
"""跑分执行器回归测试（v1.4.37 分段跑分）—— 全部用假 SSH（tools/bench_fake_ssh.py），不连任何服务器。

覆盖那些「硬件不够就跑不完」的场景：
  · plan_segments：内存 / 磁盘 / 架构 / 工具 / 低优先级 → 哪些段跳过，原因写清楚
  · run_benchmark：分段执行、YABS 参数、ip_info 只查一次、每段存一次盘、
    部分完成、取消（远端进程组要杀、测试目录要删）、SSH 中途断开、YABS 下载失败、
    测试目录真实路径（带 SSH 用户名）不进结果
  · 生成的远端脚本能过 sh / bash 语法检查（找得到 Git Bash 时）
  · 后端接口：同一台不能同时跑两次（409）/ 取消 / 历史里的状态（部分完成、已取消、中断）/
    对比页按维度合并 / 落盘文件里没有测试目录、地址、私钥路径

真实 Linux 上的端到端验证（预检脚本、gzip 粗测、timeout 进程组取消）见 docs/bench-guide.md §8。

用法：python tools/test_bench_runner.py
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from bench_fake_ssh import FakeSSH, scenario, prepare_fake_env, install_fake_ssh  # noqa: E402
from backend import bench as B  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), "%s%s" % (name, (" -> " + str(extra)) if extra else "")))


def st(plan):
    return {s["key"]: (s["status"], s.get("reason") or "") for s in plan}


# --------------------------------------------------------------------------
# 1. 预检 → 排段
# --------------------------------------------------------------------------
def pre_of(**over):
    return B._preflight(FakeSSH(scenario(**over)))


def test_plan():
    p = pre_of()
    check("预检解析：架构 / 核数 / 工具", p["arch"] == "x86_64" and p["cores"] == 4
          and p["has"]["gzip"] and not p["has"]["fio"], p["has"])
    pub = B.public_preflight(p)
    check("对外的预检信息里测试目录只写种类，不写真实路径",
          pub.get("work_dir") == "/var/tmp" and "devcenter_bench" not in json.dumps(pub), pub.get("work_dir"))

    s = st(B.plan_segments("quick", True, p))
    check("quick 只有基础体检", list(s) == ["base"], s)
    s = st(B.plan_segments("standard", False, p))
    check("standard 全速：四段都排上",
          [k for k, (v, _) in s.items() if v == "pending"] == ["base", "yabs_disk", "yabs_net", "yabs_cpu"], s)
    s = st(B.plan_segments("standard", True, p))
    check("低优先级跳过 iperf3 并写明原因", s["yabs_net"][0] == "skipped" and "低优先级" in s["yabs_net"][1],
          s["yabs_net"])
    s = st(B.plan_segments("full", True, p))
    check("full + 低优先级也不跑 iperf3（和文档一致）", s["yabs_net"][0] == "skipped", s["yabs_net"])
    check("full 多一段路由 / IP 质量", s.get("extra", ("",))[0] == "pending", s.get("extra"))

    small = pre_of(mem_avail_kib=600 * 1024)
    s = st(B.plan_segments("standard", False, small))
    check("可用内存 600 MB → Geekbench 跳过，原因写出 1536 MB",
          s["yabs_cpu"][0] == "skipped" and "1536" in s["yabs_cpu"][1], s["yabs_cpu"])
    check("可用内存 600 MB → fio 照跑", s["yabs_disk"][0] == "pending", s["yabs_disk"])
    s = st(B.plan_segments("standard", False, small, limits={"geekbench_min_avail_mb": 512}))
    check("bench_preflight 配置能放宽门槛", s["yabs_cpu"][0] == "pending", s["yabs_cpu"])

    s = st(B.plan_segments("standard", False, pre_of(mem_avail_kib=200 * 1024)))
    check("可用内存 200 MB → fio 也跳过", s["yabs_disk"][0] == "skipped" and "256" in s["yabs_disk"][1],
          s["yabs_disk"])
    s = st(B.plan_segments("standard", False, pre_of(arch="armv7l")))
    check("32 位 ARM 不跑 Geekbench", s["yabs_cpu"][0] == "skipped" and "armv7l" in s["yabs_cpu"][1],
          s["yabs_cpu"])
    s = st(B.plan_segments("standard", False, pre_of(work_free_kib=2 * 1024 * 1024)))
    check("x86 只剩 2 GB → fio 跳过", s["yabs_disk"][0] == "skipped" and "2.0 GB" in s["yabs_disk"][1],
          s["yabs_disk"])
    s = st(B.plan_segments("standard", False, pre_of(arch="aarch64", work_free_kib=2 * 1024 * 1024)))
    check("ARM 只剩 2 GB → fio 照跑（ARM 测试文件小）", s["yabs_disk"][0] == "pending", s["yabs_disk"])
    s = st(B.plan_segments("standard", False, pre_of(work_fs="tmpfs")))
    check("测试目录在内存盘 → fio 跳过", s["yabs_disk"][0] == "skipped" and "内存盘" in s["yabs_disk"][1],
          s["yabs_disk"])
    s = st(B.plan_segments("standard", False, pre_of(no_workdir=True)))
    check("没有可写目录 → YABS 三段都跳过",
          all(s[k][0] == "skipped" for k in ("yabs_disk", "yabs_net", "yabs_cpu")), s)
    s = st(B.plan_segments("standard", False, pre_of(has={"timeout": 0})))
    check("缺 timeout → YABS 跳过（没有它就取消不干净）",
          s["yabs_disk"][0] == "skipped" and "timeout" in s["yabs_disk"][1], s["yabs_disk"])
    s = st(B.plan_segments("standard", False, pre_of(has={"curl": 0, "wget": 0})))
    check("curl / wget 都没有 → YABS 跳过", "curl / wget" in s["yabs_cpu"][1], s["yabs_cpu"])


# --------------------------------------------------------------------------
# 2. 执行
# --------------------------------------------------------------------------
def run(sc=None, profile="standard", low=False, cancel_on=None, **kw):
    c = FakeSSH(scenario(**(sc or {})))
    events, cps, out = [], [], {}
    ev = threading.Event()

    def go():
        try:
            out["res"] = B.run_benchmark({"id": "t1", "name": "测试机"}, profile=profile, low_priority=low,
                                         progress_cb=events.append, cancel_event=ev,
                                         checkpoint_cb=lambda r: cps.append(json.loads(json.dumps(r))),
                                         connect=lambda s: c, **kw)
        except Exception as e:      # noqa: BLE001
            out["exc"] = e

    t0 = time.time()
    th = threading.Thread(target=go, daemon=True)
    th.start()
    if cancel_on:
        deadline = time.time() + 10
        while time.time() < deadline and c.hanging != cancel_on:
            time.sleep(0.05)
        time.sleep(0.3)
        ev.set()
    th.join(30)
    return {"c": c, "res": out.get("res"), "exc": out.get("exc"), "events": events, "cps": cps,
            "took": time.time() - t0}


def segst(res):
    return {s["key"]: s["status"] for s in (res or {}).get("segments") or []}


def seg_cmd(c, key):
    for k, d in c.calls:
        if k == "seg" and d["key"] == key:
            return d["cmd"]
    return ""


def test_quick():
    r = run(profile="quick", low=True)
    res, c = r["res"], r["c"]
    check("quick 完成", res and res["status"] == "complete", res and res.get("status"))
    check("quick 有 CPU 粗测", (res or {}).get("raw", {}).get("cpu_light_single_mbps") is not None)
    check("quick 不下载 YABS", "ensure_yabs" not in c.kinds(), c.kinds())
    check("结束后杀残留 + 删测试目录（带上目录）", c.killed == [c.workdir], c.killed)
    check("结束后断开 SSH", c.closed)
    check("结果里没有测试目录真实路径", "devcenter_bench" not in json.dumps(res, ensure_ascii=False))
    check("进度事件带 segments 清单", any(e.get("segments") for e in r["events"]))
    check("quick 存了一次盘", len(r["cps"]) == 1, len(r["cps"]))

    r = run(sc={"has": {"gzip": 0}}, profile="quick", low=True)
    res = r["res"]
    check("没有 gzip → CPU 粗测跳过并记一条说明",
          res["raw"].get("cpu_light_single_mbps") is None and any("CPU 粗测跳过" in n for n in res["notes"]),
          res["notes"])
    check("没有 gzip 时基础体检里的粗测被关掉", 'if [ "0" = "1" ] && [ -n "$WD" ]; then' in r["c"].quick_script)
    r = run(sc={"work_fs": "tmpfs"}, profile="quick", low=True)
    check("测试目录在内存盘 → dd 跳过", any("磁盘 dd 跳过" in n for n in r["res"]["notes"]), r["res"]["notes"])


def test_standard():
    r = run(profile="standard", low=False)
    res, c = r["res"], r["c"]
    check("standard 全速：四段都 ok", segst(res) == {"base": "ok", "yabs_disk": "ok", "yabs_net": "ok",
                                                     "yabs_cpu": "ok"}, segst(res))
    check("YABS 只下载一次", c.kinds().count("ensure_yabs") == 1, c.kinds())
    d, n, g = seg_cmd(c, "yabs_disk"), seg_cmd(c, "yabs_net"), seg_cmd(c, "yabs_cpu")
    check("磁盘段参数 -i -g（不跑 iperf / Geekbench），第一段查 ip_info",
          "yabs.sh -i -g -w" in d and " -n " not in d.split("yabs.sh", 1)[1], d[-120:])
    check("带宽段参数 -f -g -n", "yabs.sh -f -g -n -w" in n, n[-120:])
    check("CPU 段参数 -f -i -n", "yabs.sh -f -i -n -w" in g, g[-120:])
    check("全速模式不加 nice", "nice" not in d)
    check("每段都套了 timeout + 进程号文件（取消得掉）", "timeout -k 15 900" in d and "/.pid" in d, d[:160])
    y = res.get("yabs") or {}
    check("三块 YABS 结果都合进来了", bool(y.get("fio") and y.get("iperf") and y.get("geekbench")), list(y))
    check("ip_info 合进来了", bool(y.get("ip_info")))
    check("每段跑完都存了一次盘（4 次）", len(r["cps"]) == 4, len(r["cps"]))
    check("存盘时后面的段还是 pending（中途出事也知道停在哪）",
          [s["status"] for s in r["cps"][0]["segments"]] == ["ok", "pending", "pending", "pending"],
          [s["status"] for s in r["cps"][0]["segments"]])
    check("YABS 版本记下了", (res.get("yabs_version") or y.get("version")) == "v2026-fake",
          res.get("yabs_version"))

    r = run(profile="standard", low=True)
    d = seg_cmd(r["c"], "yabs_disk")
    check("低优先级：nice + ionice", "nice -n 19 ionice -c 3" in d, d[:200])
    check("低优先级：带宽段跳过、没有执行", segst(r["res"])["yabs_net"] == "skipped" and not seg_cmd(r["c"], "yabs_net"))
    check("跳过不算失败：整体 complete", r["res"]["status"] == "complete", r["res"]["status"])


def test_partial():
    r = run(sc={"fail": ("yabs_cpu",)}, profile="standard", low=False)
    res = r["res"]
    seg = {s["key"]: s for s in res["segments"]}
    check("Geekbench 没出结果 → 这段 failed", seg["yabs_cpu"]["status"] == "failed", seg["yabs_cpu"])
    check("失败原因摘自 YABS 输出", "Geekbench" in (seg["yabs_cpu"].get("reason") or ""), seg["yabs_cpu"].get("reason"))
    check("整体 partial，前面的成绩都在", res["status"] == "partial" and (res.get("yabs") or {}).get("fio"))

    r = run(sc={"yabs_missing": True}, profile="standard", low=True)
    seg = {s["key"]: s for s in r["res"]["segments"]}
    check("YABS 下载失败 → YABS 段 failed，基础体检照样有",
          seg["yabs_disk"]["status"] == "failed" and seg["base"]["status"] == "ok"
          and "下载 YABS" in (seg["yabs_disk"].get("reason") or ""), seg["yabs_disk"])
    check("YABS 下载失败 → 整体 partial", r["res"]["status"] == "partial")

    r = run(sc={"drop_after": "base"}, profile="standard", low=False)
    seg = {s["key"]: s for s in r["res"]["segments"]}
    check("SSH 中途断开 → 后面的段 failed 并说明", all(seg[k]["status"] == "failed" and "SSH" in (seg[k].get("reason") or "")
                                                   for k in ("yabs_disk", "yabs_net", "yabs_cpu")),
          {k: (v["status"], v.get("reason")) for k, v in seg.items()})
    check("SSH 中途断开 → 整体 partial（基础体检的成绩保住了）", r["res"]["status"] == "partial")


def test_cancel():
    r = run(sc={"hang": ("yabs_disk",)}, profile="standard", low=True, cancel_on="yabs_disk")
    res, c = r["res"], r["c"]
    check("取消：返回 cancelled，基础体检成绩保留", res and res["status"] == "cancelled"
          and res["raw"].get("cpu_model"), res and res.get("status"))
    check("取消：卡住的段和后面的段标 cancelled",
          segst(res) == {"base": "ok", "yabs_disk": "cancelled", "yabs_net": "skipped", "yabs_cpu": "cancelled"},
          segst(res))
    check("取消：很快返回（不用等那段超时）", r["took"] < 5, round(r["took"], 2))
    check("取消：杀了远端进程组并删了测试目录", c.killed == [c.workdir], c.killed)
    check("取消：卡住那段之后没有再执行别的段", seg_cmd(c, "yabs_cpu") == "")

    r = run(sc={"hang": ("base",)}, profile="standard", low=True, cancel_on="base")
    check("一段都没测完就取消 → 抛 BenchCancelled", isinstance(r["exc"], B.BenchCancelled), repr(r["exc"]))
    check("一段都没测完就取消 → 也清理了", r["c"].killed == [r["c"].workdir], r["c"].killed)


# --------------------------------------------------------------------------
# 3. 远端脚本语法
# --------------------------------------------------------------------------
def _git_bash():
    for c in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
        if os.path.exists(c):
            return c
    w = shutil.which("bash")
    # Windows 自带的 System32\bash.exe 是 WSL 启动器，不拿它做语法检查
    if w and "system32" not in w.lower():
        return w
    return None


def test_script_syntax():
    bash = _git_bash()
    if not bash:
        print("  （跳过脚本语法检查：找不到 bash）")
        return
    tmp = tempfile.mkdtemp(prefix="bench_sh_")
    try:
        scripts = {
            "preflight.sh": ("sh", B.PREFLIGHT_SCRIPT),
            "kill.sh": ("sh", B.KILL_CLEAN_SCRIPT),
            "quick.sh": ("bash", B._build_quick_script("/var/tmp/.devcenter_bench.x")),
            "quick_nocpu.sh": ("bash", B._build_quick_script("", cpu_ok=False, dd_ok=False)),
        }
        for name, (shell, text) in scripts.items():
            left = re.findall(r"__[A-Z][A-Z_]*__", text)
            check("%s 没有残留占位符" % name, not left, left)
            p = os.path.join(tmp, name)
            with io.open(p, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            # Git Bash 的 sh 也是 bash（posix 模式），够抓括号 / 引号 / if-fi 不配对
            args = [bash, "--posix", "-n", p] if shell == "sh" else [bash, "-n", p]
            rr = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
            check("%s 语法检查（%s -n）" % (name, shell), rr.returncode == 0, (rr.stderr or "")[:200])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------
# 4. 后端接口（临时目录里的假配置 + 假 SSH，起真的 uvicorn）
# --------------------------------------------------------------------------
def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class SSE(object):
    def __init__(self, url):
        self.events = []
        self.error = None
        self.th = threading.Thread(target=self._go, args=(url,), daemon=True)
        self.th.start()

    def _go(self, url):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="POST"), timeout=60) as resp:
                for line in resp:
                    line = line.decode("utf-8", "replace").strip()
                    if line.startswith("data: "):
                        self.events.append(json.loads(line[6:]))
        except urllib.error.HTTPError as e:
            self.error = e.code
        except Exception as e:      # noqa: BLE001
            self.error = repr(e)

    def last(self):
        ev = [e for e in self.events if e.get("phase") != "heartbeat"]
        return ev[-1] if ev else {}


def _get(base, path):
    with urllib.request.urlopen(base + path, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def _post(base, path):
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, method="POST"), timeout=20) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def test_app():
    tmp = prepare_fake_env()
    try:
        from backend import common_paths as CP
        check("假配置生效（不会读到用户的 config.json）", str(CP.CONFIG_PATH).startswith(tmp), CP.CONFIG_PATH)
        from backend import app as APP
        import uvicorn
        install_fake_ssh(scenarios={
            "fake-big": {}, "fake-small": {"mem_avail_kib": 600 * 1024},
            "fake-gbfail": {"fail": ("yabs_cpu",)}, "fake-hang": {"hang": ("yabs_disk",)},
        })
        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(APP.app, host="127.0.0.1", port=port, log_level="warning"))
        threading.Thread(target=server.run, daemon=True).start()
        base = "http://127.0.0.1:%d" % port
        for _ in range(60):
            try:
                _get(base, "/api/bench/compare")
                break
            except Exception:
                time.sleep(0.25)

        # ---- 取消 + 409 ----
        s = SSE(base + "/api/bench/fake-hang?profile=standard&low_priority=true")
        deadline = time.time() + 10
        h = {}
        while time.time() < deadline:
            h = _get(base, "/api/bench/fake-hang/history")
            if h.get("running") and "磁盘" in (h["running"].get("message") or ""):
                break
            time.sleep(0.1)
        check("历史接口报告「正在跑」", bool(h.get("running")), h.get("running"))
        check("正在跑的那次在历史里是 running（不是中断）",
              h.get("items") and h["items"][0]["status"] == "running", [i["status"] for i in h.get("items") or []])
        code, body = _post(base, "/api/bench/fake-hang?profile=quick")
        check("同一台正在跑时再跑 → 409", code == 409 and "正在跑分" in body, (code, body[:80]))
        code, body = _post(base, "/api/bench/fake-hang/cancel")
        check("取消接口 ok", code == 200 and json.loads(body).get("ok"), body[:120])
        s.th.join(15)
        last = s.last()
        check("取消后流里最后是 done + cancelled", last.get("phase") == "done" and last.get("status") == "cancelled",
              (last.get("phase"), last.get("status"), last.get("message")))
        h = _get(base, "/api/bench/fake-hang/history")
        check("取消后历史：已取消、不再 running", h["items"][0]["status"] == "cancelled" and not h.get("running"),
              (h["items"][0]["status"], h.get("running")))
        code, body = _post(base, "/api/bench/fake-hang/cancel")
        check("没在跑时取消 → ok=false", code == 200 and not json.loads(body).get("ok"))

        # ---- 部分完成 ----
        s = SSE(base + "/api/bench/fake-gbfail?profile=standard&low_priority=false")
        s.th.join(20)
        last = s.last()
        check("Geekbench 失败 → done + partial", last.get("phase") == "done" and last.get("status") == "partial",
              (last.get("phase"), last.get("status")))
        h = _get(base, "/api/bench/fake-gbfail/history")
        segs = {x["key"]: x for x in h["items"][0]["segments"]}
        check("历史里带每段状态和原因", segs.get("yabs_cpu", {}).get("status") == "failed"
              and "Geekbench" in (segs["yabs_cpu"].get("reason") or ""), segs.get("yabs_cpu"))

        # ---- 面板中途被关：文件停在 running ----
        B.save_result(os.environ["DEV_CENTER_DATA_DIR"], "fake-small",
                      {"server_id": "fake-small", "profile": "standard", "status": "running",
                       "collected_at": time.time(), "raw": {"cpu_cores": 1},
                       "segments": [{"key": "base", "status": "ok"}, {"key": "yabs_disk", "status": "running"}]})
        h = _get(base, "/api/bench/fake-small/history")
        check("没有线程在跑的 running 文件 → 显示中断", h["items"][0]["status"] == "interrupted",
              h["items"][0]["status"])

        # ---- 对比：quick 不盖掉 Geekbench ----
        s = SSE(base + "/api/bench/fake-big?profile=standard&low_priority=false")
        s.th.join(20)
        s = SSE(base + "/api/bench/fake-big?profile=quick&low_priority=true")
        s.th.join(20)
        check("fake-big 两次都跑完", s.last().get("status") == "complete", s.last().get("status"))
        cmp_rows = {r["server_id"]: r for r in _get(base, "/api/bench/compare")["rows"]}
        row = cmp_rows.get("fake-big") or {}
        cpu_src = [x.get("what") for x in (row.get("dim_sources") or {}).get("cpu") or []]
        net_src = [x.get("profile") for x in (row.get("dim_sources") or {}).get("network") or []]
        check("对比：CPU 仍取 standard 的 Geekbench", cpu_src == ["Geekbench 6"], cpu_src)
        check("对比：网络取的是 standard 的 iperf3（比下载测速准）", "standard" in net_src, row.get("dim_sources"))
        check("对比：合并了 2 次", row.get("runs") == 2, row.get("runs"))
        cpu_dim = ((row.get("score") or {}).get("dimensions") or {}).get("cpu") or {}
        check("对比：CPU 维度不是粗测", cpu_dim.get("score") is not None and not cpu_dim.get("provisional"),
              cpu_dim.get("score"))
        hang_row = cmp_rows.get("fake-hang") or {}
        cpu_dim = ((hang_row.get("score") or {}).get("dimensions") or {}).get("cpu") or {}
        check("对比：只有粗测的机器 CPU 标 provisional", cpu_dim.get("provisional") is True, cpu_dim)

        # ---- 落盘文件里不该有的东西 ----
        bdir = os.path.join(os.environ["DEV_CENTER_DATA_DIR"], "benchmarks")
        blob = ""
        for fn in os.listdir(bdir):
            blob += io.open(os.path.join(bdir, fn), encoding="utf-8").read()
        check("落盘文件里没有测试目录真实路径", ".devcenter_bench." not in blob)
        check("落盘文件里没有服务器地址", "192.0.2." not in blob)
        check("落盘文件里没有私钥路径", "__padc_fake_key" not in blob)
        server.should_exit = True
        time.sleep(0.5)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_plan()
    test_quick()
    test_standard()
    test_partial()
    test_cancel()
    test_script_syntax()
    test_app()
    for ok, msg in results:
        print("%s  %s" % ("PASS" if ok else "FAIL", msg))
    bad = [m for ok, m in results if not ok]
    print("----")
    print("合计 %d 项，失败 %d 项" % (len(results), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
