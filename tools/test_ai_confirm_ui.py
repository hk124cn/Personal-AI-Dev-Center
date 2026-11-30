# -*- coding: utf-8 -*-
"""AI 预检勾选 / 备份恢复 UI 回归（v1.4.35）：静态结构 + Node 抽取真实渲染函数。"""
import io
import json
import os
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
    check("静态：Agent 中心挂预检卡", "${aiPendingCardHTML()}" in src)
    check("静态：Agent 中心挂备份卡", "${backupCardHTML()}" in src)
    check("静态：确认写入按钮", "commitAIPending()" in src)
    check("静态：勾选状态走 data-ai-key（不用 onclick 传文本）", "data-ai-key" in src)
    check("静态：commit 只发 keys", "JSON.stringify({keys:keys})" in src)
    check("静态：话术改为先 check 再勾选", "/api/ai/check-projects" in src
          and "不要直接调用 ingest-projects" in src)
    check("静态：有四种状态样式", all(("ai-status-" + s) in src for s in
          ("new", "already", "server_copy", "out_of_whitelist")))
    check("静态：备份三入口", all(("'" + n + "'") in src for n in
          ("/api/backup/list", "/api/backup/create", "/api/backup/restore")))
    check("静态：备份名不塞 onclick 之外的路径拼接", "encodeURIComponent(name)" in src)
    check("静态：state 有 aiPending/aiChecked/backups 初值",
          "aiPending:{exists:false" in src and "aiChecked:{}" in src and "backups:[]" in src)


def test_runtime():
    src = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    fns = [grab(src, "aiPendingCardHTML"), grab(src, "backupCardHTML")]
    prelude = """
const icon=(n)=>'<i data-lucide="'+n+'"></i>';
const escapeHtml=(s)=>String(s||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/'/g,'&#39;');
const AI_STATUS_LABEL={new:'新项目',already:'已接入',server_copy:'服务器副本',out_of_whitelist:'白名单外',invalid:'无效'};
let state={
  aiPending:{exists:true,created_at:'2026-11-30T22:00:00',items:[
    {key:'k0',name:'新项目',local_path:'D:\\\\dev\\\\fresh',status:'new',reason:'未接入',suggested:true,existing_id:''},
    {key:'k1',name:'服务器副本',local_path:'D:\\\\dev\\\\srvcopy',status:'server_copy',reason:'已作为服务器项目接入',suggested:false,existing_id:'srv-1'},
    {key:'k2',name:'白名单外',local_path:'E:\\\\x',status:'out_of_whitelist',reason:'不在白名单',suggested:false,existing_id:''}
  ]},
  aiChecked:{k1:true},
  backups:[{name:'config_20261130_220000_123456.json',created_at:'2026-11-30T22:00:00',size:12345}]
};
"""
    body = prelude + "\n" + "\n".join(fns) + """
const pc = aiPendingCardHTML();
const bk = backupCardHTML();
console.log(JSON.stringify({
  pc_has_table: pc.includes('ai-precheck-tbl'),
  pc_has_new: pc.includes('新项目') && pc.includes('ai-status-new'),
  pc_has_server: pc.includes('服务器副本') && pc.includes('ai-status-server_copy'),
  pc_has_server_reason: pc.includes('默认不勾选'),
  pc_k0_checked: pc.includes('data-ai-key="k0" checked'),
  pc_k1_checked: pc.includes('data-ai-key="k1" checked'),
  pc_k2_disabled: pc.includes('data-ai-key="k2"') && pc.includes('disabled'),
  pc_has_commit: pc.includes('commitAIPending()'),
  pc_picked_1: pc.includes('已选 2 项'),
  bk_has_row: bk.includes('config_20261130_220000_123456.json'),
  bk_has_preview: bk.includes('previewBackup('),
  bk_has_restore: bk.includes('restoreBackup('),
  bk_has_manual: bk.includes('createBackupNow()')
}));
"""
    js = os.path.join(tempfile.gettempdir(), "_dc_ai_confirm_ui.mjs")
    io.open(js, "w", encoding="utf-8").write("new Function(" + json.dumps(body) + ")();")
    r = subprocess.run([NODE, js], capture_output=True, text=True, encoding="utf-8")
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except Exception:
        out = {}
    check("运行：预检表渲染", out.get("pc_has_table"), r.stderr[:160])
    check("运行：新项目状态徽章", out.get("pc_has_new"))
    check("运行：服务器副本徽章+说明", out.get("pc_has_server") and out.get("pc_has_server_reason"))
    check("运行：默认建议项勾选", out.get("pc_k0_checked"))
    check("运行：用户勾选的服务器副本保留", out.get("pc_k1_checked"))
    check("运行：白名单外不可勾", out.get("pc_k2_disabled"))
    check("运行：有确认写入按钮", out.get("pc_has_commit"))
    check("运行：计数含默认建议+手动勾选", out.get("pc_picked_1"))
    check("运行：备份列表渲染 + 三个操作", all(out.get(k) for k in
          ("bk_has_row", "bk_has_preview", "bk_has_restore", "bk_has_manual")))
    if os.path.exists(js):
        os.remove(js)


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
