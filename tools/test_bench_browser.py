# -*- coding: utf-8 -*-
"""跑分弹窗的**真实浏览器**回归测试（Chrome 无头 + 真点「开始跑分」按钮）。

为什么必须有它（2026-10-25 真实事故）：
    跑分弹窗用 `EventSource` 发 POST —— 但 **EventSource 只支持 GET**，
    浏览器直接拒绝 → 立刻 onerror → 界面显示「连接中断」。
    而当时：
      · 后端 API 测试 **全绿**（Python 用 urllib 手动发 POST 当然通）
      · 静态检查 **全绿**（JS 语法没问题）
    这个 bug **只有真浏览器点一次按钮**才暴露。

验证分两层：
  ① **前端层**：title 里记录步骤轨迹。断言拿到了后端的 `start` 事件
     （老 bug 下 EventSource 被拒，连 start 都收不到 → 立刻 CONN_ERROR）。
  ② **后端层**：断言 `benchmarks/` 目录新增了结果文件 —— 浏览器只负责发请求，
     真正干活的是后端。EventSource 被拒时后端**根本收不到请求** → 不会新增文件。

v1.4.37 起**默认不连任何真实服务器**：
    以前它读用户真实的 config.json、对第一台服务器真跑一次 quick ——
    跑回归就会 SSH 到生产机器上压 CPU 和磁盘，用户没点头不能这么干。
    现在默认在临时目录里放假配置（tools/bench_fake_ssh.py），跑分走假 SSH；
    要验证真机器，显式加 --real。

    另外：v1.4.37 起后端跑分线程不随连接断开而停止（关掉弹窗也会跑完并存盘），
    所以不再需要「第 2 轮 Chrome 保持存活等落盘」，改成直接轮询历史接口等它跑完。

用法：
    python tools/test_bench_browser.py          # 假服务器（默认，run_checks 用这个）
    python tools/test_bench_browser.py --real   # ⚠️ 真的 SSH 到配置里第一台服务器跑 quick
    需要 Chrome；截图留在 %TEMP%/padc_bench_real/
"""
import os
import re
import sys
import io
import glob
import json
import time
import shutil
import tempfile
import threading
import subprocess
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def _free_port():
    """找一个空闲的 TCP 端口（避免与残留 Chrome / 其他测试抢端口）。"""
    import socket
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


PORT = int(os.environ.get("BENCH_TEST_PORT") or _free_port())
OUT = os.path.join(tempfile.gettempdir(), "padc_bench_real")
os.makedirs(OUT, exist_ok=True)
REAL = "--real" in sys.argv
if REAL:
    os.environ.setdefault("DEV_CENTER_DATA_DIR", os.path.join(
        os.environ.get("APPDATA", os.path.expanduser("~")), "Personal AI Dev Center", "data"))
else:
    # ⚠️ 必须在 import backend 之前：后端在 import 时就定下配置 / 数据目录
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from bench_fake_ssh import prepare_fake_env, install_fake_ssh  # noqa: E402
    FAKE_TMP = prepare_fake_env()


def check(name, cond, extra=""):
    results.append((bool(cond), "%s%s" % (name, (" -> " + str(extra)) if extra else "")))


CHROME_CANDIDATES = [
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
    os.path.expandvars(r'%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe'),
]
CHROME = next((c for c in CHROME_CANDIDATES if os.path.exists(c)), None)

# 步骤**累积**到 title（只留最后一步会丢掉前面所有证据）
INJECT = r"""
<script>
(function(){
  window.__steps=[];
  function step(s){ if(window.__last===s) return; window.__last=s; window.__steps.push(s); document.title='BENCH_STEP|'+window.__steps.join('>'); }
  step('INJECTED');
  var _si=window.setInterval; window.setInterval=function(){return 0;};
  var tries=0;
  var iv=_si(function(){
    tries++;
    if(!(state.servers && state.servers.length)){
      if(tries>80){ clearInterval(iv); step('NO_SERVERS'); }
      return;
    }
    clearInterval(iv);
    step('HAVE_SERVERS');
    try{
      state.view='servers'; render();
      step('RENDERED');
      setTimeout(function(){
        step('OPENING');
        try{ openServerBench(state.servers[0].id); }catch(e){ step('OPEN_EX|'+String(e).slice(0,120)); }
        setTimeout(function(){
          var btn=document.getElementById('bench-run-btn');
          if(!btn){ step('NO_BUTTON'); return; }
          step('CLICKING');
          btn.click();
          step('CLICKED');
          var t2=0;
          var iv2=_si(function(){
            t2++;
            // 结果态渲染检测：必须用**真实 DOM 查询**，不能用字符串匹配 ——
            // --dump-dom 会把 <script> 源码也序列化进 DOM，源码里的 "bench-ring"
            // 会被误判成"已渲染"（假阳性）。
            if(document.querySelectorAll('.bench-ring').length>0
               && document.querySelectorAll('.bench-dim').length>0){
              var st=(typeof _benchState!=='undefined')?_benchState:null;
              var sc=(st&&st.result&&st.result.score)||{};
              step('DONE|score='+(sc.total_score===null||sc.total_score===undefined?'NOSCORE':sc.total_score)
                   +'|dims='+document.querySelectorAll('.bench-dim').length
                   +'|rows='+document.querySelectorAll('.bench-items tbody tr').length
                   +'|segs='+document.querySelectorAll('.bench-segs-wrap .bench-seg').length
                   +'|st='+((st&&st.result&&st.result.status)||'?'));
              clearInterval(iv2);
              return;
            }
            var msgEl=document.getElementById('bench-prog-msg');
            var msg=msgEl?msgEl.textContent:'';
            if(msg && (msg.indexOf('连接失败')>=0 || msg.indexOf('连接中断')>=0
                       || msg.indexOf('出错')>=0)){
              step('CONN_ERROR|'+msg); clearInterval(iv2);
            } else if(msg && msg.indexOf('开始跑分')>=0){
              step('GOT_START');
            } else if(msg){
              step('PROG|'+msg);
            }
            if(t2>600){ clearInterval(iv2); }
          }, 300);
        }, 400);
      }, 250);
    }catch(e){ step('EXCEPTION|'+String(e)); }
  }, 200);
})();
</script>
"""


