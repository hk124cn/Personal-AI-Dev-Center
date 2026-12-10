# -*- coding: utf-8 -*-
"""跑分评分引擎回归测试。

覆盖那些**真踩过**的坑：
  · 反向指标（CPU 抢占率越低越好）—— 之前 0% 反而得 0 分
  · 延迟分组（国内组优先，不能混算）—— 之前混算中位数给出"4ms 满分"的假象
  · quick 档指标没提升到顶层 —— 之前磁盘/网络维度整块算不出来（可信度仅 25%）
  · YABS 空值 JSON（"ram":,）—— 不修就整个解析失败
  · 内存容量项的 IndexError
  · v1.4.37：CPU 粗测计分 / 有 Geekbench 时只参考 / 粗测维度可信度减半 /
    延迟取国内组而不是 iperf 的欧美节点 / YABS 空数组 `"x": ]` / 多次跑分按维度合并

用法：python tools/test_bench_score.py
"""
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend import bench_score as BS  # noqa: E402
from backend import bench as B  # noqa: E402

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), "%s%s" % (name, (" -> " + str(extra)) if extra else "")))


# --------------------------------------------------------------------------
# 1. 打分函数基础
# --------------------------------------------------------------------------
def test_score_value():
    up = [(0, 0), (100, 100)]          # 越大越好
    check("越大越好：低于最低锚点按比例", BS.score_value(50, up) == 50.0, BS.score_value(50, up))
    check("越大越好：等于最高锚点", BS.score_value(100, up) == 100.0)
    check("越大越好：超过最高锚点封顶", BS.score_value(999, up) == 100.0)
    check("越大越好：None 返回 None", BS.score_value(None, up) is None)
    check("越大越好：非数字返回 None", BS.score_value("abc", up) is None)

    down = [(0, 100), (100, 0)]        # 越小越好
    check("越小越好：0 得满分", BS.score_value(0, down) == 100.0, BS.score_value(0, down))
    check("越小越好：超过最高锚点封底", BS.score_value(999, down) == 0.0)
    check("越小越好：中间插值", BS.score_value(50, down) == 50.0, BS.score_value(50, down))


def test_reverse_metrics():
    """CPU 抢占率与延迟都是越小越好 —— 这是真踩过的 bug。"""
    steal = BS.DEFAULT_THRESHOLDS["cpu_steal_pct"]
    check("CPU 抢占率 0% 得满分", BS.score_value(0, steal) == 100.0, BS.score_value(0, steal))
    check("CPU 抢占率 0.5% 接近满分", BS.score_value(0.5, steal) >= 90)
    check("CPU 抢占率 20% 很低", BS.score_value(20, steal) <= 35, BS.score_value(20, steal))
    check("CPU 抢占率 50% 极差", BS.score_value(50, steal) <= 10, BS.score_value(50, steal))

    lat = BS.DEFAULT_THRESHOLDS["net_latency_ms"]
    check("延迟 5ms 得满分", BS.score_value(5, lat) == 100.0, BS.score_value(5, lat))
    check("延迟 500ms 很低", BS.score_value(500, lat) <= 25, BS.score_value(500, lat))
    check("延迟 5ms 确实比 500ms 高", BS.score_value(5, lat) > BS.score_value(500, lat))


