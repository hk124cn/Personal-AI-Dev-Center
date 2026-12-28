"""
Dev Center - FastAPI Backend
提供 API 接口供前端驾驶舱读取数据，并支持手动触发同步。
"""

import json
import os
import shutil
import subprocess
import sys
import time
import signal
import socket
import re
import markdown
import threading
import tempfile
import html as _html
from html.parser import HTMLParser
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel
from typing import Optional, List, Any

# 让 backend 作为正式包可导入（dev 下需把仓库根加入 sys.path；打包后 backend 已被收集）
_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from backend.common_paths import (
    USER_DATA_DIR, CONFIG_PATH, RESOURCE_DIR, BASE_DIR, DATA_DIR, LATEST_JSON,
    RESOURCE_CONFIG, RESOURCE_CONFIG_EXAMPLE, APP_VERSION,
)

# 如果用户配置不存在，从资源目录复制默认配置（首次启动）
if not CONFIG_PATH.exists():
    src = RESOURCE_CONFIG if RESOURCE_CONFIG.exists() else RESOURCE_CONFIG_EXAMPLE
    if src.exists():
        shutil.copy2(src, CONFIG_PATH)

app = FastAPI(title="Personal AI Dev Center API", version=APP_VERSION)

# v1.4.44：端口可由外壳通过 DEV_CENTER_PORT 指定（8765 被别的程序占用时自动换备用端口）。
# 默认仍是 8765 —— 独立启动、文档、手机访问口径不变。
try:
    APP_PORT = int(os.environ.get("DEV_CENTER_PORT", "8765"))
except ValueError:
    APP_PORT = 8765
if not (1 <= APP_PORT <= 65535):
    APP_PORT = 8765

# CORS - 仅允许本机前端（同源 localhost / Electron app:// / 本地文件）调用，不再对全网开放。
# 备用端口也放行（8765 被占时外壳会选 8766+，前端 location.origin 跟着变）。
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8765",
        "http://127.0.0.1:8765",
        f"http://localhost:{APP_PORT}",
        f"http://127.0.0.1:{APP_PORT}",
        "app://.",
        "file://",
        "null",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


def load_json(path: Path):
    if not path.exists():
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ==================== Pydantic Models ====================

class ServerModel(BaseModel):
    id: str
    name: str
    provider: str = ""
    providerHue: int = 0
    cpu: str = ""
    ram: int = 0
    disk: str = ""
    ip: str = ""
    host: str = ""  # alias for ip in config
    region: str = ""
    os: str = ""
    tools: List[str] = []
    expiry: str = ""
    status: str = "online"
    projects: List[str] = []
    sshPort: Optional[int] = 22
    sshUser: Optional[str] = None
    sshKey: Optional[str] = None


class ProjectModel(BaseModel):
    id: str
    name: str
    desc: str = ""
    server: str = ""
    status: str = "dev"
    priority: str = "medium"
    progress: int = 0
    techStack: List[str] = []
    features: List[dict] = []
    todos: List[dict] = []
    lastUpdate: str = ""
    agent: str = "-"
    remote_path: str = ""
    local_path: str = ""
    localPath: str = ""
    url: str = ""
    # ⚠️ 本地项目（server 为空）专用：本机启动方式。服务器项目不使用这些字段。
    launch_exe: str = ""   # 本地启动 EXE 路径（如 D:\app\xxx\app.exe）
    launch_bat: str = ""   # 本地启动 BAT/脚本路径（如 D:\app\xxx\start.bat）


class AIBridgeConfigModel(BaseModel):
    enabled: bool = False
    token: str = ""
    allowed_roots: List[str] = []  # AI 只能登记这些根目录下面的项目（Windows 盘符/UNC 均可）


class AIIngestProjectModel(BaseModel):
    """AI 扫盘后上报的单个项目。只接受白名单字段，绝不接收 id 之外的任意结构。"""
    id: str = ""                 # 有则按 id 精确匹配；为空则按 local_path 匹配
    name: str
    local_path: str
    desc: str = ""
    tech_stack: List[str] = []
    status: str = "dev"
    priority: str = "medium"
    launch_exe: str = ""
    launch_bat: str = ""
    url: str = ""
    # L2（v1.4.41）：AI 可顺带上报进度/待办/功能/更新时间。
    # 全部只写非空；features 仅在用户未手填（当前为空）时接受，绝不覆盖（见 ai_content.py）。
    # todos/features 用 List[Any]：AI 常传字符串数组 ["登录"]，交给 ai_content 规范化，别在入口就 422。
    progress: Any = 0            # 允许 "55%" 这类写法，交给 ai_content 规范化
    todos: List[Any] = []
    features: List[Any] = []
    lastUpdate: str = ""


class AIIngestRequest(BaseModel):
    projects: List[AIIngestProjectModel] = []


class AgentModel(BaseModel):
    id: str
    name: str
    icon: str = "bot"
    color: str = "#3b82f6"
    bg: str = "rgba(59,130,246,.1)"
    desc: str = ""
    servers: List[str] = []
    # 该 agent 使用的大模型（单独填写，不绑定 llm_configs）
    llm_provider: str = ""
    llm_model: str = ""
    llm_api_key: str = ""


class DomainModel(BaseModel):
    id: str
    name: str  # 主域名，如 example.com
    registrar: str = ""  # 注册商
    expiry: str = ""  # 到期时间
    auto_renew: bool = False  # 自动续费
    status: str = "active"  # active, expired, pending
    subdomains: List[dict] = []  # [{name: "www", type: "A", value: "1.2.3.4", note: ""}]
    note: str = ""


class AssetModel(BaseModel):
    id: str
    category: str = "sim"  # sim, credit_card, membership
    name: str = ""  # 名称/运营商/平台
    provider: str = ""  # 运营商/银行/平台
    status: str = "active"  # active, suspended, expired, pending
    note: str = ""
    # --- 费用（通用）---
    total_fee: float = 0  # 总费用
    currency: str = "CNY"  # 货币单位 CNY/USD/JPY/GBP/EUR
    expiry: str = ""  # 到期时间（用于计算月费）
    # --- SIM 卡专属 ---
    phone_number: str = ""  # 手机号（前端只显示后4位）
    home_region: str = ""  # 归属地（日本/英国/中国等）
    data_allowance: str = ""  # 流量额度描述（如 3G高速/月）
    throttle_speed: str = ""  # 超量降速（如 200Kbps）
    sms_capable: bool = True  # 能否收短信
    voice_capable: bool = False  # 能否打电话
    roaming: bool = False  # 海外漫游
    roaming_data: str = ""  # 海外流量额度（如 1G高速/月）
    contract_months: int = 0  # 合约期限（月）
    # --- 信用卡专属 ---
    card_network: str = ""  # VISA/Mastercard/JCB/UnionPay/Amex
    card_form: str = "physical"  # physical/virtual
    last_four: str = ""  # 卡号后四位
    issuing_bank: str = ""  # 发卡银行
    annual_fee: float = 0  # 年费
    credit_limit: float = 0  # 信用额度
    billing_day: int = 0  # 账单日
    payment_due_day: int = 0  # 还款日
    # --- 会员订阅专属 ---
    plan_type: str = "paid"  # trial/paid
    trial_expiry: str = ""  # 试用到期日
    paid_expiry: str = ""  # 正式付费到期日
    auto_renew: bool = False  # 自动续费
    # --- 预付卡 / 注册网站 ---
    prepaid: bool = False  # 是否预付卡（信用卡）：预付卡看余额，信用赊账卡看额度
    prepaid_balance: float = 0  # 预付卡内余额
    registrations: List[dict] = []  # 注册/申请的网站 [{name, url}]（SIM 卡 / 邮箱通用）
    # --- 邮箱专属 ---
    email: str = ""  # 邮箱地址（邮箱名）
    register_date: str = ""  # 邮箱注册时间
    # --- 跨资产关联（主键-外键式，存被引用资产的 id）---
    linked_phone_id: str = ""  # 注册/预留手机号 → SIM 卡资产 id（邮箱/信用卡/会员订阅用）
    linked_email_id: str = ""  # 绑定邮箱 → 邮箱资产 id（会员订阅用）


# ==================== 安全与写入工具 ====================

# 配置/数据写入锁：避免并发读写导致文件损坏或互相覆盖
_write_lock = threading.Lock()


