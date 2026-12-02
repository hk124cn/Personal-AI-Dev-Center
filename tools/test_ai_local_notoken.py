# -*- coding: utf-8 -*-
"""本地直连免令牌回归（v1.4.36）：桌面端不该让用户翻令牌。

覆盖：
  · 纯本地（remote_access 未启用）→ check / ingest 不带令牌也能写
  · 远程访问开启 → 必须带令牌（细粒度隔离仍有效）
  · 话术本地版不含令牌 / API Key，远程版含
  · 接入卡本地模式不渲染令牌输入框（没有可翻的东西）
用临时 config + monkeypatch 状态，绝不读写真实配置。
"""
import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
NODE = r"C:\Program Files\nodejs\node.exe"
results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def grab(src, name):
    i = src.find("function " + name + "(")
    if i < 0:
        return ""
    d, started = 0, False
    for j in range(i, len(src)):
        if src[j] == "{":
            d += 1
            started = True
        elif src[j] == "}":
            d -= 1
            if started and d == 0:
                return src[i:j + 1]
    return ""


def backend_tests():
    from fastapi.testclient import TestClient
    from backend import app as A

    td = tempfile.mkdtemp(prefix="_dc_local_notoken_")
    cfgp = os.path.join(td, "config.json")
    with io.open(cfgp, "w", encoding="utf-8") as fh:
        json.dump({"servers": [], "projects": [], "ai_bridge": {
            "enabled": False, "token": "", "allowed_roots": [r"D:\dev"]}}, fh)
    orig_path = A.CONFIG_PATH
    orig_state = dict(A._REMOTE_STATE)
    orig_local = A._ai_local_mode
    A.CONFIG_PATH = Path(cfgp)
    tc = TestClient(A.app)
    try:
        # ---- 1) 纯本地：_ai_local_mode 认的是 remote_access 令牌（没有=本地）----
        A._REMOTE_STATE["token"] = ""
        A._REMOTE_STATE["host"] = "127.0.0.1"
        check("本地判定：无手机令牌 → 本地模式", A._ai_local_mode() is True)

        scan = {"projects": [{"name": "本地新项目", "local_path": r"D:\dev\p1"}]}
        r = tc.post("/api/ai/check-projects", json=scan)   # 故意不带任何令牌
        check("本地：预检免令牌 200", r.status_code == 200, str(r.status_code))
        check("本地：预检正确识别新项目",
              r.json()["items"][0]["status"] == "new")
        key = r.json()["items"][0]["key"]
        r = tc.post("/api/ai/commit", json={"keys": [key]})
        check("本地：确认写入免令牌 200", r.status_code == 200, str(r.status_code))
        check("本地：项目真的写进去了",
              any(p["name"] == "本地新项目" for p in json.load(io.open(cfgp, encoding="utf-8"))["projects"]))

        r = tc.post("/api/ai/ingest-projects", json={"projects": [
            {"name": "本地直写项目", "local_path": r"D:\dev\p2"}]})
        check("本地：旧 ingest 免令牌 200", r.status_code == 200, str(r.status_code))

        # ---- 2) 远程：config 里开 remote_access → 手机令牌存在 = 非本地 ----
        cfg = json.load(io.open(cfgp, encoding="utf-8"))
        cfg["remote_access"] = {"enabled": True, "token": "phone-token"}
        with io.open(cfgp, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        A._refresh_remote_state(force=True)     # 模拟请求时的自动重算
        PH = {"X-DevCenter-Token": "phone-token"}  # remote_access 开了，全局 /api/* 都要手机令牌
        check("远程判定：有手机令牌 → 非本地", A._ai_local_mode() is False)
        r = tc.post("/api/ai/check-projects", json=scan, headers=PH)
        check("远程：预检缺 AI 令牌被拒 401", r.status_code == 401, str(r.status_code))
        r = tc.post("/api/ai/check-projects", json=scan,
                    headers={**PH, "X-AI-Token": "wrong"})
        check("远程：错 AI 令牌被拒 401", r.status_code == 401)
        # 启用 + 令牌后才能过
        tc.put("/api/ai/config", json={"enabled": True, "token": "ai-tk",
                                       "allowed_roots": [r"D:\dev"]},
               headers={**PH, "X-AI-Token": "ai-tk"})
        r = tc.post("/api/ai/check-projects", json=scan,
                    headers={**PH, "X-AI-Token": "ai-tk"})
        check("远程：带正确令牌 200", r.status_code == 200, str(r.status_code))
        check("远程：面板侧 pending 仍可无 AI 令牌读",
              tc.get("/api/ai/pending", headers=PH).status_code == 200)
    finally:
        A.CONFIG_PATH = orig_path
        A._REMOTE_STATE.clear()
        A._REMOTE_STATE.update(orig_state)
        A._ai_local_mode = orig_local


def frontend_tests():
    src = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    check("静态：AI 卡区分本地/远程", "const remote=!!ra.enabled" in src)
    check("静态：本地模式不渲染令牌框", "const tokenRow=remote?" in src)
    check("静态：本地模式不渲染启用开关", "const authFields=remote?" in src)
    check("静态：话术本地不写令牌头",
          "const authLine=remote?" in src and "本地直连，无需令牌" in src)
    check("静态：话术地址跟随当前来源", "const addr=(location.protocol" in src)
    check("静态：保存白名单兼容无令牌框", "const enabled=en?en.checked:!!old.enabled" in src)

    fns = grab(src, "aiBridgeCardHTML")
    prelude = """
const icon=(n)=>'<i data-lucide="'+n+'"></i>';
const escapeHtml=(s)=>String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/'/g,'&#39;');
const AI_STATUS_LABEL={};
let state={aiBridge:{enabled:false,token:'',allowed_roots:['D:\\\\dev']},remoteAccess:{enabled:false}};
"""
    body = prelude + "\n" + fns + """
const localCard=aiBridgeCardHTML();
state.remoteAccess={enabled:true};
const remoteCard=aiBridgeCardHTML();
console.log(JSON.stringify({
  local_no_token_input: !localCard.includes('name="aib_token"'),
  local_no_enable_toggle: !localCard.includes('name="aib_enabled"'),
  local_has_tip: localCard.includes('本地直连'),
  local_has_roots: localCard.includes('name="aib_roots"'),
  local_has_copy: localCard.includes('copyAIBridgePrompt()'),
  remote_has_token: remoteCard.includes('name="aib_token"'),
  remote_has_enable: remoteCard.includes('name="aib_enabled"')
}));
"""
    js = os.path.join(tempfile.gettempdir(), "_dc_local_notoken_ui.mjs")
    io.open(js, "w", encoding="utf-8").write("new Function(" + json.dumps(body) + ")();")
    import subprocess
    r = subprocess.run([NODE, js], capture_output=True, text=True, encoding="utf-8")
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except Exception:
        out = {}
    check("运行：本地卡无令牌输入框", out.get("local_no_token_input"), r.stderr[:160])
    check("运行：本地卡无启用开关", out.get("local_no_enable_toggle"))
    check("运行：本地卡有说明/白名单/复制", all(out.get(k) for k in
          ("local_has_tip", "local_has_roots", "local_has_copy")))
    check("运行：远程卡仍有令牌+开关", out.get("remote_has_token") and out.get("remote_has_enable"))
    if os.path.exists(js):
        os.remove(js)


def main():
    backend_tests()
    frontend_tests()
    for ok, msg in results:
        print(f"{'PASS' if ok else 'FAIL'}  {msg}")
    bad = [m for ok, m in results if not ok]
    print("----")
    print(f"合计 {len(results)} 项，失败 {len(bad)} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