# --------------------------------------------------------------------------
# 2. quick 档指标必须提升到顶层
# --------------------------------------------------------------------------
def test_quick_promotion():
    """quick 档没有 fio 数据，磁盘/网络要靠 raw 里的 dd/curl 结果算出来。"""
    extra = {
        "disk_seq_write_mbps": 300.0,
        "disk_seq_read_mbps": 500.0,
        "net_down_mbps": 800.0,
        "net_latency_ms": 35.0,
        "cpu_steal_pct": 0.1,
        "ram_kib": 2097152,
    }
    m = BS.extract_metrics(None, extra=extra)
    check("quick: 顺序写提升到顶层", m.get("seq_write_mbps") == 300.0, m.get("seq_write_mbps"))
    check("quick: 顺序读提升到顶层", m.get("seq_read_mbps") == 500.0, m.get("seq_read_mbps"))
    check("quick: 下行带宽提升到顶层", m.get("net_down_mbps") == 800.0, m.get("net_down_mbps"))
    check("quick: 延迟提升到顶层", m.get("net_latency_ms") == 35.0, m.get("net_latency_ms"))

    scored = BS.score(m)
    disk = (scored.get("dimensions") or {}).get("disk")
    check("quick: 磁盘维度能算出来", disk is not None and disk.get("score") is not None,
          disk.get("score") if disk else None)
    net = (scored.get("dimensions") or {}).get("network")
    check("quick: 网络维度能算出来", net is not None and net.get("score") is not None,
          net.get("score") if net else None)
    check("quick: 可信度不再只有 25%", scored.get("confidence", 0) >= 60, scored.get("confidence"))
    check("quick: 总分有值", scored.get("total_score") is not None, scored.get("total_score"))


# --------------------------------------------------------------------------
# 3. 延迟分组：国内组优先
# --------------------------------------------------------------------------
def test_latency_group():
    """腾讯云首尔那台：到 1.1.1.1 anycast 只要 4ms，但到国内要 41ms。
    混算会给出「4ms 满分」的假象 —— 必须分组，且评分取国内组。"""
    m = BS.extract_metrics(None, extra={
        "net_latency_ms": 41.0,       # 已按国内组算好的代表值
        "ram_kib": 1048576,
        "cpu_steal_pct": 0.0,
    })
    scored = BS.score(m)
    net = (scored.get("dimensions") or {}).get("network")
    lat_items = [i for i in (net or {}).get("items", []) if i["key"] == "net_latency_ms"]
    check("延迟项存在", len(lat_items) == 1)
    if lat_items:
        s = lat_items[0]["score"]
        check("41ms 延迟不应得满分", s < 95, s)
        # 用**相对关系**而不是绝对阈值断言 —— 以后调锚点不会误报
        s200 = BS.score_value(200.0, BS.DEFAULT_THRESHOLDS["net_latency_ms"])
        check("41ms 应明显优于 200ms", s > s200 + 30, (s, s200))
        check("41ms 落在良好区间（>=70）", s >= 70, s)


def test_latency_group_parsing():
    """脚本输出的 key 必须能正确分组解析。"""
    kv = {
        "LAT_D_223.5.5.5_MS": "7.0",
        "LAT_D_119.29.29.29_MS": "41.0",
        "LAT_I_1.1.1.1_MS": "4.0",
        "PING_D_223.5.5.5_MS": "9.3",
    }
    # 复刻 _collect_quick 里的解析逻辑
    detail = {}
    ping = {}
    for k, v in kv.items():
        if k.startswith("LAT_") and k.endswith("_MS"):
            mid_part = k[4:-3]
            grp, host = mid_part.split("_", 1) if "_" in mid_part else ("D", mid_part)
            detail.setdefault(grp, {})[host] = float(v)
        elif k.startswith("PING_") and k.endswith("_MS"):
            mid_part = k[5:-3]
            grp, host = mid_part.split("_", 1) if "_" in mid_part else ("D", mid_part)
            ping.setdefault(grp, {})[host] = float(v)
    check("延迟分组解析：国内组", set(detail.get("D", {}).keys()) == {"223.5.5.5", "119.29.29.29"},
          detail.get("D"))
    check("延迟分组解析：国际组", set(detail.get("I", {}).keys()) == {"1.1.1.1"}, detail.get("I"))
    check("ping 分组解析", set(ping.get("D", {}).keys()) == {"223.5.5.5"}, ping.get("D"))

    def _median(values):
        vals = sorted(v for v in values if v and v < 10000)
        if not vals:
            return None, 0
        mid = len(vals) // 2
        if len(vals) % 2:
            return float(vals[mid]), len(vals)
        return (vals[mid - 1] + vals[mid]) / 2.0, len(vals)

    d_med, d_n = _median(list(detail.get("D", {}).values()) + list(ping.get("D", {}).values()))
    check("国内组中位数 = (7+9.3+41)/3 ≈ 9.3", d_med == 9.3, d_med)
    i_med, _ = _median(list(detail.get("I", {}).values()))
    check("国际组中位数 = 4.0", i_med == 4.0, i_med)
    check("国内组 ≠ 国际组（不能混算）", d_med != i_med, (d_med, i_med))


