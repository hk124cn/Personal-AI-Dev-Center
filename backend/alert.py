# -*- coding: utf-8 -*-
"""阈值告警（v1.4.45）。

复用 explain.py 的 findings，做「持续超阈值」判定：
  - bad 级（内存紧张 / 磁盘快满 / 在等磁盘 / CPU 被抢占 / 联系不上）连续 2 次采样 → 告警
  - warn 级（内存偏高 / 磁盘偏高 / 正在交换 / CPU 忙 / 负载偏高 / 磁盘在涨）连续 3 次 → 告警
  - info 级不告警（卡片上已标「留意」，不打扰）

为什么要「连续 N 次」：单次采样可能撞上瞬时尖峰（备份、编译、SSH 抖动），
直接弹告警会狼来了；连续出现才说明是持续状态，值得处理。

设计约束：
  1. 纯函数：evaluate_alerts() 不读写文件、不联网，输入采样窗口 + 上次活跃状态，输出结果。
  2. 有据可查：每条告警带 why / advice / basis（直接继承 explain 的结论），并带 since / 持续时长。
  3. 只报 warn/bad，info 不算告警；恢复时进 recovered，不静默消失。

用法：
    from backend.alert import evaluate_alerts
    res = evaluate_alerts(windows, active=prev_active, server_names=names)
"""
from datetime import datetime

LEVEL_ORDER = {"ok": 0, "info": 1, "warn": 2, "bad": 3}

# 连续采样次数阈值（仪表盘每 10 秒一次：bad 约 20s，warn 约 30s）
DEFAULT_RULES = {"warn": 3, "bad": 2}
MAX_WINDOW = 12  # 每次判定只看最近 12 次采样
MAX_RECOVERED = 10


def _finding_key(f):
    return f.get("title") or f.get("level") or "未知"


def _parse_ts(s):
    try:
        return datetime.fromisoformat(s)
    except (ValueError, TypeError):
        return None


def _duration_min(since, now):
    t = _parse_ts(since)
    if t is None:
        return 0
    mins = int((now - t).total_seconds() // 60)
    return max(0, mins)


def _consecutive_count(window, title, min_level):
    """从最近一次采样往前数，连续出现同 title 且级别 >= min_level 的次数。"""
    need = LEVEL_ORDER.get(min_level, 0)
    cnt = 0
    for snap in reversed(window or []):
        fs = snap.get("findings") or []
        hit = any(
            f.get("title") == title and LEVEL_ORDER.get(f.get("level"), 0) >= need
            for f in fs
        )
        if not hit:
            break
        cnt += 1
    return cnt


def evaluate_alerts(windows, active=None, now=None, server_names=None, rules=None):
    """评估持续超阈值告警。

    参数：
      windows: {server_id: [{"ts": iso, "findings": [finding, ...]}, ...]}（时间升序）
      active:  上次持久化的活跃告警 {key: alert_item}
      now:     当前时间（可注入，方便测试）
      server_names: {server_id: 显示名}
      rules:   {"warn": N, "bad": M} 连续次数阈值

    返回：
      {"active": [item, ...], "recovered": [item, ...], "state": {key: item}}
      active 按严重度降序、持续时长降序排列；state 供下次调用持久化传入。
    """
    merged = dict(DEFAULT_RULES)
    if rules:
        merged.update(rules)
    active = dict(active or {})
    now = now or datetime.now()
    names = server_names or {}

    new_active = {}
    recovered = []

    # 收集所有待评估的 key：本次采样里出现的 warn/bad + 上次仍活跃的 key（用于判断恢复）
    keys = set(active.keys())
    for sid, window in (windows or {}).items():
        if not window:
            continue
        for f in (window[-1].get("findings") or []):
            if f.get("level") in ("warn", "bad"):
                keys.add(f"{sid}::{_finding_key(f)}")

    for key in sorted(keys):
        sid, _, title = key.partition("::")
        window = (windows or {}).get(sid, [])[-MAX_WINDOW:]
        latest_f = None
        if window:
            for f in (window[-1].get("findings") or []):
                if f.get("title") == title and f.get("level") in ("warn", "bad"):
                    latest_f = f
                    break
        level = latest_f["level"] if latest_f else active.get(key, {}).get("level", "warn")
        needed = merged.get(level, 3)
        cnt = _consecutive_count(window, title, level)

        if latest_f and cnt >= needed:
            prev = active.get(key, {})
            # since 取首次满足连续条件的那次采样时间；老状态沿用原 since，避免重启后归零
            since = prev.get("since")
            if not since:
                idx = max(0, len(window) - cnt)
                since = (window[idx].get("ts") if idx < len(window) else None) or now.isoformat(timespec="seconds")
            new_active[key] = {
                "key": key,
                "server_id": sid,
                "server_name": names.get(sid, sid),
                "level": level,
                "title": title,
                "why": latest_f.get("why", ""),
                "advice": latest_f.get("advice", ""),
                "basis": latest_f.get("basis", []),
                "since": since,
                "duration_min": _duration_min(since, now),
                "samples": cnt,
            }
        elif key in active:
            item = dict(active[key])
            item["resolved_at"] = now.isoformat(timespec="seconds")
            recovered.append(item)

    # 活跃告警按严重度降序、持续时长降序
    ordered = sorted(
        new_active.values(),
        key=lambda a: (LEVEL_ORDER.get(a["level"], 0), a.get("duration_min", 0)),
        reverse=True,
    )
    return {
        "active": ordered,
        "recovered": recovered[-MAX_RECOVERED:],
        "state": new_active,
    }