def _run_once():
    if not CHROME:
        print("跳过：找不到 Chrome")
        return 0

    from backend import app as APP
    import uvicorn
    if not REAL:
        # 第一台假服务器（fake-big）不加延迟：dump-dom 那轮 Chrome 到点就导出，
        # 假跑分要在那之前跑完，才能抓到结果态
        install_fake_ssh(scenarios={"fake-big": {}})
    cfg = uvicorn.Config(APP.app, host="127.0.0.1", port=PORT, log_level="warning")
    server = uvicorn.Server(cfg)
    threading.Thread(target=server.run, daemon=True).start()
    base = "http://127.0.0.1:%d" % PORT
    for _ in range(60):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen(base + "/openapi.json", timeout=3):
                break
        except Exception:
            continue
    else:
        print("!! 后端没起来")
        return 1

    src = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    v = src.replace("</head>", INJECT + "</head>")
    # API_BASE 声明从「单行字符串」改成了「按 location.protocol 三元」——
    # 用正则吃到第一个分号，兼容两种形态，把页面指到本测试自起的后端。
    v = re.sub(r"const API_BASE = [^;]+;",
               "const API_BASE = '%s';" % base, v, count=1)
    vpath = os.path.join(OUT, "variant_real.html")
    io.open(vpath, "w", encoding="utf-8").write(v)

    # 后端侧基线
    bdir = os.path.join(os.environ["DEV_CENTER_DATA_DIR"], "benchmarks")

    def bench_files():
        return set(glob.glob(os.path.join(bdir, "*.json"))) if os.path.isdir(bdir) else set()

    before = bench_files()

    # 虚拟时间给足（60 秒）：SSE 长连接期间虚拟时间会暂停，
    # 所以这个预算实际能覆盖真实跑分的 15 秒。
    flags = ['--headless=new', '--disable-gpu', '--no-sandbox', '--hide-scrollbars',
             '--disable-extensions', '--force-device-scale-factor=1.5',
             '--window-size=1680,1150', '--virtual-time-budget=60000']

    prof = tempfile.mkdtemp(prefix="bbench_")
    try:
        r = subprocess.run([CHROME] + flags + ['--user-data-dir=' + prof, '--dump-dom',
                           'file:///' + vpath.replace("\\", "/")],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=300)
        dom = r.stdout or ""
    except subprocess.TimeoutExpired as e:
        out = e.stdout
        dom = out.decode("utf-8", "replace") if isinstance(out, bytes) else (out or "")
    finally:
        shutil.rmtree(prof, ignore_errors=True)

    m = re.search(r"<title>([^<]*)</title>", dom)
    title = m.group(1) if m else ""
    print("  页面 title: %s" % title[:200])

    check("注入脚本执行了", title.startswith("BENCH_STEP|"), title[:80])
    check("拿到了服务器列表", "HAVE_SERVERS" in title, title[:150])
    check("打开了跑分弹窗",
          any(k in title for k in ("OPENING", "CLICKING", "CLICKED", "GOT_START", "DONE")),
          title[:150])
    check("真的点了「开始跑分」", "CLICKED" in title, title[:150])
    check("前端没有报连接错误", "CONN_ERROR" not in title and "EXCEPTION" not in title, title[:150])
    # 拿到后端 start 事件 → SSE 流通了（EventSource 老 bug 的直接反证）
    # 「开始跑分」那条马上会被预检进度盖掉（300ms 才查一次），所以预检 / 分段进度 / 结果态都算数：
    # 这些文字只可能来自后端推过来的事件（老 bug 下连 start 都收不到）
    check("前端收到了后端推送的事件（SSE 流通了）",
          any(k in title for k in ("GOT_START", "开始跑分", "PROG|预检", "PROG|（", "DONE|")), title[-180:])
    if not REAL:
        check("前端画出了结果（总分环 + 维度）", "DONE|" in title, title[-160:])
        m2 = re.search(r"segs=(\d+)", title)
        check("结果里有「本次检测」分段清单", bool(m2) and int(m2.group(1)) >= 1, title[-80:])
        check("前端拿到的状态是 complete", "st=complete" in title, title[-60:])

    # ---- 后端侧：等这次跑分自己跑完 ----
    # v1.4.37 起跑分线程不随连接断开而停 —— Chrome 早就退了，后端照样跑完、存盘。
    sid = None
    try:
        with urllib.request.urlopen(base + "/api/config", timeout=10) as r0:
            lst = json.loads(r0.read().decode("utf-8"))
            lst = lst.get("servers", lst) if isinstance(lst, dict) else lst
            sid = (lst[0] or {}).get("id") if lst else None
    except Exception:
        sid = None
    print("  等后端跑完并落盘（最多 150 秒）...", flush=True)
    deadline = time.time() + 150
    while time.time() < deadline:
        time.sleep(2)
        if not sid:
            if len(bench_files()) > len(before):
                break
            continue
        try:
            with urllib.request.urlopen(base + "/api/bench/%s/history?limit=1" % sid, timeout=10) as r1:
                h = json.loads(r1.read().decode("utf-8"))
            if not h.get("running") and len(bench_files()) > len(before):
                break
        except Exception:
            continue

    after = bench_files()
    check("后端真的收到请求并完成了跑分（新增了结果文件）",
          len(after) > len(before), "before=%d after=%d" % (len(before), len(after)))

    # 落盘文件里必须真有评分结果（这才是结果态的数据源）。
    # 不查第 1 轮的 title：那一轮 Chrome 在跑分完成前就 dump 了，抓不到结果态。
    new_files = sorted(after - before, key=os.path.getmtime)
    if new_files:
        try:
            payload = io.open(new_files[-1], encoding="utf-8").read()
            j = json.loads(payload)
            raw = j.get("raw") or {}
            check("落盘结果含 CPU 型号", bool(raw.get("cpu_model")), raw.get("cpu_model"))
            check("落盘结果含磁盘速度", raw.get("disk_seq_write_mbps") is not None,
                  raw.get("disk_seq_write_mbps"))
            check("落盘结果含延迟分组", bool(j.get("latency_groups")), j.get("latency_groups"))
            check("落盘结果状态是 complete（浏览器早退了，后端照样跑完）",
                  j.get("status") == "complete", j.get("status"))
            check("落盘结果带分段清单", bool(j.get("segments")), [x.get("status") for x in j.get("segments") or []])
        except Exception as e:
            check("落盘结果可解析", False, "%s: %s" % (type(e).__name__, e))

    # 源码里不该再有真的 EventSource 调用（只允许出现在注释里）
    src_calls = [l for l in src.split("\n")
                 if "new EventSource" in l and not l.strip().startswith("//")]
    check("源码里没有真的 EventSource 调用", not src_calls, src_calls[:1])

    for ok, msg in results:
        print("%s  %s" % ("PASS" if ok else "FAIL", msg))
    bad = [m2 for ok, m2 in results if not ok]
    print("----")
    print("合计 %d 项，失败 %d 项" % (len(results), len(bad)))
    print("截图目录: %s" % OUT)

    server.should_exit = True
    time.sleep(1)
    return 1 if bad else 0


