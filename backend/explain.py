# -*- coding: utf-8 -*-
"""可解释状态（v1.4.42）。

把监控指标翻译成人话：不只报数字，还说清「为什么是这个数」和「要不要管」。
参考 myvps.litneo.com 的 why()/basis 思路，但剥掉拟人化外壳，保持面板克制风格。

设计约束：
  1. 纯函数：输入 metrics + 可选 history，输出结论，不读写任何文件、不联网。
  2. 有据可查：每条结论都带 basis（来源指标 + 数值），不凭感觉下判断。
  3. 消歧优先：内存高不等于紧张——swap 没动时多为缓存占用，别一上来就报警。
     swap 数据来自已有的 /proc/meminfo（SwapTotal/SwapFree），零额外 SSH 开销。
  4. 分级：ok / info / warn / bad，取所有发现里最高级作为整体状态。
  5. 不动拟人化、不加造物：只输出 level/title/why/advice/basis/findings。

用法：
    from backend.explain import explain_metrics
    result = explain_metrics(metrics, history=history)
"""
import re

LEVEL_ORDER = {"ok": 0, "info": 1, "warn": 2, "bad": 3}


def _num(v):
    """把可能是 None / 字符串的数字统一成 float，失败返回 None。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None


def _fmt(v, unit="%", digits=1):
    n = _num(v)
    if n is None:
        return "—"
    return f"{round(n, digits)}{unit}"


def _finding(level, title, why, advice, basis):
    return {"level": level, "title": title, "why": why, "advice": advice, "basis": basis}


def _swap_growth(history):
    """从历史 swap_used_mb 序列估算每小时增长 MB。样本不足返回 None。"""
    if not history or len(history) < 3:
        return None
    pts = []
    for h in history:
        v = _num(h.get("swap_used_mb"))
        ts = h.get("ts")
        if v is None or not ts:
            continue
        try:
            from datetime import datetime
            t = datetime.fromisoformat(ts)
        except (ValueError, TypeError):
            continue
        pts.append((t, v))
    if len(pts) < 3:
        return None
    pts.sort(key=lambda x: x[0])
    span_h = (pts[-1][0] - pts[0][0]).total_seconds() / 3600
    if span_h < 0.05:
        return None
    delta = pts[-1][1] - pts[0][1]
    return round(delta / span_h, 1)  # MB/小时，负数=在回收


def _disk_growth(history):
    """从历史 disk_percent 序列估算每小时增长百分点。样本不足返回 None。"""
    if not history or len(history) < 3:
        return None
    pts = []
    for h in history:
        p = _num(h.get("disk_percent"))
        ts = h.get("ts")
        if p is None or not ts:
            continue
        try:
            from datetime import datetime
            t = datetime.fromisoformat(ts)
        except (ValueError, TypeError):
            continue
        pts.append((t, p))
    if len(pts) < 3:
        return None
    pts.sort(key=lambda x: x[0])
    span_h = (pts[-1][0] - pts[0][0]).total_seconds() / 3600
    if span_h < 0.05:
        return None
    delta = pts[-1][1] - pts[0][1]
    if delta <= 0:
        return None
    return round(delta / span_h, 2)  # 百分点/小时


def explain_metrics(metrics: dict, history=None) -> dict:
    """把一次监控采样解释成三段式结论。

    返回：
      level: ok/info/warn/bad
      title: 一句话状态（卡片摘要）
      why: 归因（为什么是这个数）
      advice: 要不要管、管什么
      basis: [{label, text}] 每个判断依据的原始指标
      findings: 全部发现（详情弹窗可展开）
    """
    m = metrics if isinstance(metrics, dict) else {}
    status = m.get("status")
    findings = []

    # 1) 采集失败 —— 最高优先级，别拿半截数据硬解释
    if status == "error" or m.get("error"):
        err = str(m.get("error") or "采集失败")
        findings.append(_finding(
            "bad", "联系不上", "这次没采到数据，不是指标异常，是连接本身没通。",
            "先看这台机器的 SSH 和网络；其它机器正常的话，多半是它自己的问题。",
            [{"label": "采集状态", "text": "error"}, {"label": "错误", "text": err[:120]}]))
    else:
        cpu = _num(m.get("cpu_percent"))
        iowait = _num(m.get("iowait_percent"))
        steal = _num(m.get("steal_percent"))
        mem = _num(m.get("mem_percent"))
        disk = _num(m.get("disk_percent"))
        load1 = _num(m.get("load1"))
        cores = _num(m.get("cpu_cores"))
        swap_used = _num(m.get("swap_used_mb"))
        swap_growth = _swap_growth(history)

        # 2) steal：被宿主机抢走 CPU（共享 VPS 常见，用户以前踩过）
        if steal is not None and steal >= 10:
            lv = "bad" if steal >= 25 else "warn"
            findings.append(_finding(
                lv, "CPU 被抢占", f"宿主机抢走了 {_fmt(steal)} 的 CPU 时间，不是这台机器在算。",
                "共享宿主机太吵。持续被抢就考虑换机或找商家，别误判成自己程序慢。",
                [{"label": "steal", "text": _fmt(steal)},
                 {"label": "CPU 使用率", "text": _fmt(cpu) + "（已剔除 steal/iowait）"}]))

        # 3) iowait：在等磁盘，不是算不过来（v1.4.33 口径修正的延续）
        if iowait is not None and iowait >= 20:
            lv = "bad" if iowait >= 40 else "warn"
            findings.append(_finding(
                lv, "在等磁盘", f"CPU 有 {_fmt(iowait)} 的时间在等磁盘响应，不是算不过来。",
                "查磁盘 I/O：是不是数据库/备份在跑，或云盘本身慢。CPU 数字低不代表没事。",
                [{"label": "iowait", "text": _fmt(iowait)},
                 {"label": "CPU 使用率", "text": _fmt(cpu)}]))

        # 4) 内存：先消歧，再分级（v1.4.43：60% 和 90% 不能再压成同一句「内存紧张」）
        if mem is not None:
            swap_moved = swap_used is not None and swap_used > 0
            # swap 已用量是**累计状态**，不是实时压力：换出去的页可能长期不回收。
            # 只有「还在涨」才是实时压力信号；否则按内存占用本身分层，别把所有 swap 占用都叫紧张。
            swap_growing = swap_growth is not None and swap_growth > 1
            mtxt = _fmt(mem)
            stxt = f"{round(swap_used)}MB" if swap_moved else "0MB"

            if swap_growing:
                # swap 正在涨 = 真正在交换，内存再低也要管；内存同时高就是 red alert
                if mem >= 85:
                    findings.append(_finding(
                        "bad", "内存紧张",
                        f"内存用了 {mtxt}，swap 涨到 {stxt} 且还在涨（{swap_growth}MB/小时）—— 这是真紧张，不是缓存。",
                        "查大内存进程；先别急着加内存，看看是不是某个服务异常膨胀。",
                        [{"label": "内存", "text": mtxt},
                         {"label": "swap 已用", "text": stxt},
                         {"label": "swap 增速", "text": f"{swap_growth}MB/小时"}]))
                else:
                    findings.append(_finding(
                        "warn", "正在交换",
                        f"内存只用了 {mtxt}，但 swap 以 {swap_growth}MB/小时 涨到 {stxt} —— 有进程在被换出，这是真紧张。",
                        "查是谁在吃内存；swap 持续涨会拖慢整台机器。",
                        [{"label": "内存", "text": mtxt},
                         {"label": "swap 已用", "text": stxt},
                         {"label": "swap 增速", "text": f"{swap_growth}MB/小时"}]))
            elif mem >= 95:
                findings.append(_finding(
                    "bad", "内存紧张",
                    f"内存用了 {mtxt}，已经快满了 —— 这是真紧张，不是缓存。",
                    "立刻查大内存进程；必要时重启异常服务，别等 OOM。",
                    [{"label": "内存", "text": mtxt},
                     {"label": "swap 已用", "text": stxt}]))
            elif mem >= 90:
                findings.append(_finding(
                    "warn", "内存紧张",
                    f"内存用了 {mtxt}" + (f"，swap 也有 {stxt} 占用" if swap_moved else "，已经很高") + " —— 这是真紧张，不是缓存。",
                    "查大内存进程；先别急着加内存，看看是不是某个服务异常膨胀。",
                    [{"label": "内存", "text": mtxt},
                     {"label": "swap 已用", "text": stxt}]))
            elif mem >= 75 and swap_moved:
                # 79% + 1533MB 这类：偏高但 swap 没在涨，黄色「注意」，和 90%+ 的真紧张区分开
                findings.append(_finding(
                    "warn", "内存偏高",
                    f"内存用了 {mtxt}，swap 有 {stxt} 占用但没继续涨 —— 比纯缓存占用要多留意，但还不是正在交换。",
                    "先观察 swap 会不会涨；涨了才是真紧张，到时候查大内存进程。",
                    [{"label": "内存", "text": mtxt},
                     {"label": "swap 已用（没在涨）", "text": stxt}]))
            elif mem >= 60:
                # 60~75% + swap 占用 → 蓝色「留意」，明确说 swap 是历史残留
                tail = f"，swap 里的 {stxt} 是历史换出的页，没在涨" if swap_moved else "，但 swap 没动"
                findings.append(_finding(
                    "info", "内存看着高",
                    f"内存用了 {mtxt}{tail} —— 多半是缓存占用，不是真紧张。",
                    "通常不用管。真要确认就看 swap 有没有开始涨；swap 一动才是信号。",
                    [{"label": "内存", "text": mtxt},
                     {"label": "swap 已用", "text": f"{stxt}（没在涨）" if swap_moved else stxt}]))
            elif swap_moved:
                findings.append(_finding(
                    "info", "swap 有历史占用",
                    f"swap 用了 {stxt}，但内存只用了 {mtxt} —— 现在内存是空的，多半是以前换出去的页还没收回来。",
                    "看 swap 还在不在涨；不涨就不用管。真紧张是内存和 swap 一起高。",
                    [{"label": "内存", "text": mtxt},
                     {"label": "swap 已用（累计）", "text": stxt}]))
            # mem < 60 且 swap 没涨不单独出 finding，交给末尾兜底的「没事，不用管」统一表达

        # 5) 磁盘：看占用 + 历史增速，能预测就预测
        if disk is not None:
            growth = _disk_growth(history)
            if disk >= 90:
                findings.append(_finding(
                    "bad", "磁盘快满", f"根分区用了 {_fmt(disk, digits=0)}，快没空间了。",
                    "立刻清日志/旧备份。满了会写不进东西，比内存紧张严重得多。",
                    [{"label": "磁盘", "text": _fmt(disk, digits=0)}]))
            elif disk >= 80:
                findings.append(_finding(
                    "warn", "磁盘偏高", f"根分区用了 {_fmt(disk, digits=0)}，该留意了。",
                    "看看大文件在哪，别等满了再处理。",
                    [{"label": "磁盘", "text": _fmt(disk, digits=0)}]))
            elif growth and growth > 0.5:
                remain_h = (100 - disk) / growth
                unit = "小时" if remain_h < 48 else "天"
                val = round(remain_h) if remain_h < 48 else round(remain_h / 24)
                findings.append(_finding(
                    "warn", "磁盘在涨", f"磁盘目前 {_fmt(disk, digits=0)}，按最近速度约 {val} {unit}后会满。",
                    "现在占用不高，但涨得快，趁早查是谁在写。",
                    [{"label": "磁盘", "text": _fmt(disk, digits=0)},
                     {"label": "增速", "text": f"{growth} 百分点/小时"}]))

        # 6) CPU / 负载：结合核数看，别把 4 核的 3.5 当高负载
        if cpu is not None and cpu >= 85:
            findings.append(_finding(
                "warn" if cpu < 95 else "bad", "CPU 忙",
                f"CPU 用了 {_fmt(cpu)}，确实在算。（iowait {_fmt(iowait)} / steal {_fmt(steal)} 已单列）",
                "看是哪个进程吃满。如果同时 iowait 高，先解决磁盘问题。",
                [{"label": "CPU", "text": _fmt(cpu)},
                 {"label": "iowait", "text": _fmt(iowait)},
                 {"label": "steal", "text": _fmt(steal)}]))
        if load1 is not None and cores and cores > 0 and load1 / cores > 1.5:
            findings.append(_finding(
                "warn", "负载偏高", f"一分钟负载 {round(load1, 2)}，{round(cores)} 核，平均每个核排了 {round(load1 / cores, 2)} 个任务。",
                "持续超出核数说明任务排队，查进程。",
                [{"label": "load1", "text": round(load1, 2)}, {"label": "核数", "text": round(cores)}]))

        # 7) 没发现任何异常
        if not findings:
            findings.append(_finding(
                "ok", "没事，不用管", "CPU、内存、磁盘、负载都在正常范围，没发现需要处理的信号。",
                "不用管。",
                [{"label": "CPU", "text": _fmt(cpu)}, {"label": "内存", "text": _fmt(mem)},
                 {"label": "磁盘", "text": _fmt(disk, digits=0)}]))

    # 取最高级别；同级取第一个（按上面的优先级顺序）
    top = max(findings, key=lambda f: LEVEL_ORDER.get(f["level"], 0))
    return {
        "level": top["level"],
        "title": top["title"],
        "why": top["why"],
        "advice": top["advice"],
        "basis": top["basis"],
        "findings": findings,
    }


def parse_swap(meminfo: str) -> float:
    """从 /proc/meminfo 文本里解析 swap 已用量（MB）。供采集端调用。"""
    total = free = None
    for line in (meminfo or "").splitlines():
        if line.startswith("SwapTotal:"):
            m = re.search(r"(\d+)", line)
            total = int(m.group(1)) if m else None
        elif line.startswith("SwapFree:"):
            m = re.search(r"(\d+)", line)
            free = int(m.group(1)) if m else None
    if total is None or free is None:
        return 0.0
    return round(max(0, total - free) / 1024)
