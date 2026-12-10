# -*- coding: utf-8 -*-
"""跑分测试用的假 SSH + 假面板后端（纯 Python，**不连任何真实服务器**）。

两个用处：
  1. FakeSSH：交给 bench.run_benchmark(connect=...)，或替换 bench._ssh_connect。
     它按命令的形状认出是哪一步（预检 / 基础体检 / 下载 YABS / YABS 某段 / 读结果 / 清理），
     回放写好的输出。可以让某段失败（测「部分完成」）、卡住（测取消）、断线。
  2. serve_fake_panel()：在临时目录里放一份假配置（虚构服务器、TEST-NET 文档地址），
     起一个真的后端，跑分走 FakeSSH。浏览器测试、手工看界面都用它 ——
     **不读用户的 config.json、不写用户的数据目录、不碰真实服务器**。

手工看界面：
    python tools/bench_fake_ssh.py --serve 8790
    然后浏览器打开 http://127.0.0.1:8790/ → 服务器 → 任意一台 → 跑分

真实 Linux 上的端到端验证（预检脚本、gzip 粗测、进程组取消）另见 docs/bench-guide.md §8。
"""
import base64
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ---------------------------------------------------------------------------
# 场景：一台假服务器长什么样、哪一段会出什么事
# ---------------------------------------------------------------------------
BASE_SCENARIO = {
    "arch": "x86_64",
    "cores": 4,
    "mem_total_kib": 8 * 1024 * 1024,
    "mem_avail_kib": 3600 * 1024,
    "swap_total_kib": 0,
    "swap_free_kib": 0,
    "has": {"bash": 1, "curl": 1, "wget": 1, "timeout": 1, "gzip": 1, "seq": 1,
            "fio": 0, "iperf3": 0},
    "ionice_ok": 1,
    "tmp_fs": "tmpfs",
    "work_kind": "/var/tmp",
    "work_fs": "ext4",
    "work_free_kib": 30 * 1024 * 1024,
    "no_workdir": False,
    "cpu_model": "Fake EPYC 7B13",
    "quick": {},                 # 覆盖基础体检输出里的某些键
    "fail": (),                  # 这些段 YABS 不给结果（测「部分完成」）
    "hang": (),                  # 这些段一直不结束，直到被取消（测取消）；可含 "base"
    "drop_after": None,          # 这一段跑完后 SSH 断开
    "yabs_missing": False,       # 下载 YABS 失败
    "delay": {"preflight": 0.0, "base": 0.0, "yabs": 0.0, "seg": 0.0, "other": 0.0},
}

QUICK_TEMPLATE = {
    "CPU_MODEL": None, "CPU_CORES": None, "CPU_FREQ_MHZ": "2450", "VIRT_TYPE": "kvm",
    "CPU_STEAL_PCT": "0.80",
    "MEM_TOTAL_KIB": None, "MEM_AVAIL_KIB": None, "SWAP_TOTAL_KIB": None,
    "CPU_LIGHT_BYTES": "18888896", "CPU_LIGHT_T1": "0.62", "CPU_LIGHT_T2": "0.60",
    "CPU_LIGHT_T3": "0.61", "CPU_LIGHT_MULTI_N": None, "CPU_LIGHT_MULTI_T": "0.70",
    "DISK_WRITE_MBPS": "420.5", "DISK_READ_MBPS": "1210.0",
    "LAT_D_alidns_MS": "32.1", "LAT_D_dnspod_MS": "30.5", "LAT_D_114dns_MS": "35.0",
    "LAT_I_cloudflare_MS": "160.2", "LAT_I_google_MS": "170.4",
    "BANDWIDTH_cloudflare_MBPS": "210.3", "BANDWIDTH_tele2_MBPS": "95.1",
    "CPU_STEAL_WINDOW_PCT": "0.40",
}
CPU_KEYS = ("CPU_LIGHT_BYTES", "CPU_LIGHT_T1", "CPU_LIGHT_T2", "CPU_LIGHT_T3",
            "CPU_LIGHT_MULTI_N", "CPU_LIGHT_MULTI_T")
DD_KEYS = ("DISK_WRITE_MBPS", "DISK_READ_MBPS")

YABS_INFO = {"version": "v2026-fake", "os": {"distro": "Ubuntu 24.04", "vm": "kvm"},
             "net": {"ipv4": True, "ipv6": False},
             "cpu": {"model": "Fake EPYC 7B13", "cores": 4, "freq": "2450.000 MHz"},
             "mem": {"ram": 8 * 1024 * 1024, "swap": 0, "disk": 60 * 1024 * 1024}}