# --------------------------------------------------------------------------
# 4. YABS JSON 修复
# --------------------------------------------------------------------------
def test_fix_yabs_json():
    broken = '{"version":"v2026-10-07","cpu":{"model":"Xeon","cores":2},"mem":{"ram":1915896,"swap":,"disk":,}}'
    d = B.fix_yabs_json(broken)
    check("YABS 空值 JSON 能修复", d is not None)
    if d:
        check("修复后 ram 保留", d.get("mem", {}).get("ram") == 1915896)
        check("修复后 swap 为 null", d.get("mem", {}).get("swap") is None)
        check("修复后尾逗号已去", d.get("cpu", {}).get("cores") == 2)

    check("空输入返回 None", B.fix_yabs_json("") is None)
    check("非 JSON 返回 None", B.fix_yabs_json("not json at all") is None)

    good = '{"a":1,"b":[1,2,3]}'
    d2 = B.fix_yabs_json(good)
    check("正常 JSON 不受影响", d2 is not None and d2.get("a") == 1)


# --------------------------------------------------------------------------
# 5. 内存容量项（之前 IndexError）
# --------------------------------------------------------------------------
def test_memory_capacity():
    m = BS.extract_metrics(None, extra={"ram_kib": 2097152})
    scored = BS.score(m)
    mem = (scored.get("dimensions") or {}).get("memory")
    check("内存维度存在", mem is not None)
    items = [i for i in (mem or {}).get("items", []) if i["key"] == "mem_capacity"]
    check("内存容量项存在（不再 IndexError）", len(items) == 1, len(items))
    if items:
        check("2GB 容量有分数", items[0]["score"] is not None, items[0]["score"])
        check("2GB 显示为 MB", "MB" in items[0]["display"], items[0]["display"])


