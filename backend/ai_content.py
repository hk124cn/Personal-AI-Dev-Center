# -*- coding: utf-8 -*-
"""L2 AI 上报内容规范化（v1.4.41）。

外部 AI 扫盘登记项目时，除基本信息外还可上报「进度 / 待办 / 功能清单 / 更新时间」，
本模块负责把这些自由格式的字段规范化成面板约定格式，供 app.py 的预检/commit 使用。

设计约束（与 L1 local_scan.py 一脉相承）：
  1. 纯函数：只做规范化，不读写 config、不写任何文件，方便单测。
  2. 只写非空：进度 0、空数组、占位符都视为「未上报」，不覆盖已有内容；
     非空的 progress/todos/lastUpdate 在用户预检勾选确认后覆盖（与 L1 对齐）。
  3. features 高危：历史上把自动项塞进 features 造成过 292 条脏数据。
     L2 只在「用户未手填（当前为空）」时接受 AI 上报的 features，绝不覆盖非空清单。
  4. 格式统一：todos -> [{id,name,done}]（pending 1..n / completed 100..，同 L1 与前端 mergeAPIData）；
     features -> [{name,done}]（同前端渲染）；progress -> 0..100 整数。
  5. 来源标记：写入方打 ai_content_at，与 L1 的 local_scanned_at 区分，避免数据混淆。

用法：
    content = normalize_reported(item_dict)   # 返回 {"progress":int|None,"todos":list|None,
                                              #        "features":list|None,"lastUpdate":str,
                                              #        "reported":bool}
"""
import re

_PLACEHOLDER = ("", "暂无", "尚未开始", "待定", "无", "none", "n/a", "null", "-")


def _is_placeholder(s) -> bool:
    return str(s or "").strip().lower() in _PLACEHOLDER


def _text(v) -> str:
    return "" if v is None else str(v).strip()


def normalize_progress(v):
    """进度 -> 0..100 整数；0 / 无效 / 未上报 -> None（不覆盖）。"""
    if v is None or isinstance(v, bool):
        return None
    try:
        m = re.search(r"-?\d+", str(v))
        if not m:
            return None
        n = int(m.group())
    except (ValueError, TypeError):
        return None
    if n <= 0:
        return None
    return max(0, min(100, n))


def normalize_todos(v):
    """待办 -> [{id,name,done}]；空 -> None。

    接受三种写法：
      - 字符串数组 ["甲","乙"]        -> 未完成
      - 对象数组 [{name,done}]        -> 保留 done
      - 对象数组 [{text,completed}]   -> 兼容别名
    已完成项 id 从 100 起（同 L1/前端），未完成从 1 起，避免与用户手填 id 冲突。
    """
    if not isinstance(v, (list, tuple)) or not v:
        return None
    pending, done = [], []
    for raw in v:
        if isinstance(raw, dict):
            name = _text(raw.get("name") or raw.get("text") or raw.get("title"))
            is_done = bool(raw.get("done", raw.get("completed", False)))
        else:
            name, is_done = _text(raw), False
        if not name or _is_placeholder(name):
            continue
        (done if is_done else pending).append(name)
    out = [{"id": i + 1, "name": n, "done": False} for i, n in enumerate(pending)]
    out += [{"id": 100 + i, "name": n, "done": True} for i, n in enumerate(done)]
    return out or None


def normalize_features(v):
    """功能清单 -> [{name,done}]；空 -> None。

    接受字符串数组（全部未完成）或 [{name,done}] / [{title,done}]。
    """
    if not isinstance(v, (list, tuple)) or not v:
        return None
    out = []
    for raw in v:
        if isinstance(raw, dict):
            name = _text(raw.get("name") or raw.get("title") or raw.get("text"))
            is_done = bool(raw.get("done", raw.get("completed", False)))
        else:
            name, is_done = _text(raw), False
        if not name or _is_placeholder(name):
            continue
        out.append({"name": name, "done": is_done})
    return out or None


def normalize_last_update(v) -> str:
    """更新时间：占位符/空 -> ''。"""
    return "" if _is_placeholder(v) else _text(v)


def normalize_reported(item: dict) -> dict:
    """把一个 AI 上报项目里的 L2 字段规范化成统一结构。

    返回 dict：
      progress / todos / features : 规范化后的值，None 表示未上报（不要覆盖）
      lastUpdate : 字符串，'' 表示未上报
      reported : 是否至少上报了一项 L2 内容（用于预检摘要/来源标记）
    """
    d = item if isinstance(item, dict) else {}
    prog = normalize_progress(d.get("progress"))
    todos = normalize_todos(d.get("todos"))
    feats = normalize_features(d.get("features"))
    lu = normalize_last_update(d.get("lastUpdate"))
    return {
        "progress": prog,
        "todos": todos,
        "features": feats,
        "lastUpdate": lu,
        "reported": prog is not None or todos is not None or feats is not None or bool(lu),
    }


def summary(content: dict) -> dict:
    """给预检 UI 用的精简摘要（不含具体条目，避免草案过大）。"""
    c = content or {}
    return {
        "progress": c.get("progress"),
        "todos": len(c.get("todos") or []),
        "features": len(c.get("features") or []),
        "lastUpdate": c.get("lastUpdate") or "",
        "reported": bool(c.get("reported")),
    }
