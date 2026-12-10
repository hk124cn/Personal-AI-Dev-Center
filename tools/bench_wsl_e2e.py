# -*- coding: utf-8 -*-
"""分段跑分的**真 Linux** 端到端验证：在本机 WSL 里真跑 bench.run_benchmark（wsl.exe 冒充 SSH）。

为什么要它：tools/test_bench_runner.py 用的是假 SSH，只能验证 Python 这一侧的编排；
远端那几段 shell（预检挑目录、gzip CPU 粗测、dd、timeout 进程组、取消时杀整组 + 删目录）
只有在真 Linux 上跑一遍才知道对不对。改了 bench.py 里任何一段远端脚本，都手动跑一次这个。

不碰任何真实服务器、不访问外网：
  · YABS 换成本地假脚本（file:// 下载），支持 -f/-i/-g/-n/-w，可以让 fio 卡住、Geekbench 失败
  · 延迟目标指向 127.0.0.1，下载测速用 file:// 读一个 25MB 的本地文件

前提：装了 WSL，并且有一个带 bash / coreutils / gzip 的发行版（默认 Ubuntu-24.04）。
用法：
    backend/build_venv/Scripts/python.exe tools/bench_wsl_e2e.py            # 全部（约 2 分钟）
    backend/build_venv/Scripts/python.exe tools/bench_wsl_e2e.py cancel     # 只测取消
    set BENCH_WSL_DISTRO=Debian   # 换发行版
不在 run_checks 里（依赖 WSL，且要跑一两分钟）。
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from backend import bench as B  # noqa: E402

DISTRO = os.environ.get("BENCH_WSL_DISTRO") or "Ubuntu-24.04"


def to_wsl_path(p):
    p = os.path.abspath(p)
    if len(p) > 1 and p[1] == ":":
        return "/mnt/%s%s" % (p[0].lower(), p[2:].replace("\\", "/"))
    return p


def wsl(cmd, timeout=120):
    # ⚠️ wsl.exe 会把 -- 后面的参数再交给一层 shell，命令里的 $变量 会被提前展开成空 →
    #    一律 base64 包一层，里面再解码执行
    b = base64.b64encode(cmd.encode()).decode()
    r = subprocess.run(["wsl.exe", "-d", DISTRO, "--", "bash", "-c", "echo %s|base64 -d|bash" % b],
                       capture_output=True, timeout=timeout)
    return r.stdout.decode("utf-8", "replace").replace("\r", "")


class Chan(object):
    """把一个 wsl.exe 子进程包成 paramiko Channel 的样子（只实现 bench._run 用到的方法）。"""

    def __init__(self, proc):
        self.p = proc
        self.out, self.err = bytearray(), bytearray()
        self.lock = threading.Lock()
        self.closed = False
        self.t1 = threading.Thread(target=self._pump, args=(proc.stdout, self.out), daemon=True)
        self.t2 = threading.Thread(target=self._pump, args=(proc.stderr, self.err), daemon=True)
        self.t1.start()
        self.t2.start()

    def _pump(self, f, buf):
        while True:
            try:
                d = f.read1(65536) if hasattr(f, "read1") else f.read(65536)
            except (ValueError, OSError):
                break
            if not d:
                break
            with self.lock:
                buf.extend(d)

    def shutdown_write(self):
        pass

    def recv_ready(self):
        with self.lock:
            return len(self.out) > 0

    def recv_stderr_ready(self):
        with self.lock:
            return len(self.err) > 0

    def recv(self, n):
        with self.lock:
            d = bytes(self.out[:n])
            del self.out[:n]
            return d

    def recv_stderr(self, n):
        with self.lock:
            d = bytes(self.err[:n])
            del self.err[:n]
            return d

    def exit_status_ready(self):
        return self.p.poll() is not None and not self.t1.is_alive() and not self.t2.is_alive()

    def recv_exit_status(self):
        return self.p.wait()

    def close(self):
        # 模拟「SSH 通道关了」：本地这头断开，远端进程不受影响（和真 SSH 一样，没有 pty 就没有 SIGHUP）。
        # 只标记关闭、不关管道：Windows 上关一个正被别的线程阻塞读的管道会卡住
        self.closed = True


class _Std(object):
    def __init__(self, ch):
        self.channel = ch


class _Transport(object):
    def is_active(self):
        return True


class WSLClient(object):
    def __init__(self):
        self.cmds = []

    def exec_command(self, cmd, timeout=None):
        self.cmds.append(cmd)
        wrapped = ("f=$(mktemp /tmp/.fakessh.XXXXXX); echo %s|base64 -d>\"$f\"; bash \"$f\"; rc=$?; "
                   "rm -f \"$f\"; exit $rc" % base64.b64encode(cmd.encode()).decode())
        outer = "echo %s|base64 -d|bash" % base64.b64encode(wrapped.encode()).decode()
        p = subprocess.Popen(["wsl.exe", "-d", DISTRO, "--", "bash", "-c", outer],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ch = Chan(p)
        return _Std(ch), _Std(ch), _Std(ch)

    def get_transport(self):
        return _Transport()

    def close(self):
        pass


# 假 YABS：认 -f/-d（不跑 fio）-i（不跑 iperf）-g（不跑 Geekbench）-n（不查 ip_info）-w（JSON 输出）
# 测试目录里放了 hang_fio → fio 那段卡 120 秒（测取消）；放了 fail_gb → Geekbench 失败（测部分完成）
FAKE_YABS = r'''#!/bin/bash
YABS_VERSION="v2026-fake"
SKIP_FIO=0; SKIP_IPERF=0; SKIP_GB=0; NO_NET=0; OUT=""
while getopts "fdighnr4569jw:s:" o; do
  case $o in f|d) SKIP_FIO=1;; i) SKIP_IPERF=1;; g) SKIP_GB=1;; n) NO_NET=1;; w) OUT=$OPTARG;; esac
done
echo "fake yabs args: $*"
J='{"version":"v2026-fake","os":{"distro":"Ubuntu 24.04","vm":"wsl"},"net":{"ipv4":true,"ipv6":false},"cpu":{"model":"Fake CPU","cores":8,"freq":"2000.000 MHz"},"mem":{"ram":16109176,"swap":4194304,"disk":1000000000}'
[ $NO_NET = 0 ] && J="$J,\"ip_info\":{\"isp\":\"FakeISP\",\"country\":\"Nowhere\"}"
if [ $SKIP_FIO = 0 ]; then
  if [ -f "$(dirname "$0")/hang_fio" ]; then
    sh -c 'sleep 120; echo done' fakefio &
    wait
  fi
  sleep 1
  J="$J,\"fio\":[{\"bs\":\"4k\",\"speed_r\":40000,\"iops_r\":10000,\"speed_w\":40000,\"iops_w\":10000,\"speed_rw\":80000,\"iops_rw\":20000},{\"bs\":\"1m\",\"speed_r\":900000,\"iops_r\":900,\"speed_w\":800000,\"iops_w\":800,\"speed_rw\":1700000,\"iops_rw\":1700}]"
fi
if [ $SKIP_IPERF = 0 ]; then J="$J,\"iperf\":[{\"mode\":\"IPv4\",\"provider\":\"Fake\",\"loc\":\"Nowhere\",\"send\":900.0,\"recv\":950.0,\"latency\":180.0}]"; fi
if [ $SKIP_GB = 0 ]; then
  if [ -f "$(dirname "$0")/fail_gb" ]; then echo "Geekbench test failed. Run manually to determine cause."; echo "Add at least 1GB of SWAP or use GB4 instead (pass -4 flag)."; else
  sleep 1; J="$J,\"geekbench\":[{\"version\":6,\"single\":1500,\"multi\":5200,\"url\":\"https://example.invalid/x\"}]"; fi
fi
J="$J}"
[ -n "$OUT" ] && echo "$J" > "$OUT"
echo "fake yabs done"
'''

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), name))
    print(("PASS " if cond else "FAIL ") + name + ((" -> " + str(extra)) if extra != "" else ""), flush=True)


def leftover_dirs():
    return wsl("ls -d /var/tmp/.devcenter_bench.* /tmp/.devcenter_bench.* 2>/dev/null | wc -l").strip()


def with_marker(marker):
    """下载完假 YABS 后在测试目录里放个标记文件（假 YABS 看 $(dirname $0)/<marker>）。"""
    orig = B._ensure_yabs

    def ensure(client, workdir, cancel_event=None):
        v = orig(client, workdir, cancel_event)
        B._run(client, "touch %s/%s" % (workdir, marker), timeout=30)
        return v
    return orig, ensure


def main():
    if not shutil.which("wsl.exe") or "ok" not in wsl("echo ok", timeout=60):
        print("跳过：没有 WSL 发行版 %s（用 BENCH_WSL_DISTRO 指定）" % DISTRO)
        return 0
    tmp = tempfile.mkdtemp(prefix="bench_wsl_")
    with open(os.path.join(tmp, "fake_yabs.sh"), "w", newline="\n") as fh:
        fh.write(FAKE_YABS)
    wsl("head -c 26214400 /dev/zero > /var/tmp/.bwprobe.bin")   # 25MB，给 file:// 下载测速用
    B.YABS_URL = "file://%s/fake_yabs.sh" % to_wsl_path(tmp)
    lat = [{"group": "domestic", "host": "127.0.0.1", "port": 9}]
    bw = [("local", "file:///var/tmp/.bwprobe.bin")]
    srv = {"id": "wsl", "name": "wsl"}
    only_cancel = len(sys.argv) > 1 and sys.argv[1] == "cancel"
    before = leftover_dirs()
    try:
        if not only_cancel:
            # ---------- 1. quick ----------
            ev = []
            t0 = time.time()
            r = B.run_benchmark(srv, profile="quick", low_priority=True, progress_cb=ev.append,
                                latency_targets=lat, bandwidth_targets=bw, connect=lambda s: WSLClient())
            raw = r["raw"]
            check("quick 完成", r["status"] == "complete", r["status"])
            check("quick 耗时 < 90 秒", time.time() - t0 < 90, round(time.time() - t0, 1))
            check("CPU 粗测单核有值", (raw.get("cpu_light_single_mbps") or 0) > 5, raw.get("cpu_light_single_mbps"))
            check("CPU 粗测全核 > 单核", (raw.get("cpu_light_multi_mbps") or 0) > (raw.get("cpu_light_single_mbps") or 0),
                  (raw.get("cpu_light_multi_mbps"), raw.get("cpu_light_threads"), raw.get("cpu_light_scaling")))
            check("dd 写速度有值", raw.get("disk_seq_write_mbps") is not None, raw.get("disk_seq_write_mbps"))
            check("dd 读速度有值", raw.get("disk_seq_read_mbps") is not None, raw.get("disk_seq_read_mbps"))
            check("下载测速走通（file://）", (r.get("bandwidth_detail") or {}).get("local") is not None,
                  r.get("bandwidth_detail"))
            check("窗口 steal 有值", raw.get("cpu_steal_window_pct") is not None, raw.get("cpu_steal_window_pct"))
            check("预检挑的测试目录是 /var/tmp", r["preflight"]["work_dir"] == "/var/tmp", r["preflight"]["work_dir"])
            check("结果里没有测试目录真实路径", ".devcenter_bench." not in json.dumps(r, ensure_ascii=False))
            check("进度事件带 segments", any(e.get("segments") for e in ev))
            check("quick 跑完测试目录删掉了", leftover_dirs() == before, (before, leftover_dirs()))

            # ---------- 2. standard 全速：四段都跑 ----------
            saves = []
            r = B.run_benchmark(srv, profile="standard", low_priority=False,
                                latency_targets=lat, bandwidth_targets=bw, connect=lambda s: WSLClient(),
                                checkpoint_cb=lambda res: saves.append([s["status"] for s in res["segments"]]))
            st = {s["key"]: s["status"] for s in r["segments"]}
            y = r.get("yabs") or {}
            check("standard 全速：四段都 ok", st == {"base": "ok", "yabs_disk": "ok", "yabs_net": "ok", "yabs_cpu": "ok"}, st)
            check("Geekbench / fio / iperf 都合进来了", bool(y.get("geekbench") and y.get("fio") and y.get("iperf")))
            check("ip_info 只在第一段查", (y.get("ip_info") or {}).get("isp") == "FakeISP")
            check("每段结束都存了一次盘（4 次）", len(saves) == 4, saves)
            check("YABS 版本记下了", r.get("yabs_version") == "v2026-fake", r.get("yabs_version"))

            # ---------- 3. 低优先级 + Geekbench 失败 → partial ----------
            orig, ensure = with_marker("fail_gb")
            B._ensure_yabs = ensure
            try:
                r = B.run_benchmark(srv, profile="standard", low_priority=True,
                                    latency_targets=lat, bandwidth_targets=bw, connect=lambda s: WSLClient())
            finally:
                B._ensure_yabs = orig
            st = {s["key"]: (s["status"], s.get("reason")) for s in r["segments"]}
            check("低优先级：iperf3 跳过", st["yabs_net"][0] == "skipped", st["yabs_net"])
            check("Geekbench 失败记成 failed，原因摘自 YABS 输出",
                  st["yabs_cpu"][0] == "failed" and "Geekbench" in (st["yabs_cpu"][1] or ""), st["yabs_cpu"])
            check("整体 partial，fio 的成绩还在", r["status"] == "partial" and (r.get("yabs") or {}).get("fio"), r["status"])

        # ---------- 4. 取消：fio 那段卡住，进去 8 秒后取消 ----------
        cancel = threading.Event()
        marks = {}

        def prog(d):
            if d.get("step") == "yabs_disk" and (d.get("message") or "").startswith("（") and "t" not in marks:
                marks["t"] = time.time()
                threading.Timer(8.0, cancel.set).start()
        orig, ensure = with_marker("hang_fio")
        B._ensure_yabs = ensure
        try:
            r = B.run_benchmark(srv, profile="standard", low_priority=True, progress_cb=prog, cancel_event=cancel,
                                latency_targets=lat, bandwidth_targets=bw, connect=lambda s: WSLClient())
        finally:
            B._ensure_yabs = orig
        took = time.time() - marks.get("t", time.time())
        alive = wsl("pgrep -f fakefio | wc -l").strip()
        st = {s["key"]: s["status"] for s in r["segments"]}
        check("取消后返回 cancelled，基础体检成绩保留", r["status"] == "cancelled" and st["base"] == "ok", (r["status"], st))
        check("卡住的段和后面的段标 cancelled", st["yabs_disk"] == "cancelled" and st["yabs_cpu"] == "cancelled", st)
        check("从卡住那段开始到返回 < 40 秒（不用等 fio 的 120 秒）", took < 40, round(took, 1))
        check("返回时远端进程组已经被杀（fakefio 不在了）", alive == "0", alive)
        check("取消后测试目录删掉了", leftover_dirs() == before, (before, leftover_dirs()))
    finally:
        wsl("rm -f /var/tmp/.bwprobe.bin")
        shutil.rmtree(tmp, ignore_errors=True)
    bad = [x for x in results if not x[0]]
    print("---- %d 项，失败 %d 项" % (len(results), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
