# -*- coding: utf-8 -*-
"""L1 本地项目内容扫描回归（v1.4.40）。

覆盖：
  1. scan_project 解析 PROGRESS/TODO/ISSUES/README，复用 sync parser 的格式
  2. 只写非空：解析不到 / 0% / 占位符 不覆盖用户手填值
  3. 不碰 features（防历史脏数据事故）
  4. 只处理纯本地项目（server 为空 + local_path）；服务器副本跳过
  5. 白名单校验
  6. 接口：写前自动备份 + save_config，无变化不写
  7. 前端：按钮 / 函数 / i18n key 存在

用临时目录 monkeypatch CONFIG_PATH，绝不读写真实 config.json。
用法：python tools/test_local_scan.py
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
        json.dump(cfg, fh, ensure_ascii=False)


def read_cfg(tmp):
    return json.load(io.open(tmp, encoding="utf-8"))


def mkproj(root, name, files):
    d = Path(root) / name
    d.mkdir(parents=True, exist_ok=True)
    for fn, content in files.items():
        (d / fn).write_text(content, encoding="utf-8")
    return str(d)


def main():
    from backend import local_scan as LS
    from fastapi.testclient import TestClient
    from backend import app as A

    tdir = tempfile.mkdtemp(prefix="_dc_local_scan_")
    work = os.path.join(tdir, "dev")
    os.makedirs(work, exist_ok=True)

    # ---- 1) 解析格式 ----
    p1 = mkproj(work, "proj1", {
        "PROGRESS.md": "# Progress\n\n## 整体进度\n\n- 当前进度: 65%\n- 最后更新: 2026-12-18\n\n## 里程碑\n\n- [x] v0.1 框架\n",
        "TODO.md": "# TODO\n\n## 待办\n\n- [ ] 写测试\n- [ ] 发版\n\n## 已完成\n\n- [x] 初始化\n",
        "ISSUES.md": "# Issues\n\n## 当前问题\n\n- 首页白屏\n- 暂无已知问题\n",
        "README.md": "# Proj1\n\n一个测试项目\n",
    })
    s = LS.scan_project(p1)
    check("解析 progress 65%", s["progress"] == 65, str(s["progress"]))
    check("解析 lastUpdate", s["lastUpdate"] == "2026-12-18", s["lastUpdate"])
    check("解析 todos pending/completed", len(s["todos"]) == 3 and
          [t["done"] for t in s["todos"]] == [False, False, True], str(s["todos"]))
    check("todo id 规则 1..n / 100..", s["todos"][0]["id"] == 1 and s["todos"][2]["id"] == 100)
    check("解析 issues 当前(跳过暂无)", s["issues"] == ["首页白屏"], str(s["issues"]))
    check("found 四个文件", len(s["found"]) == 4, str(s["found"]))
    check("latest_mtime 有值", bool(s["latest_mtime"]))

    # README 兜底进度
    p2 = mkproj(work, "proj2", {"README.md": "# Proj2\n\n进度: 30%\n"})
    s2 = LS.scan_project(p2)
    check("README 兜底进度 30%", s2["progress"] == 30, str(s2["progress"]))

    # 0% 与占位符 = 未解析到
    p3 = mkproj(work, "proj3", {"PROGRESS.md": "- 当前进度: 0%\n- 最后更新: 尚未开始\n"})
    s3 = LS.scan_project(p3)
    check("0% 不算有效进度", s3["progress"] is None)
    check("占位符不算更新时间", s3["lastUpdate"] == "")

    # 空目录
    p4 = mkproj(work, "proj4", {})
    s4 = LS.scan_project(p4)
    check("空目录 found=[]", s4["found"] == [])

    # ---- 2/3/4/5) apply_scans ----
    cfg = {
        "servers": [],
        "projects": [
            {"id": "L1", "name": "本地1", "local_path": p1, "server": "",
             "progress": 10, "todos": [{"id": 1, "name": "旧待办", "done": False}],
             "features": [{"name": "用户手填功能"}], "lastUpdate": "旧时间"},
            {"id": "S1", "name": "服务器副本", "local_path": p2, "server": "某服务器",
             "progress": 5, "features": []},
            {"id": "L3", "name": "本地3零进度", "local_path": p3, "server": "",
             "progress": 42, "lastUpdate": "别覆盖我"},
            {"id": "OUT", "name": "白名单外", "local_path": r"D:\other\proj", "server": ""},
        ],
    }
    details = LS.apply_scans(cfg, [work])
    by_id = {d["id"]: d for d in details}
    check("只扫本地项目(跳过服务器副本)", "S1" not in by_id, str(list(by_id)))
    check("白名单外被挡", by_id.get("OUT", {}).get("error") == "不在白名单目录内")
    check("L1 changed", by_id["L1"]["changed"])
    check("L1 progress 65 写回", cfg["projects"][0]["progress"] == 65)
    check("L1 todos 覆盖", len(cfg["projects"][0]["todos"]) == 3)
    check("L1 lastUpdate 非空变化", cfg["projects"][0]["lastUpdate"] != "旧时间")
    check("features 不被动", cfg["projects"][0]["features"] == [{"name": "用户手填功能"}])
    check("local_scanned_at 打点", bool(cfg["projects"][0].get("local_scanned_at")))
    check("0%/占位符不覆盖手填", cfg["projects"][2]["progress"] == 42 and
          cfg["projects"][2]["lastUpdate"] == "别覆盖我",
          "progress=%s lastUpdate=%s" % (cfg["projects"][2]["progress"], cfg["projects"][2]["lastUpdate"]))

    # 空值不覆盖：再跑一次同样数据不应变
    cfg2 = json.loads(json.dumps(cfg))
    d2 = LS.apply_scans(cfg2, [work], ["L1"])
    check("幂等：无变化不再标 changed", not d2[0]["changed"], str(d2))

    # ---- 6) 接口写前备份 ----
    tmp = os.path.join(tdir, "config.json")
    write_cfg(tmp, {
        "servers": [],
        "ai_bridge": {"enabled": False, "token": "", "allowed_roots": [work]},
        "projects": [
            {"id": "L1", "name": "本地1", "local_path": p1, "server": "",
             "progress": 0, "todos": [], "features": [], "lastUpdate": ""},
        ],
    })
    orig_cfg = A.CONFIG_PATH
    A.CONFIG_PATH = Path(tmp)
    tc = TestClient(A.app)
    try:
        r = tc.post("/api/local-scan", json={})
        check("接口 200", r.status_code == 200, str(r.status_code))
        data = r.json()
        check("接口 scanned/updated", data["scanned"] == 1 and data["updated"] == 1, str(data))
        check("接口写了备份", bool(data.get("backup")), str(data.get("backup")))
        check("接口改了 config progress", read_cfg(tmp)["projects"][0]["progress"] == 65)
        backups = list((Path(tmp).parent / "backups").glob("config_*.json"))
        check("备份文件落盘", len(backups) >= 1)
        # 指定 project_ids 只扫一个
        r2 = tc.post("/api/local-scan", json={"project_ids": ["不存在的ID"]})
        check("指定不存在ID updated=0", r2.json()["updated"] == 0, str(r2.json()))
    finally:
        A.CONFIG_PATH = orig_cfg

    # ---- 7) 前端 ----
    idx = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    check("前端有扫描按钮", "onclick=\"scanLocalProjects(this)\"" in idx)
    check("前端有 scanLocalProjects 函数", "async function scanLocalProjects" in idx)
    check("前端有 lscan-card CSS", ".lscan-card{" in idx)
    for key in ("lscan_title", "lscan_btn", "lscan_result", "lscan_nochange"):
        check("i18n key %s" % key, ("%s:{zh:" % key) in idx)

    # 版本号
    pkg = json.load(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8"))
    _ver = str(pkg.get("version") or "")
    check("版本号为三段式", _ver.count(".") == 2 and all(p.isdigit() for p in _ver.split(".")), _ver)

    passed = sum(1 for ok, _ in results if ok)
    print("本地内容扫描回归: %d/%d 通过" % (passed, len(results)))
    for ok, name in results:
        if not ok:
            print("  FAIL:", name)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