# --------------------------------------------------------------------------
# 6. 完整 YABS JSON 端到端
# --------------------------------------------------------------------------
def test_full_yabs_scoring():
    yabs = {
        "version": "v2026-10-07",
        "os": {"distro": "Ubuntu 22.04", "kernel": "5.15", "vm": "KVM"},
        "net": {"ipv4": "1.2.3.4", "ipv6": "none"},
        "cpu": {"model": "Intel Xeon Platinum", "cores": 2, "freq": "2500.0 MHz"},
        "mem": {"ram": 4194304, "swap": 2097148, "disk": 41104868},
        "ip_info": {"isp": "Test", "asn": "AS1", "city": "Seoul", "country": "South Korea"},
        "fio": [
            {"bs": "4k", "speed_r": 8192, "iops_r": 4096, "speed_w": 8192, "iops_w": 4096,
             "speed_rw": 16384, "iops_rw": 8192},
            {"bs": "64k", "speed_r": 65536, "iops_r": 1024, "speed_w": 65536, "iops_w": 1024,
             "speed_rw": 131072, "iops_rw": 2048},
            {"bs": "1m", "speed_r": 512000, "iops_r": 512, "speed_w": 512000, "iops_w": 512,
             "speed_rw": 1024000, "iops_rw": 1024},
        ],
        "iperf": [
            {"mode": "send", "provider": "Test", "loc": "Amsterdam", "send": 940.0,
             "recv": None, "latency": 38.0},
            {"mode": "recv", "provider": "Test", "loc": "Amsterdam", "send": None,
             "recv": 950.0, "latency": 38.0},
        ],
        "geekbench": [{"version": "6", "single": 1250, "multi": 2600, "url": "http://x"}],
    }
    m = BS.extract_metrics(yabs)
    check("YABS cpu 型号", m["raw"].get("cpu_model") == "Intel Xeon Platinum")
    check("YABS 核数", m["raw"].get("cpu_cores") == 2)
    check("YABS 4k IOPS 提取", m["f4"].get("iops_w") == 4096, m["f4"].get("iops_w"))
    check("YABS iperf 下行(Mbps)", abs((m.get("net_down_mbps") or 0) - 950.0) < 1,
          m.get("net_down_mbps"))
    check("YABS iperf 上行(Mbps)", abs((m.get("net_up_mbps") or 0) - 940.0) < 1,
          m.get("net_up_mbps"))
    check("YABS 延迟", m.get("net_latency_ms") == 38.0, m.get("net_latency_ms"))
    check("YABS geekbench 单核", m["geekbench"].get("single") == 1250)

    scored = BS.score(m)
    check("YABS 端到端总分", scored.get("total_score") is not None, scored.get("total_score"))
    # 稳定性维度没有数据（无 steal / 波动），权重 0.10 未覆盖 → 可信度 90% 是**正确行为**
    check("YABS 端到端可信度 90%（稳定性缺测）", scored.get("confidence") == 90,
          scored.get("confidence"))
    for dim in ("cpu", "disk", "network", "memory"):
        d = (scored.get("dimensions") or {}).get(dim)
        check("YABS 维度 %s 有分" % dim, d is not None and d.get("score") is not None,
              d.get("score") if d else None)
    check("总结文案非空", len(BS.summarize(scored)) > 5, BS.summarize(scored)[:60])


# --------------------------------------------------------------------------
# 7. 阈值可配置
# --------------------------------------------------------------------------
def test_configurable_thresholds():
    m = BS.extract_metrics(None, extra={"ram_kib": 2097152, "cpu_steal_pct": 0.0})
    base = BS.score(m)
    # 把内存容量阈值调到极苛刻，分数应下降
    custom = dict(BS.DEFAULT_THRESHOLDS)
    custom["mem_capacity"] = [(2048, 0), (4096, 10), (8192, 20)]
    strict = BS.score(m, thresholds=custom)
    b = (base.get("dimensions") or {}).get("memory", {}).get("score")
    s = (strict.get("dimensions") or {}).get("memory", {}).get("score")
    check("自定义阈值生效（更严格 → 分数更低）", s is not None and b is not None and s < b, (b, s))


# --------------------------------------------------------------------------
# 8. v1.4.37：CPU 粗测
# --------------------------------------------------------------------------
LIGHT_RAW = {"cpu_model": "X", "cpu_cores": 4, "ram_kib": 4194304,
             "cpu_light_single_mbps": 30.0, "cpu_light_multi_mbps": 110.0,
             "cpu_light_threads": 4, "cpu_light_scaling": 3.67}


def _items(sc, dim):
    return {it["key"]: it for it in ((sc.get("dimensions") or {}).get(dim) or {}).get("items") or []}


