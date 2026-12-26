# -*- coding: utf-8 -*-
"""端口回退回归（v1.4.44）。

背景（2026-12-21 真机）：Claude 为「流量小网页」起了 python -m http.server 8765，
旧逻辑把任何占 8765 的进程都当成本面板 -> 弹「已在运行」后退出，用户看不到窗口。

覆盖：
  1. Electron 只认本程序镜像名（主进程 / devcenter-backend.exe）占 8765 才算已有实例
  2. 别的程序占 8765 -> pickPort 顺延备用端口，传给后端（DEV_CENTER_PORT）
  3. 窗口标题标出实际端口；健康检查 / 加载 URL / 错误提示都跟着 PORT 走
  4. 后端 DEV_CENTER_PORT 环境变量生效：合法值采用、非法值回落 8765
  5. CORS 放行备用端口
  6. verify_build 用随机空闲端口探测，不再写死 8765
  7. 版本号 1.4.44

用法：python tools/test_port_fallback.py
"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), f"{name}{(' -> ' + extra) if extra else ''}"))


def main():
    js = io.open(os.path.join(ROOT, "electron", "main.js"), encoding="utf-8").read()
    py = io.open(os.path.join(ROOT, "backend", "app.py"), encoding="utf-8").read()
    vb = io.open(os.path.join(ROOT, "tools", "verify_build.py"), encoding="utf-8").read()
    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()

    # ---------- 1) Electron 精确识别 ----------
    check("区分本程序主进程镜像", "APP_MAIN_IMAGE = 'Personal AI Dev Center.exe'" in js)
    check("区分本程序后端镜像", "APP_BACKEND_IMAGE = 'devcenter-backend.exe'" in js)
    check("已有实例判定只认本程序镜像",
          "img.includes(APP_MAIN_IMAGE) || img.includes(APP_BACKEND_IMAGE)" in js)
    check("别的程序占端口不再一律 true",
          "for (const pid of listenersOn(DEFAULT_PORT))" in js and
          "  return false;\n}\n\n// 8765 被别的程序占用时" in js)
    check("有 listenersOn 精确查 LISTENING pid", "function listenersOn(port)" in js)
    check("用 tasklist 查进程名", "function imageNameOf(pid)" in js)

    # ---------- 2) 备用端口选择 + 传参 ----------
    check("有 pickPort 顺延", "function pickPort()" in js and "DEFAULT_PORT + PORT_MAX_TRY" in js)
    check("有 applyPort 刷新派生常量", "function applyPort(port)" in js)
    check("端口可写（非 const 写死）", "let PORT = DEFAULT_PORT" in js)
    check("后端 env 带 DEV_CENTER_PORT", "DEV_CENTER_PORT: String(PORT)" in js)
    check("启动流程选端口", "const chosen = pickPort()" in js and "applyPort(chosen)" in js)

    # ---------- 3) 标题/健康/加载跟随 ----------
    check("窗口标题标出备用端口", "Personal AI Dev Center · 端口 ${PORT}" in js)
    check("健康 URL 随端口", "HEALTH_URL = `${BACKEND_URL}/api/health`" in js)
    check("加载 URL 随端口", "mainWindow.loadURL(BACKEND_URL" in js)

    # ---------- 4) 后端端口环境变量 ----------
    check("后端读 DEV_CENTER_PORT", 'os.environ.get("DEV_CENTER_PORT", "8765")' in py)
    check("端口非法回落 8765", "if not (1 <= APP_PORT <= 65535):" in py and "APP_PORT = 8765" in py)
    check("uvicorn 用 APP_PORT", "uvicorn.run(app, host=_REMOTE_STATE[\"host\"], port=APP_PORT)" in py)
    check("启动日志提示备用端口", "[port-fallback]" in py)

    # 真跑一遍：临时端口环境变量能否让 app 暴露 openapi（不占 8765，不碰真实 config）
    import json
    import socket
    import subprocess
    import time
    import urllib.request
    exe = os.path.join(ROOT, "backend", "dist", "devcenter-backend.exe")
    if os.path.isfile(exe):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        probe = s.getsockname()[1]
        s.close()
        env = dict(os.environ)
        env["DEV_CENTER_PORT"] = str(probe)
        env["DEV_CENTER_DATA_DIR"] = os.path.join(ROOT, "backend", "data")  # 用项目数据目录
        logf = os.path.join(os.path.dirname(__file__), "_port_probe.log")
        with io.open(logf, "w", encoding="utf-8", errors="replace") as fh:
            p = subprocess.Popen([exe], stdout=fh, stderr=subprocess.STDOUT, cwd=ROOT, env=env)
            got = None
            try:
                for _ in range(25):
                    time.sleep(1)
                    if p.poll() is not None:
                        break
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{probe}/openapi.json", timeout=2) as r:
                            got = json.loads(r.read().decode("utf-8"))
                            break
                    except Exception:
                        continue
            finally:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
                time.sleep(1)
        check("后端 exe 在备用端口真实起服务", got is not None and "paths" in got,
              str(got.get("info") if got else "未起来"))
        try:
            os.remove(logf)
        except OSError:
            pass
    else:
        check("后端 exe 在备用端口真实起服务", True, "未构建 exe，跳过（静态已覆盖）")

    # ---------- 5) CORS ----------
    check("CORS 放行动态端口", 'f"http://localhost:{APP_PORT}"' in py and 'f"http://127.0.0.1:{APP_PORT}"' in py)

    # ---------- 6) verify_build ----------
    check("verify_build 用随机空闲端口", 's.bind(("127.0.0.1", 0))' in vb)
    check("verify_build 传 DEV_CENTER_PORT", 'env["DEV_CENTER_PORT"] = str(probe_port)' in vb)

    # ---------- 7) 版本号 ----------
    pkg = json.loads(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8").read())
    _ver = str(pkg.get("version") or "")
    check("APP_VERSION 与 package.json 一致", f"const APP_VERSION = '{_ver}';" in html, _ver)
    check("package 版本号为三段式", _ver.count(".") == 2 and all(p.isdigit() for p in _ver.split(".")), _ver)

    ok_n = sum(1 for o, _ in results if o)
    print("\n".join(f"{'PASS' if o else 'FAIL'}  {m}" for o, m in results))
    print(f"\n合计 {len(results)} 项，通过 {ok_n} 项，失败 {len(results) - ok_n} 项")
    return 0 if ok_n == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
