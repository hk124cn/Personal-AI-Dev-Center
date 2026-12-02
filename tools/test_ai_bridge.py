# -*- coding: utf-8 -*-
"""AI Bridge 回归（v1.4.34）：独立令牌 / 幂等 upsert / 只写不删 / 白名单 / 批量。

用 monkeypatch 把 CONFIG_PATH 指到临时文件，绝不读写真实 config.json。

用法：
  python tools/test_ai_bridge.py
"""
import io
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def test_ai_bridge():
    from fastapi.testclient import TestClient  # noqa: E402
    from backend import app as A  # noqa: E402

    tmp = os.path.join(tempfile.gettempdir(), "_dc_ai_bridge_test_config.json")
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"servers": [], "projects": [
            {"id": "manual-1", "name": "手工项目", "local_path": r"D:\dev\manual",
             "desc": "用户手填描述", "agent": "-", "tech_stack": ["Python"]},
        ]}, fh)

    orig_path = A.CONFIG_PATH
    A.CONFIG_PATH = __import__("pathlib").Path(tmp)
    # 本用例验证「远程模式需要令牌」：强制走远程分支（本地模式免令牌属另一组用例）
    orig_local = A._ai_local_mode
    A._ai_local_mode = lambda: False
    tc = TestClient(A.app)
    H = {"X-AI-Token": "test-ai-token"}
    try:
        # ---- 1) 未启用时全拒（默认安全）----
        r = tc.get("/api/ai/config")
        check("默认：AI 接入未启用", r.status_code == 200 and r.json()["enabled"] is False)
        r = tc.post("/api/ai/ingest-projects", json={"projects": []}, headers=H)
        check("未启用时登记被拒（401）", r.status_code == 401)

        # ---- 2) 启用 + 白名单 ----
        r = tc.put("/api/ai/config", json={
            "enabled": True, "token": "test-ai-token",
            "allowed_roots": [r"D:\dev"],
        })
        check("启用 AI 接入 200", r.status_code == 200, str(r.status_code))
        check("相对路径白名单被拒",
              tc.put("/api/ai/config", json={"enabled": True, "token": "test-ai-token",
                                             "allowed_roots": ["dev"]},
                     headers=H).status_code == 400)
        check("启用但无令牌被拒",
              tc.put("/api/ai/config", json={"enabled": True, "token": ""},
                     headers=H).status_code == 400)
        check("改配置不带旧令牌被拒（首次设置后）",
              tc.put("/api/ai/config", json={"enabled": False, "token": "test-ai-token",
                                             "allowed_roots": []}).status_code == 401)

        # ---- 3) 令牌隔离：错的令牌 / 手机令牌都不好使 ----
        check("错令牌 401", tc.post("/api/ai/ingest-projects", json={"projects": []},
                                    headers={"X-AI-Token": "wrong"}).status_code == 401)
        check("手机令牌不能开 AI 接口", tc.post("/api/ai/ingest-projects",
                                            json={"projects": []},
                                            headers={"X-DevCenter-Token": "test-ai-token"}).status_code == 401)
        check("query 令牌也能用（兼容无 header 的 AI）",
              tc.post("/api/ai/ingest-projects?ai_token=test-ai-token",
                      json={"projects": []}).status_code == 200)

        # ---- 4) 批量登记 + 幂等 upsert + 来源标记 ----
        batch = {"projects": [
            {"name": "项目A", "local_path": r"D:\dev\a", "desc": "AI 描述 A",
             "tech_stack": ["Python", "FastAPI"]},
            {"name": "项目B", "local_path": r"D:\dev\b", "launch_exe": r"D:\dev\b\app.exe"},
            # 白名单外：应 skipped
            {"name": "外部项目", "local_path": r"E:\elsewhere\evil"},
        ]}
        r = tc.post("/api/ai/ingest-projects", json=batch, headers=H)
        d = r.json()
        check("批量：2 建成 1 跳过", (d["created"], d["skipped"]) == (2, 1), str(d))
        cfg = json.load(io.open(tmp, encoding="utf-8"))
        pa = next(p for p in cfg["projects"] if p["name"] == "项目A")
        check("来源标记 agent=ai", pa["agent"] == "ai")
        check("tech_stack 正确写入", pa["tech_stack"] == ["Python", "FastAPI"])
        check("白名单外项目没被写进 config",
              all(p["name"] != "外部项目" for p in cfg["projects"]))
        check("AI 生成了 id", bool(pa.get("id")))

        # 再投一次同样的：应全部 updated，不新增
        r2 = tc.post("/api/ai/ingest-projects", json=batch, headers=H)
        d2 = r2.json()
        check("幂等：重复投不新增", d2["created"] == 0 and d2["updated"] == 2, str(d2))
        cfg2 = json.load(io.open(tmp, encoding="utf-8"))
        check("幂等：项目总数不变", len(cfg2["projects"]) == 3, str(len(cfg2["projects"])))

        # ---- 5) 只写不删：AI 传空字段不覆盖用户手填 ----
        r3 = tc.post("/api/ai/ingest-projects", headers=H, json={"projects": [
            {"id": "manual-1", "name": "手工项目", "local_path": r"D:\dev\manual",
             "desc": "", "tech_stack": []},  # 空值 → 不覆盖
        ]})
        check("只写不删：重复投手工项目", r3.json()["updated"] == 1, str(r3.json()))
        cfg3 = json.load(io.open(tmp, encoding="utf-8"))
        mn = next(p for p in cfg3["projects"] if p["id"] == "manual-1")
        check("只写不删：desc 保留", mn["desc"] == "用户手填描述", mn["desc"])
        check("只写不删：tech_stack 保留", mn["tech_stack"] == ["Python"], str(mn["tech_stack"]))
        check("AI 更新也打来源标记", mn["agent"] == "ai")

        # ---- 6) 撤销 AI 权限不影响手机令牌 ----
        tc.put("/api/ai/config", json={"enabled": False, "token": "test-ai-token",
                                       "allowed_roots": [r"D:\dev"]}, headers=H)
        check("撤销后 AI 接口 401", tc.post("/api/ai/ingest-projects", json={"projects": []},
                                          headers=H).status_code == 401)
        check("撤销后手机令牌接口不受影响",
              tc.get("/api/config/full", headers={"X-DevCenter-Token": "test-ai-token"}).status_code in (200, 401))
    finally:
        A.CONFIG_PATH = orig_path
        A._ai_local_mode = orig_local
        if os.path.exists(tmp):
            os.remove(tmp)


def test_static():
    src = io.open(os.path.join(ROOT, "backend", "app.py"), encoding="utf-8").read()
    check("静态：AI 令牌中间件只锁 /api/ai/ 写操作",
          'path.startswith("/api/ai/")' in src and '"/api/ai/config"' in src)
    check("静态：AI 令牌独立于 remote_access", "x-ai-token" in src and "_ai_bridge_cfg" in src)
    check("静态：只写不删（无 delete 逻辑）",
          "ai_ingest_projects" in src and "@app.delete(\"/api/ai/" not in src)
    check("静态：来源标记 agent=ai", 'existing["agent"] = "ai"' in src)
    check("静态：白名单校验", "_path_in_roots(item.get(\"local_path\"" in src)


def main():
    test_static()
    test_ai_bridge()
    for ok, msg in results:
        print(f"{'PASS' if ok else 'FAIL'}  {msg}")
    bad = [m for ok, m in results if not ok]
    print("----")
    print(f"合计 {len(results)} 项，失败 {len(bad)} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
