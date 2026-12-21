# Personal AI Dev Center

**[English](README_EN.md)** | 中文

> 本地「多服务器 / 多项目管理面板」——一台面板掌控你的全部开发资源：服务器、远程项目、AI Agent、知识库与个人资产。

![版本](https://img.shields.io/badge/version-1.4.39-blue) ![平台](https://img.shields.io/badge/platform-Windows-lightgrey) ![技术栈](https://img.shields.io/badge/Electron%20%2B%20FastAPI%20%2B%20SPA-green)

## 简介

Personal AI Dev Center 是一个运行在本地的个人开发控制台。它把散落在多台云服务器上的项目、SSH 同步、AI 编程工具（Agent）、项目文档（Markdown）、知识库和个人资产台账集中到一个桌面应用里管理。

- **Electron 外壳 + FastAPI 后端**（localhost:8765）+ **纯静态 SPA**（无前端构建步骤）
- **SSH/Paramiko 同步引擎**：tar-over-SSH 双向增量同步，文件清单走 stdin，下载对服务器**只读零写入**
- **可选 LLM 分析**：对项目 Markdown 文档做智能分析（OpenAI 兼容接口，可配多套）
- **零环境依赖**：后端已用 PyInstaller 打包为自包含 `devcenter-backend.exe`，**运行目标机无需安装 Python**；源码模式仍可用系统 Python 调试
- 数据全部存本地（`%APPDATA%/Personal AI Dev Center/`），不上传任何云端

## 截图

| 首页概览 | 个人资产 |
|---|---|
| ![首页概览](docs/screenshots/dashboard.png) | ![个人资产](docs/screenshots/assets.png) |

| 资产详情卡片 | Agent 中心 | 知识库 |
|---|---|---|
| ![资产详情](docs/screenshots/asset-detail.png) | ![Agent 中心](docs/screenshots/agents.png) | ![知识库](docs/screenshots/knowledge.png) |

> 截图中均为内置演示数据（`config.example.json`），非真实环境。

## 功能特性

- **首页概览**：在线服务器、活跃项目、AI 工具、总体进度一屏掌控
- **服务器管理**：多台云服务器卡片、TCP 端口实时测速（并行）、一键 SSH 终端
- **项目中心**：项目卡片 + 进度/优先级/技术栈，远程 `TODO.md` / `PROGRESS.md` / `ISSUES.md` 解析同步
- **双向文件同步**：增量下载 / 上传（tar-over-SSH 批量传输，流式解包，逐文件进度，可取消；下载不改动服务器任何文件）
- **Agent 中心**：管理各 AI 编程工具及其使用的大模型（厂商/模型/Key），同厂商+同模型+同 Key 自动标红「撞车」提醒
- **知识库**：分类 Markdown 笔记 + 编辑器（左写右预览）+ 全文搜索 + 导出/导入备份
- **个人资产**：SIM 卡 / 信用卡（含预付卡余额）/ 邮箱 / 会员订阅台账；总额一览统计卡；注册网站可点击打开；**跨资产主键-外键关联**（邮箱/信用卡/会员 ↔ 手机号 ↔ 邮箱，双向同步、增删自动更新选项、删除自动清理引用）；点击先出详情卡片再进编辑
- **域名管理**：域名 / 资产台账
- **LLM 智能分析**：同步时对项目文档做 AI 分析（issues/todos/架构/总结）；
  硬超时 + md 指纹增量跳过 + 429 退避，支持 OpenAI 兼容多套配置切换
- **实时主机监控**：SSH 连接池 + 单命令合并采集，环形/列表两种视图，多曲线历史图，
  CPU 口径与 `top` 一致（iowait/steal 单列）；详情卡有 SSH 快捷按钮
- **远程计划任务**：读写服务器 crontab，备份→校验→回写→读回验证→失败回滚
- **定时同步**：按周/月规则自动跑同步，进度浮窗 + 结果追踪
- **VPS 跑分 / 采购评估**：quick / standard / full 三档采集，评分引擎多维加权，
  本地侧测速（你 → VPS 的真实延迟）；开跑前预检内存和磁盘，小机器跑不动的项自动跳过并写明原因，
  分段保存、可随时取消（v1.4.37）；跑标准 / 完整档前自动暂停服务器上常驻的 OpenClaw / Hermes 腾内存，
  跑完自动恢复（v1.4.38，见 `docs/bench-guide.md`）
- **手机访问（Tailscale）**：响应式布局 + PWA，独立访问令牌，安全边界见 `docs/mobile-access.md`
- **AI 接入（v1.4.34+）**：让你自己的 AI（Claude / Cursor / WorkBuddy…）扫描本地目录，
  预检后勾选确认，批量登记项目；**本地直连免令牌/API Key**，详见 `docs/ai-bridge.md`
- **配置备份与恢复**：写入前自动快照 `config.json`（保留 10 份），差异预览 + 一键恢复
- **本地项目**：独立于服务器项目，支持本地文件夹、EXE/BAT 启动路径；
  界面状态（当前页、分组折叠）自动持久化

## 技术架构

> 后端已通过 PyInstaller 打包为自包含 `devcenter-backend.exe`（内嵌 Python 运行时 + 全部依赖），随 Electron 一并分发，运行目标机**无需安装 Python**。

```
┌────────────────────────────────────────────┐
│ Electron 外壳（electron/main.js）           │
│  └─ spawn FastAPI 后端（localhost:8765）    │
├────────────────────────────────────────────┤
│ backend/app.py    FastAPI：REST API + 静态SPA│
│ backend/sync.py   SSH 同步引擎（Paramiko）   │
│ backend/llm_analyzer.py  LLM 分析（raw HTTP）│
│ index.html        单文件 SPA（无构建步骤）   │
├────────────────────────────────────────────┤
│ config.json       唯一事实源（gitignored）   │
│ %APPDATA%/.../    知识库 / 运行时数据        │
└────────────────────────────────────────────┘
```

数据流：SPA 编辑配置 → `config.json` → 手动触发同步 → SSH 读取远程 Markdown → 解析（可选 LLM 增强）→ `backend/data/latest.json` → SPA 渲染仪表盘。

## 快速开始

### 方式一：下载打包好的 exe（Windows）

从 Releases 下载 `Personal-AI-Dev-Center.exe`，双击即用（portable，免安装，**无需安装 Python 环境**）。首次运行会自动把演示配置复制到 `%APPDATA%/Personal AI Dev Center/config.json`，之后改成你自己的服务器即可。

> **端口 8765 被占用怎么办？**（v1.4.44）面板默认用 8765；若别的程序（如另一个本地网页服务的 `python -m http.server 8765`）占了它，面板会**自动改用 8766、8767…** 并在窗口标题标出实际端口，不会再弹「已在运行」却看不到窗口。只有本程序自己的进程占 8765 时才会提示「已在运行」。手机/Tailscale 访问请以窗口标题显示的端口为准。

### 方式二：源码运行

```bash
pip install -r backend/requirements.txt
python backend/app.py
# 打开 http://localhost:8765
```

开发模式（Electron 热调试）：

```bash
npm install
npm start
```

### 自行打包

```bash
build_backend.bat   # 先把后端用 PyInstaller 打包为内置 devcenter-backend.exe（需本机 Python 环境）
npm run build        # portable exe → dist/（自动把内置后端 exe 随 resources 一并打包）
npm run build:setup  # NSIS 安装包
```

> 若跳过 `build_backend.bat`，Electron 会回退到用系统 Python 启动后端（仍可用，但分发给未装 Python 的机器将起不来）。

## 配置说明

1. 复制 `config.example.json` 为 `config.json`（或直接用界面编辑，会自动生成）
2. 填入你的服务器（host/user/port/SSH key 路径）与项目（remote_path）
3. SSH 免密：用 `deploy_key.ps1` / `deploy_key.sh` 把本机公钥部署到服务器
4. LLM 分析：在「设置」里填 OpenAI 兼容接口（厂商/base_url/api_key/model），支持多套配置切换

**隐私设计**：真实 `config.json`（含 IP / 密钥 / 资产数据）被 `.gitignore` 排除，永远不会入库；仓库内的 `config.example.json` 是一套纯演示模拟数据，截图也全部基于演示数据。

## 给 AI 协作者

如果你是用 Claude Code / WorkBuddy / Codex 接手本项目开发：
**唯一权威上下文在 [`AGENTS.md`](./AGENTS.md)**（`CLAUDE.md` 只是指向它的短引用）。
动手前请先读 §1 铁律、§7 前端约定、§9.5 安全边界、§11 当前状态速览。
改完按 §10 同步两处版本号，跑 `tools/run_checks.py`，再按 §5.4 换包。
**默认只本地 commit，不主动 push GitHub。**

## 目录结构

```
├── electron/          Electron 外壳（main.js / preload.js / 图标）
├── backend/
│   ├── app.py         FastAPI 应用（API + SPA 托管）
│   ├── sync.py        SSH 同步引擎（增量下载/上传、Markdown 解析）
│   ├── llm_analyzer.py LLM 分析
│   └── requirements.txt
├── index.html         单文件 SPA（全部前端，无构建）
├── config.example.json 演示配置（模拟数据，可安全分享）
├── templates/         远程项目 Markdown 约定（TODO/PROGRESS/ISSUES）
├── docs/              文档与截图
└── package.json       electron-builder 配置
```

## 同步机制

- **手动触发**：UI 按钮 / `/api/sync` / `/api/sync/{project_id}`，无自动调度
- **增量**：按 mtime+size 对比，只传变化的文件
- **下载**：远程 `find` 一次性扫描（只读）→ `tar --null -cf - -T -`（清单走 stdin，无命令行长度上限，服务器零写入）→ 本地流式解包，逐文件进度，支持取消
- **上传**：本地打包 tar 流式上传，远程解包（上传前可预览文件清单）
- **忽略规则**：默认智能过滤（跳过 `.git` / `node_modules` / `__pycache__` 等目录与 csv/log/zip/exe 等扩展名）；每次下载/上传可现场选择「智能过滤」或「全部文件」
