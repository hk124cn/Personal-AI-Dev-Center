# -*- coding: utf-8 -*-
"""手机访问小收尾回归（v1.4.48）。

覆盖：
  1. GET /api/access-info：返回实际端口、候选 IP 分类（Tailscale 100.64/10 / 局域网 / 其它）、
     推荐 URL、remote_enabled；只读且不含令牌
  2. 端口回退时 port_fallback=True，URL 用实际端口
  3. monkeypatch getaddrinfo 验证分类与排序（Tailscale 优先）
  4. 前端：关于弹窗地址区块、loadAccessInfo、复制按钮、令牌浮层「已更换」提示 + 清除重输
  5. i18n key 齐全、版本号 1.4.48

用法：python tools/test_access_info.py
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


def main():
    from backend import app as A
    import socket as real_socket

    html = io.open(os.path.join(ROOT, "index.html"), encoding="utf-8").read()

    # ---------- 1) 接口基础 ----------
    tdir = tempfile.mkdtemp(prefix="_dc_access_")
    tmp = os.path.join(tdir, "config.json")
    cfg = {"servers": [], "projects": [], "remote_access": {"enabled": False, "token": ""}}
    with io.open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    orig_cfg, orig_port = A.CONFIG_PATH, A.APP_PORT
    A.CONFIG_PATH = Path(tmp)
    from fastapi.testclient import TestClient
    tc = TestClient(A.app)

    def fake_getaddrinfo(host, port, family):
        return [
            (family, real_socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0)),
            (family, real_socket.SOCK_STREAM, 6, "", ("100.88.1.7", 0)),
            (family, real_socket.SOCK_STREAM, 6, "", ("10.0.0.5", 0)),
            (family, real_socket.SOCK_STREAM, 6, "", ("172.18.0.1", 0)),
        ]

    orig_gai = A.socket.getaddrinfo
    A.socket.getaddrinfo = fake_getaddrinfo
    try:
        A.APP_PORT = 8765
        r = tc.get("/api/access-info")
        check("GET /api/access-info 200", r.status_code == 200, str(r.status_code))
        d = r.json()
        check("返回实际端口", d.get("port") == 8765, str(d.get("port")))
        check("默认端口不标记回退", not d.get("port_fallback"))
        check("返回候选 IP（含假造的 4 个）", len(d.get("candidates", [])) == 4, str(len(d.get("candidates", []))))
        check("Tailscale 段识别正确", any(c["kind"] == "tailscale" and c["ip"] == "100.88.1.7" for c in d["candidates"]))
        check("局域网段识别正确", any(c["kind"] == "lan" and c["ip"] == "192.168.1.20" for c in d["candidates"]))
        check("Docker/WSL 虚拟网卡降级为其它", any(c["kind"] == "other" and c["ip"] == "172.18.0.1" for c in d["candidates"]))
        check("Tailscale 推荐优先", d.get("recommended") == "http://100.88.1.7:8765", str(d.get("recommended")))
        check("未启用远程访问", not d.get("remote_enabled"))
        check("接口不含令牌", "token" not in json.dumps(d, ensure_ascii=False))

        # 端口回退
        A.APP_PORT = 8766
        r2 = tc.get("/api/access-info").json()
        check("端口回退标记", r2.get("port_fallback") and r2.get("port") == 8766, str(r2.get("port")))
        check("回退后 URL 用实际端口", r2.get("recommended") == "http://100.88.1.7:8766", str(r2.get("recommended")))
    finally:
        A.APP_PORT = orig_port
        A.socket.getaddrinfo = orig_gai
        A.CONFIG_PATH = orig_cfg

    # ---------- 2) getaddrinfo 失败兜底 ----------
    def broken_gai(host, port, family):
        raise OSError("no addresses")
    A.socket.getaddrinfo = broken_gai
    try:
        # 直接调函数，避免 UDP connect 真发包（这里只断言不抛异常且字段齐全）
        d = A.access_info()
        check("gai 失败不抛异常", isinstance(d, dict) and "port" in d and "candidates" in d)
    finally:
        A.socket.getaddrinfo = orig_gai

    # ---------- 3) 前端接入 ----------
    check("关于弹窗有地址区块", 'id="ra-access-info"' in html)
    check("弹窗打开后异步拉地址", "loadAccessInfo();" in html)
    check("有 loadAccessInfo 函数", "async function loadAccessInfo()" in html)
    check("拉 access-info 接口", "/api/access-info" in html)
    check("候选地址可点开", 'href="${escapeHtml(c.url)}"' in html)
    check("有复制地址按钮", "function copyAccessUrl(url)" in html)
    check("端口回退有提示", "${t('ra_port_fallback')} ${d.default_port} → ${d.port}" in html)

    # 令牌浮层
    check("令牌浮层有『已更换』提示", "${t('token_gate_changed')}" in html)
    check("令牌浮层有清除重输入口", "clearDcToken()" in html and "${t('token_gate_clear')}" in html)
    check("clearDcToken 函数存在", "function clearDcToken()" in html)

    # i18n
    for key in ["ra_addr_title", "ra_addr_loading", "ra_addr_none", "ra_addr_hint",
                "ra_copy_addr", "ra_copied", "ra_addr_fail", "ra_port_fallback",
                "token_gate_changed", "token_gate_clear"]:
        check(f"i18n key {key}", (key + ":{zh:") in html)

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
