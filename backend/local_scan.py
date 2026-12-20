# -*- coding: utf-8 -*-
"""本地项目内容扫描（v1.4.40, L1）。

面板侧功能：直接读本地项目目录下的 PROGRESS.md / TODO.md / ISSUES.md / README.md，
复用 sync.py 的解析器，把「进度 / 待办 / 内容更新时间」写回 config.json 对应本地项目。

设计约束：
  1. 只读扫描 + 只写非空：解析不到就保留用户手填值（同 AI Bridge「只写不删」哲学）。
  2. 只碰纯本地项目（server 为空且有 local_path）；服务器项目的本地副本走同步管道，不插手。
  3. 路径必须在 allowed_roots 白名单内，防 config 被篡改后读任意目录。
  4. 不碰 features —— 历史上把问题/自动项塞进 features 造成过 292 条脏数据，
     features 归 LLM（L3）或手填，本模块绝不写。
  5. 所有解析函数复用 sync.py，不重复造轮子；sync 导入失败时降级为内置极简解析。

用法（由 app.py 路由调用）：
    details = apply_scans(config, allowed_roots, project_ids=None)
    changed = any(d["changed"] for d in details)
    if changed: backup = _auto_backup_config(); save_config(config)
"""
from pathlib import Path
from datetime import datetime

SCAN_FILES = ("PROGRESS.md", "TODO.md", "ISSUES.md", "README.md")
_PLACEHOLDER = ("", "暂无", "尚未开始", "待定", "无", "none", "n/a")


def _read(p: Path) -> str:
    if not p.is_file():
        return ""
    try:
        return p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _is_placeholder(s: str) -> bool:
    return (s or "").strip().lower() in _PLACEHOLDER


def _parsers():
    """复用 sync.py 的解析器；导入失败时给极简兜底（保证模块独立可用）。"""
    try:
        from backend.sync import (
            parse_todo_md, parse_progress_md, parse_issues_md, parse_generic_md,
        )
        return parse_todo_md, parse_progress_md, parse_issues_md, parse_generic_md
    except Exception:
        import re

        def todo(content):
            pending, done = [], []
            for line in content.splitlines():
                m = re.match(r"^\s*-\s*\[(x|X| )\]\s+(.+)", line.strip())
                if not m:
                    continue
                item = {"name": m.group(2).strip(), "done": m.group(1).lower() == "x"}
                (done if item["done"] else pending).append(item)
            return {"pending": pending, "completed": done}

        def prog(content):
            m = re.search(r"当前进度[：:]\s*(\d+)%", content)
            u = re.search(r"最后更新[：:]\s*(.+)", content)
            return {"progress": int(m.group(1)) if m else 0,
                    "last_update": u.group(1).strip() if u else ""}

        def issues(content):
            return {"current": [l.strip()[2:].strip() for l in content.splitlines()
                                if l.strip().startswith("- ") and "暂无" not in l]}

        def generic(content):
            m = re.search(r"(?:进度|progress)[：:]\s*(\d+)%", content, re.IGNORECASE)
            return {"progress": int(m.group(1)) if m else None}
        return todo, prog, issues, generic