def test_cpu_light():
    sc = BS.score(BS.extract_metrics(None, extra=dict(LIGHT_RAW)))
    cpu = (sc.get("dimensions") or {}).get("cpu") or {}
    it = _items(sc, "cpu")
    check("粗测：quick 也有 CPU 分了", cpu.get("score") is not None, cpu.get("score"))
    check("粗测单核 30 MB/s → 70 分（对上 GB6 单核 1500 → 70）",
          it.get("cpu_light_single_mbps", {}).get("score") == 70.0,
          it.get("cpu_light_single_mbps", {}).get("score"))
    check("粗测全核 110 MB/s → 65 分", it.get("cpu_light_multi_mbps", {}).get("score") == 65.0,
          it.get("cpu_light_multi_mbps", {}).get("score"))
    check("粗测项标了 provisional", all(x.get("provisional") for k, x in it.items()
                                       if k.startswith("cpu_light")))
    check("只有粗测时 CPU 维度标 provisional", cpu.get("provisional") is True)
    check("全核显示带线程数和倍数", "4 线程" in str(it.get("cpu_light_multi_mbps", {}).get("display")),
          it.get("cpu_light_multi_mbps", {}).get("display"))
    # 可信度：CPU 30% 只算一半 → 其余（内存 15%）满额 → 15 + 15 = 30
    check("粗测维度可信度只算一半", sc.get("confidence") == 30, sc.get("confidence"))
    check("总结里说明 CPU 是粗测", "粗测" in BS.summarize(sc), BS.summarize(sc)[:80])

    # 同一次里有 Geekbench：粗测只展示、不计分
    yabs = {"geekbench": [{"version": 6, "single": 1500, "multi": 5000}]}
    sc2 = BS.score(BS.extract_metrics(yabs, extra=dict(LIGHT_RAW)))
    it2 = _items(sc2, "cpu")
    cpu2 = (sc2.get("dimensions") or {}).get("cpu") or {}
    check("有 Geekbench 时粗测权重为 0",
          it2.get("cpu_light_single_mbps", {}).get("weight") == 0, it2.get("cpu_light_single_mbps"))
    check("有 Geekbench 时粗测标 reference", it2.get("cpu_light_single_mbps", {}).get("reference") is True)
    check("有 Geekbench 时 CPU 维度不是 provisional", not cpu2.get("provisional"))
    no_light = {k: v for k, v in LIGHT_RAW.items() if not k.startswith("cpu_light")}
    cpu_gb = BS.score(BS.extract_metrics(yabs, extra=no_light))["dimensions"]["cpu"]
    check("有 Geekbench 时粗测不影响 CPU 分", cpu2.get("score") == cpu_gb.get("score"),
          (cpu2.get("score"), cpu_gb.get("score")))

    # 刻度单调
    for key in ("cpu_light_single_mbps", "cpu_light_multi_mbps"):
        anc = BS.DEFAULT_THRESHOLDS[key]
        check("%s 刻度单调递增" % key,
              all(anc[i][0] < anc[i + 1][0] and anc[i][1] <= anc[i + 1][1] for i in range(len(anc) - 1)))


def test_parse_quick_cpu_light():
    out = "\n".join(["BEGIN_QUICK", "CPU_CORES=4", "CPU_LIGHT_BYTES=18888896",
                     "CPU_LIGHT_T1=0.64", "CPU_LIGHT_T2=0.60", "CPU_LIGHT_T3=0.62",
                     "CPU_LIGHT_MULTI_N=4", "CPU_LIGHT_MULTI_T=0.70", "END_QUICK"])
    raw = B.parse_quick_output(out)["raw"]
    check("粗测单核取 3 次中位数（0.62 秒）", raw.get("cpu_light_single_mbps") == round(18.888896 / 0.62, 1),
          raw.get("cpu_light_single_mbps"))
    check("粗测全核 = N 份总量 / 时间", raw.get("cpu_light_multi_mbps") == round(4 * 18.888896 / 0.70, 1),
          raw.get("cpu_light_multi_mbps"))
    check("粗测记下线程数", raw.get("cpu_light_threads") == 4, raw.get("cpu_light_threads"))
    raw2 = B.parse_quick_output("BEGIN_QUICK\nCPU_LIGHT_BYTES=18888896\nCPU_LIGHT_T1=\nEND_QUICK")["raw"]
    check("没测到时间就没有粗测值（不是假 0）", raw2.get("cpu_light_single_mbps") is None)


