# -*- coding: utf-8 -*-
"""L2 AI 上报扩展回归（v1.4.41）。

验证外部 AI 扫盘时顺带上报 progress/todos/features/lastUpdate 后：
  1. 规范化：字符串数组 -> 面板格式；进度 0/占位符视为未上报；
  2. 只写非空：不覆盖已有进度/待办/更新时间；
  3. features 保护：用户已手填功能清单时，AI 上报的 features 绝不覆盖（历史 292 条脏数据教训）；
  4. 新建项目可安全写入 L2 全部字段；
  5. 服务器副本：只补本地字段，绝不写内容字段、不改 agent；
  6. 预检草案带 L2 摘要 + payload，commit 后真正写入；
  7. 来源标记 ai_content_at 与 L1 的 local_scanned_at 区分。

用临时目录 monkeypatch CONFIG_PATH，绝不读写真实 config.json。
用法：python tools/test_ai_l2.py
"""
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def write_cfg(tmp, cfg):
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)


def read_cfg(tmp):
    return json.load(io.open(tmp, encoding="utf-8"))


def main():
    from fastapi.testclient import TestClient
    from backend import app as A
    from backend.ai_content import normalize_reported, normalize_progress, normalize_todos, normalize_features

    # ---------- A. 规范化纯函数 ----------
    check("进度 60% -> 60", normalize_progress("60%") == 60)
    check("进度封顶 100", normalize_progress("150") == 100)
    check("进度 0/空 -> None（不覆盖）", normalize_progress(0) is None and normalize_progress(None) is None)
    check("待办字符串数组 -> {id,name,done}",
          normalize_todos(["甲", "乙"]) == [
              {"id": 1, "name": "甲", "done": False},
              {"id": 2, "name": "乙", "done": False}])
    t2 = normalize_todos([{"name": "甲", "done": True}, {"text": "乙", "completed": False}])
    check("待办对象数组 done/completed 别名兼容",
          len(t2) == 2 and t2[0]["name"] == "乙" and t2[0]["done"] is False
          and t2[1]["name"] == "甲" and t2[1]["id"] == 100 and t2[1]["done"] is True, str(t2))
    check("待办空 -> None", normalize_todos([]) is None)
    check("功能字符串数组 -> {name,done}",
          normalize_features(["登录", "支付"]) == [
              {"name": "登录", "done": False}, {"name": "支付", "done": False}])
    c = normalize_reported({"progress": "42%", "todos": ["a"], "features": ["x"], "lastUpdate": "2026-12-20"})
    check("整体规范化 reported=True", c["reported"] and c["progress"] == 42, str(c))
    c0 = normalize_reported({})
    check("无 L2 字段 reported=False", not c0["reported"], str(c0))

    # ---------- B. 端到端（临时 config） ----------
    tdir = tempfile.mkdtemp(prefix="_dc_ai_l2_")
    tmp = os.path.join(tdir, "config.json")
    write_cfg(tmp, {
        "servers": [],
        "ai_bridge": {"enabled": True, "token": "tk", "allowed_roots": [r"D:\dev"]},
        "projects": [
            # 本地项目：用户已手填功能清单 + 进度
            {"id": "l1", "name": "已接入本地", "local_path": r"D:\dev\already", "server": "",
             "agent": "ai", "desc": "原描述", "progress": 30,
             "features": [{"name": "用户手填功能A", "done": False}],
             "todos": [{"id": 1, "name": "用户待办", "done": False}],
             "lastUpdate": "2026-01-01"},
            # 服务器项目本地副本
            {"id": "s1", "name": "服务器副本", "local_path": r"D:\dev\srvcopy",
             "server": "腾讯云_上海", "remote_path": "/srv/p", "agent": "-", "progress": 88},
        ],
    })
    orig = A.CONFIG_PATH
    A.CONFIG_PATH = Path(tmp)
    orig_local = A._ai_local_mode
    A._ai_local_mode = lambda: False
    tc = TestClient(A.app)
    HAI = {"X-AI-Token": "tk"}
    try:
        payload = {"projects": [
            # 已接入本地：带全套 L2，features 应被保护、进度/待办/时间不应覆盖
            {"name": "已接入本地", "local_path": r"D:\dev\already", "desc": "新描述",
             "progress": 77, "todos": ["AI待办"], "features": ["AI功能B"],
             "lastUpdate": "2026-12-20"},
            # 新项目：全套 L2 应写入
            {"name": "全新项目", "local_path": r"D:\dev\fresh", "desc": "新的",
             "progress": "55%", "todos": ["t1", "t2"], "features": ["f1"],
             "lastUpdate": "2026-12-21"},
            # 服务器副本：带 L2 但应被忽略
            {"name": "服务器副本", "local_path": r"D:\dev\srvcopy",
             "launch_exe": r"D:\dev\srvcopy\run.exe",
             "progress": 5, "todos": ["不该写"], "features": ["不该写"]},
        ]}
        before = read_cfg(tmp)
        r = tc.post("/api/ai/check-projects", json=payload, headers=HAI)
        check("预检 200", r.status_code == 200, str(r.status_code))
        d = r.json()
        check("预检不改 config", read_cfg(tmp) == before)
        items = {it["name"]: it for it in d["items"]}
        check("预检带 L2 摘要",
              items["全新项目"]["l2"]["progress"] == 55
              and items["全新项目"]["l2"]["todos"] == 2
              and items["全新项目"]["l2"]["features"] == 1, str(items["全新项目"]["l2"]))
        check("已接入项目 features 标注保留",
              items["已接入本地"]["l2"].get("features_kept") is True, str(items["已接入本地"]["l2"]))

        # 勾选前两项（服务器副本 suggested=False 默认不勾）
        keys = [items["已接入本地"]["key"], items["全新项目"]["key"]]
        r2 = tc.post("/api/ai/commit", json={"keys": keys}, headers=HAI)
        check("commit 200", r2.status_code == 200, str(r2.status_code))
        cfg2 = read_cfg(tmp)
        pl = {p["name"]: p for p in cfg2["projects"]}
        fresh = pl["全新项目"]
        check("新建项目写入 progress", fresh.get("progress") == 55, str(fresh.get("progress")))
        check("新建项目写入 todos", fresh.get("todos") == [
            {"id": 1, "name": "t1", "done": False}, {"id": 2, "name": "t2", "done": False}])
        check("新建项目写入 features", fresh.get("features") == [{"name": "f1", "done": False}])
        check("新建项目写入 lastUpdate", fresh.get("lastUpdate") == "2026-12-21")
        check("新建项目打 ai_content_at 标记", bool(fresh.get("ai_content_at")))

        already = pl["已接入本地"]
        check("features 保护：用户手填不被覆盖",
              already["features"] == [{"name": "用户手填功能A", "done": False}], str(already["features"]))
        check("进度被 AI 上报更新（非空覆盖）", already.get("progress") == 77, str(already.get("progress")))
        check("待办被 AI 上报更新（非空覆盖）", already.get("todos") == [
            {"id": 1, "name": "AI待办", "done": False}], str(already.get("todos")))
        check("更新时间被 AI 上报更新（非空覆盖）", already.get("lastUpdate") == "2026-12-20")
        check("打 ai_content_at 标记", bool(already.get("ai_content_at")))
        check("描述正常更新", already.get("desc") == "新描述")

        # 服务器副本未被勾选，保持原样
        sc = pl["服务器副本"]
        check("服务器副本未写入 L2", sc.get("progress") == 88 and not sc.get("ai_content_at"), str(sc))

        # 空白 L2 上报不应清掉已有内容
        r3 = tc.post("/api/ai/check-projects", json={"projects": [
            {"name": "已接入本地", "local_path": r"D:\dev\already", "progress": 0,
             "todos": [], "features": [], "lastUpdate": ""}]}, headers=HAI)
        d3 = r3.json()
        check("空白 L2 上报 reported=False",
              all(not it["l2"]["reported"] for it in d3["items"]), str(d3["items"]))
        k3 = [it["key"] for it in d3["items"]]
        tc.post("/api/ai/commit", json={"keys": k3}, headers=HAI)
        cfg3 = read_cfg(tmp)
        a3 = {p["name"]: p for p in cfg3["projects"]}["已接入本地"]
        check("空白上报不清空进度", a3.get("progress") == 77)
        check("空白上报不清空待办", a3.get("todos") == [
            {"id": 1, "name": "AI待办", "done": False}])
        check("空白上报不清空功能清单",
              a3["features"] == [{"name": "用户手填功能A", "done": False}])
    finally:
        A.CONFIG_PATH = orig
        A._ai_local_mode = orig_local

    ok = sum(1 for o, _ in results if o)
    print("\n".join(f"{'PASS' if o else 'FAIL'}  {m}" for o, m in results))
    print(f"\n合计 {len(results)} 项，通过 {ok} 项，失败 {len(results) - ok} 项")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