YABS_PART = {
    "yabs_disk": ("fio", [
        {"bs": "4k", "speed_r": 40000, "iops_r": 10000, "speed_w": 40000, "iops_w": 10000,
         "speed_rw": 80000, "iops_rw": 20000},
        {"bs": "1m", "speed_r": 900000, "iops_r": 900, "speed_w": 800000, "iops_w": 800,
         "speed_rw": 1700000, "iops_rw": 1700}]),
    "yabs_net": ("iperf", [
        {"mode": "IPv4", "provider": "Fake", "loc": "Nowhere", "send": 900.0, "recv": 950.0,
         "latency": 180.0}]),
    "yabs_cpu": ("geekbench", [
        {"version": 6, "single": 1500, "multi": 5200, "url": "https://example.invalid/x"}]),
}
FAIL_TEXT = {
    "yabs_disk": "fio test failed: not enough free space",
    "yabs_net": "iperf3 test failed: unable to connect to any server",
    "yabs_cpu": ("Geekbench test failed. Run manually to determine cause.\n"
                 "Add at least 1GB of SWAP or use GB4 instead (pass -4 flag)."),
}


def scenario(**over):
    sc = json.loads(json.dumps(BASE_SCENARIO))
    for k, v in over.items():
        if k in ("has", "delay", "quick") and isinstance(v, dict):
            sc[k].update(v)
        else:
            sc[k] = v
    sc["fail"] = set(sc.get("fail") or ())
    sc["hang"] = set(sc.get("hang") or ())
    return sc


# ---------------------------------------------------------------------------
# 假通道 / 假连接（只实现 bench._run 用到的那几个方法）
# ---------------------------------------------------------------------------
class FakeChannel(object):
    def __init__(self, out="", err="", rc=0, delay=0.0, hang=False):
        self._out = out.encode("utf-8") if isinstance(out, str) else out
        self._err = err.encode("utf-8") if isinstance(err, str) else err
        self._rc = rc
        self._ready_at = time.time() + max(0.0, delay)
        self._hang = hang
        self._sent_out = self._sent_err = False
        self.closed = False

    def shutdown_write(self):
        pass

    def _done(self):
        return (not self._hang) and time.time() >= self._ready_at

    def recv_ready(self):
        return self._done() and not self._sent_out and bool(self._out)

    def recv(self, n):
        self._sent_out = True
        return self._out

    def recv_stderr_ready(self):
        return self._done() and not self._sent_err and bool(self._err)

    def recv_stderr(self, n):
        self._sent_err = True
        return self._err

    def exit_status_ready(self):
        return self._done()

    def recv_exit_status(self):
        return self._rc

    def close(self):
        self.closed = True


class _Std(object):
    def __init__(self, ch):
        self.channel = ch


class _Transport(object):
    def __init__(self, client):
        self._c = client

    def is_active(self):
        return self._c.alive and not self._c.closed


B64_RE = re.compile(r"^echo '?([A-Za-z0-9+/=]+)'? \| base64 -d(.*)$", re.S)


