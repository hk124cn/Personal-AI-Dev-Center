# -*- coding: utf-8 -*-
"""监控提速三件套的回归测试：SSH 连接池 / 单命令合并采集 / monitor-all 批量接口。

背景（v1.4.31）：监控卡片卡的根因是每次采样都重新 SSH 握手（腾讯云 4-12s）
+ 10 次串行 exec + 本机 sleep(1)。三件套：
  ① _MONITOR_POOL 长连接复用（keepalive 30s + 失效重建 + 配置指纹）
  ② _collect_metrics 合并为单次 exec（远端 sleep 1，=DC=XXX= marker 分段）
  ③ /api/monitor-all 并行接口 + 前端 dashboardMonTick 单请求（in-flight 保护）

本测试守这三个机制不回退。不连真实服务器（SSH 全 mock）。

用法：
  python tools/test_monitor_pool.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


# 伪造的远端合并输出（结构与 _MON_CMD 一致：10 段 =DC=XXX= marker）
FAKE_RAW = """=DC=NET1=
Inter-|   |Receive
 face|bytes
 eth0: 1000 0 0 0 0 0 0 0 500 0
=DC=STAT1=
cpu  100 0 0 100 0 0 0 0 0 0
=DC=STAT2=
cpu  110 0 0 108 0 0 0 0 0 0
Inter-|   |Receive
 face|bytes
 eth0: 2000 0 0 0 0 0 0 0 1000 0
