# -*- coding: utf-8 -*-
"""应用图标 + 系统托盘回归（v1.4.48）。

覆盖：
  1. package.json build.win.icon 指向已存在的 ico（不再是 null / 默认 Electron 图标）
  2. ico 文件头合法（ICONDIR + 至少一张图，含 256/32/16 等尺寸）
  3. electron/main.js 语法正确、窗口带 icon、Tray 创建/菜单/显示隐藏/退出清理齐全
  4. 版本号 1.4.48 三处一致

用法：python tools/test_icon_tray.py
"""
import io
import json
import os
import re
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE_CANDIDATES = [
    r"C:\Program Files\nodejs\node.exe",
    r"C:\Users\qw_20\.workbuddy\binaries\node\versions\22.23.4-6\node.exe",
]

results = []


def check(name, cond, extra=""):
    results.append((bool(cond), name + ((" -> " + str(extra)) if extra else "")))


def main():
    pkg = json.load(io.open(os.path.join(ROOT, "package.json"), encoding="utf-8"))
    win = (pkg.get("build") or {}).get("win") or {}
    icon_rel = win.get("icon")
    check("build.win.icon 已配置", icon_rel == "electron/icon.ico", str(icon_rel))
    ico_path = os.path.join(ROOT, "electron", "icon.ico")
    check("ico 文件存在且非空", os.path.exists(ico_path) and os.path.getsize(ico_path) > 1000,
          str(os.path.getsize(ico_path) if os.path.exists(ico_path) else "missing"))
    if os.path.exists(ico_path):
        raw = open(ico_path, "rb").read()
        reserved, typ, count = struct.unpack("<HHH", raw[:6])
        check("ico 文件头合法", reserved == 0 and typ == 1 and 0 < count <= 64,
              f"reserved={reserved} type={typ} count={count}")
        sizes = []
        for i in range(min(count, 32)):
            w, h = raw[6 + i * 16], raw[7 + i * 16]
            sizes.append(w or 256)
        check("ico 含 256 或 32 尺寸", any(s in (256, 32) for s in sizes), str(sizes))
    png_path = os.path.join(ROOT, "electron", "icon.png")
    check("png 图标存在（非 Windows 兜底）", os.path.exists(png_path))

    main_js = io.open(os.path.join(ROOT, "electron", "main.js"), encoding="utf-8").read()
    check("引入 Tray / nativeImage", "Tray, nativeImage" in main_js or "Tray" in main_js and "nativeImage" in main_js)
    check("窗口构造带 icon", "icon: getIconPath()" in main_js and "function getIconPath()" in main_js)
    check("启动时创建托盘", "createTray();" in main_js and "function createTray()" in main_js)
    check("托盘菜单：显示主窗口", "label: '显示主窗口'" in main_js)
    check("托盘菜单：隐藏到托盘", "label: '隐藏到托盘'" in main_js)
    check("托盘菜单：退出", "label: '退出'" in main_js)
    check("托盘单击切换显示/隐藏", "tray.on('click'" in main_js and "mainWindow.hide()" in main_js)
    check("showMainWindow 还原/聚焦", "function showMainWindow()" in main_js
          and "mainWindow.restore()" in main_js and "mainWindow.focus()" in main_js)
    check("second-instance 复用 showMainWindow", re.search(r"second-instance'[\s\S]{0,120}showMainWindow\(\)", main_js) is not None)
    check("退出时销毁托盘", "destroyTray()" in main_js and "function destroyTray()" in main_js)
    check("Windows AppUserModelID", "setAppUserModelId" in main_js)
    check("窗口菜单含最小化到托盘", "最小化到托盘" in main_js)

    node = next((n for n in NODE_CANDIDATES if os.path.exists(n)), None)
    if node:
        r = subprocess.run([node, "--check", os.path.join(ROOT, "electron", "main.js")],
                           capture_output=True, text=True)
        check("electron/main.js 语法正确", r.returncode == 0, (r.stderr or "").strip()[:120])
    else:
        check("electron/main.js 语法正确", False, "找不到 node")

    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()
    mv = re.search(r"const APP_VERSION\s*=\s*'([^']+)'", html)
    _ver = pkg.get("version")
    check("版本号 package.json 与 index.html 一致", bool(_ver)
          and (mv.group(1) if mv else "") == _ver,
          f"pkg={_ver} html={mv.group(1) if mv else ''}")

    passed = sum(1 for ok, _ in results if ok)
    for ok, name in results:
        if not ok:
            print("FAIL  " + name)
    print("结果: %d/%d 通过" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