def atomic_write_json(path, data):
    """原子写入 JSON：先写唯一临时文件再 os.replace 重命名，避免读到半截文件，
    也避免并发写同一文件时因共用临时文件名而产生竞争。Windows 下并发替换可能
    因文件被短暂占用而偶发“拒绝访问”，对替换步骤做有限重试以吸收瞬时竞争。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.stem + ".tmp", suffix="")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    last_err = None
    for _ in range(5):
        try:
            os.replace(tmp, path)
            return
        except (PermissionError, OSError) as e:
            last_err = e
            time.sleep(0.02 * (_ + 1))
    try:
        os.unlink(tmp)
    except Exception:
        pass
    raise last_err


# 知识库 Markdown 渲染白名单：仅保留安全标签/属性，阻断 script/iframe/on* 与危险 URL
_ALLOWED_TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
    "strong", "em", "b", "i", "u", "s", "code", "pre", "blockquote",
    "ul", "ol", "li", "a", "span", "div",
    "table", "thead", "tbody", "tr", "td", "th", "img",
}
_ALLOWED_ATTRS = {
    "a": {"href", "title", "target", "rel"},
    "img": {"src", "alt", "title", "width", "height"},
    "td": {"align"}, "th": {"align"},
    "code": {"class"}, "pre": {"class"}, "span": {"class"}, "div": {"class"},
}


class _HTMLSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self._stack = []

    def _safe_url(self, value):
        if not value:
            return ""
        v = value.strip()
        if v.startswith(("/", "#", "./", "../")):
            return v
        low = v.lower()
        if low.startswith(("http://", "https://", "mailto:")):
            return v
        return ""

    def handle_starttag(self, tag, attrs):
        if tag not in _ALLOWED_TAGS:
            self._stack.append(tag)  # 仍入栈以便正确闭合
            return
        self._stack.append(tag)
        allowed = _ALLOWED_ATTRS.get(tag, set())
        parts = [tag]
        for k, v in attrs:
            if k not in allowed:
                continue
            if k in ("href", "src"):
                sv = self._safe_url(v or "")
                if tag == "img" and k == "src" and not sv.lower().startswith(("http://", "https://")):
                    continue
                if not sv:
                    continue
                parts.append(f'{k}="{_html.escape(sv, quote=True)}"')
            else:
                parts.append(f'{k}="{_html.escape(v or "", quote=True)}"')
        self.out.append("<" + " ".join(parts) + ">")

    def handle_endtag(self, tag):
        if tag not in _ALLOWED_TAGS:
            if tag in self._stack:
                self._stack.remove(tag)
            return
        if tag in self._stack:
            while self._stack and self._stack[-1] != tag:
                t = self._stack.pop()
                self.out.append(f"</{t}>")
            if self._stack:
                self._stack.pop()
                self.out.append(f"</{tag}>")

    def handle_startendtag(self, tag, attrs):
        if tag not in _ALLOWED_TAGS:
            return
        allowed = _ALLOWED_ATTRS.get(tag, set())
        parts = [tag]
        for k, v in attrs:
            if k not in allowed:
                continue
            if k in ("href", "src"):
                sv = self._safe_url(v or "")
                if not sv:
                    continue
                parts.append(f'{k}="{_html.escape(sv, quote=True)}"')
            else:
                parts.append(f'{k}="{_html.escape(v or "", quote=True)}"')
        self.out.append("<" + " ".join(parts) + " />")

    def handle_data(self, data):
        # 处于被禁用的标签（script/style 等）内部时，丢弃其内容，避免脚本文本泄漏为可见文字
        if self._stack and self._stack[-1] not in _ALLOWED_TAGS:
            return
        self.out.append(_html.escape(data))

    def handle_comment(self, data):
        pass  # 丢弃注释（可能含条件注释）

    def handle_decl(self, decl):
        pass  # 丢弃 <!DOCTYPE> 等声明


def sanitize_html(html_str: str) -> str:
    """白名单消毒：仅保留安全标签/属性，阻断 script/iframe/on* 与危险 URL。"""
    if not html_str:
        return ""
    s = _HTMLSanitizer()
    s.feed(html_str)
    s.close()
    return "".join(s.out)


def save_config(config):
    with _write_lock:
        atomic_write_json(CONFIG_PATH, config)


# ==================== Remote Access（手机访问安全层，2026-11-24） ====================
# 目标：手机通过 Tailscale/局域网访问后端时，既绑得上、又不裸奔。
# 规则（安全优先）：
#   1. 默认（remote_access 未启用）→ 只绑 127.0.0.1，不校验令牌，行为与旧版完全一致；
#   2. enabled + token 非空 → 绑 0.0.0.0（含 Tailscale 网卡），所有 /api/* 必须带令牌
#      （header `X-DevCenter-Token` 或 query `?token=`，后者供 EventSource SSE 用）；
#   3. enabled 但 token 为空 → 视为配置错误，拒绝对外绑定（仍只听回环）并打印警告；
#   4. `/`（前端外壳）与 `/manifest.webmanifest`（PWA 元数据）不校验令牌 —— 页面壳本身无数据，
#      所有敏感数据都从 /api/* 走，壳加载后由前端检测 401 弹令牌输入。
#   5. 环境变量 DEV_CENTER_BIND / DEV_CENTER_TOKEN 优先于 config.json（power 用法）。
#   ⚠️ 永远不要在启用 remote_access 时把 8765 直接端口转发/暴露到公网 —— 令牌挡不住暴力枚举之外的一切。

_REMOTE_STATE = {"mtime": None, "host": "127.0.0.1", "token": "", "checked": False}
# 进程启动时是否已对外绑定（重启前 socket 关不掉，见 _compute_remote_state 的兜底）
_STARTUP_EXTERNAL = False


def _compute_remote_state():
    config = load_json(CONFIG_PATH) or {}
    ra = config.get("remote_access") or {}
    enabled = bool(ra.get("enabled"))
    token = str(ra.get("token") or "").strip()
    # 环境变量覆盖
    env_bind = os.environ.get("DEV_CENTER_BIND", "").strip()
    env_token = os.environ.get("DEV_CENTER_TOKEN", "").strip()
    if env_token:
        token = env_token
    want_external = bool(enabled or env_bind)
    if want_external and not token:
        print("[remote-access] ⚠️ 已启用远程访问但未设置令牌 —— 拒绝对外绑定，仍只监听 127.0.0.1"
              "（请在 app 设置里配置访问令牌，或设 DEV_CENTER_TOKEN）")
        want_external = False
    host = "0.0.0.0" if want_external else "127.0.0.1"
    # 兜底：进程启动时已对外绑定（_STARTUP_EXTERNAL）后，即使运行中把 enabled 关掉/清了令牌，
    # 端口在重启前依然开着 —— 这段时间沿用**旧令牌**继续把门，绝不能裸奔。
    if _STARTUP_EXTERNAL and not token and _REMOTE_STATE.get("token"):
        token = _REMOTE_STATE["token"]
    _REMOTE_STATE["host"] = host
    _REMOTE_STATE["token"] = token if (want_external or _STARTUP_EXTERNAL) else ""
    _REMOTE_STATE["checked"] = True


def _refresh_remote_state(force=False):
    """config.json 变了才重算（mtime 缓存），中间件每请求调用，开销可忽略。"""
    try:
        m = os.path.getmtime(CONFIG_PATH)
    except OSError:
        m = None
    if force or m != _REMOTE_STATE["mtime"] or not _REMOTE_STATE.get("checked"):
        _REMOTE_STATE["mtime"] = m
        _compute_remote_state()
    return _REMOTE_STATE


_refresh_remote_state()


@app.middleware("http")
async def _remote_access_guard(request, call_next):
    st = _refresh_remote_state()
    if st["token"]:
        path = request.url.path
        if path.startswith("/api/"):
            supplied = request.headers.get("x-devcenter-token") or (request.query_params.get("token") or "")
            if supplied != st["token"]:
                from fastapi.responses import JSONResponse
                return JSONResponse({"detail": "需要访问令牌"}, status_code=401)
    return await call_next(request)


class RemoteAccessModel(BaseModel):
    enabled: bool = False
    token: str = ""


@app.put("/api/remote-access")
def update_remote_access(ra: RemoteAccessModel):
    token = ra.token.strip()
    if ra.enabled and not token:
        raise HTTPException(400, "启用远程访问必须先设置访问令牌")
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    config["remote_access"] = {"enabled": bool(ra.enabled), "token": token}
    save_config(config)
    _refresh_remote_state(force=True)
    # 绑定地址是启动时定的，改完要重启才对外生效（令牌校验是即时的）
    return {"success": True, "restart_required": True,
            "host": _REMOTE_STATE["host"]}


# ==================== AI Bridge（外部 AI 自动登记项目，v1.4.34；v1.4.35 加预检勾选 + 备份） ====================
# 方向：外部 AI（用户自己的 Claude / Cursor / WorkBuddy…）扫描本地目录，
#       把识别出的项目通过受控接口写回面板。与 remote_access 完全独立的两把钥匙：
#       - remote_access 令牌：管全部 /api/*（手机访问）
#       - ai_bridge 令牌：只管 /api/ai/*（AI 写项目），可单独撤销不影响手机。
# 安全护栏：只写不删、白名单目录、字段白名单、来源标记 agent="ai"、幂等 upsert。

def _ai_bridge_cfg() -> dict:
    cfg = load_json(CONFIG_PATH) or {}
    b = cfg.get("ai_bridge") or {}
    return {
        "enabled": bool(b.get("enabled")),
        "token": str(b.get("token") or ""),
        "allowed_roots": [str(x) for x in (b.get("allowed_roots") or []) if str(x).strip()],
    }


def _ai_local_mode() -> bool:
    """纯本地模式：面板只绑 127.0.0.1（remote_access 未启用/无令牌）。
    此时 AI 扫盘写接口免令牌 —— 桌面端用户没有"令牌"这个概念，更不该让他去翻。
    只有开了远程访问（手机/Tailscale），AI 令牌才有意义：细粒度隔离 AI 写入权。"""
    _refresh_remote_state()
    return not bool(_REMOTE_STATE.get("token"))


def _ai_token_ok(request) -> bool:
    """AI 令牌校验：本地直接放行；远程才校验 header X-AI-Token / query ?ai_token=。"""
    if _ai_local_mode():
        return True
    b = _ai_bridge_cfg()
    if not b["enabled"] or not b["token"]:
        return False
    supplied = request.headers.get("x-ai-token") or (request.query_params.get("ai_token") or "")
    return supplied == b["token"]


def _normalize_path(p: str) -> str:
    """路径归一：统一斜杠、大小写（Windows 不区分大小写），用于白名单/幂等匹配。"""
    s = str(p or "").strip().strip('"').replace("/", "\\")
    return os.path.normcase(os.path.normpath(s)) if s else ""


def _path_in_roots(path: str, roots: list) -> bool:
    """path 是否落在某个 allowed_root 内（含根目录本身）。roots 为空 = 不限制。"""
    if not roots:
        return True
    norm = _normalize_path(path)
    if not norm:
        return False
    for r in roots:
        nr = _normalize_path(r)
        if nr and (norm == nr or norm.startswith(nr.rstrip("\\") + "\\")):
            return True
    return False


@app.middleware("http")
async def _ai_bridge_guard(request, call_next):
    """只锁 /api/ai/* 的「写操作」；配置读写接口自身不能被自己的令牌锁住
    （否则首次启用会陷入鸡生蛋）。配置接口仍受 remote_access 全局令牌约束，不会裸奔。"""
    path = request.url.path
    # /api/ai/pending 与 /api/ai/commit 是面板侧操作（读草案 / 用户勾选后写入），
    # 走 remote_access 令牌即可；只有 AI 自己扫盘调用的 check/ingest 需要 AI 令牌。
    _panel_ai_paths = ("/api/ai/config", "/api/ai/pending", "/api/ai/commit")
    is_ai_write = path.startswith("/api/ai/") and path not in _panel_ai_paths
    if is_ai_write and not _ai_token_ok(request):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "远程访问下 AI 写入需要令牌：在面板 Agent 中心 → AI 接入卡复制令牌，"
                                       "以 X-AI-Token 头或 ?ai_token= 传入（纯本地使用无需令牌）"},
                            status_code=401)
    return await call_next(request)


@app.get("/api/ai/config")
def get_ai_bridge_config():
    """读取 AI 接入配置（令牌仅本地可见，与 remote_access 惯例一致）。"""
    return _ai_bridge_cfg()


@app.put("/api/ai/config")
def set_ai_bridge_config(cfg: AIBridgeConfigModel, request: Request):
    old = _ai_bridge_cfg()
    # 已设令牌时，改配置必须带旧令牌（防本机其它进程偷偷篡改 AI 权限）
    if old["token"]:
        supplied = request.headers.get("x-ai-token") or (request.query_params.get("ai_token") or "")
        if supplied != old["token"]:
            raise HTTPException(401, "修改 AI 接入配置需带当前令牌")
    token = cfg.token.strip()
    if cfg.enabled and not token:
        raise HTTPException(400, "启用 AI 接入必须先设置令牌")
    # 白名单逐条校验必须是绝对路径，避免相对路径被当成任意位置
    roots = []
    for r in cfg.allowed_roots:
        r = str(r).strip()
        if not r:
            continue
        if not os.path.isabs(r):
            raise HTTPException(400, "AI 可扫描目录必须是绝对路径: " + r)
        roots.append(r)
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    config["ai_bridge"] = {"enabled": bool(cfg.enabled), "token": token,
                           "allowed_roots": roots}
    save_config(config)
    return {"success": True, "enabled": bool(cfg.enabled), "allowed_roots": roots}


# ---------- 草案 / 备份路径（从 CONFIG_PATH 派生，便于测试 monkeypatch） ----------
def _pending_path():
    return Path(CONFIG_PATH).parent / "ai_pending.json"


def _backup_dir():
    return Path(CONFIG_PATH).parent / "backups"


_BACKUP_NAME_RE = re.compile(r"^config_\d{8}_\d{6}_\d{6}\.json$")


def _prune_backups(keep=10):
    bdir = _backup_dir()
    if not bdir.is_dir():
        return
    files = sorted((p for p in bdir.glob("config_*.json") if _BACKUP_NAME_RE.match(p.name)),
                   reverse=True)
    for p in files[keep:]:
        try:
            p.unlink()
        except OSError:
            pass


def _auto_backup_config():
    """写配置前留快照，返回备份文件名。失败不阻断主流程（静默跳过）。"""
    try:
        cfg = load_json(CONFIG_PATH)
        if cfg is None:
            return ""
        bdir = _backup_dir()
        bdir.mkdir(parents=True, exist_ok=True)
        name = "config_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json"
        atomic_write_json(bdir / name, cfg)
        _prune_backups(10)
        return name
    except Exception:
        return ""


def _apply_l2_content(target, item, is_new=False):
    """L2：把 AI 上报的进度/待办/功能/更新时间写进项目 dict，返回实际写入的字段名列表。

    规则（沿用只写不删哲学）：
      - 只写非空：progress<=0、空数组、占位符全部忽略；
      - features 高危：仅当目标当前为空（新建或用户未手填）时接受，绝不覆盖非空清单；
      - lastUpdate 非空有效值覆盖（与 L1 对齐：用户已在预检里看到摘要并勾选确认）；
      - 服务器副本由调用方跳过（绝不写内容字段）；
      - 有实际写入时打 ai_content_at，与 L1 的 local_scanned_at 区分来源。
    """
    from backend.ai_content import normalize_reported
    c = normalize_reported(item)
    written = []
    if c["progress"] is not None and c["progress"] != target.get("progress"):
        target["progress"] = c["progress"]
        written.append("progress")
    if c["todos"] is not None and c["todos"] != target.get("todos"):
        target["todos"] = c["todos"]
        written.append("todos")
    # features：只在用户未手填（当前为空）时接受 AI 上报，绝不覆盖（历史 292 条脏数据的教训）
    if c["features"] is not None and not target.get("features"):
        target["features"] = c["features"]
        written.append("features")
    elif c["features"] is not None and target.get("features"):
        written.append("features_kept")
    if c["lastUpdate"] and c["lastUpdate"] != target.get("lastUpdate"):
        target["lastUpdate"] = c["lastUpdate"]
        written.append("lastUpdate")
    if any(w in ("progress", "todos", "features", "lastUpdate") for w in written):
        target["ai_content_at"] = datetime.now().isoformat(timespec="seconds")
    return written


def _apply_ingest_items(config, items):
    """共享的幂等 upsert：check/commit/旧 ingest 都走这里，规则只有一份。"""
    projects = config.setdefault("projects", [])
    by_id = {p.get("id"): p for p in projects if p.get("id")}
    by_path = {}
    for p in projects:
        n = _normalize_path(p.get("local_path"))
        if n:
            by_path[n] = p

    created, updated, skipped, detail = 0, 0, 0, []
    for raw in items:
        l2_written = []  # 服务器副本/skipped 分支不写 L2，detail 里也不会带该字段
        item = raw if isinstance(raw, dict) else raw.dict()
        name = str(item.get("name") or "").strip()
        norm = _normalize_path(item.get("local_path"))
        if not name or not norm:
            skipped += 1
            detail.append({"name": name, "path": item.get("local_path", ""),
                           "result": "skipped", "reason": "缺少名称或本地路径"})
            continue
        if not _path_in_roots(item.get("local_path", ""), _ai_bridge_cfg()["allowed_roots"]):
            skipped += 1
            detail.append({"name": name, "path": item.local_path if hasattr(item, "local_path") else item.get("local_path", ""),
                           "result": "skipped", "reason": "路径不在允许的白名单目录内"})
            continue
        existing = by_id.get(item.get("id", "")) if item.get("id") else by_path.get(norm)
        if existing is not None:
            if existing.get("server"):
                # 服务器项目的本地副本：只补本地字段，绝不改写 agent / 状态 / 服务器关联
                for key in ("local_path", "launch_exe", "launch_bat"):
                    val = item.get(key)
                    if val not in (None, "", []) and not existing.get(key):
                        existing[key] = val
                existing["ai_local_copy_at"] = datetime.now().isoformat(timespec="seconds")
                result = "linked"
            else:
                for key, val in (
                    ("name", item.get("name")), ("local_path", item.get("local_path")),
                    ("desc", item.get("desc")), ("tech_stack", item.get("tech_stack")),
                    ("status", item.get("status")), ("priority", item.get("priority")),
                    ("launch_exe", item.get("launch_exe")), ("launch_bat", item.get("launch_bat")),
                    ("url", item.get("url")),
                ):
                    # AI 传空 = 不修改该字段，防止误清用户手填的内容
                    if val not in (None, "", []):
                        existing[key] = val
                l2_written = _apply_l2_content(existing, item)
                existing["agent"] = "ai"
                existing["ai_updated_at"] = datetime.now().isoformat(timespec="seconds")
                result = "updated"
            updated += 1
        else:
            pid = item.get("id") or ("ai-" + __import__("uuid").uuid4().hex[:12])
            new_p = {
                "id": pid, "name": name, "local_path": item.get("local_path"),
                "desc": item.get("desc", ""), "server": "", "status": item.get("status", "dev"),
                "priority": item.get("priority", "medium"), "progress": 0,
                "tech_stack": item.get("tech_stack", []), "features": [], "todos": [],
                "lastUpdate": "", "agent": "ai", "remote_path": "",
                "url": item.get("url", ""), "launch_exe": item.get("launch_exe", ""),
                "launch_bat": item.get("launch_bat", ""),
                "ai_updated_at": datetime.now().isoformat(timespec="seconds"),
            }
            l2_written = _apply_l2_content(new_p, item, is_new=True)
            projects.append(new_p)
            by_id[pid] = new_p
            by_path[norm] = new_p
            created += 1
            result = "created"
        drow = {"id": existing.get("id") if existing is not None else pid,
                "name": name, "path": item.get("local_path", ""), "result": result}
        if l2_written:
            drow["l2"] = l2_written
        detail.append(drow)
    return created, updated, skipped, detail


@app.post("/api/ai/check-projects")
def ai_check_projects(req: AIIngestRequest):
    """预检（dry-run）：只判断状态并落草案，绝不改 config.json。"""
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    projects = config.get("projects", [])
    by_id = {p.get("id"): p for p in projects if p.get("id")}
    by_path = {}
    for p in projects:
        n = _normalize_path(p.get("local_path"))
        if n:
            by_path[n] = p
    roots = _ai_bridge_cfg()["allowed_roots"]
    payload_keys = ("id", "name", "local_path", "desc", "tech_stack", "status",
                    "priority", "launch_exe", "launch_bat", "url",
                    # L2：内容字段随草案保存，勾选确认时才写入（防串改）
                    "progress", "todos", "features", "lastUpdate")
    items = []
    for idx, raw in enumerate(req.projects):
        d = raw.dict()
        name = str(d.get("name") or "").strip()
        norm = _normalize_path(d.get("local_path"))
        base = {"key": "k%d" % idx, "name": name, "local_path": d.get("local_path", ""),
                "payload": {k: d.get(k) for k in payload_keys}}
        existing = None
        if not name or not norm:
            status, reason, suggested = "invalid", "缺少名称或本地路径", False
        elif not _path_in_roots(d.get("local_path", ""), roots):
            status, reason, suggested = "out_of_whitelist", "路径不在允许的白名单目录内", False
        else:
            existing = by_id.get(d.get("id", "")) if d.get("id") else by_path.get(norm)
            if existing is None:
                status, reason, suggested = "new", "未接入，将新建本地项目", True
            elif existing.get("server"):
                status = "server_copy"
                reason = "已作为服务器项目「%s」接入：只补本地路径/启动方式，不改来源" % existing.get("server")
                suggested = False
            else:
                status, reason, suggested = "already", "已接入本地项目，将更新填写的字段", True
        base["status"] = status
        base["reason"] = reason
        base["suggested"] = suggested
        base["existing_id"] = existing.get("id", "") if existing is not None else ""
        # L2 摘要：让面板能提示「这项会附带写入进度/待办/功能」，features 非空项目标注保留
        from backend.ai_content import normalize_reported, summary as _l2_summary
        l2c = normalize_reported(d)
        base["l2"] = _l2_summary(l2c)
        if existing is not None and existing.get("features") and l2c["features"]:
            base["l2"]["features_kept"] = True  # 用户已手填功能清单，AI 上报的会被忽略
        items.append(base)
    draft_time = datetime.now().isoformat(timespec="seconds")
    atomic_write_json(_pending_path(), {"created_at": draft_time, "items": items})
    counts = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    return {"success": True, "created_at": draft_time, "items": items, "counts": counts}


@app.get("/api/ai/pending")
def ai_get_pending():
    """面板读取预检草案（面板侧操作，不受 AI 令牌中间件约束）。"""
    d = load_json(_pending_path())
    if not d:
        return {"exists": False, "created_at": "", "items": []}
    return {"exists": True, "created_at": d.get("created_at", ""), "items": d.get("items", [])}


class AICommitModel(BaseModel):
    keys: List[str] = []


@app.post("/api/ai/commit")
def ai_commit(body: AICommitModel):
    """面板确认写入：只处理勾选的 key，用草案里保存的 payload（防串改）。"""
    draft = load_json(_pending_path())
    if not draft or not draft.get("items"):
        raise HTTPException(400, "没有待确认的预检草案，请先让 AI 执行预检")
    keys = set(body.keys or [])
    if not keys:
        raise HTTPException(400, "没有勾选任何项目")
    selected = [it for it in draft["items"] if it.get("key") in keys]
    if not selected:
        raise HTTPException(400, "勾选的项目不在当前草案中，请重新预检")
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    backup = _auto_backup_config()
    created, updated, skipped, detail = _apply_ingest_items(
        config, [it.get("payload", {}) for it in selected])
    save_config(config)
    try:
        _pending_path().unlink()
    except OSError:
        pass
    return {"success": True, "committed": len(selected), "backup": backup,
            "created": created, "updated": updated, "skipped": skipped, "detail": detail}


@app.post("/api/ai/ingest-projects")
def ai_ingest_projects(req: AIIngestRequest):
    """旧入口（AI 直接写）：保留兼容，写入前自动备份。"""
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    _auto_backup_config()
    created, updated, skipped, detail = _apply_ingest_items(config, req.projects)
    save_config(config)
    return {"success": True, "created": created, "updated": updated,
            "skipped": skipped, "detail": detail}


# ==================== 配置备份 / 恢复 ====================
@app.get("/api/backup/list")
def backup_list():
    bdir = _backup_dir()
    out = []
    if bdir.is_dir():
        for p in bdir.glob("config_*.json"):
            if not _BACKUP_NAME_RE.match(p.name):
                continue
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size,
                        "created_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
    out.sort(key=lambda x: x["name"], reverse=True)
    return {"items": out, "dir": str(bdir)}


@app.post("/api/backup/create")
def backup_create():
    name = _auto_backup_config()
    if not name:
        raise HTTPException(500, "备份失败：配置不可读或目录不可写")
    return {"success": True, "name": name}


def _diff_configs(current, backup):
    """描述「从当前恢复到备份」会有哪些变化，供 UI 预览。"""
    changes = []
    scopes = (("servers", "服务器"), ("projects", "项目"), ("agents", "Agent"), ("assets", "资产"))
    for key, label in scopes:
        cur_list = current.get(key) or []
        bak_list = backup.get(key) or []
        cur = {str(x.get("id") or x.get("name")): x for x in cur_list if isinstance(x, dict)}
        bak = {str(x.get("id") or x.get("name")): x for x in bak_list if isinstance(x, dict)}
        for k in sorted(bak.keys() - cur.keys()):
            changes.append({"scope": label, "type": "added", "name": str(bak[k].get("name", k))})
        for k in sorted(cur.keys() - bak.keys()):
            changes.append({"scope": label, "type": "removed", "name": str(cur[k].get("name", k))})
        for k in sorted(cur.keys() & bak.keys()):
            diffs = [f for f in set(cur[k]) | set(bak[k])
                     if cur[k].get(f) != bak[k].get(f) and f not in ("ai_updated_at", "ai_local_copy_at")]
            if diffs:
                changes.append({"scope": label, "type": "changed",
                                "name": str(cur[k].get("name", k)), "fields": ", ".join(sorted(diffs))})
    return changes


@app.get("/api/backup/preview")
def backup_preview(name: str = ""):
    if not _BACKUP_NAME_RE.match(name):
        raise HTTPException(400, "备份名不合法")
    p = _backup_dir() / name
    if not p.is_file():
        raise HTTPException(404, "备份不存在")
    backup = load_json(p) or {}
    current = load_json(CONFIG_PATH) or {}
    return {"success": True, "name": name, "changes": _diff_configs(current, backup)}


class BackupRestoreModel(BaseModel):
    name: str


@app.post("/api/backup/restore")
def backup_restore(body: BackupRestoreModel):
    if not _BACKUP_NAME_RE.match(body.name):
        raise HTTPException(400, "备份名不合法")
    p = _backup_dir() / body.name
    if not p.is_file():
        raise HTTPException(404, "备份不存在")
    backup = load_json(p)
    if not isinstance(backup, dict):
        raise HTTPException(400, "备份内容格式不合法")
    safety = _auto_backup_config()  # 恢复前先给当前留一份，可再次回滚
    save_config(backup)
    _refresh_remote_state(force=True)
    return {"success": True, "restored_from": body.name, "safety_backup": safety}


def sync_active_llm_config(config: dict) -> None:
    llm_configs = config.get("llm_configs")
    active_id = config.get("llm_active_id")
    if not isinstance(llm_configs, list):
        return

    active = next((c for c in llm_configs if c.get("id") == active_id), None)
    if active:
        config["llm"] = {k: v for k, v in active.items() if k not in {"id", "name"}}
        config["llm"]["enabled"] = True
    else:
        previous = config.get("llm", {})
        config["llm"] = {
            "enabled": False,
            "provider": previous.get("provider", "anthropic"),
            "api_key": previous.get("api_key", ""),
            "model": previous.get("model", "claude-3-5-sonnet-20241022"),
        }


class LocalScanModel(BaseModel):
    project_ids: List[str] = []   # 空 = 扫描全部本地项目


@app.post("/api/local-scan")
def local_scan_projects(body: LocalScanModel = LocalScanModel()):
    """L1 本地内容扫描：读本地项目的 PROGRESS/TODO/ISSUES/README.md，
    把进度/待办/更新时间写回 config。只写非空、不动 features、写前自动备份。
    面板侧操作（非 AI 扫盘），走 remote_access 全局令牌即可，不占 AI 令牌体系。"""
    from backend.local_scan import apply_scans
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    roots = _ai_bridge_cfg()["allowed_roots"]
    # 没配白名单时，退回用 config 里已有的 local_path 所在盘符，避免白名单为空导致全跳过
    if not roots:
        seen = set()
        for p in config.get("projects", []):
            lp = p.get("local_path") or ""
            if lp and not p.get("server"):
                seen.add(str(Path(lp).anchor))
        roots = sorted(seen)
    details = apply_scans(config, roots, body.project_ids or None)
    changed = [d for d in details if d.get("changed")]
    backup = ""
    if changed:
        backup = _auto_backup_config()
        save_config(config)
    return {
        "success": True,
        "scanned": len(details),
        "updated": len(changed),
        "backup": backup,
        "details": details,
    }


# ==================== API Routes ====================

@app.get("/api/data")
def get_latest_data():
    """获取最新的同步数据"""
    data = load_json(LATEST_JSON)
    if data is None:
        return {
            "synced_at": None,
            "project_count": 0,
            "projects": [],
            "message": "尚未同步数据，请先运行同步或等待定时任务执行",
        }
    return data


@app.get("/api/config")
def get_config():
    """获取服务器和项目配置（隐藏敏感信息）"""
    config = load_json(CONFIG_PATH)
    if config is None:
        raise HTTPException(status_code=404, detail="Config not found")
    # 隐藏 IP 和密钥路径
    safe_servers = []
    for s in config.get("servers", []):
        safe_servers.append({
            "id": s["id"],
            "name": s["name"],
            "host": s["host"][:4] + ".xx.xx.xx",
            "user": s["user"],
        })
    result = {"servers": safe_servers, "projects": config.get("projects", [])}
    if "llm" in config:
        llm_safe = {k: v for k, v in config["llm"].items() if k != "api_key"}
        result["llm"] = llm_safe
    if "llm_configs" in config:
        result["llm_configs"] = [
            {k: v for k, v in llm_config.items() if k != "api_key"}
            for llm_config in config.get("llm_configs", [])
        ]
        result["llm_active_id"] = config.get("llm_active_id")
    return result


@app.post("/api/config")
def update_config(payload: dict):
    """更新配置（仅支持 LLM 配置）"""
    config = load_json(CONFIG_PATH)
    if config is None:
        raise HTTPException(status_code=404, detail="Config not found")

    if "llm_configs" in payload:
        existing_keys = {
            c.get("id"): c.get("api_key", "")
            for c in config.get("llm_configs", [])
            if c.get("id")
        }
        config["llm_configs"] = payload["llm_configs"]
        for llm_config in config["llm_configs"]:
            if "api_key" not in llm_config and llm_config.get("id") in existing_keys:
                llm_config["api_key"] = existing_keys[llm_config["id"]]
        active_id = payload.get("llm_active_id")
        if not active_id:
            enabled_config = next((c for c in config["llm_configs"] if c.get("enabled")), None)
            active_id = enabled_config.get("id") if enabled_config else None
        config["llm_active_id"] = active_id
        sync_active_llm_config(config)
        save_config(config)
        return {"success": True, "message": "LLM configs updated"}

    if "llm" in payload:
        if "api_key" not in payload["llm"] and "llm" in config:
            payload["llm"]["api_key"] = config["llm"].get("api_key", "")
        config["llm"] = payload["llm"]
        default_id = config.get("llm_active_id") or "cfg-default"
        existing = next((c for c in config.get("llm_configs", []) if c.get("id") == default_id), {})
        default_config = {"id": default_id, "name": existing.get("name", "默认配置"), **payload["llm"]}
        config["llm_configs"] = [
            default_config if c.get("id") == default_id else c
            for c in config.get("llm_configs", [])
        ]
        if not any(c.get("id") == default_id for c in config["llm_configs"]):
            config["llm_configs"].append(default_config)
        config["llm_active_id"] = default_id if payload["llm"].get("enabled", False) else None
        save_config(config)
        return {"success": True, "message": "LLM config updated"}

    raise HTTPException(status_code=400, detail="Only LLM config can be updated")


@app.post("/api/llm-test")
def test_llm_connection(payload: dict):
    """测试 LLM 配置是否可用"""
    try:
        from backend.llm_analyzer import test_connection
    except ImportError:
        sys.path.insert(0, str(BASE_DIR))
        from backend.llm_analyzer import test_connection

    llm_config = payload.get("llm", payload)
    return test_connection(llm_config)


def _kill_proc_tree(proc):
    """跨平台杀掉进程及其子进程（Windows 用 taskkill /T），避免超时后子进程残留。"""
    try:
        if proc.poll() is not None:
            return
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=10,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


@app.post("/api/sync")
def trigger_sync():
    """手动触发一次数据同步。
    - 打包模式（DEV_CENTER_PACKAGED=1）：进程内调用 sync_all()，不依赖外部 python/sync.py。
    - dev 模式：沿用 subprocess 调 python backend/sync.py（保留 R8 超时杀进程树语义）。
    """
    try:
        if os.environ.get("DEV_CENTER_PACKAGED") == "1":
            return _trigger_sync_inprocess()
        # ---- dev 模式：subprocess 隔离，超时杀进程树 ----
        proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "backend" / "sync.py")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(BASE_DIR),
        )
        try:
            out, err = proc.communicate(timeout=120)
            success = proc.returncode == 0
        except subprocess.TimeoutExpired:
            # 超时：彻底杀掉子进程树，避免其派生的 SSH 子进程残留后台
            _kill_proc_tree(proc)
            try:
                out, err = proc.communicate(timeout=10)
            except Exception:
                out, err = "", "Sync timed out and child process killed"
            raise HTTPException(status_code=504, detail="Sync timed out (120s), process killed")
        data = load_json(LATEST_JSON)
        return {
            "success": success,
            "output": (out or "") + (err or ""),
            "data": data,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _trigger_sync_inprocess():
    """打包模式的全量同步：进程内执行 sync_all，带线程超时（保留 R8 超时兜底）。"""
    from backend.sync import sync_all

    box: dict = {}
    err_box: dict = {}

    def _run():
        try:
            box["result"] = sync_all()
        except Exception as e:  # noqa: BLE001
            err_box["error"] = e

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(120)
    if t.is_alive():
        # 无法强杀 paramiko 线程，但至少不阻塞 API，返回超时
        raise HTTPException(status_code=504, detail="Sync timed out (120s)")
    if "error" in err_box:
        raise HTTPException(status_code=500, detail=str(err_box["error"]))
    data = load_json(LATEST_JSON)
    return {
        "success": True,
        "output": "[packaged] in-process sync_all completed",
        "data": data,
    }


@app.post("/api/sync/{project_id}")
def trigger_sync_single(project_id: str):
    """只同步指定项目"""
    try:
        from backend.sync import sync_single
    except ImportError:
        sys.path.insert(0, str(BASE_DIR))
        from backend.sync import sync_single

    try:
        result = sync_single(project_id)
        if "error" in result and "not found" in result["error"]:
            raise HTTPException(404, result["error"])
        return {"success": result.get("sync_error") is None, "data": result}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ==================== 定时同步调度 ====================

def _coerce_ints(vals, lo, hi):
    """把可迭代值过滤成 [lo, hi] 闭区间内的整数列表；无法转换的丢弃。"""
    out = []
    for x in (vals or []):
        try:
            v = int(x)
            if lo <= v <= hi:
                out.append(v)
        except (TypeError, ValueError):
            pass
    return out


@app.get("/api/schedules")
def list_schedules():
    """列出所有定时同步规则。"""
    config = load_json(CONFIG_PATH) or {}
    return config.get("schedules", [])


@app.get("/api/sync-progress")
def get_sync_progress():
    """实时同步进度快照：当前项目、远程目录、各项目状态(等待/同步中/完成/失败)。

    前端轮询此接口即可展示「正在同步到哪个项目 / 哪个目录 / 哪些已完成 / 哪些等待」。
    """
    try:
        from backend.sync import sync_progress
    except Exception:
        return {"running": False, "projects": []}
    return sync_progress.snapshot()


@app.post("/api/schedules")
def create_schedule(payload: dict):
    """新建一条定时同步规则（自动拉 MD + 强制 LLM 分析）。"""
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name 不能为空")
    scope = payload.get("scope", "all")
    if scope not in ("all", "selected"):
        scope = "all"
    project_ids = payload.get("project_ids", []) if scope == "selected" else []
    freq = payload.get("freq", "minutes")
    if freq not in ("minutes", "weekly", "monthly"):
        freq = "minutes"
    try:
        interval = max(15, int(payload.get("interval_minutes", 60)))
    except (TypeError, ValueError):
        interval = 60
    weekdays = _coerce_ints(payload.get("weekdays"), 0, 6) if freq == "weekly" else []
    month_days = _coerce_ints(payload.get("month_days"), 1, 31) if freq == "monthly" else []
    run_time = payload.get("run_time") or "09:00"
    enabled = bool(payload.get("enabled", True))
    sid = f"sch_{int(time.time() * 1000)}"
    schedule = {
        "id": sid,
        "name": name,
        "scope": scope,
        "project_ids": project_ids,
        "freq": freq,
        "interval_minutes": interval,
        "weekdays": weekdays,
        "month_days": month_days,
        "run_time": run_time,
        "enabled": enabled,
        "last_run": None,
        "next_run": None,
        "last_status": None,
    }
    config = load_json(CONFIG_PATH) or {}
    config.setdefault("schedules", []).append(schedule)
    save_config(config)
    # 立即按频率算出下次运行时间，便于前端展示（不会立即触发）
    from backend import scheduler as sch
    try:
        schedule["next_run"] = sch.compute_next_run(schedule, datetime.now())
        config["schedules"][-1]["next_run"] = schedule["next_run"]
        save_config(config)
    except Exception:
        pass
    return schedule


@app.put("/api/schedules/{schedule_id}")
def update_schedule(schedule_id: str, payload: dict):
    """更新一条定时同步规则。"""
    config = load_json(CONFIG_PATH) or {}
    schedules = config.setdefault("schedules", [])
    sched = next((s for s in schedules if s.get("id") == schedule_id), None)
    if not sched:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if "name" in payload:
        sched["name"] = (payload["name"] or "").strip() or sched["name"]
    if "scope" in payload and payload["scope"] in ("all", "selected"):
        sched["scope"] = payload["scope"]
    if "project_ids" in payload and isinstance(payload["project_ids"], list):
        sched["project_ids"] = payload["project_ids"] if sched["scope"] == "selected" else []
    if "enabled" in payload:
        sched["enabled"] = bool(payload["enabled"])
    if "freq" in payload and payload["freq"] in ("minutes", "weekly", "monthly"):
        sched["freq"] = payload["freq"]
    if "interval_minutes" in payload:
        try:
            sched["interval_minutes"] = max(15, int(payload["interval_minutes"]))
        except (TypeError, ValueError):
            pass
    if "weekdays" in payload:
        sched["weekdays"] = _coerce_ints(payload["weekdays"], 0, 6) if sched.get("freq") == "weekly" else []
    if "month_days" in payload:
        sched["month_days"] = _coerce_ints(payload["month_days"], 1, 31) if sched.get("freq") == "monthly" else []
    if "run_time" in payload:
        sched["run_time"] = payload["run_time"] or "09:00"
    # 编辑后让新频率/间隔立即生效：重置下次运行时间
    from backend import scheduler as sch
    try:
        sched["next_run"] = sch.compute_next_run(sched, datetime.now())
    except Exception:
        sched["next_run"] = None
    save_config(config)
    return sched


@app.delete("/api/schedules/{schedule_id}")
def delete_schedule(schedule_id: str):
    """删除一条定时同步规则。"""
    config = load_json(CONFIG_PATH) or {}
    schedules = config.get("schedules", [])
    new = [s for s in schedules if s.get("id") != schedule_id]
    if len(new) == len(schedules):
        raise HTTPException(status_code=404, detail="Schedule not found")
    config["schedules"] = new
    save_config(config)
    return {"success": True}


@app.post("/api/schedules/{schedule_id}/run")
def run_schedule_now(schedule_id: str):
    """立即运行一条定时同步规则（用于测试/手动触发）。

    改为后台线程执行并返回 202，前端轮询 /api/sync-progress 查看实时进度；
    若已有同步进行中则返回 conflict，避免进度状态互相覆盖。
    """
    from backend import scheduler as sched_mod
    from backend.sync import sync_progress
    config = load_json(CONFIG_PATH) or {}
    schedule = next((s for s in config.get("schedules", []) if s.get("id") == schedule_id), None)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    if sync_progress.running:
        return {"success": False, "conflict": True, "message": "同步进行中"}
    try:
        def _bg():
            try:
                sched_mod.run_schedule_by_id(schedule_id)
            except Exception as e:  # noqa: BLE001
                print(f"[schedule run] error: {e}")
        threading.Thread(target=_bg, daemon=True).start()
        return {"success": True, "started": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/sync-now")
def sync_now(payload: dict = None):
    """立即同步一次（独立于定时规则）：全量或指定项目 + 强制 LLM 分析 + 写「最新系统开发情况」。

    改为后台线程执行并返回 202，前端轮询 /api/sync-progress 查看实时进度；
    若已有同步进行中则返回 conflict。
    """
    payload = payload or {}
    scope = "selected" if payload.get("project_ids") else "all"
    from backend import scheduler as sch
    from backend.sync import sync_progress
    if sync_progress.running:
        return {"success": False, "conflict": True, "message": "同步进行中"}
    try:
        def _bg():
            try:
                sch.run_sync_now(scope=scope, project_ids=payload.get("project_ids") or [])
            except Exception as e:  # noqa: BLE001
                print(f"[sync-now] error: {e}")
        threading.Thread(target=_bg, daemon=True).start()
        return {"success": True, "started": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


def _get_project_and_server(project_id: str):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    project = next((p for p in config["projects"] if p["id"] == project_id), None)
    if not project:
        raise HTTPException(404, f"Project {project_id} not found")
    server = next((s for s in config["servers"] if s["id"] == project.get("server")), None)
    if not server:
        raise HTTPException(404, f"Server not found for project {project_id}")
    return project, server


# 下载取消令牌：project_id -> threading.Event
_DOWNLOAD_CANCEL = {}

# 上传取消令牌：project_id -> threading.Event
_UPLOAD_CANCEL = {}

# 取消注册表访问锁：避免同项目并发下载/上传互相覆盖取消标志
_cancel_lock = threading.Lock()


@app.post("/api/sync-download-cancel/{project_id}")
def sync_download_cancel(project_id: str):
    """取消正在进行的下载（只影响本地写入，不触碰服务器）"""
    with _cancel_lock:
        ev = _DOWNLOAD_CANCEL.get(project_id)
    if ev:
        ev.set()
        return {"success": True}
    return {"success": False, "detail": "没有正在进行的下载"}


@app.post("/api/sync-upload-cancel/{project_id}")
def sync_upload_cancel(project_id: str):
    """取消正在进行的上传（只停止本地读取与发送，不动服务器已写入部分）"""
    with _cancel_lock:
        ev = _UPLOAD_CANCEL.get(project_id)
    if ev:
        ev.set()
        return {"success": True}
    return {"success": False, "detail": "没有正在进行的上传"}


@app.post("/api/sync-download/{project_id}")
def sync_download_project(project_id: str, all: str = ""):
    """从远程服务器增量下载到本地目录（SSE 流式进度，可取消）。all=true 时不过滤目录/扩展名"""
    from fastapi.responses import StreamingResponse
    try:
        from backend.sync import sync_download
    except ImportError:
        sys.path.insert(0, str(BASE_DIR))
        from backend.sync import sync_download

    project, server = _get_project_and_server(project_id)
    local_path = project.get("local_path", "")
    if not local_path:
        raise HTTPException(400, "未配置本地目录，请先在项目设置中填写 local_path")

    local_path = os.path.expanduser(local_path)
    import queue, threading
    q = queue.Queue()
    cancel_event = threading.Event()
    with _cancel_lock:
        _DOWNLOAD_CANCEL[project_id] = cancel_event

    def progress_cb(data):
        q.put(data)

    def run():
        max_retries = 1
        try:
            for attempt in range(max_retries + 1):
                try:
                    result = sync_download(server, project, local_path, progress_cb=progress_cb,
                                           cancel_event=cancel_event, sync_all=(all == "true"))
                    errors = result.get("errors", [])
                    if cancel_event.is_set() or any("已取消" in e for e in errors):
                        q.put({"phase": "complete", "success": False,
                               "data": {**result, "cancelled": True}})
                        break
                    # 检查是否有网络传输中断错误
                    network_err = any("网络传输中断" in e or "连接失败" in e for e in errors)
                    if network_err and attempt < max_retries:
                        q.put({"phase": "retrying", "attempt": attempt + 1, "error": errors[-1]})
                        time.sleep(2)
                        continue
                    q.put({"phase": "complete", "success": not errors, "data": result})
                    break
                except Exception as e:
                    err_msg = str(e)
                    if attempt < max_retries and not cancel_event.is_set():
                        q.put({"phase": "retrying", "attempt": attempt + 1, "error": err_msg})
                        time.sleep(2)
                    else:
                        q.put({"phase": "error", "error": err_msg})
        finally:
            with _cancel_lock:
                _DOWNLOAD_CANCEL.pop(project_id, None)
        q.put(None)

    threading.Thread(target=run, daemon=True).start()

    def stream():
        while True:
            try:
                event = q.get(timeout=5)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            if event is None:
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/project-files/{project_id}")
def list_project_files(project_id: str, all: str = ""):
    """列出项目本地目录下的文件（用于上传前预览）。all=true 时不过滤"""
    sync_all = (all == "true")
    project, server = _get_project_and_server(project_id)
    local_path = project.get("local_path", "")
    if not local_path:
        raise HTTPException(400, "未配置本地目录")
    local_path = os.path.expanduser(local_path)
    if not os.path.isdir(local_path):
        raise HTTPException(404, f"本地目录不存在: {local_path}")
    files = []
    for root, dirs, filenames in os.walk(local_path):
        # 跳过忽略的目录（不屏蔽点文件）
        if not sync_all:
            dirs[:] = [d for d in dirs if d not in {'.git', '__pycache__', 'node_modules', '.venv', 'venv', '.idea', '.vscode'}]
        for f in filenames:
            ext = os.path.splitext(f)[1].lower()
            if not sync_all and ext in {'.csv', '.log', '.pyc', '.pyo', '.class', '.o', '.so', '.zip', '.tar', '.gz', '.rar', '.7z', '.exe', '.dll', '.whl'}:
                continue
            full = os.path.join(root, f)
            rel = os.path.relpath(full, local_path).replace('\\', '/')
            size = os.path.getsize(full)
            mtime = os.path.getmtime(full)
            files.append({"path": rel, "size": size, "mtime": mtime})
    files.sort(key=lambda x: x["path"])
    return {"files": files, "total": len(files), "total_size": sum(f["size"] for f in files)}


@app.post("/api/sync-upload/{project_id}")
def sync_upload_project(project_id: str, force: bool = False, files: str = "", all: str = ""):
    """从本地目录增量上传到远程服务器（SSE 流式进度）。force=True 时强制上传所有文件。files=JSON 文件列表时只上传选中文件。all=true 时不过滤目录/扩展名"""
    from fastapi.responses import StreamingResponse
    import json as _json
    try:
        from backend.sync import sync_upload
    except ImportError:
        sys.path.insert(0, str(BASE_DIR))
        from backend.sync import sync_upload

    project, server = _get_project_and_server(project_id)
    local_path = project.get("local_path", "")
    if not local_path:
        raise HTTPException(400, "未配置本地目录，请先在项目设置中填写 local_path")

    local_path = os.path.expanduser(local_path)
    import queue, threading
    q = queue.Queue()
    cancel_event = threading.Event()
    with _cancel_lock:
        _UPLOAD_CANCEL[project_id] = cancel_event

    def progress_cb(data):
        q.put(data)

    # 解析选中的文件列表
    selected_files = []
    if files:
        try:
            selected_files = _json.loads(files)
        except Exception:
            pass

    def run():
        max_retries = 1
        try:
            for attempt in range(max_retries + 1):
                try:
                    result = sync_upload(server, project, local_path, progress_cb=progress_cb, force=force, selected_files=selected_files, sync_all=(all == "true"), cancel_event=cancel_event)
                    errors = result.get("errors", [])
                    if cancel_event.is_set() or any("已取消" in e for e in errors):
                        q.put({"phase": "complete", "success": False,
                               "data": {**result, "cancelled": True}})
                        break
                    # 检查是否有网络传输中断错误
                    network_err = any("网络传输中断" in e or "连接失败" in e for e in errors)
                    if network_err and attempt < max_retries:
                        q.put({"phase": "retrying", "attempt": attempt + 1, "error": errors[-1]})
                        time.sleep(2)
                        continue
                    q.put({"phase": "complete", "success": not errors, "data": result})
                    break
                except Exception as e:
                    err_msg = str(e)
                    if attempt < max_retries and not cancel_event.is_set():
                        q.put({"phase": "retrying", "attempt": attempt + 1, "error": err_msg})
                        time.sleep(2)
                    else:
                        q.put({"phase": "error", "error": err_msg})
        finally:
            with _cancel_lock:
                _UPLOAD_CANCEL.pop(project_id, None)
        q.put(None)

    threading.Thread(target=run, daemon=True).start()

    def stream():
        while True:
            try:
                event = q.get(timeout=5)
            except queue.Empty:
                yield ": keepalive\n\n"
                continue
            if event is None:
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/analyze/{project_id}")
def analyze_local_project(project_id: str):
    """分析本地已同步的文件，SSE 流式返回进度"""
    from fastapi.responses import StreamingResponse

    def sse(data_dict):
        return f"data: {json.dumps(data_dict, ensure_ascii=False)}\n\n"

    def run():
        try:
            from backend.llm_analyzer import build_analysis_prompt, call_llm_api
        except ImportError:
            sys.path.insert(0, str(BASE_DIR))
            from backend.llm_analyzer import build_analysis_prompt, call_llm_api

        yield sse({"step": "config", "message": "正在加载配置...", "status": "progress"})
        config = load_json(CONFIG_PATH)
        if not config:
            yield sse({"step": "error", "message": "配置文件不存在", "status": "error"}); return
        project = next((p for p in config["projects"] if p["id"] == project_id), None)
        if not project:
            yield sse({"step": "error", "message": f"项目 {project_id} 不存在", "status": "error"}); return

        local_path = project.get("local_path", "")
        if not local_path:
            yield sse({"step": "error", "message": "未配置本地目录", "status": "error"}); return
        local_path = os.path.expanduser(local_path)
        if not os.path.isdir(local_path):
            yield sse({"step": "error", "message": f"本地目录不存在: {local_path}", "status": "error"}); return

        yield sse({"step": "reading", "message": f"正在扫描 {local_path} ...", "status": "progress"})
        md_contents = {}
        # 优先扫描项目文档，也可以看其他文件，但限制长度
        target_files = {"README.md", "readme.md", "TODO.md", "todo.md", "PROGRESS.md", "progress.md", "ISSUES.md", "issues.md", "CLAUDE.md", "claude.md"}
        max_file_size = 100 * 1024  # 单个文件最大 100KB
        max_files = 30  # 最多 30 个文件
        for root, dirs, files in os.walk(local_path):
            dirs[:] = [d for d in dirs if d not in {".git", "__pycache__", "node_modules", ".venv"}]
            for f in files:
                if f.lower().endswith(".md") and len(md_contents) < max_files:
                    # 排除数字开头的文件
                    if f[0].isdigit():
                        continue
                    # 排除文件名含"歌词"的文件
                    if "歌词" in f:
                        continue
                    # 排除含"xueqiu"的文件
                    if "xueqiu" in f.lower():
                        continue
                    # 排除风格/文章/模板/内容文件
                    lower_f = f.lower()
                    if any(k in lower_f for k in ["style_", "article_", "template_", "_raw", "_topics", "buffett", "雪球", "通知", "小学一年级", "侠客行", "侠客", "通知"]):
                        continue
                    # 排除纯汉字文件名（保留带英文/数字的）
                    base_name = f[:-3]
                    if all('一' <= ch <= '鿿' for ch in base_name):
                        continue
                    full = os.path.join(root, f)
                    try:
                        if os.path.getsize(full) > max_file_size:
                            continue
                        with open(full, "r", encoding="utf-8", errors="replace") as fh:
                            content = fh.read()
                            # 项目文档保留完整内容，其他文件取前 3000 字符
                            if f not in target_files:
                                content = content[:3000] + "\n...\n(文件过长已截断)"
                            md_contents[f] = content
                    except Exception:
                        pass

        if not md_contents:
            yield sse({"step": "error", "message": "本地目录中没有找到合适的 .md 文件", "status": "error"}); return
        yield sse({"step": "reading", "message": f"找到 {len(md_contents)} 个文件: {', '.join(md_contents.keys())}", "status": "progress"})

        # LLM 配置
        llm_configs = config.get("llm_configs")
        active_id = config.get("llm_active_id")
        if isinstance(llm_configs, list) and active_id:
            active = next((c for c in llm_configs if c.get("id") == active_id), None)
            if active:
                llm_config = {k: v for k, v in active.items() if k not in {"id", "name"}}
                llm_config["enabled"] = True
            else:
                llm_config = config.get("llm", {})
        else:
            llm_config = config.get("llm", {})

        provider = llm_config.get("provider", "")
        model = llm_config.get("model", "")
        if not llm_config.get("enabled"):
            yield sse({"step": "error", "message": "LLM 未启用", "status": "error"}); return
        if not llm_config.get("api_key"):
            yield sse({"step": "error", "message": "API Key 未配置", "status": "error"}); return

        yield sse({"step": "llm", "message": f"正在调用 LLM: {provider} / {model} ...", "status": "progress"})
        try:
            prompt = build_analysis_prompt(project.get("name", project_id), md_contents)
            yield sse({"step": "llm", "message": f"提示词 {len(prompt)} 字符，等待响应...", "status": "progress"})
            llm_result, llm_error = call_llm_api(prompt, llm_config)
        except Exception as e:
            yield sse({"step": "error", "message": f"LLM 异常: {type(e).__name__}: {e}", "status": "error"}); return

        if not llm_result:
            yield sse({"step": "error", "message": f"LLM 返回为空或解析失败: {llm_error or ''}", "status": "error"}); return

        # 写入结果
        try:
            if LATEST_JSON.exists():
                with open(LATEST_JSON, "r", encoding="utf-8") as f:
                    output = json.load(f)
            else:
                output = {"projects": []}

            entry = {
                "id": project["id"], "name": project.get("name", ""),
                "llm_analyzed": True, "llm_status": "analyzed",
                "llm_features": llm_result.get("features", []),
                "llm_architecture": llm_result.get("architecture", {}),
                "llm_routes": llm_result.get("routes", []),
                "llm_summary": llm_result.get("summary", ""),
                "llm_error": llm_error,
                "synced_at": datetime.now().isoformat(),
            }
            if llm_result.get("issues"):
                entry["issues"] = llm_result["issues"]
            if llm_result.get("todos"):
                entry["todos"] = llm_result["todos"]

            projects = output.get("projects", [])
            for i, p in enumerate(projects):
                if p.get("id") == project_id:
                    projects[i].update(entry); break
            else:
                projects.append(entry)

            output["projects"] = projects
            output["synced_at"] = datetime.now().isoformat()
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(LATEST_JSON, "w", encoding="utf-8") as f:
                json.dump(output, f, ensure_ascii=False, indent=2)
        except Exception as e:
            yield sse({"step": "error", "message": f"写入失败: {e}", "status": "error"}); return

        yield sse({"step": "done", "message": "分析完成！", "status": "success", "data": entry})

    return StreamingResponse(run(), media_type="text/event-stream")


class PickDirRequest(BaseModel):
    initial_dir: str = ""


@app.post("/api/pick-directory")
def pick_directory(req: PickDirRequest = None):
    """打开系统原生目录选择对话框（打包后由 Electron 原生对话框接管，见 electron/main.js + preload.js）。

    initial_dir：项目当前本地路径 —— 存在且是目录时，对话框直接打开在那儿（2026-11-24 需求）。
    """
    initial = ""
    if req and req.initial_dir:
        cand = req.initial_dir.strip()
        try:
            if os.path.isabs(cand) and os.path.isdir(cand):
                initial = cand
        except Exception:
            initial = ""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(title="选择项目本地目录", initialdir=initial or None)
        root.destroy()
        if path:
            return {"success": True, "path": path}
        return {"success": False, "path": ""}
    except Exception as e:
        return {"success": False, "error": str(e)}


@app.get("/api/speed-test")
def speed_test():
    """测试所有服务器的连接延迟（TCP 端口探测，绕过 ICMP 被防火墙拦截的情况）"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    config = load_json(CONFIG_PATH) or {"servers": []}
    results = {}

    def probe(server):
        sid = server.get("id")
        host = server.get("host") or server.get("ip")
        if not host or host in ("localhost", "待购"):
            return sid, {"status": "skip", "reason": "无有效地址"}
        try:
            port = int(server.get("port") or server.get("sshPort") or 22)
        except (TypeError, ValueError):
            port = 22
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(3)
            start = time.perf_counter()
            rc = sock.connect_ex((host, port))
            elapsed = (time.perf_counter() - start) * 1000
            sock.close()
            if rc == 0:
                return sid, {"status": "ok", "latency": round(elapsed)}
            return sid, {"status": "error", "reason": f"端口 {port} 不可达"}
        except socket.timeout:
            return sid, {"status": "timeout", "reason": f"{port} 端口连接超时"}
        except Exception as e:
            return sid, {"status": "error", "reason": str(e)}

    servers = config.get("servers", [])
    if not servers:
        return results
    with ThreadPoolExecutor(max_workers=min(8, len(servers))) as ex:
        futures = [ex.submit(probe, s) for s in servers]
        for f in as_completed(futures):
            try:
                sid, res = f.result()
                results[sid] = res
            except Exception:
                pass
    return results


# ==================== 主机监控 (Host Monitoring) ====================

def _connect_ssh_monitor(server: dict):
    """复用 sync.py 的 Paramiko 连接方式，支持多密钥类型回退"""
    import paramiko
    key_path = os.path.expanduser(server.get("key_path") or server.get("sshKey") or "")
    if not key_path:
        raise RuntimeError("服务器未配置 SSH 私钥路径 (key_path)")
    pkey = None
    last_err = None
    for key_cls in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
        try:
            pkey = key_cls.from_private_key_file(key_path)
            break
        except Exception as e:
            last_err = e
            continue
    if pkey is None:
        raise RuntimeError(f"无法加载私钥: {last_err}")
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=server.get("host") or server.get("ip"),
        port=int(server.get("port") or server.get("sshPort") or 22),
        username=server.get("user") or server.get("sshUser"),
        pkey=pkey,
        timeout=15,
    )
    return client


def _ssh_run(client, cmd, timeout=None):
    """执行远端命令；timeout 同时作用于 channel（防半开连接挂死读端）"""
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    if timeout:
        stdout.channel.settimeout(timeout)
    return stdout.read().decode("utf-8", "replace").strip()


# ---------- 监控 SSH 连接池（v1.4.31） ----------
# 每次采样都重新握手（腾讯云 4-12s）是监控卡顿的根因；池化后握手成本只付一次。
_MONITOR_POOL = {}  # server_id -> {"fp": str, "client": SSHClient}
_MONITOR_POOL_LOCK = threading.Lock()


def _monitor_fp(server: dict) -> str:
    """连接指纹：host/port/user/key 变了就必须换连接"""
    return "|".join([
        str(server.get("host") or server.get("ip") or ""),
        str(server.get("port") or server.get("sshPort") or 22),
        str(server.get("user") or server.get("sshUser") or ""),
        str(server.get("key_path") or server.get("sshKey") or ""),
    ])


def _pool_alive(entry) -> bool:
    try:
        t = entry["client"].get_transport()
        return t is not None and t.is_active()
    except Exception:
        return False


def _monitor_pool_drop(server_id: str, close: bool = True):
    """把某台服务器的池连接移出（连接疑似失效 / 配置已删改时调用）"""
    with _MONITOR_POOL_LOCK:
        entry = _MONITOR_POOL.pop(server_id, None)
    if entry and close:
        try:
            entry["client"].close()
        except Exception:
            pass


def _monitor_pool_prune(servers: list):
    """清掉已删除 / 配置变更 / 失效的池连接（便宜操作，每次 monitor-all 前跑一遍）"""
    live = {s.get("id"): _monitor_fp(s) for s in servers}
    stale = []
    with _MONITOR_POOL_LOCK:
        for sid, entry in list(_MONITOR_POOL.items()):
            if sid not in live or entry["fp"] != live[sid] or not _pool_alive(entry):
                stale.append(sid)
                _MONITOR_POOL.pop(sid, None)
    for sid in stale:
        _monitor_pool_drop(sid)


def _get_pooled_client(server: dict):
    """取该服务器的长连接；失效则在锁外重建（握手可达 4-12s，不能阻塞其它服务器）"""
    sid = server.get("id")
    fp = _monitor_fp(server)
    with _MONITOR_POOL_LOCK:
        entry = _MONITOR_POOL.get(sid)
        if entry is not None:
            if entry["fp"] == fp and _pool_alive(entry):
                return entry["client"]
            # 失效 / 配置变更：移出，锁外重建
            _MONITOR_POOL.pop(sid, None)
    # ---- 锁外握手 ----
    client = _connect_ssh_monitor(server)
    try:
        t = client.get_transport()
        if t is not None:
            t.set_keepalive(30)
    except Exception:
        pass
    with _MONITOR_POOL_LOCK:
        old = _MONITOR_POOL.get(sid)
        _MONITOR_POOL[sid] = {"fp": fp, "client": client}
    if old is not None:
        # 并发竞态时后写者胜；被顶掉的连接直接关闭，避免泄漏
        try:
            old["client"].close()
        except Exception:
            pass
    return client


def _parse_stat_line(s):
    """解析 /proc/stat 的 cpu 聚合行。

    字段顺序：user nice system idle iowait irq softirq steal [guest guest_nice]
    ⚠️ v1.4.33 修正口径：此前取 parts[1:7] 把 iowait 算进 total 却没算进 idle，
       导致小鸡 iowait 88% 时 cpu_percent 显示接近 100%（等磁盘被当成算 CPU）。
       现在 iowait / steal 单列，cpu% = 100% - idle% - iowait%（与 top 一致）。
       guest/guest_nice 已包含在 user/nice 里，不再重复计入 total。
    """
    parts = s.split()
    if not parts or parts[0] != "cpu":
        return None
    try:
        vals = [int(x) for x in parts[1:9]]  # 8 项：user..steal
    except (ValueError, IndexError):
        return None
    if len(vals) < 4:
        return None
    while len(vals) < 8:
        vals.append(0)  # 老内核缺 softirq/steal 字段时补 0
    user, nice, system, idle, iowait, irq, softirq, steal = vals
    return {
        "total": user + nice + system + idle + iowait + irq + softirq + steal,
        "idle": idle,
        "iowait": iowait,
        "steal": steal,
    }


def _parse_netdev(s):
    rx = tx = 0
    for line in s.splitlines()[2:]:
        c = line.split(":")
        if len(c) < 2:
            continue
        f = c[1].split()
        if len(f) < 10 or c[0].strip() == "lo":
            continue
        rx += int(f[0])
        tx += int(f[8])
    return {"rx": rx, "tx": tx}


def _grep_kv(text, key):
    for line in text.splitlines():
        if line.startswith(key + ":"):
            try:
                return int(line.split()[1])
            except Exception:
                return None
    return None


# 单命令合并采集（v1.4.31）：10 次串行 exec → 1 次。
# CPU 速率需要两个采样点，sleep 1 放在远端 shell 里跑，不占本机线程；
# 各段用 =DC=XXX= marker 行分隔，本地再按 marker 切开解析。
_MON_CMD = (
    "echo =DC=NET1=; cat /proc/net/dev; "
    "echo =DC=STAT1=; head -1 /proc/stat; "
    "sleep 1; "
    "echo =DC=STAT2=; head -1 /proc/stat; cat /proc/net/dev; "
    "echo =DC=MEM=; cat /proc/meminfo; "
    "echo =DC=DF=; df -Pk / | tail -1; "
    "echo =DC=LOAD=; cat /proc/loadavg; "
    "echo =DC=UNAME=; uname -a; "
    "echo =DC=NPROC=; nproc; "
    "echo =DC=UPTIME=; cat /proc/uptime; "
    "echo =DC=END="
)
_MON_CMD_TIMEOUT = 25  # 含远端 sleep 1，留足余量


def _split_markers(text: str) -> dict:
    """按 =DC=XXX= 行把合并输出切成 {段名: 内容}"""
    out, cur, buf = {}, None, []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("=DC=") and s.endswith("=") and len(s) > 6:
            if cur is not None:
                out[cur] = "\n".join(buf)
            cur, buf = s[4:-1], []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf)
    return out


def _collect_metrics(client):
    """采集一次服务器资源指标（单次 exec），返回 (metrics, error)"""
    m = {
        "status": "ok", "hostname": None, "kernel": None, "cpu_cores": None,
        "cpu_percent": None, "iowait_percent": None, "steal_percent": None,
        "mem_total_mb": None, "mem_used_mb": None, "mem_percent": None,
        "swap_used_mb": None,   # v1.4.42：内存消歧用（swap 没动 = 多为缓存占用）
        "disk_total_gb": None, "disk_used_gb": None, "disk_percent": None,
        "load1": None, "load5": None, "load15": None,
        "net_rx_kbps": None, "net_tx_kbps": None, "uptime_seconds": None,
    }
    try:
        sec = _split_markers(_ssh_run(client, _MON_CMD, timeout=_MON_CMD_TIMEOUT))

        net1 = _parse_netdev(sec.get("NET1", ""))
        cpu1 = sec.get("STAT1", "")
        # STAT2 段 = 第二个 /proc/stat 采样行 + 第二次 /proc/net/dev（同一秒窗口）
        stat2_lines = sec.get("STAT2", "").splitlines()
        cpu2 = stat2_lines[0] if stat2_lines else ""
        net2 = _parse_netdev("\n".join(stat2_lines[1:]))

        a, b = _parse_stat_line(cpu1), _parse_stat_line(cpu2)
        if a and b and b["total"] > a["total"]:
            di = b["total"] - a["total"]
            # iowait / steal 都单列，不计入 CPU 使用率
            # （iowait=等磁盘、steal=被宿主机抢走时间，都不是本机 CPU 在算）
            # 口径与 top 一致：CPU% = 100% - idle% - iowait% - steal%
            di_idle = b["idle"] - a["idle"]
            di_iowait = b["iowait"] - a["iowait"]
            di_steal = b["steal"] - a["steal"]
            m["cpu_percent"] = round(max(0.0, min(100.0, (di - di_idle - di_iowait - di_steal) / di * 100)), 1)
            m["iowait_percent"] = round(max(0.0, min(100.0, di_iowait / di * 100)), 1)
            m["steal_percent"] = round(max(0.0, min(100.0, di_steal / di * 100)), 1)

        mi = sec.get("MEM", "")
        mt, ma = _grep_kv(mi, "MemTotal"), _grep_kv(mi, "MemAvailable")
        if mt:
            m["mem_total_mb"] = round(mt / 1024)
            if ma:
                used = mt - ma
                m["mem_used_mb"] = round(used / 1024)
                m["mem_percent"] = round(used / mt * 100, 1)
        # swap 已用（MB）：同一段 meminfo 里就有，零额外 SSH 开销。
        # 内存占用高时靠它消歧——swap 没动就别急着报警（可解释状态 v1.4.42）。
        from backend.explain import parse_swap
        m["swap_used_mb"] = parse_swap(mi)

        df = sec.get("DF", "").split()
        if len(df) >= 5:
            tk, uk = int(df[1]), int(df[2])
            m["disk_total_gb"] = round(tk / 1024 / 1024, 1)
            m["disk_used_gb"] = round(uk / 1024 / 1024, 1)
            m["disk_percent"] = int(df[4].rstrip("%"))

        la = sec.get("LOAD", "").split()
        if len(la) >= 3:
            m["load1"], m["load5"], m["load15"] = float(la[0]), float(la[1]), float(la[2])

        if net1 and net2:
            m["net_rx_kbps"] = round((net2["rx"] - net1["rx"]) / 1024, 1)
            m["net_tx_kbps"] = round((net2["tx"] - net1["tx"]) / 1024, 1)

        uname = sec.get("UNAME", "").split()
        if uname:
            m["hostname"] = uname[1] if len(uname) > 1 else None
            m["kernel"] = uname[2] if len(uname) > 2 else None
        try:
            m["cpu_cores"] = int(sec.get("NPROC", "").strip())
        except Exception:
            pass
        up = sec.get("UPTIME", "").split()
        try:
            m["uptime_seconds"] = int(float(up[0]))
        except Exception:
            pass
        return m, None
    except Exception as e:
        m["status"] = "error"
        return m, str(e)


_MONITOR_HISTORY = {}
_MONITOR_HISTORY_MAX = 60
# v1.4.48：监控历史与每日峰值落盘（此前只在内存，关掉面板/重启即丢）
_DAILY_STATS = {}          # {"YYYY-MM-DD": {sid: {cpu_max, mem_max, disk_max, swap_max, samples}}}
_DAILY_KEEP_DAYS = 14
_ALERT_EVENTS_MAX = 500
_HISTORY_LOADED_PATH = None


def _history_dir() -> Path:
    return Path(CONFIG_PATH).parent / "history"


def _monitor_history_file() -> Path:
    return _history_dir() / "monitor-history.json"


def _alert_events_file() -> Path:
    return _history_dir() / "alert-events.json"


def _prune_daily(daily: dict, today: datetime = None) -> dict:
    """每日汇总只保留最近 _DAILY_KEEP_DAYS 天（含今天）。"""
    today = today or datetime.now()
    keep = {(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(_DAILY_KEEP_DAYS)}
    return {k: v for k, v in (daily or {}).items() if k in keep}


def _ensure_history_loaded():
    """首次访问时把落盘的历史 / 每日汇总读回内存（进程重启后图表与按天回看能接上）。"""
    global _HISTORY_LOADED_PATH
    p = _monitor_history_file()
    key = str(p)
    if _HISTORY_LOADED_PATH == key:
        return
    _HISTORY_LOADED_PATH = key
    if not p.exists():
        return
    try:
        d = load_json(p) or {}
    except Exception:
        return
    servers = d.get("servers")
    if isinstance(servers, dict):
        for sid, hist in servers.items():
            if isinstance(hist, list) and hist and sid not in _MONITOR_HISTORY:
                _MONITOR_HISTORY[sid] = hist[-_MONITOR_HISTORY_MAX:]
    daily = d.get("daily")
    if isinstance(daily, dict):
        for k, v in _prune_daily(daily).items():
            _DAILY_STATS.setdefault(k, v)


def _persist_monitor_history():
    try:
        _history_dir().mkdir(parents=True, exist_ok=True)
        atomic_write_json(_monitor_history_file(), {
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "servers": _MONITOR_HISTORY,
            "daily": _prune_daily(_DAILY_STATS),
        })
    except Exception as e:  # 落盘失败不能影响监控主流程
        print(f"[monitor-history] 落盘失败: {e}")


def _record_monitor_history(server_id: str, metrics: dict):
    """写入历史缓存（内存 + 落盘）并更新当天峰值汇总（单台与批量接口共用）。"""
    _ensure_history_loaded()
    if metrics.get("cpu_percent") is None or metrics.get("status") != "ok":
        return
    now = datetime.now()
    hist = _MONITOR_HISTORY.setdefault(server_id, [])
    hist.append({
        "cpu_percent": metrics["cpu_percent"],
        "mem_percent": metrics.get("mem_percent"),
        "disk_percent": metrics.get("disk_percent"),
        # v1.4.42：swap 累计值入历史，用于判断「还在不在涨」（区分历史残留 vs 正在交换）
        "swap_used_mb": metrics.get("swap_used_mb"),
        # 采样时间戳：前端趋势图 X 轴需要显示「日期+时间」
        "ts": now.isoformat(timespec="seconds"),
    })
    if len(hist) > _MONITOR_HISTORY_MAX:
        hist[:] = hist[-_MONITOR_HISTORY_MAX:]

    # 每日峰值汇总（按天回看用）：只留最近 _DAILY_KEEP_DAYS 天
    day = now.strftime("%Y-%m-%d")
    ds = _DAILY_STATS.setdefault(day, {}).setdefault(server_id, {
        "cpu_max": None, "mem_max": None, "disk_max": None, "swap_max": None, "samples": 0,
    })
    for field, key in (("cpu_max", "cpu_percent"), ("mem_max", "mem_percent"),
                       ("disk_max", "disk_percent"), ("swap_max", "swap_used_mb")):
        v = metrics.get(key)
        if v is not None and (ds.get(field) is None or v > ds[field]):
            ds[field] = v
    ds["samples"] = int(ds.get("samples") or 0) + 1
    keep = set(_prune_daily(_DAILY_STATS, now).keys())
    for old in [k for k in _DAILY_STATS if k not in keep]:
        _DAILY_STATS.pop(old, None)
    _persist_monitor_history()


def _load_alert_events() -> list:
    p = _alert_events_file()
    if not p.exists():
        return []
    try:
        d = load_json(p)
    except Exception:
        return []
    if isinstance(d, dict):
        ev = d.get("events")
        if isinstance(ev, list):
            return [x for x in ev if isinstance(x, dict)][-_ALERT_EVENTS_MAX:]
    if isinstance(d, list):
        return [x for x in d if isinstance(x, dict)][-_ALERT_EVENTS_MAX:]
    return []


def _append_alert_events(events: list):
    if not events:
        return
    try:
        _history_dir().mkdir(parents=True, exist_ok=True)
        all_ev = _load_alert_events() + list(events)
        atomic_write_json(_alert_events_file(), {
            "saved_at": datetime.now().isoformat(timespec="seconds"),
            "events": all_ev[-_ALERT_EVENTS_MAX:],
        })
    except Exception as e:  # 事件落盘失败不能影响监控主流程
        print(f"[alert-history] 落盘失败: {e}")


def _alert_transition_events(prev_active: dict, res: dict, ts: str) -> list:
    """比较上一轮活跃告警与本轮结果，生成触发 / 恢复事件（纯函数，便于测试）。"""
    prev = prev_active or {}
    new_state = res.get("state") or {}
    events = []
    for key, item in new_state.items():
        if key in prev:
            continue
        events.append({
            "ts": ts, "kind": "triggered", "key": key,
            "server_id": item.get("server_id"), "server_name": item.get("server_name"),
            "level": item.get("level"), "title": item.get("title"),
            "why": item.get("why", ""), "since": item.get("since"),
        })
    for item in (res.get("recovered") or []):
        events.append({
            "ts": item.get("resolved_at") or ts, "kind": "recovered", "key": item.get("key"),
            "server_id": item.get("server_id"), "server_name": item.get("server_name"),
            "level": item.get("level"), "title": item.get("title"),
            "since": item.get("since"),
        })
    return events


# ========== 阈值告警（v1.4.45）：持续超阈值才报，避免瞬时抖动误报 ==========
_ALERT_SAMPLES = {}       # {sid: [{"ts", "findings"}, ...]} 内存采样窗口
_ALERT_SAMPLES_MAX = 12


def _alerts_path():
    return Path(CONFIG_PATH).parent / "alerts.json"


def _load_alert_state():
    try:
        p = _alerts_path()
        if p.exists():
            d = load_json(p)
            if isinstance(d, dict):
                return {"active": d.get("active") or {}, "recovered": d.get("recovered") or []}
    except Exception:
        pass
    return {"active": {}, "recovered": []}


def _save_alert_state(state: dict):
    try:
        atomic_write_json(_alerts_path(), {
            "active": state.get("active") or {},
            "recovered": state.get("recovered") or [],
        })
    except Exception:
        pass  # 告警状态写失败不能影响监控主流程


def _alert_notify_state_path():
    """外发通知的冷却台账 + 最近发送记录（独立小文件，不往 config.json 高频写）。"""
    return Path(CONFIG_PATH).parent / "alert-notify-state.json"


def _dispatch_alert_notifications(events, sync=False):
    """v1.4.50：告警状态迁移事件 → 外发通知。

    配置未启用 / 没有事件直接跳过；默认后台线程发送（不阻塞监控轮询）。
    这里的任何异常都要吞掉，绝不能影响 /api/monitor 主流程。
    """
    if not events:
        return None
    try:
        cfg = (load_json(CONFIG_PATH) or {}).get("alert_notify") or {}
        if not cfg.get("enabled"):
            return None
        from backend.alert_notify import dispatch_events, dispatch_events_async
        state_path = _alert_notify_state_path()
        if sync:
            return dispatch_events(events, cfg, state_path=state_path)
        return dispatch_events_async(events, cfg, state_path=state_path)
    except Exception:
        return None


def _evaluate_alerts(results: dict, config: dict = None) -> dict:
    """把本轮 explain.findings 计入采样窗口，评估持续超阈值告警并持久化。

    results: {sid: metrics}（必须先算好 m["explain"]）
    """
    from backend.alert import evaluate_alerts
    cfg = config or load_json(CONFIG_PATH) or {"servers": []}
    names = {s.get("id"): s.get("name") for s in cfg.get("servers", []) if s.get("id")}
    ts = datetime.now().isoformat(timespec="seconds")
    for sid, m in results.items():
        ex = m.get("explain") or {}
        if not ex.get("findings"):
            continue
        samples = _ALERT_SAMPLES.setdefault(sid, [])
        samples.append({"ts": ts, "findings": ex["findings"]})
        if len(samples) > _ALERT_SAMPLES_MAX:
            samples[:] = samples[-_ALERT_SAMPLES_MAX:]
    prev = _load_alert_state()
    res = evaluate_alerts(_ALERT_SAMPLES, active=prev["active"], server_names=names)
    # 告警状态变化（新触发 / 恢复）落盘成事件流水，用于按天回看
    trans_events = _alert_transition_events(prev.get("active"), res, ts)
    _append_alert_events(trans_events)
    # v1.4.50：状态迁移时外发通知（后台线程；未配置/未启用时是空操作）
    _dispatch_alert_notifications(trans_events)
    # 恢复记录累积保留最近 10 条，别在下一轮被空列表覆盖掉
    seen = {(r.get("key"), r.get("resolved_at")) for r in res["recovered"]}
    merged_rec = list(res["recovered"])
    for r in (prev.get("recovered") or []):
        k = (r.get("key"), r.get("resolved_at"))
        if k not in seen:
            merged_rec.append(r)
            seen.add(k)
    merged_rec = merged_rec[-10:]
    _save_alert_state({"active": res["state"], "recovered": merged_rec})
    return {"active": res["active"], "recovered": merged_rec}


@app.get("/api/alerts/history")
def alerts_history(days: int = 7):
    """按天回看（v1.4.48）：近 N 天（默认 7，最多 14）的告警事件流水 + 各服务器当日峰值。"""
    try:
        n = int(days)
    except (TypeError, ValueError):
        n = 7
    n = max(1, min(n, _DAILY_KEEP_DAYS))
    _ensure_history_loaded()
    events = _load_alert_events()
    today = datetime.now()
    day_list = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(n)]
    by_day = {d: [] for d in day_list}
    for ev in events:
        d = str(ev.get("ts") or "")[:10]
        if d in by_day:
            by_day[d].append(ev)
    daily = _prune_daily(_DAILY_STATS, today)
    out = []
    for d in day_list:
        evs = sorted(by_day.get(d, []), key=lambda x: str(x.get("ts") or ""), reverse=True)
        trig = [e for e in evs if e.get("kind") == "triggered"]
        rec = [e for e in evs if e.get("kind") == "recovered"]
        out.append({
            "date": d,
            "triggered": len(trig),
            "recovered": len(rec),
            "bad": sum(1 for e in trig if e.get("level") == "bad"),
            "warn": sum(1 for e in trig if e.get("level") == "warn"),
            "events": evs,
            "servers": daily.get(d) or {},
        })
    return {"days": out, "today": today.strftime("%Y-%m-%d"), "keep_days": _DAILY_KEEP_DAYS}


@app.get("/api/alerts")
def get_alerts():
    """读取当前活跃告警与最近恢复记录（只读，不触发 SSH 采集）"""
    st = _load_alert_state()
    from backend.alert import DEFAULT_RULES
    return {"active": list(st["active"].values()), "recovered": st["recovered"], "rules": DEFAULT_RULES}


# ==================== 告警外发通知（v1.4.50） ====================
# 告警触发 / 恢复时推送到 企业微信 / 钉钉 / 飞书 机器人或自定义 Webhook。
# 实现在 backend/alert_notify.py；配置存 config.json["alert_notify"]；
# 冷却台账 + 最近发送记录存 <配置目录>/alert-notify-state.json。
class AlertNotifyModel(BaseModel):
    config: Optional[dict] = None


class AlertNotifyTestModel(BaseModel):
    channel: Optional[dict] = None


@app.get("/api/alerts/notify")
def get_alert_notify():
    """读取告警通知配置 + 渠道类型选项 + 最近发送记录"""
    from backend.alert_notify import CHANNEL_TYPES, load_log, normalize_config
    cfg = (load_json(CONFIG_PATH) or {}).get("alert_notify") or {}
    return {
        "config": normalize_config(cfg),
        "types": [{"key": k, "label": v} for k, v in CHANNEL_TYPES.items()],
        "log": load_log(_alert_notify_state_path(), 20),
    }


@app.post("/api/alerts/notify")
def update_alert_notify(payload: AlertNotifyModel):
    """保存告警通知配置（校验 URL / 启用时至少有一个渠道）"""
    from backend.alert_notify import validate_config
    cfg, errs = validate_config(payload.config or {})
    if errs:
        raise HTTPException(status_code=400, detail="；".join(errs))
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    config["alert_notify"] = cfg
    save_config(config)
    return {"success": True, "config": cfg}


@app.post("/api/alerts/notify/test")
def test_alert_notify(payload: AlertNotifyTestModel):
    """发送测试消息：传 channel 测单个渠道；不传则测已保存的全部启用渠道"""
    from backend.alert_notify import normalize_config, send_test
    if payload.channel:
        res = send_test(payload.channel)
        return dict(res, success=bool(res.get("ok")))
    cfg = normalize_config((load_json(CONFIG_PATH) or {}).get("alert_notify") or {})
    chans = [c for c in cfg["channels"] if c.get("enabled")]
    if not chans:
        raise HTTPException(status_code=400, detail="没有启用的渠道可测试")
    results = [dict(send_test(c), channel=c.get("name") or c.get("id")) for c in chans]
    return {"success": all(r.get("ok") for r in results), "results": results}


def _monitor_one(server: dict) -> dict:
    """采集单台（走连接池）。出错时把池连接丢掉，下次采样自动重建。"""
    sid = server.get("id")
    try:
        client = _get_pooled_client(server)
    except Exception as e:
        return {"status": "error", "error": f"SSH 连接失败: {e}", "server_id": sid}
    metrics, err = _collect_metrics(client)
    if err:
        metrics["error"] = err
        # 命令失败大概率是连接半开失效：移出池，避免后续采样一直挂在死连接上
        _monitor_pool_drop(sid)
    return metrics


@app.get("/api/monitor/{server_id}")
def monitor_server(server_id: str):
    """采集单台服务器的实时资源指标（长连接复用），并写入历史缓存"""
    config = load_json(CONFIG_PATH) or {"servers": []}
    server = next((s for s in config.get("servers", []) if s.get("id") == server_id), None)
    if not server:
        raise HTTPException(status_code=404, detail="服务器不存在")
    metrics = _monitor_one(server)
    _record_monitor_history(server_id, metrics)
    metrics["history"] = _MONITOR_HISTORY.get(server_id, [])
    from backend.explain import explain_metrics
    metrics["explain"] = explain_metrics(metrics, metrics["history"])
    _evaluate_alerts({server_id: metrics}, config)
    return metrics


@app.get("/api/monitor-all")
def monitor_all():
    """并行采集全部服务器（仪表盘专用：一次请求替代前端逐台并发 fetch）"""
    from concurrent.futures import ThreadPoolExecutor
    config = load_json(CONFIG_PATH) or {"servers": []}
    servers = [s for s in config.get("servers", []) if s.get("id")]
    _monitor_pool_prune(servers)
    results = {}
    if not servers:
        return {"servers": results, "alerts": {"active": [], "recovered": []}}
    with ThreadPoolExecutor(max_workers=min(8, len(servers))) as ex:
        futures = [ex.submit(_monitor_one, s) for s in servers]
        # 按配置顺序回填，保证前端渲染稳定
        by_id = {}
        for s, f in zip(servers, futures):
            try:
                by_id[s["id"]] = f.result()
            except Exception:
                continue
    from backend.explain import explain_metrics
    for s in servers:
        sid = s["id"]
        if sid in by_id:
            m = by_id[sid]
            _record_monitor_history(sid, m)
            # 可解释状态：单台/批量接口同口径，卡片拿 explain 直接显示摘要
            m["explain"] = explain_metrics(m, _MONITOR_HISTORY.get(sid, []))
            results[sid] = m
    alerts = _evaluate_alerts(results, config)
    return {"servers": results, "alerts": alerts}


@app.get("/api/monitor/{server_id}/history")
def monitor_history(server_id: str):
    _ensure_history_loaded()
    return {"server_id": server_id, "history": _MONITOR_HISTORY.get(server_id, [])}


# ==================== Web SFTP 文件管理（v1.4.48） ====================
# 面板内浏览 / 下载 / 上传 / 删除远端文件；接口都在 /api/ 前缀下，受 remote_access 令牌守卫。
# 路径安全边界见 backend/sftp_ops.py：只允许「SSH 家目录 + 该项目 remote_path（+ 可选 sftp_roots）」。
import stat as _statmod
from urllib.parse import quote as _url_quote
from backend import sftp_ops as _sftp_ops


class SftpPathModel(BaseModel):
    path: str = ""


class SftpRenameModel(BaseModel):
    path: str = ""
    new_path: str = ""


class SftpDeleteModel(BaseModel):
    path: str = ""
    recursive: bool = False


def _sftp_raise(e):
    """把 SFTP / 路径错误统一映射成 HTTPException。"""
    if isinstance(e, HTTPException):
        raise e
    if isinstance(e, _sftp_ops.SftpPathError):
        raise HTTPException(e.status, e.message) from e
    if isinstance(e, FileNotFoundError):
        raise HTTPException(404, "文件或目录不存在") from e
    if isinstance(e, PermissionError):
        raise HTTPException(403, "远端权限不足") from e
    raise HTTPException(502, f"SFTP 操作失败: {e}") from e


def _sftp_close(sftp):
    if sftp is None:
        return
    try:
        sftp.close()
    except Exception:
        pass


def _sftp_open(server_id: str):
    """复用监控连接池的 SSH 长连接，新开一条 SFTP 通道。

    返回 (server, sftp, roots, home)；失败抛 HTTPException，成功由调用方在 finally 关 sftp。
    """
    config = load_json(CONFIG_PATH) or {"servers": []}
    server = next((s for s in config.get("servers", []) if s.get("id") == server_id), None)
    if not server:
        raise HTTPException(404, "服务器不存在")
    if not (server.get("key_path") or server.get("sshKey")):
        raise HTTPException(400, "该服务器未配置 SSH 私钥，无法使用文件管理")
    try:
        client = _get_pooled_client(server)
        sftp = client.open_sftp()
    except Exception as e:
        _monitor_pool_drop(server_id)
        raise HTTPException(502, f"SSH/SFTP 连接失败: {e}") from e
    try:
        home = _sftp_ops.norm_path(sftp.normalize("."))
    except Exception as e:
        _sftp_close(sftp)
        raise HTTPException(502, f"无法确定远端家目录: {e}") from e
    # 允许根目录：家目录（normalize('.') 极少返回 /，那种 chroot 环境只认项目路径，绝不放开整个根）
    roots = [home] if home != "/" else []
    cand = []
    for p in config.get("projects", []):
        if p.get("server") != server_id:
            continue
        rp = (p.get("remote_path") or "").strip()
        if rp:
            cand.append(rp)
    for r in (server.get("sftp_roots") or []):
        if isinstance(r, str) and r.strip():
            cand.append(r.strip())
    for r in cand:
        rp = _sftp_ops.expand_home(r, home)
        try:
            real = sftp.normalize(rp)
        except Exception:
            real = rp
        real = _sftp_ops.norm_path(real)
        if real != "/" and real not in roots:
            roots.append(real)
    return server, sftp, roots, home


@app.get("/api/sftp/{server_id}/list")
def sftp_list(server_id: str, path: str = ""):
    """列目录：只返回允许根目录内的路径。"""
    server, sftp, roots, home = _sftp_open(server_id)
    try:
        p = _sftp_ops.resolve_safe(sftp, roots, path, home, allow_root=True)
        entries = _sftp_ops.list_dir(sftp, p)
        parent = None
        if not any(_sftp_ops.norm_path(r) == p for r in roots):
            cand = _sftp_ops.parent_of(p)
            if cand and _sftp_ops.in_roots(cand, roots):
                parent = cand
        return {"server_id": server_id, "path": p, "parent": parent,
                "roots": roots, "home": home, "entries": entries}
    except Exception as e:
        _sftp_raise(e)
    finally:
        _sftp_close(sftp)


@app.get("/api/sftp/{server_id}/download")
def sftp_download(server_id: str, path: str = ""):
    """流式下载远端文件（分块读取，不把整个文件读进内存）。"""
    server, sftp, roots, home = _sftp_open(server_id)
    stream_started = False
    try:
        p = _sftp_ops.resolve_safe(sftp, roots, path, home, allow_root=True)
        st = sftp.stat(p)
        if _statmod.S_ISDIR(getattr(st, "st_mode", 0) or 0):
            raise HTTPException(400, "目录不能直接下载")
        size = int(getattr(st, "st_size", 0) or 0)
        try:
            fh = sftp.open(p, "rb")
        except FileNotFoundError as e:
            raise HTTPException(404, "文件不存在") from e

        def _gen():
            try:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    yield chunk
            finally:
                try:
                    fh.close()
                except Exception:
                    pass
                _sftp_close(sftp)

        name = _sftp_ops.basename_of(p)
        disp = "attachment; filename*=UTF-8''" + _url_quote(name)
        stream_started = True
        return StreamingResponse(_gen(), media_type="application/octet-stream", headers={
            "Content-Disposition": disp,
            "Content-Length": str(size),
            "Cache-Control": "no-cache",
        })
    except Exception as e:
        _sftp_raise(e)
    finally:
        if not stream_started:
            _sftp_close(sftp)


@app.get("/api/sftp/{server_id}/read")
def sftp_read(server_id: str, path: str = "", max_bytes: int = 262144):
    """文本预览（默认最多读 256KB，检测到二进制置 binary=True）。"""
    server, sftp, roots, home = _sftp_open(server_id)
    try:
        p = _sftp_ops.resolve_safe(sftp, roots, path, home)
        st = sftp.stat(p)
        if _statmod.S_ISDIR(getattr(st, "st_mode", 0) or 0):
            raise HTTPException(400, "目录不能预览")
        try:
            limit = int(max_bytes)
        except (TypeError, ValueError):
            limit = 262144
        limit = max(1024, min(limit, 1024 * 1024))
        with sftp.open(p, "rb") as fh:
            raw = fh.read(limit + 1)
        truncated = len(raw) > limit
        raw = raw[:limit]
        binary = b"\x00" in raw[:4096]
        text = "" if binary else raw.decode("utf-8", "replace")
        return {"path": p, "size": int(getattr(st, "st_size", 0) or 0),
                "truncated": truncated, "binary": binary, "text": text}
    except Exception as e:
        _sftp_raise(e)
    finally:
        _sftp_close(sftp)


@app.post("/api/sftp/{server_id}/upload")
async def sftp_upload(server_id: str, request: Request, path: str = "", name: str = ""):
    """上传文件（原始字节流 + ?path=目标目录&name=文件名）。

    不依赖 python-multipart：前端直接把 File 当 body 发过来，这里边收边写 SFTP；
    先写临时文件再改名，避免半截文件；同名文件覆盖，拒绝覆盖目录。
    """
    try:
        fname = _sftp_ops.safe_filename(name or request.headers.get("x-filename") or "")
    except _sftp_ops.SftpPathError as e:
        raise HTTPException(e.status, e.message) from e
    server, sftp, roots, home = _sftp_open(server_id)
    try:
        dirp = _sftp_ops.resolve_safe(sftp, roots, path, home)
        st = sftp.stat(dirp)
        if not _statmod.S_ISDIR(getattr(st, "st_mode", 0) or 0):
            raise HTTPException(400, "上传目标不是目录")
        target = _sftp_ops.join_path(dirp, fname)
        _sftp_ops.resolve_safe(sftp, roots, target, home, allow_missing=True)
        try:
            tst = sftp.stat(target)
        except OSError:
            tst = None
        if tst is not None and _statmod.S_ISDIR(getattr(tst, "st_mode", 0) or 0):
            raise HTTPException(400, "同名目录已存在")
        import uuid
        tmp_path = _sftp_ops.join_path(dirp, _sftp_ops.TEMP_PREFIX + uuid.uuid4().hex[:12])
        total = 0
        try:
            with sftp.open(tmp_path, "wb") as dst:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    dst.write(chunk)
                    total += len(chunk)
            if hasattr(sftp, "posix_rename"):
                sftp.posix_rename(tmp_path, target)
            else:
                try:
                    sftp.rename(tmp_path, target)
                except OSError:
                    # 某些 SFTP 实现 rename 不覆盖已有文件：先删旧文件再换
                    try:
                        sftp.remove(target)
                    except OSError:
                        pass
                    sftp.rename(tmp_path, target)
        except Exception:
            try:
                sftp.remove(tmp_path)
            except Exception:
                pass
            raise
        return {"success": True, "path": target, "name": fname, "size": total}
    except Exception as e:
        _sftp_raise(e)
    finally:
        _sftp_close(sftp)


@app.post("/api/sftp/{server_id}/mkdir")
def sftp_mkdir(server_id: str, req: SftpPathModel):
    server, sftp, roots, home = _sftp_open(server_id)
    try:
        p = _sftp_ops.resolve_safe(sftp, roots, req.path, home, allow_missing=True)
        try:
            sftp.stat(p)
            raise HTTPException(409, "已存在同名文件或目录")
        except FileNotFoundError:
            pass
        sftp.mkdir(p)
        return {"success": True, "path": p}
    except Exception as e:
        _sftp_raise(e)
    finally:
        _sftp_close(sftp)


@app.post("/api/sftp/{server_id}/rename")
def sftp_rename(server_id: str, req: SftpRenameModel):
    server, sftp, roots, home = _sftp_open(server_id)
    try:
        src = _sftp_ops.resolve_safe(sftp, roots, req.path, home, allow_root=False)
        dst = _sftp_ops.resolve_safe(sftp, roots, req.new_path, home, allow_missing=True, allow_root=False)
        if src == dst:
            return {"success": True, "path": dst}
        try:
            sftp.stat(dst)
            raise HTTPException(409, "目标已存在")
        except FileNotFoundError:
            pass
        sftp.rename(src, dst)
        return {"success": True, "path": dst}
    except Exception as e:
        _sftp_raise(e)
    finally:
        _sftp_close(sftp)


@app.post("/api/sftp/{server_id}/delete")
def sftp_delete(server_id: str, req: SftpDeleteModel):
    server, sftp, roots, home = _sftp_open(server_id)
    try:
        p = _sftp_ops.resolve_safe(sftp, roots, req.path, home, allow_root=False)
        try:
            n = _sftp_ops.delete_target(sftp, p, recursive=bool(req.recursive))
        except OSError as e:
            if req.recursive:
                raise
            raise HTTPException(400, "目录非空：需确认递归删除（recursive=true）") from e
        return {"success": True, "path": p, "deleted": n}
    except Exception as e:
        _sftp_raise(e)
    finally:
        _sftp_close(sftp)


# ==================== VPS 跑分 / 采购评估 ====================
# 采集在 backend/bench.py（SSH 执行），评分在 backend/bench_score.py。
# 三档：quick（零依赖，约 30 秒）/ standard（+ YABS 分段）/ full（+路由+IP质量）
#
# v1.4.37 起，一次跑分由**后台线程**负责到底：
#   · 每段跑完就存盘（同一个文件原地覆盖），浏览器关了、弹窗关了都不影响
#   · 取消标记在线程结束时才清 —— 弹窗关掉再打开，照样能取消
#   · 同一台服务器同时只允许一个跑分（两个 YABS 抢一台机器，结果都不准）
_BENCH_CANCEL = {}          # server_id -> threading.Event
_BENCH_RUNNING = {}         # server_id -> {"profile", "low_priority", "started_at", "message", "file"}
_BENCH_CANCEL_LOCK = threading.Lock()


def _bench_server(server_id: str):
    """按 server_id 找服务器配置。"""
    config = load_json(CONFIG_PATH) or {"servers": []}
    server = next((s for s in config.get("servers", []) if s.get("id") == server_id), None)
    if not server:
        return None
    return server


def _bench_module():
    try:
        from backend import bench as BENCH
    except ImportError:
        sys.path.insert(0, str(BASE_DIR))
        from backend import bench as BENCH
    return BENCH


def _bench_score_of(result, thresholds=None):
    """把采集结果转成评分结构。"""
    try:
        from backend import bench_score as BS
    except ImportError:
        sys.path.insert(0, str(BASE_DIR))
        from backend import bench_score as BS
    extra = result.get("raw") or {}
    metrics = BS.extract_metrics(result.get("yabs"), extra=extra)
    scored = BS.score(metrics, thresholds=thresholds)
    scored["summary"] = BS.summarize(scored)
    return scored


def _bench_running_info(server_id: str):
    with _BENCH_CANCEL_LOCK:
        info = _BENCH_RUNNING.get(server_id)
        return dict(info) if info else None


def _bench_seg_brief(segments):
    """历史列表里只带每段的状态、原因和用时（前端画小标签；后台跑完直接画结果也用它）。"""
    out = []
    for s in segments or []:
        if isinstance(s, dict):
            out.append({"key": s.get("key"), "label": s.get("label"),
                        "status": s.get("status"), "reason": s.get("reason"),
                        "elapsed_sec": s.get("elapsed_sec")})
    return out


# ---------- 暂停了、还没确认恢复的常驻 AI 助手（v1.4.38）----------
# 跑分前暂停的 OpenClaw / Hermes，正常情况下跑完就恢复了。面板中途被关（或者恢复时连不上服务器）
# 才会留在这本台账里：下次启动面板自动去恢复，跑分弹窗里也会提示、能手动恢复。
# 服务器上另有一道保险（到点自己恢复），两边谁先到都行。
_AGENTS_LEDGER_LOCK = threading.Lock()


def _agents_ledger_path():
    return Path(DATA_DIR) / "bench_agents_paused.json"


def _agents_ledger():
    try:
        d = load_json(_agents_ledger_path())
    except (ValueError, OSError):
        d = None
    return d if isinstance(d, dict) else {}


def _agents_ledger_set(server_id, entry):
    """entry 为 None 就划掉。"""
    with _AGENTS_LEDGER_LOCK:
        d = _agents_ledger()
        if entry is None and server_id not in d:
            return
        if entry is None:
            d.pop(server_id, None)
        else:
            d[server_id] = entry
        path = _agents_ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, d)


def _agents_ledger_note(server_id, rec, profile):
    """跑分进度里带着常驻助手的记录 → 记一笔 / 划掉。pending=None（没查清）时不动。"""
    if rec.get("pending") is False:
        _agents_ledger_set(server_id, None)
    elif rec.get("pending") is True:
        old = _agents_ledger().get(server_id) or {}
        at = old.get("at") if old.get("run") == rec.get("run") and rec.get("run") else time.time()
        items = [i for i in rec.get("paused") or [] if i.get("ok")] or rec.get("detected") or []
        _agents_ledger_set(server_id, {
            "at": at, "run": rec.get("run"), "until": at + 60 * (int(rec.get("watchdog_min") or 75) + 1),
            "profile": profile,
            "items": [{k: i.get(k) for k in ("label", "where", "name")} for i in items]})


def _agents_resume_now(server_id):
    """立刻连上服务器，把跑分前暂停的常驻助手拉起来。没连上 / 脚本没跑起来会抛异常（台账留着）。"""
    BENCH = _bench_module()
    server = _bench_server(server_id)
    if not server:
        raise HTTPException(404, "服务器不存在")
    with _BENCH_CANCEL_LOCK:
        if server_id in _BENCH_CANCEL:
            raise HTTPException(409, "这台服务器正在跑分，跑完会自动恢复")
        _BENCH_CANCEL[server_id] = threading.Event()        # 占住：恢复的时候别让新的跑分进来
    try:
        client = BENCH._ssh_connect(server)
        try:
            rr = BENCH.AGENTS.resume(BENCH._run, client, None)
        finally:
            client.close()
    finally:
        with _BENCH_CANCEL_LOCK:
            _BENCH_CANCEL.pop(server_id, None)
    _agents_ledger_set(server_id, None)
    if rr.get("none"):
        return {"ok": True, "items": [], "message": "服务器上已经没有暂停记录了：之前就恢复过（多半是到点自动恢复的）"}
    bad = [i for i in rr["items"] if not i["ok"]]
    if bad:
        return {"ok": False, "items": [BENCH.AGENTS.public_item(i) for i in rr["items"]],
                "message": "%s 没起来，可以手动执行：%s" % (
                    "、".join(i["name"] for i in bad),
                    "；".join(BENCH.AGENTS.manual_command(i) for i in bad))}
    pub = [BENCH.AGENTS.public_item(i) for i in rr["items"]]
    return {"ok": True, "items": pub, "message": "已恢复：%s" % "、".join(
        "%s（%s %s）" % (i["label"], i["where"], i["name"]) for i in pub)}


def _agents_resume_pending(waits=(5, 60, 180)):
    """面板启动后：上次跑分没来得及恢复的，接着去恢复。只连台账里记着的那几台。"""
    for wait in waits:
        time.sleep(wait)
        pend = _agents_ledger()
        if not pend:
            return
        for sid in list(pend):
            if not _bench_server(sid):
                _agents_ledger_set(sid, None)               # 这台已经从面板里删掉了
                continue
            try:
                _agents_resume_now(sid)
                print("[bench] 上次跑分暂停的常驻助手：已去恢复")
            except Exception as e:  # noqa: BLE001
                print("[bench] 上次跑分暂停的常驻助手：这次没恢复成（%s）" % type(e).__name__)


@app.post("/api/bench/{server_id}/agents/resume")
def bench_agents_resume(server_id: str):
    """跑分弹窗里的「现在恢复」：把上次跑分暂停、还没恢复的常驻 AI 助手拉起来。"""
    try:
        return _agents_resume_now(server_id)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "items": [], "message": "没能恢复：%s: %s" % (type(e).__name__, str(e)[:200])}


@app.post("/api/bench/{server_id}")
def bench_run(server_id: str, profile: str = "quick", low_priority: bool = True,
              pause_agents: bool = False):
    """对一台服务器跑分（SSE 流式进度，可取消）。

    profile: quick | standard | full
    low_priority: true 时用 nice -n 19 + ionice -c 3 降权执行，并且不跑 iperf3
    pause_agents: true 时标准 / 完整档跑之前暂停 OpenClaw / Hermes 等常驻 AI 助手，跑完自动恢复
                  （见 bench_agents.py；快速体检只检测不暂停）

    事件：start → progress（带 segments 清单）… → done（status=complete/partial/cancelled）
    一段数据都没测到才发 error。
    """
    from fastapi.responses import StreamingResponse
    import queue
    BENCH = _bench_module()

    if profile not in BENCH.PROFILES:
        raise HTTPException(400, "未知 profile: %s（可选 quick/standard/full）" % profile)
    server = _bench_server(server_id)
    if not server:
        raise HTTPException(404, "服务器不存在")

    cancel_event = threading.Event()
    with _BENCH_CANCEL_LOCK:
        if server_id in _BENCH_CANCEL:
            raise HTTPException(409, "这台服务器正在跑分，等它跑完或先取消")
        _BENCH_CANCEL[server_id] = cancel_event
        _BENCH_RUNNING[server_id] = {"profile": profile, "low_priority": low_priority,
                                     "pause_agents": pause_agents,
                                     "started_at": time.time(), "message": "连接服务器…",
                                     "file": None}

    config = load_json(CONFIG_PATH) or {}
    thresholds = config.get("bench_thresholds") or None
    latency_targets = config.get("bench_latency_targets") or None
    limits = config.get("bench_preflight") or None
    q = queue.Queue()
    saved = {"path": None}

    def checkpoint(res):
        try:
            saved["path"] = BENCH.save_result(DATA_DIR, server_id, res, path=saved["path"])
            with _BENCH_CANCEL_LOCK:
                info = _BENCH_RUNNING.get(server_id)
                if info is not None:
                    info["file"] = os.path.basename(saved["path"])
        except Exception:
            pass   # 存盘失败不打断跑分，最后还会再存一次

    run_id = "%d" % int(time.time() * 1000)

    def progress_cb(d):
        if d.get("message"):
            with _BENCH_CANCEL_LOCK:
                info = _BENCH_RUNNING.get(server_id)
                if info is not None:
                    info["message"] = d["message"]
        if d.get("agents"):
            try:
                _agents_ledger_note(server_id, dict(d["agents"], run=run_id), profile)
            except Exception:
                pass   # 台账写不了不影响跑分，服务器上还有一道保险
        q.put(d)

    def worker():
        item = None
        try:
            res = BENCH.run_benchmark(server, profile=profile, low_priority=low_priority,
                                      progress_cb=progress_cb, cancel_event=cancel_event,
                                      latency_targets=latency_targets,
                                      checkpoint_cb=checkpoint, limits=limits,
                                      pause_agents=pause_agents)
            try:
                path = BENCH.save_result(DATA_DIR, server_id, res, path=saved["path"])
            except Exception as e:
                path = "(保存失败: %s)" % e
            item = {"phase": "collected", "result": res, "path": path}
        except BENCH.BenchCancelled as e:
            item = {"phase": "error", "cancelled": True, "message": str(e) or "已取消"}
        except Exception as e:
            item = {"phase": "error", "message": "%s: %s" % (type(e).__name__, str(e)[:400])}
        finally:
            # 先撤掉「正在跑」的登记、再把结果交给前端：前端收到 done 会马上拉历史，
            # 顺序反过来的话可能又看到「正在后台跑分」
            with _BENCH_CANCEL_LOCK:
                _BENCH_CANCEL.pop(server_id, None)
                _BENCH_RUNNING.pop(server_id, None)
            q.put(item or {"phase": "error", "message": "跑分线程意外退出"})

    th = threading.Thread(target=worker, daemon=True)
    th.start()

    def sse(d):
        return "data: %s\n\n" % json.dumps(d, ensure_ascii=False)

    def run():
        yield sse({"phase": "start", "profile": profile,
                   "low_priority": low_priority,
                   "message": "开始跑分（%s 档%s）" % (
                       profile, "，低优先级" if low_priority else "，全速")})
        while True:
            try:
                item = q.get(timeout=3.0)
            except queue.Empty:
                if not th.is_alive() and q.empty():
                    break
                # 心跳：防中间代理把长连接掐掉。3 秒一次足够，
                # 之前 1 秒一次在 quick 档（13 秒）里刷出 40 多条，前端根本没法看。
                yield sse({"phase": "heartbeat"})
                continue
            if item.get("phase") == "collected":
                res = item["result"]
                scored = _bench_score_of(res, thresholds)
                yield sse({"phase": "done", "status": res.get("status") or "complete",
                           "result": res, "score": scored, "saved_to": item["path"]})
                break
            if item.get("phase") == "error":
                yield sse(item)
                break
            # 采集层的进度事件统一是 phase='progress'（step + message + segments）
            yield sse(item)

    return StreamingResponse(run(), media_type="text/event-stream")


@app.post("/api/bench/{server_id}/cancel")
def bench_cancel(server_id: str):
    with _BENCH_CANCEL_LOCK:
        ev = _BENCH_CANCEL.get(server_id)
    if ev:
        ev.set()
        return {"ok": True, "message": "已请求取消：正在停掉远端进程、保存已测完的部分"}
    return {"ok": False, "message": "该服务器当前没有在跑分"}


@app.get("/api/bench/{server_id}/history")
def bench_history(server_id: str, limit: int = 20):
    """历史跑分记录（新的在前）+ 当前是否有跑分在进行（running）。"""
    BENCH = _bench_module()
    config = load_json(CONFIG_PATH) or {}
    thresholds = config.get("bench_thresholds") or None
    running = _bench_running_info(server_id)
    items = []
    for r in BENCH.list_results(DATA_DIR, server_id=server_id, limit=limit):
        try:
            scored = _bench_score_of(r, thresholds)
        except Exception:
            scored = None
        status = r.get("status") or "complete"
        # 文件里还写着 running、但已经没有线程在跑它 → 面板中途被关了
        if status == "running" and not (running and running.get("file") == r.get("_file")):
            status = "interrupted"
        items.append({
            "collected_at": r.get("collected_at"),
            "saved_at": r.get("saved_at"),
            "profile": r.get("profile"),
            "low_priority": r.get("low_priority"),
            "status": status,
            "segments": _bench_seg_brief(r.get("segments")),
            "score": scored,
            "raw": r.get("raw"),
            "latency_groups": r.get("latency_groups"),
            # v1.4.39：进度流断了（电脑待机 / 网络切换）时，前端等后台跑完，直接拿最新一条画结果，
            # 这几样要齐，才和收到 done 时画出来的一样（done 事件本来就整份发给前端，不算多露）
            "preflight": r.get("preflight"),
            "notes": r.get("notes") or [],
            "agents": r.get("agents"),
        })
    return {"server_id": server_id, "items": items, "running": running,
            # 暂停了还没确认恢复的常驻 AI 助手；正在跑的那次跑完自己会恢复，不用提示
            "agents_pending": None if running else _agents_ledger().get(server_id)}


@app.get("/api/bench/compare")
def bench_compare(limit: int = 10):
    """多服务器横向对比。

    每台机器各维度取「最近一次真测到的」数据（见 bench.merge_runs）：
    跑一次 quick 不会把上周 standard 测到的 Geekbench / fio 盖掉。
    """
    BENCH = _bench_module()
    config = load_json(CONFIG_PATH) or {}
    thresholds = config.get("bench_thresholds") or None
    rows = []
    for s in config.get("servers", []):
        sid = s.get("id")
        hist = BENCH.list_results(DATA_DIR, server_id=sid, limit=30)
        merged = BENCH.merge_runs(hist) if hist else None
        if not merged:
            rows.append({"server_id": sid, "server_name": s.get("name"), "has_data": False})
            continue
        try:
            scored = _bench_score_of(merged, thresholds)
        except Exception:
            scored = None
        rows.append({
            "server_id": sid,
            "server_name": s.get("name"),
            "has_data": True,
            "collected_at": merged.get("collected_at"),
            "profile": merged.get("profile"),
            "status": merged.get("status"),
            "runs": merged.get("runs"),
            "score": scored,
            "raw": merged.get("raw"),
            "latency_groups": merged.get("latency_groups"),
            "dim_sources": merged.get("dim_sources"),
        })
    rows.sort(key=lambda x: (x.get("score") or {}).get("total_score") or -1, reverse=True)
    return {"rows": rows}


# ==================== 计划任务 / Cron 管理 (docs/1panel-analysis.md §5.3.2) ====================
from backend.cron_manager import CronManager


def _cron_manager(server_id: str):
    """按 server_id 找服务器并建连，返回 (manager, error)"""
    config = load_json(CONFIG_PATH) or {"servers": []}
    server = next((s for s in config.get("servers", []) if s.get("id") == server_id), None)
    if not server:
        return None, "服务器不存在"
    try:
        client = _connect_ssh_monitor(server)
    except Exception as e:
        return None, f"SSH 连接失败: {e}"
    return CronManager(client), None


@app.get("/api/cron/{server_id}/list")
def cron_list(server_id: str):
    mgr, err = _cron_manager(server_id)
    if err:
        return {"status": "error", "error": err, "server_id": server_id}
    try:
        data = mgr.list_sources()
    except Exception as e:
        return {"status": "error", "error": f"枚举 cron 来源失败: {e}", "server_id": server_id}
    finally:
        try:
            mgr.client.close()
        except Exception:
            pass
    data["status"] = "ok"
    data["server_id"] = server_id
    return data


@app.get("/api/cron/{server_id}/get")
def cron_get(server_id: str, scope: str = ""):
    mgr, err = _cron_manager(server_id)
    if err:
        return {"status": "error", "error": err, "server_id": server_id}
    try:
        item = mgr.get(scope)
    except Exception as e:
        return {"status": "error", "error": f"读取失败: {e}", "server_id": server_id}
    finally:
        try:
            mgr.client.close()
        except Exception:
            pass
    item["status"] = "ok"
    return item


@app.post("/api/cron/{server_id}/save")
def cron_save(server_id: str, body: dict):
    scope = body.get("scope", "")
    content = body.get("content", "")
    mgr, err = _cron_manager(server_id)
    if err:
        return {"status": "error", "error": err, "server_id": server_id}
    try:
        res = mgr.save(scope, content)
    except Exception as e:
        return {"status": "error", "error": f"保存失败: {e}", "server_id": server_id}
    finally:
        try:
            mgr.client.close()
        except Exception:
            pass
    res["status"] = "ok" if res.get("ok") else "error"
    return res


@app.post("/api/cron/{server_id}/backup")
def cron_backup(server_id: str, body: dict):
    scope = body.get("scope", "")
    mgr, err = _cron_manager(server_id)
    if err:
        return {"status": "error", "error": err, "server_id": server_id}
    try:
        res = mgr.backup(scope)
    except Exception as e:
        return {"status": "error", "error": f"备份失败: {e}", "server_id": server_id}
    finally:
        try:
            mgr.client.close()
        except Exception:
            pass
    res["status"] = "ok" if res.get("ok") else "error"
    return res


@app.get("/api/health")
def health():
    """健康检查"""
    return {
        "status": "ok",
        "version": APP_VERSION,
        "time": datetime.now().isoformat(),
        "data_exists": LATEST_JSON.exists(),
    }


# ==================== Config CRUD ====================

@app.get("/api/config/full")
def get_full_config():
    """获取完整配置（含敏感信息，仅本地使用）"""
    config = load_json(CONFIG_PATH)
    if config is None:
        return {"servers": [], "projects": []}
    # Map config servers to frontend format
    servers = []
    for s in config.get("servers", []):
        servers.append({
            "id": s["id"], "name": s["name"], "provider": s.get("provider", ""),
            "providerHue": s.get("providerHue", 0),
            "cpu": s.get("cpu", ""), "ram": s.get("ram", 0),
            "disk": s.get("disk", ""), "ip": s.get("host", ""),
            "host": s.get("host", ""), "region": s.get("region", ""),
            "os": s.get("os", ""), "tools": s.get("tools", []),
            "expiry": s.get("expiry", ""), "status": s.get("status", "online"),
            "projects": s.get("projects", []),
            "sshPort": s.get("port", 22), "sshUser": s.get("user"),
            "sshKey": s.get("key_path"),
        })
    projects = []
    for p in config.get("projects", []):
        projects.append({
            "id": p["id"], "name": p["name"], "desc": p.get("desc", ""),
            "server": p.get("server", ""), "status": p.get("status", "dev"),
            "priority": p.get("priority", "medium"), "progress": p.get("progress", 0),
            "techStack": p.get("tech_stack", []), "features": p.get("features", []),
            "todos": p.get("todos", []), "lastUpdate": p.get("lastUpdate", ""),
            "agent": p.get("agent", "-"), "remote_path": p.get("remote_path", ""),
            "localPath": p.get("local_path", ""),
            "url": p.get("url", ""),
            "launch_exe": p.get("launch_exe", ""), "launch_bat": p.get("launch_bat", ""),
        })
    result = {"servers": servers, "projects": projects,
              "agents": config.get("agents", [])}
    # 手机访问配置（设置页用；令牌是用户自己的，仅本地/Tailnet 内可见）
    _ra = config.get("remote_access") or {}
    result["remote_access"] = {"enabled": bool(_ra.get("enabled")),
                               "token": str(_ra.get("token") or "")}
    result["ai_bridge"] = _ai_bridge_cfg()
    if "llm" in config:
        result["llm"] = config["llm"]
    if "llm_configs" in config:
        result["llm_configs"] = config["llm_configs"]
        result["llm_active_id"] = config.get("llm_active_id")
    return result


@app.get("/api/access-info")
def access_info():
    """手机访问地址自检（v1.4.46）：返回实际端口 + 本机候选 IP + 可直接打开的 URL。

    只读、不含令牌。端口回退（8765 被占 → 8766）后，手机必须按实际端口访问，
    这个接口把「该输哪个地址」直接告诉用户，避免桌面开了却连不上。
    """
    import ipaddress
    ra = _refresh_remote_state()
    port = APP_PORT
    enabled = bool(ra.get("token")) and ra.get("host") != "127.0.0.1"

    ips = []
    try:
        hostname = socket.gethostname()
        # getaddrinfo 拿全部网卡 IPv4（含 Tailscale 的 100.x.y.z）
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except Exception:
        pass
    # 兜底：UDP connect 探出口网卡（不真发包）
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            if ip and not ip.startswith("127."):
                ips.append(ip)
        except Exception:
            pass

    def classify(ip):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return "other"
        if a in ipaddress.ip_network("100.64.0.0/10"):
            return "tailscale"      # Tailscale CGNAT 段
        # 172.16~31 里的 Docker / WSL / Hyper-V 虚拟网卡很常见，手机连不上。
        # 真机验证见过 172.17.64.1 / 172.18.0.1 被误列为「局域网」，降级为「其它网络」排后面。
        if a in ipaddress.ip_network("172.16.0.0/12"):
            return "other"
        if a.is_private:
            return "lan"
        return "other"

    candidates = []
    for ip in ips:
        kind = classify(ip)
        candidates.append({
            "ip": ip, "kind": kind,
            "url": f"http://{ip}:{port}",
            "label": {"tailscale": "Tailscale", "lan": "局域网", "other": "其它网络"}[kind],
        })
    # Tailscale 优先、局域网次之
    order = {"tailscale": 0, "lan": 1, "other": 2}
    candidates.sort(key=lambda c: order.get(c["kind"], 9))
    return {
        "port": port,
        "default_port": 8765,
        "port_fallback": port != 8765,
        "remote_enabled": enabled,
        "bind": ra.get("host"),
        "candidates": candidates,
        "recommended": candidates[0]["url"] if candidates else "",
    }


@app.post("/api/servers")
def add_server(server: ServerModel):
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    new_s = {
        "id": server.id, "name": server.name, "provider": server.provider,
        "providerHue": server.providerHue, "cpu": server.cpu, "ram": server.ram,
        "disk": server.disk, "host": server.host or server.ip,
        "region": server.region, "os": server.os, "tools": server.tools,
        "expiry": server.expiry, "status": server.status,
        "projects": server.projects, "port": server.sshPort or 22,
        "user": server.sshUser, "key_path": server.sshKey,
        "projects_root": "/root/projects"  # default
    }
    config["servers"].append(new_s)
    save_config(config)
    return {"success": True, "id": server.id}


@app.put("/api/servers/{server_id}")
def update_server(server_id: str, server: ServerModel):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    for i, s in enumerate(config["servers"]):
        if s["id"] == server_id:
            config["servers"][i] = {
                "id": server.id, "name": server.name, "provider": server.provider,
                "providerHue": server.providerHue, "cpu": server.cpu, "ram": server.ram,
                "disk": server.disk, "host": server.host or server.ip,
                "region": server.region, "os": server.os, "tools": server.tools,
                "expiry": server.expiry, "status": server.status,
                "projects": server.projects, "port": server.sshPort or 22,
                "user": server.sshUser, "key_path": server.sshKey,
                "projects_root": s.get("projects_root", "/root/projects")
            }
            save_config(config)
            return {"success": True}
    raise HTTPException(404, "Server not found")


@app.delete("/api/servers/{server_id}")
def delete_server(server_id: str):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    config["servers"] = [s for s in config["servers"] if s["id"] != server_id]
    save_config(config)
    return {"success": True}


@app.post("/api/projects")
def add_project(project: ProjectModel):
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": []}
    new_p = {
        "id": project.id, "name": project.name, "desc": project.desc,
        "server": project.server, "status": project.status,
        "priority": project.priority, "progress": project.progress,
        "tech_stack": project.techStack, "features": project.features,
        "todos": project.todos, "lastUpdate": project.lastUpdate,
        "agent": project.agent,
        # ⚠️ 本地项目（server 为空）没有远端路径 —— 不能回退成 project.id，
        #    那会造出一个根本不存在的远端目录，后面同步/上传会对着它报错。
        "remote_path": project.remote_path or ("" if not project.server else project.id),
        "local_path": project.local_path or project.localPath, "url": project.url,
        "launch_exe": project.launch_exe, "launch_bat": project.launch_bat,
    }
    config["projects"].append(new_p)
    save_config(config)
    return {"success": True, "id": project.id}


@app.put("/api/projects/{project_id}")
def update_project(project_id: str, project: ProjectModel):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    for i, p in enumerate(config["projects"]):
        if p["id"] == project_id:
            existing = config["projects"][i]
            # Preserve existing fields when frontend sends empty/default values
            new_local = project.local_path or project.localPath or existing.get("local_path", "")
            new_tech = project.techStack if project.techStack else existing.get("tech_stack", [])
            config["projects"][i] = {
                "id": project.id, "name": project.name, "desc": project.desc,
                "server": project.server, "status": project.status,
                "priority": project.priority, "progress": project.progress,
                "tech_stack": new_tech, "features": project.features,
                "todos": project.todos, "lastUpdate": project.lastUpdate,
                "agent": project.agent,
                # 同 add_project：本地项目（server 为空）不保留/不造远端路径
                "remote_path": project.remote_path or ("" if not project.server else existing.get("remote_path", project.id)),
                "local_path": new_local,
                "url": project.url or existing.get("url", ""),
                # 前端（saveEdit）总是全量传这两个字段：本地项目传 DOM 值（可为空=清空），
                # 服务器项目传 existing 旧值（保留）。这里直接信任前端传值。
                "launch_exe": project.launch_exe, "launch_bat": project.launch_bat,
            }
            save_config(config)
            return {"success": True}
    raise HTTPException(404, "Project not found")


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    config["projects"] = [p for p in config["projects"] if p["id"] != project_id]
    save_config(config)
    return {"success": True}


class LaunchRequest(BaseModel):
    kind: str = "exe"  # exe | bat


# 本地项目的「启动」入口：按配置的 EXE/BAT 路径在本机拉起。
# ⚠️ 只允许显式配置过的项目 + 白名单扩展名，路径来自用户自己的 config.json（本机数据，不出网）。
@app.post("/api/projects/{project_id}/launch")
def launch_project(project_id: str, req: LaunchRequest):
    config = load_json(CONFIG_PATH) or {"projects": []}
    proj = next((p for p in config.get("projects", []) if p["id"] == project_id), None)
    if not proj:
        raise HTTPException(404, "Project not found")
    if req.kind not in ("exe", "bat"):
        raise HTTPException(400, "kind must be 'exe' or 'bat'")
    key = "launch_exe" if req.kind == "exe" else "launch_bat"
    path = (proj.get(key) or "").strip().strip('"')
    if not path:
        raise HTTPException(400, "该项目未配置" + (" EXE" if req.kind == "exe" else " BAT") + " 启动路径")
    if not os.path.isabs(path):
        raise HTTPException(400, "启动路径必须是绝对路径: " + path)
    ext = os.path.splitext(path)[1].lower()
    if ext not in (".exe", ".bat", ".cmd", ".lnk"):
        raise HTTPException(400, "不支持的启动文件类型: " + ext + "（仅 .exe/.bat/.cmd/.lnk）")
    if not os.path.exists(path):
        raise HTTPException(404, "启动文件不存在: " + path)
    try:
        if sys.platform == "win32":
            # os.startfile 走 shell 关联：.exe 直接运行，.bat/.cmd 弹新窗口跑，.lnk 按快捷方式打开
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", path])
        return {"success": True, "path": path}
    except Exception as e:
        raise HTTPException(500, "启动失败: " + str(e))


# ==================== Agents CRUD ====================
# agent 为受管实体：每个 agent 单独填大模型厂商+模型（llm_provider/llm_model/llm_api_key）
# 撞车判定由前端按 (llm_provider, llm_model, llm_api_key) 分组标红

@app.get("/api/agents")
def list_agents():
    config = load_json(CONFIG_PATH) or {"agents": []}
    return {"agents": config.get("agents", [])}


@app.post("/api/agents")
def add_agent(agent: AgentModel):
    config = load_json(CONFIG_PATH) or {"servers": [], "projects": [], "agents": []}
    config.setdefault("agents", [])
    new_a = {
        "id": agent.id, "name": agent.name, "icon": agent.icon,
        "color": agent.color, "bg": agent.bg, "desc": agent.desc,
        "servers": agent.servers,
        "llm_provider": agent.llm_provider, "llm_model": agent.llm_model,
        "llm_api_key": agent.llm_api_key,
    }
    config["agents"].append(new_a)
    save_config(config)
    return {"success": True, "id": agent.id}


@app.put("/api/agents/{agent_id}")
def update_agent(agent_id: str, agent: AgentModel):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    for i, a in enumerate(config.get("agents", [])):
        if a["id"] == agent_id:
            config["agents"][i] = {
                "id": agent.id, "name": agent.name, "icon": agent.icon,
                "color": agent.color, "bg": agent.bg, "desc": agent.desc,
                "servers": agent.servers,
                "llm_provider": agent.llm_provider, "llm_model": agent.llm_model,
                "llm_api_key": agent.llm_api_key,
            }
            save_config(config)
            return {"success": True}
    raise HTTPException(404, "Agent not found")


@app.delete("/api/agents/{agent_id}")
def delete_agent(agent_id: str):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    config["agents"] = [a for a in config.get("agents", []) if a["id"] != agent_id]
    save_config(config)
    return {"success": True}


# ==================== Domains CRUD ====================

@app.get("/api/domains")
def list_domains():
    config = load_json(CONFIG_PATH) or {"domains": []}
    return config.get("domains", [])


@app.post("/api/domains")
def create_domain(domain: DomainModel):
    config = load_json(CONFIG_PATH) or {"domains": []}
    if "domains" not in config:
        config["domains"] = []
    config["domains"].append(domain.dict())
    save_config(config)
    return {"success": True, "id": domain.id}


@app.put("/api/domains/{domain_id}")
def update_domain(domain_id: str, domain: DomainModel):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    domains = config.get("domains", [])
    for i, d in enumerate(domains):
        if d["id"] == domain_id:
            domains[i] = domain.dict()
            config["domains"] = domains
            save_config(config)
            return {"success": True}
    raise HTTPException(404, "Domain not found")


@app.delete("/api/domains/{domain_id}")
def delete_domain(domain_id: str):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    config["domains"] = [d for d in config.get("domains", []) if d["id"] != domain_id]
    save_config(config)
    return {"success": True}


# ==================== Assets CRUD ====================

@app.get("/api/assets")
def list_assets():
    config = load_json(CONFIG_PATH) or {"assets": []}
    return config.get("assets", [])


@app.post("/api/assets")
def create_asset(asset: AssetModel):
    config = load_json(CONFIG_PATH) or {"assets": []}
    if "assets" not in config:
        config["assets"] = []
    config["assets"].append(asset.dict())
    save_config(config)
    return {"success": True, "id": asset.id}


@app.put("/api/assets/{asset_id}")
def update_asset(asset_id: str, asset: AssetModel):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    assets = config.get("assets", [])
    for i, a in enumerate(assets):
        if a["id"] == asset_id:
            assets[i] = asset.dict()
            config["assets"] = assets
            save_config(config)
            return {"success": True}
    raise HTTPException(404, "Asset not found")


@app.delete("/api/assets/{asset_id}")
def delete_asset(asset_id: str):
    config = load_json(CONFIG_PATH)
    if not config:
        raise HTTPException(404, "Config not found")
    config["assets"] = [a for a in config.get("assets", []) if a["id"] != asset_id]
    save_config(config)
    return {"success": True}


# ==================== Exchange Rate ====================

@app.get("/api/exchange-rate")
def get_exchange_rate():
    """获取最新汇率（以 CNY 为基准），用于外币换算人民币显示"""
    import urllib.request
    try:
        # 使用免费汇率 API
        url = "https://open.er-api.com/v6/latest/CNY"
        req = urllib.request.Request(url, headers={"User-Agent": "DevCenter/1.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
        rates = data.get("rates", {})
        # 返回 1 外币 = 多少 CNY
        result = {}
        for cur in ["USD", "JPY", "GBP", "EUR", "KRW", "HKD", "TWD"]:
            if cur in rates and rates[cur] > 0:
                result[cur] = round(1.0 / rates[cur], 4)
        result["CNY"] = 1.0
        return {"success": True, "rates": result, "time": datetime.now().isoformat()}
    except Exception as e:
        # 返回备用汇率
        return {"success": False, "error": str(e), "rates": {
            "USD": 7.25, "JPY": 0.048, "GBP": 9.15, "EUR": 7.85,
            "KRW": 0.0053, "HKD": 0.93, "TWD": 0.23, "CNY": 1.0
        }}


# ==================== SSH Launch ====================

class SSHLaunchRequest(BaseModel):
    host: str
    port: int = 22
    user: str = "root"
    key_path: Optional[str] = None


@app.post("/api/ssh-launch")
def launch_ssh(req: SSHLaunchRequest):
    """打开本地终端并自动 SSH 到远程服务器"""
    import platform
    import os
    import glob as globmod

    # 找到 ssh.exe 的完整路径
    ssh_exe = "ssh"
    system = platform.system()
    if system == "Windows":
        for candidate in [
            r"C:\Windows\System32\OpenSSH\ssh.exe",
            r"C:\Program Files\OpenSSH\ssh.exe",
        ]:
            if os.path.isfile(candidate):
                ssh_exe = candidate
                break
        if ssh_exe == "ssh":
            try:
                r = subprocess.run(["where", "ssh"], capture_output=True, text=True)
                if r.returncode == 0 and r.stdout.strip():
                    ssh_exe = r.stdout.strip().splitlines()[0]
            except Exception:
                pass

    ssh_args = [ssh_exe, f"{req.user}@{req.host}", "-p", str(req.port)]
    if req.key_path:
        expanded = os.path.expanduser(req.key_path)
        ssh_args.extend(["-i", expanded])

    ssh_display = f"ssh {req.user}@{req.host} -p {req.port}"
    if req.key_path:
        ssh_display += f" -i {req.key_path}"

    try:
        if system == "Windows":
            # 优先用 Windows Terminal
            wt_path = None
            for candidate in [
                r"C:\Program Files\WindowsApps\Microsoft.WindowsTerminal_*\wt.exe",
                r"C:\Users\{}\AppData\Local\Microsoft\WindowsApps\wt.exe".format(os.environ.get("USERNAME", "")),
            ]:
                matches = globmod.glob(candidate)
                if matches:
                    wt_path = matches[0]
                    break
            if not wt_path:
                try:
                    subprocess.run(["where", "wt"], capture_output=True, check=True)
                    wt_path = "wt"
                except Exception:
                    pass

            if wt_path:
                subprocess.Popen([wt_path, "new-tab", "--title", f"{req.user}@{req.host}"] + ssh_args)
            else:
                # 回退到 cmd
                subprocess.Popen(["cmd", "/c", "start", "cmd", "/k"] + ssh_args)
        elif system == "Darwin":
            subprocess.Popen(["open", "-a", "Terminal"] + ssh_args)
        else:
            # Linux
            for term in ["gnome-terminal", "konsole", "xterm"]:
                try:
                    subprocess.Popen([term, "--"] + ssh_args)
                    break
                except FileNotFoundError:
                    continue

        return {"success": True, "command": ssh_display}
    except Exception as e:
        return {"success": False, "error": str(e), "command": ssh_display}


# ==================== Knowledge Base ====================
# 本地知识库：backend/data/knowledge/<分类>/<id>.md
# frontmatter: title / category / tags / author / created / updated
# author 用于区分来源：human=手动输入, ai=AI agent 维护（绝不自动灌，需显式调用）

KB_DIR = USER_DATA_DIR / "knowledge"
DEFAULT_KB_CATEGORIES = ["架构设计", "开发文档", "运维笔记", "AI工具指南", "项目模板", "灵感收集"]


def _kb_slug(title: str) -> str:
    s = (title or "untitled").strip()
    s = re.sub(r'[^\w一-龥]+', '-', s, flags=re.UNICODE)
    s = s.strip('-').lower()
    return s or "untitled"


def _kb_safe_cat(cat: str) -> str:
    cat = (cat or "未分类").strip()
    return cat.replace('\\', '_').replace('/', '_') or "未分类"


def _kb_parse_frontmatter(text: str):
    meta, body = {}, text
    if text.startswith('---'):
        end = text.find('\n---', 3)
        if end != -1:
            fm = text[3:end]
            body = text[end + 4:].lstrip('\n')
            for line in fm.splitlines():
                if ':' not in line:
                    continue
                k, v = line.split(':', 1)
                k, v = k.strip(), v.strip()
                if k == 'tags' and v.startswith('['):
                    try:
                        meta[k] = json.loads(v)
                        continue
                    except Exception:
                        pass
                meta[k] = v
    return meta, body


def _kb_build_md(meta: dict, body: str) -> str:
    lines = ["---",
             f"title: {meta.get('title', '')}",
             f"category: {meta.get('category', '未分类')}",
             f"tags: {json.dumps(meta.get('tags', []), ensure_ascii=False)}",
             f"author: {meta.get('author', 'human')}",
             f"created: {meta.get('created', '')}",
             f"updated: {meta.get('updated', '')}",
             "---", "", body]
    return "\n".join(lines)


def _kb_scan_docs():
    docs = []
    if not KB_DIR.exists():
        return docs
    for f in KB_DIR.rglob("*.md"):
        try:
            text = f.read_text(encoding="utf-8")
        except Exception:
            continue
        meta, body = _kb_parse_frontmatter(text)
        rel = f.relative_to(KB_DIR)
        category = meta.get("category") or (rel.parts[0] if len(rel.parts) > 1 else "未分类")
        docs.append({
            "id": f.stem,
            "category": category,
            "title": meta.get("title", f.stem),
            "tags": meta.get("tags", []),
            "author": meta.get("author", "human"),
            "created": meta.get("created", ""),
            "updated": meta.get("updated", ""),
            "excerpt": body[:120].replace("\n", " "),
        })
    return docs


@app.get("/api/kb/categories")
def kb_categories():
    docs = _kb_scan_docs()
    counts = {}
    for d in docs:
        counts[d["category"]] = counts.get(d["category"], 0) + 1
    cats = list(DEFAULT_KB_CATEGORIES)
    for c in counts:
        if c not in cats:
            cats.append(c)
    return [{"name": c, "count": counts.get(c, 0)} for c in cats]


@app.get("/api/kb/docs")
def kb_docs(cat: str = None, q: str = None):
    docs = _kb_scan_docs()
    if cat:
        docs = [d for d in docs if d["category"] == cat]
    if q:
        ql = q.lower()
        docs = [d for d in docs
                if ql in (d["title"] or "").lower()
                or ql in " ".join(d.get("tags", [])).lower()
                or ql in (d.get("excerpt", "") or "").lower()]
    docs.sort(key=lambda d: d.get("updated") or d.get("created") or "", reverse=True)
    return docs


@app.get("/api/kb/doc/{doc_id}")
def kb_get_doc(doc_id: str):
    if not KB_DIR.exists():
        raise HTTPException(status_code=404, detail="not found")
    for f in KB_DIR.rglob(f"{doc_id}.md"):
        text = f.read_text(encoding="utf-8")
        meta, body = _kb_parse_frontmatter(text)
        return {"id": doc_id, **meta, "body": body}
    raise HTTPException(status_code=404, detail="not found")


@app.post("/api/kb/doc")
def kb_save_doc(payload: dict):
    cat = _kb_safe_cat(payload.get("category") or "未分类")
    title = (payload.get("title") or "").strip() or "未标题"
    tags = payload.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    author = payload.get("author") or "human"
    body = payload.get("body") or ""
    now = datetime.now().isoformat(timespec="seconds")
    doc_id = payload.get("id")
    existing = None
    if doc_id and KB_DIR.exists():
        for f in KB_DIR.rglob(f"{doc_id}.md"):
            existing = f
            break
    created = now
    if existing:
        old_meta, _ = _kb_parse_frontmatter(existing.read_text(encoding="utf-8"))
        created = old_meta.get("created") or now
        if (old_meta.get("category") or existing.parent.name) != cat:
            existing.unlink()
            existing = None
    if not doc_id or existing is None:
        doc_id = _kb_slug(title)
        cat_dir = KB_DIR / cat
        cat_dir.mkdir(parents=True, exist_ok=True)
        target = cat_dir / f"{doc_id}.md"
        if target.exists() and not payload.get("id"):
            doc_id = f"{doc_id}-{int(time.time())}"
            target = cat_dir / f"{doc_id}.md"
    else:
        target = existing
    meta = {"title": title, "category": cat, "tags": tags, "author": author,
            "created": created, "updated": now}
    target.write_text(_kb_build_md(meta, body), encoding="utf-8")
    return {"id": doc_id, **meta}


@app.delete("/api/kb/doc/{doc_id}")
def kb_delete_doc(doc_id: str):
    if KB_DIR.exists():
        for f in KB_DIR.rglob(f"{doc_id}.md"):
            f.unlink()
            return {"success": True}
    raise HTTPException(status_code=404, detail="not found")


@app.post("/api/kb/render")
def kb_render(payload: dict):
    body = payload.get("body", "")
    try:
        html = markdown.markdown(body, extensions=["fenced_code", "tables", "nl2br"])
        html = sanitize_html(html)
    except Exception:
        html = "<pre>" + body.replace("&", "&amp;").replace("<", "&lt;") + "</pre>"
    return {"html": html}


@app.get("/api/kb/export")
def kb_export():
    docs = _kb_scan_docs()
    full = []
    for d in docs:
        body = ""
        if KB_DIR.exists():
            for f in KB_DIR.rglob(f"{d['id']}.md"):
                _, body = _kb_parse_frontmatter(f.read_text(encoding="utf-8"))
                break
        full.append({**d, "body": body})
    return JSONResponse(
        content={"version": 1, "exported_at": datetime.now().isoformat(timespec="seconds"), "docs": full},
        headers={"Content-Disposition": "attachment; filename=knowledge-backup.json"},
    )


@app.post("/api/kb/import")
def kb_import(payload: dict):
    docs = payload.get("docs", [])
    n = 0
    for d in docs:
        cat = _kb_safe_cat(d.get("category") or "未分类")
        title = d.get("title") or "未标题"
        tags = d.get("tags") or []
        body = d.get("body") or ""
        doc_id = d.get("id") or _kb_slug(title)
        created = d.get("created") or datetime.now().isoformat(timespec="seconds")
        updated = d.get("updated") or created
        author = d.get("author") or "human"
        cat_dir = KB_DIR / cat
        cat_dir.mkdir(parents=True, exist_ok=True)
        target = cat_dir / f"{doc_id}.md"
        if not target.exists():
            meta = {"title": title, "category": cat, "tags": tags, "author": author,
                    "created": created, "updated": updated}
            target.write_text(_kb_build_md(meta, body), encoding="utf-8")
            n += 1
    return {"imported": n}


# ==================== Static Files ====================

# 页面类响应一律 no-cache（v1.4.39）：浏览器每次都得先问后端「还是不是这一版」。
# 不加的话 Chromium 会按 Last-Modified 自己估一个保质期，升级后窗口可能一直用缓存里的旧页面 ——
# 2026-12-12 真实事故：后端已换成 v1.4.38，窗口跑的还是 v1.4.37 的页面，新功能全没生效。
# （Starlette 0.38 的 FileResponse 不回 304，每次都是完整 200；本机 400 多 KB，无所谓。）
# 升级前已经缓存下来的旧页面不带这个头，那一下靠 electron/main.js 加载时强制重新取。
_NO_CACHE = {"Cache-Control": "no-cache"}


# 提供前端 HTML
@app.get("/")
def serve_frontend():
    index = BASE_DIR / "index.html"
    if index.exists():
        # 显式声明 text/html，避免 PyInstaller/Windows 环境下 mimetypes 猜错，
        # 导致浏览器把 HTML 当纯文本（CSS）显示。
        return FileResponse(str(index), media_type="text/html", headers=_NO_CACHE)
    raise HTTPException(status_code=404, detail="Frontend not found")


# PWA manifest：手机 Chrome「添加到主屏幕」后获得应用名/配色/图标
# （图标用内联 SVG data URI，避免往包里塞 PNG 文件；Homescreen 快捷方式对图标格式宽容）
@app.get("/manifest.webmanifest")
def serve_manifest():
    from fastapi.responses import JSONResponse
    icon = ("data:image/svg+xml,"
            "%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E"
            "%3Crect width='100' height='100' rx='22' fill='%237c6cf0'/%3E"
            "%3Ctext x='50' y='66' font-size='52' text-anchor='middle' fill='white' "
            "font-family='monospace' font-weight='bold'%3ED%3C/text%3E%3C/svg%3E")
    return JSONResponse({
        "name": "Personal AI Dev Center",
        "short_name": "DevCenter",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#0f1117",
        "theme_color": "#7c6cf0",
        "icons": [
            {"src": icon, "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
        ],
    }, media_type="application/manifest+json", headers=_NO_CACHE)


# ==================== Entry Point ====================

# 启动定时同步调度线程（幂等，后台 daemon 线程，每 30s 扫描一次 config.json 的 schedules）
try:
    from backend import scheduler as _sched_mod
    _sched_mod.start_scheduler()
except Exception as _sched_err:  # noqa: BLE001
    print(f"[scheduler] 启动失败: {_sched_err}")


if __name__ == "__main__":
    import uvicorn

    _refresh_remote_state(force=True)
    _STARTUP_EXTERNAL = _REMOTE_STATE["host"] != "127.0.0.1"
    _refresh_remote_state(force=True)  # 带 _STARTUP_EXTERNAL 再算一次（触发旧令牌兜底语义）
    print("=" * 50)
    print("  Personal AI Dev Center API")
    print(f"  http://localhost:{APP_PORT}")
    if APP_PORT != 8765:
        print(f"  [port-fallback] 8765 被其它程序占用，已自动改用备用端口 {APP_PORT}")
    if _REMOTE_STATE["host"] != "127.0.0.1":
        print(f"  [remote-access] 对外监听 {_REMOTE_STATE['host']}:{APP_PORT}（已启用令牌校验）")
        print(f"  [remote-access] 手机经 Tailscale/局域网访问 http://<本机IP>:{APP_PORT}，首次输入访问令牌")
    print("=" * 50)
    # 上次跑分跑到一半面板被关了：把暂停着的常驻 AI 助手拉起来（没有这种情况就立刻结束）
    if _agents_ledger():
        threading.Thread(target=_agents_resume_pending, daemon=True).start()
    # 默认仅绑回环（避免暴露局域网/公网）；remote_access 启用后才对外绑 0.0.0.0（带令牌校验）
    uvicorn.run(app, host=_REMOTE_STATE["host"], port=APP_PORT)