=DC=MEM=
MemTotal:       2000000 kB
MemAvailable:   1000000 kB
=DC=DF=
/dev/sda1  10240000 5120000 5120000 51% /
=DC=LOAD=
0.10 0.20 0.30 1/100 12345
=DC=UNAME=
Linux myhost 5.15.0-generic x86_64
=DC=NPROC=
4
=DC=UPTIME=
12345.67 89000.00
=DC=END=
"""


# --------------------------------------------------------------------------
# 1) 静态断言：后端 app.py
# --------------------------------------------------------------------------
def test_backend_static():
    src = open(os.path.join(ROOT, "backend", "app.py"), encoding="utf-8").read()

    check("静态：连接池存在", "_MONITOR_POOL = {}" in src)
    check("静态：池有锁保护", "_MONITOR_POOL_LOCK" in src)
    check("静态：握手在锁外（防 4-12s 握手阻塞其它服务器）",
          "# ---- 锁外握手 ----" in src)
    check("静态：keepalive 30s", "set_keepalive(30)" in src)
    check("静态：失效重建入口", "def _get_pooled_client" in src)
    check("静态：配置指纹（换 host/key 自动换连接）", "def _monitor_fp" in src)
    check("静态：池裁剪（删掉的服务器不留死连接）", "def _monitor_pool_prune" in src)

    check("静态：单命令合并（_MON_CMD）", "_MON_CMD = (" in src)
    check("静态：CPU 双采样的 sleep 移到远端", '"sleep 1; "' in src)
    check("静态：marker 分段解析", "def _split_markers" in src)
    check("静态：_ssh_run 带 channel 超时", "def _ssh_run(client, cmd, timeout=None)" in src
          and "settimeout" in src)
    # 旧的反模式必须消失：采集后 close 长连接
    check("静态：monitor 路由不再连→采→关",
          'client = _connect_ssh_monitor(server)' not in
          src.split("def _monitor_one")[1].split("def monitor_server")[0] + "x")
    check("静态：采集失败时丢掉池连接（防半开连接反复挂死）",
          "_monitor_pool_drop(sid)" in src)
    check("静态：/api/monitor-all 路由", '@app.get("/api/monitor-all")' in src)
    check("静态：monitor-all 线程池并行", "max_workers=min(8, len(servers))" in src)


# --------------------------------------------------------------------------
# 2) 静态断言：前端 index.html
# --------------------------------------------------------------------------
def test_frontend_static():
    src = open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()

    check("前端：仪表盘改单请求 monitor-all",
          "fetch(API_BASE+'/api/monitor-all'" in src)
    check("前端：in-flight 保护（防首轮握手慢时请求越叠越多）",
          "_dashMonBusy" in src and "_dashMonBusy=false" in src)
    check("前端：详情弹窗刷新 60s → 15s", "15000)" in src)
    # 旧的逐台并发 fetch 不应再出现在 dashboardMonTick 里
    tick = src.split("async function dashboardMonTick")[1].split("function updateDashMonDOM")[0]
    check("前端：dashboardMonTick 不再逐台 fetch",
          "Promise.all(ids.map" not in tick and "/api/monitor/'+'" not in tick)


# --------------------------------------------------------------------------
# 3) _split_markers 纯函数
# --------------------------------------------------------------------------
def test_split_markers():
    from backend import app as A  # noqa: E402

    sec = A._split_markers(FAKE_RAW)
    check("切分：10 段全在", len(sec) == 10, str(sorted(sec.keys())))
    check("切分：NET1 含 eth0 行", "eth0: 1000" in sec.get("NET1", ""))
    check("切分：STAT2 = stat 行 + net/dev", sec.get("STAT2", "").startswith("cpu "))
    check("切分：空串不炸", A._split_markers("") == {})


# --------------------------------------------------------------------------
# 4) _collect_metrics：伪造 client 全字段解析
# --------------------------------------------------------------------------
def test_collect_metrics():
    from backend import app as A  # noqa: E402

    class FakeChan:
        def settimeout(self, t):
            pass

    class FakeStdout:
        channel = FakeChan()

        def read(self):
            return FAKE_RAW.encode()

    class FakeClient:
        def exec_command(self, cmd, timeout=None):
            return None, FakeStdout(), None

    m, err = A._collect_metrics(FakeClient())
    check("采集：无错误", err is None, str(err))
    check("采集：status=ok", m["status"] == "ok")
    check("采集：CPU 速率 (18-8)/18=55.6", m["cpu_percent"] == 55.6, str(m["cpu_percent"]))
    check("采集：网络下行 1000B/s", m["net_rx_kbps"] == 1.0, str(m["net_rx_kbps"]))
    check("采集：网络上行 500B/s", m["net_tx_kbps"] == 0.5, str(m["net_tx_kbps"]))
    check("采集：内存总量/已用/占比", (m["mem_total_mb"], m["mem_used_mb"], m["mem_percent"])
          == (1953, 977, 50.0), str((m["mem_total_mb"], m["mem_used_mb"], m["mem_percent"])))
    check("采集：磁盘三项", (m["disk_total_gb"], m["disk_used_gb"], m["disk_percent"])
          == (9.8, 4.9, 51))
    check("采集：负载三值", (m["load1"], m["load5"], m["load15"]) == (0.1, 0.2, 0.3))
    check("采集：主机名/内核", (m["hostname"], m["kernel"]) == ("myhost", "5.15.0-generic"))
    check("采集：核数", m["cpu_cores"] == 4)
    check("采集：uptime", m["uptime_seconds"] == 12345)

    # 异常路径：exec 抛错 → status=error + 原因透传
    class DeadClient:
        def exec_command(self, cmd, timeout=None):
            raise RuntimeError("SSH session is closed")

    m2, err2 = A._collect_metrics(DeadClient())
    check("采集：连接死掉 → error + 原因", m2["status"] == "error" and err2 is not None,
          str(err2))


# --------------------------------------------------------------------------
# 4b) CPU 口径修正（v1.4.33）：iowait/steal 不算 CPU 忙碌
# --------------------------------------------------------------------------
def test_cpu_accounting():
    """复现 GCP 小鸡场景：iowait 88% 时旧口径会误报 CPU 100%。"""
    from backend import app as A  # noqa: E402

    class FakeChan:
        def settimeout(self, t):
            pass

    def parse_with(stat1, stat2):
        raw = FAKE_RAW.replace("cpu  100 0 0 100 0 0 0 0 0 0", stat1, 1)
        raw = raw.replace("cpu  110 0 0 108 0 0 0 0 0 0", stat2, 1)

        class FakeStdout:
            channel = FakeChan()

            def read(self):
                return raw.encode()

        class FakeClient:
            def exec_command(self, cmd, timeout=None):
                return None, FakeStdout(), None

        return A._collect_metrics(FakeClient())[0]

    # 小鸡场景：iowait 从 0 涨到 88，其它不变 → 旧公式 100%，新公式 0%
    m = parse_with(
        "cpu  100 0 0 100 0 0 0 0 0 0",
        "cpu  100 0 0 100 88 0 0 0 0 0",
    )
    check("CPU 口径：iowait 激增不算 CPU 使用（旧口径会报 100%）",
          m["cpu_percent"] == 0.0, str(m["cpu_percent"]))
    check("CPU 口径：iowait 单列为 100%",
          m["iowait_percent"] == 100.0, str(m["iowait_percent"]))

    # steal 单列：steal 从 0 涨到 10，总增量 28（user+10、steal+10、idle+8）
    m2 = parse_with(
        "cpu  100 0 0 100 0 0 0 0 0 0",
        "cpu  110 0 0 108 0 0 0 10 0 0",
    )
    check("CPU 口径：steal 单列（不被吞进 cpu%）",
          m2["steal_percent"] is not None and m2["steal_percent"] > 0,
          str(m2["steal_percent"]))
    # 总增量 28 = user+10 + idle+8 + steal+10；扣掉 idle/iowait/steal 后 user 占 10/28=35.7
    check("CPU 口径：steal 从 CPU% 扣除（不被当忙碌）",
          m2["cpu_percent"] == 35.7, str(m2["cpu_percent"]))

    # _parse_stat_line 字段数：8 项全解析，guest 不重复计入
    p = A._parse_stat_line("cpu  1 2 3 4 5 6 7 8 9 10")
    check("stat 解析：8 项 total=36（不含 guest/guest_nice）",
          p["total"] == 36, str(p["total"]))
    check("stat 解析：idle=4 / iowait=5 / steal=8",
          (p["idle"], p["iowait"], p["steal"]) == (4, 5, 8), str(p))
    check("stat 解析：字段不足补 0 不崩",
          A._parse_stat_line("cpu  1 2 3 4")["iowait"] == 0)
    check("stat 解析：非 cpu 行返回 None",
          A._parse_stat_line("cpu0  1 2 3 4") is None)


# --------------------------------------------------------------------------
# 5) 连接池：复用 / 失效重建 / 指纹变化 / 裁剪
# --------------------------------------------------------------------------
class FakeTransport:
    def __init__(self, alive=True):
        self._alive = alive

    def is_active(self):
        return self._alive

    def set_keepalive(self, n):
        pass


class FakePooled:
    def __init__(self, alive=True):
        self.t = FakeTransport(alive)
        self.closed = False

    def get_transport(self):
        return self.t

    def close(self):
        self.closed = True


def test_pool():
    from backend import app as A  # noqa: E402

    built = []
    orig = A._connect_ssh_monitor

    def fake_connect(server):
        c = FakePooled(True)
        built.append(c)
        return c

    A._connect_ssh_monitor = fake_connect
    srv = {"id": "s1", "host": "h", "user": "u", "key_path": "k"}
    try:
        c1 = A._get_pooled_client(srv)
        c2 = A._get_pooled_client(srv)
        check("池：两次获取复用同一连接（只握手一次）", c1 is c2 and len(built) == 1,
              f"built={len(built)}")

        c1.t._alive = False
        c3 = A._get_pooled_client(srv)
        check("池：连接失效 → 重建", c3 is not c1 and len(built) == 2, f"built={len(built)}")

        c4 = A._get_pooled_client(dict(srv, host="h2"))
        check("池：配置指纹变化 → 重建", c4 is not c3 and len(built) == 3, f"built={len(built)}")

        A._monitor_pool_prune([])
        check("池：prune 清掉已删除的服务器", "s1" not in A._MONITOR_POOL)

        # 命令失败 → _monitor_one 丢连接，下次重建
        A._MONITOR_POOL.clear()
        built.clear()
        class BoomClient(FakePooled):
            def exec_command(self, cmd, timeout=None):
                raise RuntimeError("channel closed")
        def fake_connect_boom(server):
            c = BoomClient(False)
            built.append(c)
            return c
        A._connect_ssh_monitor = fake_connect_boom
        res = A._monitor_one(srv)
        check("monitor_one：命令失败 → 返回 error", res.get("status") == "error")
        check("monitor_one：失败后池被清空（下次重建）", len(A._MONITOR_POOL) == 0)
    finally:
        A._connect_ssh_monitor = orig
        A._MONITOR_POOL.clear()


# --------------------------------------------------------------------------
# 6) API 层：TestClient（SSH 全 mock，不碰真实配置）
# --------------------------------------------------------------------------
def test_api():
    from fastapi.testclient import TestClient  # noqa: E402
    from backend import app as A  # noqa: E402

    import tempfile  # noqa: E402
    from pathlib import Path  # noqa: E402
    orig_load, orig_connect = A.load_json, A._connect_ssh_monitor
    orig_cfg = A.CONFIG_PATH
    orig_daily, orig_loaded, orig_samples = A._DAILY_STATS, A._HISTORY_LOADED_PATH, A._ALERT_SAMPLES
    # v1.4.48：监控接口会写 history/ 与 alerts.json，必须把配置目录指到临时目录，别污染真实数据
    tdir = tempfile.mkdtemp(prefix="_dc_monpool_")
    A.CONFIG_PATH = Path(tdir) / "config.json"
    A._DAILY_STATS = {}
    A._HISTORY_LOADED_PATH = None
    A._ALERT_SAMPLES = {}
    servers_cfg = {"servers": [
        {"id": "m1", "host": "h1", "user": "u", "key_path": "k"},
        {"id": "m2", "host": "h2", "user": "u", "key_path": "k"},
    ]}
    built = []

    class FakeStdout:
        class channel:
            @staticmethod
            def settimeout(t):
                pass

        def read(self):
            return FAKE_RAW.encode()

    class GoodClient(FakePooled):
        def exec_command(self, cmd, timeout=None):
            return None, FakeStdout(), None

    def fake_connect(server):
        c = GoodClient(True)
        built.append(c)
        return c

    A.load_json = lambda p: servers_cfg
    A._connect_ssh_monitor = fake_connect
    tc = TestClient(A.app)
    try:
        # 未知服务器 → 404
        r = tc.get("/api/monitor/none")
        check("API：未知服务器 404", r.status_code == 404)

        # monitor-all：两台并行、一次握手各一次、字段完整
        built.clear()
        A._MONITOR_POOL.clear()
        r = tc.get("/api/monitor-all")
        d = r.json()
        check("API：monitor-all 200", r.status_code == 200)
        check("API：两台都返回", set(d.get("servers", {}).keys()) == {"m1", "m2"},
              str(d.get("servers", {}).keys()))
        check("API：每台只握手一次（连接池生效）", len(built) == 2, f"built={len(built)}")
        m1 = d["servers"]["m1"]
        check("API：字段完整", m1["cpu_percent"] == 55.6 and m1["hostname"] == "myhost",
              str(m1.get("cpu_percent")))

        # 再来一轮 → 零握手（纯复用）
        built.clear()
        r2 = tc.get("/api/monitor-all")
        check("API：第二轮零握手（池复用）",
              r2.status_code == 200 and len(built) == 0, f"built={len(built)}")

        # 单台接口同样走池
        r3 = tc.get("/api/monitor/m1")
        check("API：单台接口 200 且零握手", r3.status_code == 200 and len(built) == 0,
              f"built={len(built)}")
        check("API：单台响应带 history（趋势图需要）",
              isinstance(r3.json().get("history"), list))

        # 采集失败 → 返回 error（连接被丢，不 500）
        class BoomStdout:
            class channel:
                @staticmethod
                def settimeout(t):
                    pass

            def read(self):
                raise RuntimeError("half-closed")

        class BoomClient(FakePooled):
            def exec_command(self, cmd, timeout=None):
                return None, BoomStdout(), None

        A._MONITOR_POOL["m1"]["client"] = BoomClient(True)
        r4 = tc.get("/api/monitor/m1")
        check("API：半开连接 → error 而非 500", r4.status_code == 200
              and r4.json().get("status") == "error", str(r4.status_code))
        check("API：失败连接被移出池（下次重建）", "m1" not in A._MONITOR_POOL)
    finally:
        A.load_json, A._connect_ssh_monitor = orig_load, orig_connect
        A.CONFIG_PATH = orig_cfg
        A._DAILY_STATS, A._HISTORY_LOADED_PATH, A._ALERT_SAMPLES = orig_daily, orig_loaded, orig_samples
        A._MONITOR_POOL.clear()
        A._MONITOR_HISTORY.clear()


def main():
    test_backend_static()
    test_frontend_static()
    test_split_markers()
    test_collect_metrics()
    test_cpu_accounting()
    test_pool()
    test_api()

    for ok, msg in results:
        print(f"{'PASS' if ok else 'FAIL'}  {msg}")
    bad = [m for ok, m in results if not ok]
    print("----")
    print(f"合计 {len(results)} 项，失败 {len(bad)} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