class FakeSSH(object):
    """按命令形状回放输出。self.calls 记下每一步：(kind, detail)。"""

    def __init__(self, sc=None, speed=1.0):
        self.sc = sc if isinstance(sc, dict) and "has" in sc else scenario(**(sc or {}))
        self.speed = speed
        self.calls = []
        self.alive = True
        self.closed = False
        self.workdir = "" if self.sc["no_workdir"] else "/var/tmp/.devcenter_bench.Fk3x9Q"
        self._json = {}
        self.killed = []
        self.quick_script = ""
        self.hanging = None

    # paramiko 接口
    def get_transport(self):
        return _Transport(self)

    def close(self):
        self.closed = True

    def kinds(self):
        return [k for k, _ in self.calls]

    def exec_command(self, cmd, timeout=None):
        if not self.alive or self.closed:
            raise EOFError("SSH session not active")
        kind, detail = self._classify(cmd)
        self.calls.append((kind, detail))
        ch = self._respond(kind, detail)
        return None, _Std(ch), _Std(ch)

    # ------------------------------------------------------------------
    def _d(self, key):
        return (self.sc["delay"].get(key) or 0.0) * self.speed

    def _classify(self, cmd):
        m = B64_RE.match(cmd)
        if m:
            script = base64.b64decode(m.group(1)).decode("utf-8", "replace")
            tail = m.group(2)
            if "BEGIN_PREFLIGHT" in script:
                return "preflight", tail.strip()
            if "CLEAN_OK" in script:
                return "kill", tail.split("--", 1)[-1].strip().strip("'")
            if "BEGIN_QUICK" in script:
                self.quick_script = script
                return "base", cmd
            return "script", script[:80]
        if "YABS_VERSION=" in cmd:
            return "ensure_yabs", cmd
        if "/yabs.sh" in cmd:
            mm = re.search(r"r_(\w+)\.json", cmd)
            return "seg", {"key": mm.group(1) if mm else "?", "cmd": cmd}
        if cmd.startswith("cat "):
            mm = re.search(r"r_(\w+)\.json", cmd)
            return "cat", mm.group(1) if mm else "?"
        return "other", cmd[:120]

    def _respond(self, kind, detail):
        sc = self.sc
        if kind == "preflight":
            has = sc["has"]
            lines = ["BEGIN_PREFLIGHT", "ARCH=%s" % sc["arch"], "CPU_CORES=%s" % sc["cores"],
                     "MEM_TOTAL_KIB=%s" % sc["mem_total_kib"], "MEM_AVAIL_KIB=%s" % sc["mem_avail_kib"],
                     "SWAP_TOTAL_KIB=%s" % sc["swap_total_kib"], "SWAP_FREE_KIB=%s" % sc["swap_free_kib"]]
            for c in ("bash", "curl", "wget", "timeout", "gzip", "seq", "fio", "iperf3"):
                lines.append("HAS_%s=%s" % (c.upper(), 1 if has.get(c) else 0))
            lines += ["IONICE_OK=%s" % (1 if sc["ionice_ok"] else 0), "LOAD1=0.12",
                      "TMP_FS=%s" % sc["tmp_fs"],
                      "WORK_KIND=%s" % ("" if not self.workdir else sc["work_kind"]),
                      "WORK_FS=%s" % ("" if not self.workdir else sc["work_fs"]),
                      "WORK_FREE_KIB=%s" % ("" if not self.workdir else sc["work_free_kib"]),
                      "WORK_DIR=%s" % self.workdir, "END_PREFLIGHT"]
            return FakeChannel("\n".join(lines) + "\n", delay=self._d("preflight"))
        if kind == "base":
            if "base" in sc["hang"]:
                self.hanging = "base"
                return FakeChannel("BEGIN_QUICK\n", hang=True)
            s = self.quick_script
            cpu_on = re.search(r'if \[ "1" = "1" \] && \[ -n "\$WD" \]; then', s) is not None
            dd_on = re.search(r'\[ "1" = "1" \] && \[ -n "\$WD" \] && DF=', s) is not None
            kv = dict(QUICK_TEMPLATE)
            kv.update({"CPU_MODEL": sc["cpu_model"], "CPU_CORES": str(sc["cores"]),
                       "MEM_TOTAL_KIB": str(sc["mem_total_kib"]),
                       "MEM_AVAIL_KIB": str(sc["mem_avail_kib"]),
                       "SWAP_TOTAL_KIB": str(sc["swap_total_kib"]),
                       "CPU_LIGHT_MULTI_N": str(min(int(sc["cores"]), 64))})
            kv.update(sc["quick"])
            out = ["BEGIN_QUICK"]
            for k, v in kv.items():
                if (k in CPU_KEYS and not cpu_on) or (k in DD_KEYS and not dd_on):
                    continue
                out.append("%s=%s" % (k, "" if v is None else v))
            out.append("END_QUICK")
            self._after("base")
            return FakeChannel("\n".join(out) + "\n", delay=self._d("base"))
        if kind == "ensure_yabs":
            if sc["yabs_missing"]:
                return FakeChannel("YABS_MISSING\n", delay=self._d("yabs"))
            return FakeChannel('YABS_VERSION="v2026-fake"\n', delay=self._d("yabs"))
        if kind == "seg":
            key = detail["key"]
            cmd = detail["cmd"]
            if key in sc["hang"]:
                self.hanging = key
                return FakeChannel("fake yabs: running %s\n" % key, hang=True)
            if key in sc["fail"]:
                self._after(key)
                return FakeChannel("fake yabs args\n%s\nfake yabs done\n" % FAIL_TEXT.get(key, "failed"),
                                   delay=self._d("seg"))
            data = json.loads(json.dumps(YABS_INFO))
            yabs_flags = cmd.split("/yabs.sh", 1)[-1] + " "
            if " -n " not in yabs_flags:          # 注意别和 nice -n 19 混了：只看 yabs.sh 后面的参数
                data["ip_info"] = {"isp": "FakeISP", "country": "Nowhere"}
            part, payload = YABS_PART[key]
            data[part] = payload
            self._json[key] = json.dumps(data)
            self._after(key)
            return FakeChannel("fake yabs args\nfake yabs done\n", delay=self._d("seg"))
        if kind == "cat":
            return FakeChannel(self._json.pop(detail, ""))
        if kind == "kill":
            self.killed.append(detail)
            out = ("KILLED=4242\n" if self.hanging else "") + "CLEAN_OK\n"
            self.hanging = None
            return FakeChannel(out)
        return FakeChannel("", delay=self._d("other"))

    def _after(self, key):
        if self.sc.get("drop_after") == key:
            self.alive = False


# ---------------------------------------------------------------------------
# 假面板：临时目录 + 假配置 + 真后端（跑分走 FakeSSH）
# ---------------------------------------------------------------------------
DEMO_DELAY = {"preflight": 0.6, "base": 3.0, "yabs": 0.8, "seg": 2.5, "other": 0.8}