def scan_project(local_path: str) -> dict:
    """只读扫描单个本地项目目录。不写任何文件。"""
    out = {
        "local_path": local_path, "found": [], "error": "",
        "progress": None, "todos": None, "issues": None,
        "lastUpdate": "", "latest_mtime": "",
    }
    d = Path(local_path)
    if not d.is_dir():
        out["error"] = "目录不存在"
        return out

    p_todo, p_prog, p_issues, p_generic = _parsers()
    contents = {}
    for name in SCAN_FILES:
        txt = _read(d / name)
        if txt.strip():
            contents[name] = txt
            out["found"].append(name)
    if not contents:
        return out

    # 进度：PROGRESS.md 优先，README 兜底（0 视为未解析到，同前端约定）
    if "PROGRESS.md" in contents:
        pv = p_prog(contents["PROGRESS.md"])
        if pv.get("progress", 0) > 0:
            out["progress"] = int(pv["progress"])
        lu = pv.get("last_update", "")
        if not _is_placeholder(lu):
            out["lastUpdate"] = lu.strip()
    if out["progress"] is None and "README.md" in contents:
        gv = p_generic(contents["README.md"])
        if gv.get("progress"):
            out["progress"] = int(gv["progress"])

    # 待办：TODO.md → 前端数组格式（pending id 1..n，completed id 100..，同 mergeAPIData）
    if "TODO.md" in contents:
        tv = p_todo(contents["TODO.md"])
        todos = [{"id": i + 1, "name": t["name"], "done": False}
                 for i, t in enumerate(tv.get("pending", []))]
        todos += [{"id": 100 + i, "name": t["name"], "done": True}
                  for i, t in enumerate(tv.get("completed", []))]
        if todos:
            out["todos"] = todos

    # 问题：ISSUES.md 当前问题（附带报告，不写 config，避免污染 features）
    if "ISSUES.md" in contents:
        iv = p_issues(contents["ISSUES.md"])
        cur = iv.get("current", []) if isinstance(iv, dict) else []
        if cur:
            out["issues"] = cur

    # 内容更新时间兜底：扫描到的文件里最新的 mtime
    try:
        mtimes = [(d / n).stat().st_mtime for n in out["found"]]
        if mtimes:
            out["latest_mtime"] = datetime.fromtimestamp(max(mtimes)).isoformat(timespec="seconds")
    except OSError:
        pass
    return out


def apply_scans(config: dict, allowed_roots, project_ids=None) -> list:
    """扫描并就地修改 config（调用方负责备份与保存）。

    返回每项 detail：{id,name,local_path,found,changed,fields,progress,todos_count,error}。
    """
    wanted = set(project_ids or [])
    roots = [str(r) for r in (allowed_roots or [])]
    details = []
    for p in config.get("projects", []):
        lp = p.get("local_path") or ""
        if not lp or p.get("server"):
            continue  # 只处理纯本地项目
        if wanted and p.get("id") not in wanted:
            continue

        # 白名单校验（大小写不敏感，统一反斜杠），防 config 篡改后读任意路径
        norm_lp = lp.replace("/", "\\").lower()
        in_root = bool(roots) and any(
            norm_lp.startswith(r.replace("/", "\\").rstrip("\\").lower() + "\\")
            for r in roots if r.strip()
        )
        if not in_root:
            details.append({"id": p.get("id"), "name": p.get("name"), "local_path": lp,
                            "found": [], "changed": False, "fields": [], "error": "不在白名单目录内"})
            continue

        scan = scan_project(lp)
        fields = []
        if scan["progress"] is not None and scan["progress"] != p.get("progress"):
            p["progress"] = scan["progress"]
            fields.append("progress")
        if scan["todos"] is not None and scan["todos"] != p.get("todos"):
            p["todos"] = scan["todos"]
            fields.append("todos")
        # 明确写在 PROGRESS.md 的「最后更新」是权威值，可变；
        # mtime 只是自动推测，仅用于填空，绝不覆盖用户手填的时间文本。
        lu = scan["lastUpdate"]
        if lu and lu != p.get("lastUpdate"):
            p["lastUpdate"] = lu
            fields.append("lastUpdate")
        elif not p.get("lastUpdate") and scan["latest_mtime"]:
            p["lastUpdate"] = scan["latest_mtime"]
            fields.append("lastUpdate")
        if fields:
            p["local_scanned_at"] = datetime.now().isoformat(timespec="seconds")

        details.append({
            "id": p.get("id"), "name": p.get("name"), "local_path": lp,
            "found": scan["found"], "changed": bool(fields), "fields": fields,
            "progress": scan["progress"],
            "todos_count": len(scan["todos"]) if scan["todos"] is not None else None,
            "issues_count": len(scan["issues"]) if scan["issues"] else 0,
            "error": scan["error"],
        })
    return details
