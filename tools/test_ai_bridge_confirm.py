# -*- coding: utf-8 -*-
"""AI Bridge 预检 / 勾选确认 / 配置备份恢复 回归（v1.4.35）。

覆盖用户提的两个真实问题：
  1. 预检后能不能区分「已接入 / 未接入 / 疑似服务器副本 / 白名单外」，并手动勾选再写。
  2. 已接入服务器、只是下载到本地开发的项目，会不会被重复登记或污染来源标记。
  3. 写入前自动备份 + 手动备份/预览/恢复。

用临时目录 monkeypatch CONFIG_PATH，绝不读写真实 config.json。
用法：python tools/test_ai_bridge_confirm.py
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

    tdir = tempfile.mkdtemp(prefix="_dc_ai_confirm_")
    tmp = os.path.join(tdir, "config.json")
    write_cfg(tmp, {
        "servers": [],
        "ai_bridge": {"enabled": True, "token": "tk", "allowed_roots": [r"D:\dev"]},
        "projects": [
            # 纯本地项目，已接入
            {"id": "local-1", "name": "已接入本地", "local_path": r"D:\dev\already",
             "server": "", "agent": "ai", "desc": "原描述"},
            # 服务器项目，下载到本地开发
            {"id": "srv-1", "name": "服务器项目", "local_path": r"D:\dev\srvcopy",
             "server": "腾讯云_上海", "remote_path": "/srv/proj", "agent": "-",
             "desc": "服务器上的原项目", "launch_exe": r"D:\dev\srvcopy\old.exe"},
        ],
    })
    orig = A.CONFIG_PATH
    A.CONFIG_PATH = Path(tmp)
    # 本用例验证令牌与勾选逻辑：强制远程模式，避免本地免令牌把 401 断言打破
    orig_local = A._ai_local_mode
    A._ai_local_mode = lambda: False
    tc = TestClient(A.app)
    HAI = {"X-AI-Token": "tk"}
    try:
        # ---- 1) check dry-run：不改 config，四类状态正确 ----
        payload = {"projects": [
            {"name": "新项目", "local_path": r"D:\dev\fresh"},
            {"name": "已接入本地", "local_path": r"D:\dev\already", "desc": "新描述"},
            {"name": "服务器项目", "local_path": r"D:\dev\srvcopy",
             "launch_exe": r"D:\dev\srvcopy\new.exe"},
            {"name": "外部", "local_path": r"E:\elsewhere\x"},
            {"name": "", "local_path": r"D:\dev\nofield"},
        ]}
        before = read_cfg(tmp)
        r = tc.post("/api/ai/check-projects", json=payload, headers=HAI)
        check("预检 200", r.status_code == 200, str(r.status_code))
        d = r.json()
        check("预检不改 config", read_cfg(tmp) == before)
        check("预检四类状态齐",
              set(d["counts"]) == {"new", "already", "server_copy", "out_of_whitelist", "invalid"},
              str(d["counts"]))
        items = {it["name"]: it for it in d["items"]}
        check("未接入 → new 且建议勾选",
              items["新项目"]["status"] == "new" and items["新项目"]["suggested"] is True)
        check("已接入 → already 且建议勾选",
              items["已接入本地"]["status"] == "already" and items["已接入本地"]["suggested"] is True)
        sc = items["服务器项目"]
        check("服务器副本 → server_copy 且默认不勾选",
              sc["status"] == "server_copy" and sc["suggested"] is False, str(sc))
        check("server_copy 带服务器名说明", "腾讯云_上海" in sc["reason"], sc["reason"])
        check("白名单外 → 不建议", items["外部"]["status"] == "out_of_whitelist"
              and items["外部"]["suggested"] is False)
        check("缺字段 → invalid", items[""]["status"] == "invalid")

        # ---- 2) 面板能读草案（不需要 AI 令牌）；AI 写入口仍需令牌 ----
        check("面板读草案无需 AI 令牌", tc.get("/api/ai/pending").status_code == 200)
        pend = tc.get("/api/ai/pending").json()
        check("草案有 5 项", pend["exists"] and len(pend["items"]) == 5)
        check("check 写接口仍需 AI 令牌",
              tc.post("/api/ai/check-projects", json=payload).status_code == 401)

        # ---- 3) 勾选确认：只写选中的 key ----
        k_new = items["新项目"]["key"]
        k_already = items["已接入本地"]["key"]
        r = tc.post("/api/ai/commit", json={"keys": [k_new, k_already]})
        check("确认写入 200", r.status_code == 200, str(r.status_code))
        cd = r.json()
        check("只提交 2 项", cd["committed"] == 2, str(cd))
        check("创建 1 更新 1", (cd["created"], cd["updated"]) == (1, 1), str(cd))
        cfg = read_cfg(tmp)
        check("服务器副本没被误写", len(cfg["projects"]) == 3, str(len(cfg["projects"])))
        check("确认后草案清空", tc.get("/api/ai/pending").json()["exists"] is False)
        newp = next(p for p in cfg["projects"] if p["name"] == "新项目")
        check("新项目 agent=ai", newp["agent"] == "ai")
        upd = next(p for p in cfg["projects"] if p["id"] == "local-1")
        check("已接入项目描述更新", upd["desc"] == "新描述", upd["desc"])

        # ---- 4) 服务器副本场景：勾它也只补本地字段，不改 agent/来源/服务器关联 ----
        tc.post("/api/ai/check-projects", json=payload, headers=HAI)
        k_srv = items["服务器项目"]["key"]
        r = tc.post("/api/ai/commit", json={"keys": [k_srv]})
        check("服务器副本确认 200", r.status_code == 200, str(r.status_code))
        cfg = read_cfg(tmp)
        sp = next(p for p in cfg["projects"] if p["id"] == "srv-1")
        check("服务器项目数不变（无重复）", len(cfg["projects"]) == 3)
        check("agent 不被改成 ai", sp["agent"] == "-", sp["agent"])
        check("server 关联保留", sp["server"] == "腾讯云_上海")
        check("desc 不被覆盖", sp["desc"] == "服务器上的原项目")
        check("结果标记 linked", r.json()["detail"][0]["result"] == "linked", str(r.json()["detail"]))
        check("只补空字段：old.exe 保留", sp["launch_exe"] == r"D:\dev\srvcopy\old.exe")
        check("打了 ai_local_copy_at", bool(sp.get("ai_local_copy_at")))

        # ---- 5) 备份：写入自动生成、手动创建、列表、预览、恢复 ----
        bdir = A._backup_dir()
        snaps = [p for p in bdir.glob("config_*.json")] if bdir.is_dir() else []
        check("写入前自动备份（两次 commit 各一份）", len(snaps) >= 2, str(len(snaps)))
        check("备份名格式合法", all(A._BACKUP_NAME_RE.match(p.name) for p in snaps))
        r = tc.post("/api/backup/create")
        check("手动备份 200", r.status_code == 200, str(r.status_code))
        bname = r.json()["name"]
        r = tc.get("/api/backup/list")
        check("备份列表含该备份", any(b["name"] == bname for b in r.json()["items"]))
        check("路径穿越备份名被拒", tc.get("/api/backup/preview",
              params={"name": "../config.json"}).status_code == 400)
        r = tc.get("/api/backup/preview", params={"name": bname})
        check("预览返回 200", r.status_code == 200, str(r.status_code))
        # 改动当前配置，再恢复应还原
        cur = read_cfg(tmp)
        cur["projects"] = []
        write_cfg(tmp, cur)
        r = tc.post("/api/backup/restore", json={"name": bname})
        check("恢复 200", r.status_code == 200, str(r.status_code))
        restored = read_cfg(tmp)
        check("恢复后项目还原", len(restored["projects"]) == 3, str(len(restored["projects"])))
        check("恢复前留安全快照", bool(r.json().get("safety_backup")))
        before_restore_count = len(list(bdir.glob("config_*.json")))
        check("备份保留不超过 10", before_restore_count <= 10, str(before_restore_count))
    finally:
        A.CONFIG_PATH = orig
        A._ai_local_mode = orig_local

    # ---- 静态断言 ----
    src = io.open(os.path.join(ROOT, "backend", "app.py"), encoding="utf-8").read()
    check("静态：有 precheck 接口", '@app.post("/api/ai/check-projects")' in src)
    check("静态：有 commit 接口", '@app.post("/api/ai/commit")' in src)
    check("静态：commit 用草案 payload", 'it.get("payload", {})' in src)
    check("静态：服务器副本不改 agent", 'existing.get("server")' in src and 'ai_local_copy_at' in src)

    for ok, msg in results:
        print(f"{'PASS' if ok else 'FAIL'}  {msg}")
    bad = [m for ok, m in results if not ok]
    print("----")
    print(f"合计 {len(results)} 项，失败 {len(bad)} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