# --------------------------------------------------------------------------
# 9. v1.4.37：延迟取国内组（iperf 的延迟是到欧美节点的）
# --------------------------------------------------------------------------
def test_latency_prefers_domestic():
    yabs = {"iperf": [{"mode": "IPv4", "provider": "X", "loc": "Amsterdam",
                       "send": 900.0, "recv": 950.0, "latency": 180.0}]}
    m = BS.extract_metrics(yabs, extra={"net_latency_ms": 32.0})
    check("有国内组延迟时不用 iperf 的 180 ms", m.get("net_latency_ms") == 32.0, m.get("net_latency_ms"))
    m2 = BS.extract_metrics(yabs, extra={})
    check("没有国内组时才退回 iperf 延迟", m2.get("net_latency_ms") == 180.0, m2.get("net_latency_ms"))


def test_fix_yabs_empty_array():
    raw = '{"version":"v1","fio": ],"iperf":[{"mode":"IPv4","send":1,"recv":2,"latency":3}]}'
    d = B.fix_yabs_json(raw)
    check('YABS 空数组 "fio": ] 能修', isinstance(d, dict) and d.get("fio") == [], d)


# --------------------------------------------------------------------------
# 10. v1.4.37：多次跑分按维度合并（跑一次 quick 不能把上周的 Geekbench 盖掉）
# --------------------------------------------------------------------------
def test_merge_runs():
    old_std = {"profile": "standard", "status": "complete", "collected_at": 1000,
               "raw": {"cpu_model": "X", "cpu_cores": 4, "ram_kib": 4194304,
                       "net_latency_ms": 40.0, "net_down_mbps": 100.0},
               "latency_groups": {"D": {"median_ms": 40.0, "samples": 3}},
               "yabs": {"geekbench": [{"version": 6, "single": 1500, "multi": 5000}],
                        "fio": [{"bs": "4k", "iops_w": 9000, "iops_r": 9000}],
                        "cpu": {"model": "X", "cores": 4}}}
    new_quick = {"profile": "quick", "status": "complete", "collected_at": 2000,
                 "raw": dict(LIGHT_RAW, net_latency_ms=30.0, net_down_mbps=200.0,
                             disk_seq_write_mbps=500.0, cpu_steal_window_pct=0.5),
                 "latency_groups": {"D": {"median_ms": 30.0, "samples": 3}}}
    m = B.merge_runs([new_quick, old_std])
    check("合并：Geekbench 来自老的 standard", (m["yabs"] or {}).get("geekbench") and
          m["sources"]["geekbench"]["collected_at"] == 1000, m["sources"].get("geekbench"))
    check("合并：延迟来自新的 quick", m["raw"].get("net_latency_ms") == 30.0 and
          m["latency_groups"]["D"]["median_ms"] == 30.0)
    check("合并：带宽取新的", m["raw"].get("net_down_mbps") == 200.0)
    check("合并：CPU 来源是 Geekbench", [x["what"] for x in m["dim_sources"]["cpu"]] == ["Geekbench 6"],
          m["dim_sources"]["cpu"])
    check("合并：磁盘来源是 fio（不是 dd）", [x["what"] for x in m["dim_sources"]["disk"]] == ["fio"],
          m["dim_sources"]["disk"])
    check("合并：runs 计数", m["runs"] == 2)
    sc = BS.score(BS.extract_metrics(m["yabs"], extra=m["raw"]))
    cpu = sc["dimensions"]["cpu"]
    gb_keys = [it["key"] for it in cpu["items"] if it["weight"] > 0]
    check("合并后 CPU 按 Geekbench 算、不是粗测",
          not cpu.get("provisional") and not any(k.startswith("cpu_light") for k in gb_keys),
          (cpu["score"], gb_keys))

    m2 = B.merge_runs([new_quick])
    check("只有 quick：CPU 来源是粗测", [x["what"] for x in m2["dim_sources"]["cpu"]] == ["CPU 粗测"])
    check("空列表返回 None", B.merge_runs([]) is None)

    legacy = {"profile": "standard", "collected_at": 500, "raw": {},
              "yabs": {"cpu": {"model": "Old", "cores": 2, "freq": "2400.000 MHz"},
                       "mem": {"ram": 2097152}}}
    m3 = B.merge_runs([legacy])
    check("老版 standard（raw 为空）型号 / 核数从 YABS 补",
          m3["raw"].get("cpu_model") == "Old" and m3["raw"].get("cpu_cores") == 2
          and m3["raw"].get("ram_kib") == 2097152, m3["raw"])