DEMO_SERVERS = [
    # (id, 名字, 场景)。地址一律用 RFC 5737 文档地址（192.0.2.0/24），保证连不到任何真机器。
    ("fake-big", "演示机·全能跑", dict(delay=DEMO_DELAY)),
    ("fake-small", "演示机·小内存", dict(delay=DEMO_DELAY, cores=1, mem_total_kib=1024 * 1024,
                                       mem_avail_kib=600 * 1024, swap_total_kib=512 * 1024,
                                       swap_free_kib=400 * 1024, work_free_kib=8 * 1024 * 1024,
                                       quick={"CPU_LIGHT_T1": "1.40", "CPU_LIGHT_T2": "1.35",
                                              "CPU_LIGHT_T3": "1.38", "CPU_LIGHT_MULTI_T": "1.45",
                                              "CPU_STEAL_WINDOW_PCT": "3.20"})),
    ("fake-gbfail", "演示机·GB失败", dict(delay=DEMO_DELAY, fail=("yabs_cpu",))),
    ("fake-hang", "演示机·fio卡住", dict(delay=DEMO_DELAY, hang=("yabs_disk",))),
]


def fake_config():
    servers = []
    for i, (sid, name, _) in enumerate(DEMO_SERVERS):
        servers.append({
            "id": sid, "name": name, "provider": "演示云", "providerHue": 24 + i * 60,
            "cpu": "4", "ram": 8, "disk": "60G SSD", "host": "192.0.2.%d" % (10 + i),
            "region": "演示区", "os": "Ubuntu 24.04", "tools": [], "expiry": "2027-12-31",
            "status": "online", "projects": [], "port": 22, "user": "demo",
            "key_path": "~/.ssh/__padc_fake_key_does_not_exist", "projects_root": "/home/demo",
        })
    return {"servers": servers, "projects": [], "agents": [], "assets": [], "llm": {}}


def prepare_fake_env(tmp=None):
    """建临时用户目录 + 假配置，并把环境变量指过去。必须在 import backend 之前调用。"""
    tmp = tmp or tempfile.mkdtemp(prefix="padc_fake_")
    user_dir = os.path.join(tmp, "Personal AI Dev Center")
    os.makedirs(user_dir, exist_ok=True)
    with open(os.path.join(user_dir, "config.json"), "w", encoding="utf-8") as fh:
        json.dump(fake_config(), fh, ensure_ascii=False, indent=2)
    os.environ["APPDATA"] = tmp                 # Windows：用户目录 = %APPDATA%\Personal AI Dev Center
    if sys.platform != "win32":
        os.environ["HOME"] = tmp                # 其他平台 get_user_data_dir 走 ~
        os.makedirs(os.path.join(tmp, ".config", "Personal AI Dev Center"), exist_ok=True)
        shutil.copy2(os.path.join(user_dir, "config.json"),
                     os.path.join(tmp, ".config", "Personal AI Dev Center", "config.json"))
    os.environ["DEV_CENTER_DATA_DIR"] = os.path.join(tmp, "data")
    for k in ("DEV_CENTER_TOKEN", "DEV_CENTER_BIND", "DEV_CENTER_RESOURCE_DIR", "DEV_CENTER_PACKAGED"):
        os.environ.pop(k, None)
    return tmp


def install_fake_ssh(speed=1.0, scenarios=None):
    """把后端的 SSH 连接换成 FakeSSH（按服务器 id 选场景）。返回 {server_id: [FakeSSH,...]}。"""
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from backend import bench as B
    table = scenarios or {sid: sc for sid, _, sc in DEMO_SERVERS}
    made = {}

    def connect(server):
        c = FakeSSH(scenario(**table.get(server.get("id"), {})), speed=speed)
        made.setdefault(server.get("id"), []).append(c)
        return c

    B._ssh_connect = connect
    return made


def serve_fake_panel(port, speed=1.0, block=True):
    tmp = prepare_fake_env()
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from backend import common_paths as CP
    assert str(CP.CONFIG_PATH).startswith(tmp), "假配置没生效：%s" % CP.CONFIG_PATH
    from backend import app as APP
    made = install_fake_ssh(speed=speed)
    import uvicorn
    cfg = uvicorn.Config(APP.app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(cfg)
    if block:
        print("假面板已启动：http://127.0.0.1:%d/   （临时目录 %s，Ctrl+C 退出）" % (port, tmp), flush=True)
        try:
            server.run()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return None
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    return {"server": server, "tmp": tmp, "made": made, "thread": th}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--serve":
        speed = float(sys.argv[3]) if len(sys.argv) >= 4 else 1.0
        serve_fake_panel(int(sys.argv[2]), speed=speed)
    else:
        print(__doc__)