def _cleanup():
    if not REAL:
        shutil.rmtree(FAKE_TMP, ignore_errors=True)


def main():
    """跑分端到端测试（**带重试**）。

    为什么需要重试：这个测试依赖**真实 SSH + 真实跑分**，天然受环境影响
    （Chrome 启动慢、磁盘 IO 竞争、SSH 握手抖动）。
    实测在 run_checks 连跑多个浏览器测试时偶发失败，单独跑必过 ——
    那属于环境噪声，不是真 bug。但重试也**不能掩盖真 bug**：
    只有「第一次失败、第二次通过」才算环境噪声；两次都失败就是真问题。
    """
    max_try = 2
    for attempt in range(max_try):
        global results
        results = []
        print("  —— 尝试 %d/%d ——" % (attempt + 1, max_try), flush=True)
        rc = _run_once()
        if rc == 0:
            return 0
        if attempt < max_try - 1:
            print("  (失败，等 5 秒重试)", flush=True)
            time.sleep(5)
    print("  (重试后仍失败 —— 按真问题处理)", flush=True)
    return rc


if __name__ == "__main__":
    if REAL:
        print("  ⚠️ --real：会 SSH 到配置里第一台服务器跑一次 quick（低优先级）", flush=True)
    try:
        rc = main()
    finally:
        _cleanup()
    sys.exit(rc)