def check_steal():
    """CPU 抢占率（steal）——超售的直接证据。"""
    from backend import bench_score as BS
    from backend import bench as BENCH

    # 1) 锚点存在且是反向指标（首项得分 > 末项得分）
    anc = BS._get({}, "cpu_steal_pct")
    check("steal 有锚点", bool(anc))
    check("steal 是反向指标（0% 满分）",
          bool(anc) and anc[0][1] > anc[-1][1], "首项 %s / 末项 %s" % (anc[0], anc[-1]) if anc else "")
    check("steal 窗口值也有锚点", bool(BS._get({}, "cpu_steal_window_pct")))

    # 2) 窗口值优先于累计值
    base = {"cpu_model": "X", "cpu_cores": 2, "ram_kib": 1048576}

    def steal_of(raw):
        sc = BS.score({"raw": raw})
        stab = (sc.get("dimensions") or {}).get("stability") or {}
        for it in stab.get("items") or []:
            if it["key"] == "cpu_steal_pct":
                return it
        return None

    r = dict(base); r["cpu_steal_pct"] = 0.0; r["cpu_steal_window_pct"] = 12.0
    it = steal_of(r)
    check("窗口值优先于累计值", it is not None and abs(it["value"] - 12.0) < 1e-6,
          it.get("value") if it else "无")

    r = dict(base); r["cpu_steal_pct"] = 0.0   # 无窗口值 → 退回累计值
    it = steal_of(r)
    check("没有窗口值时退回累计值", it is not None and abs(it["value"]) < 1e-6,
          it.get("value") if it else "无")

    # 3) 分数随抢占率单调下降
    scores = []
    for v in (0.0, 1.0, 3.0, 10.0, 30.0):
        r = dict(base); r["cpu_steal_window_pct"] = v
        it = steal_of(r)
        scores.append(it["score"] if it else None)
    check("抢占率越高分越低", all(scores[i] >= scores[i + 1] for i in range(len(scores) - 1)),
          str(scores))
    check("0% 抢占率满分", scores[0] == 100.0, scores[0])
    check("30% 抢占率很低分", scores[-1] is not None and scores[-1] < 25, scores[-1])

    # 4) _num 对空值返回 None（采集失败不能变成假 0）
    check("采集失败 → None（不是假 0）", BENCH._num("") is None and BENCH._num(None) is None)
    check("正常值能解析", BENCH._num("3.50") == 3.5)

    # 5) 采集脚本里有窗口采样 + 虚拟化类型
    bsrc = io.open(os.path.join(ROOT, "backend", "bench.py"), encoding="utf-8").read()
    check("采集脚本有窗口 steal 采样", "CPU_STEAL_WINDOW_PCT" in bsrc)
    check("窗口采样是两次采样的差值", "(s2-s1)*100/(t2-t1)" in bsrc)
    check("采集脚本有虚拟化类型", "VIRT_TYPE" in bsrc)


def main():
    test_score_value()
    test_reverse_metrics()
    test_quick_promotion()
    test_latency_group()
    test_latency_group_parsing()
    test_fix_yabs_json()
    test_memory_capacity()
    test_full_yabs_scoring()
    test_configurable_thresholds()
    test_cpu_light()
    test_parse_quick_cpu_light()
    test_latency_prefers_domestic()
    test_fix_yabs_empty_array()
    test_merge_runs()
    # ⚠️ 必须在统计之前调用 —— 以前放在 bad 算完之后，它的结果从来没被计入（失败也显示通过）
    check_steal()

    for ok, msg in results:
        print("%s  %s" % ("PASS" if ok else "FAIL", msg))
    bad = [m for ok, m in results if not ok]
    print("----")
    print("合计 %d 项，失败 %d 项" % (len(results), len(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
