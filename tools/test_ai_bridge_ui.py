# -*- coding: utf-8 -*-
"""AI Bridge 前端回归（v1.4.34）：Agent 中心 AI 接入卡 / 令牌生成 / 话术内容。"""
import io
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = r"C:\Program Files\nodejs\node.exe"
results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def grab(src, name):
    i = src.find("function " + name + "(")
    if i < 0:
        raise RuntimeError("missing function " + name)
    d, started, j = 0, False, i
    for j in range(i, len(src)):
        if src[j] == "{":
            d += 1
            started = True
        elif src[j] == "}":
            d -= 1
            if started and d == 0:
                j += 1
                break
    return src[i:j]


def test_static():
    src = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    check("静态：Agent 中心挂了 AI 接入卡", "${aiBridgeCardHTML()}" in src and "${aiPendingCardHTML()}" in src)
    check("静态：有复制话术按钮", "copyAIBridgePrompt()" in src)
    check("静态：有令牌生成按钮", "genAIBridgeToken()" in src)
    check("静态：话术含预检接口地址", "/api/ai/check-projects" in src)
    check("静态：fetchConfig 读取 ai_bridge", "config.ai_bridge" in src)
    check("静态：state 有 aiBridge 初值", "aiBridge:{enabled:false" in src)
    check("静态：textarea 不塞 onclick（防截断）",
          'name="aib_roots"' in src and "onclick=\"saveAIBridge('" not in src)


def test_runtime():
    src = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    fns = [grab(src, "aiBridgeCardHTML")]  # 只执行纯渲染函数；async 的 save/copy 静态断言已覆盖
    # 只测纯渲染 + 话术拼装（不含 DOM/fetch 的分支用 stub 顶住）
    prelude = """
const icon=(n)=>'<i data-lucide="'+n+'"></i>', escapeHtml=(s)=>String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;');
// v1.4.36：开关/令牌只有远程访问模式才渲染，这里显式开启以保留原断言语义
let state={aiBridge:{enabled:true,token:'abc123',allowed_roots:['D:\\\\app','D:\\\\yun']},remoteAccess:{enabled:true}};
let copied='', toast='';
const showToast=(m)=>{toast=m;};
const API_BASE='http://127.0.0.1:8765';
Object.defineProperty(globalThis,'navigator',{value:{clipboard:{writeText:async (t)=>{copied=t;}}},configurable:true});
"""
    tail = """
const card = aiBridgeCardHTML();
const out = {
  card_has_toggle: card.includes('name="aib_enabled"'),
  card_has_token: card.includes('name="aib_token"'),
  card_has_roots: card.includes('name="aib_roots"'),
  card_roots_value: card.includes('D:\\\\app') || card.includes('D:\\app'),
  card_has_copy: card.includes('copyAIBridgePrompt()'),
  card_has_save: card.includes('saveAIBridge()'),
};
return out;
"""
    body = prelude + "\n" + "\n".join(fns) + "\nconst card=aiBridgeCardHTML();\n" + """
console.log(JSON.stringify({
  card_has_toggle: card.includes('name="aib_enabled"'),
  card_has_token: card.includes('name="aib_token"'),
  card_has_roots: card.includes('name="aib_roots"'),
  card_has_copy: card.includes('copyAIBridgePrompt()'),
  card_has_save: card.includes('saveAIBridge()')
}));
"""
    # copyAIBridgePrompt 是 async 且含 await，只抽函数来断言存在性时不执行它；
    # 但 JS 语法要求整块可解析 —— 用 new Function 包住整段，只调 aiBridgeCardHTML。
    js = os.path.join(tempfile.gettempdir(), "_dc_ai_ui_check.mjs")
    io.open(js, "w", encoding="utf-8").write("new Function(" + json.dumps(body) + ")();")
    r = subprocess.run([NODE, js], capture_output=True, text=True, encoding="utf-8")
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except Exception:
        out = {}
    check("运行：AI 卡渲染出开关", out.get("card_has_toggle"), r.stderr[:160])
    check("运行：AI 卡渲染出令牌", out.get("card_has_token"))
    check("运行：AI 卡渲染出白名单", out.get("card_has_roots"))
    check("运行：AI 卡有复制/保存按钮", out.get("card_has_copy") and out.get("card_has_save"))
    if os.path.exists(js):
        os.remove(js)


import json  # noqa: E402


def main():
    test_static()
    test_runtime()
    for ok, msg in results:
        print(f"{'PASS' if ok else 'FAIL'}  {msg}")
    bad = [m for ok, m in results if not ok]
    print("----")
    print(f"合计 {len(results)} 项，失败 {len(bad)} 项")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
