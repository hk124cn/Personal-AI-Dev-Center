# AGENTS.md — 项目上下文（AI 协作者必读）

本文件是本仓库**唯一的权威上下文说明**，适用于所有 AI 编码工具（WorkBuddy / Claude Code / Codex 等）。
`CLAUDE.md` 只是指向本文件的短引用，改内容请改这里。

维护者：千问老大（qw_20）。2026-07 起由 WorkBuddy（小汪）接手维护。

---

## 0. 这是什么

**Personal AI Dev Center** — 本地「多服务器 / 多项目管理面板」，Windows 桌面应用（便携版单 exe）。

- **Electron 外壳** → 拉起 **FastAPI 后端**（`127.0.0.1:8765`）→ 加载**纯静态 SPA**（`index.html`，无构建步骤）。
- 通过 **Paramiko SSH**（tar-over-SSH）在远端服务器上同步项目文件、读写计划任务、跑实时监控。
- 可选接入 LLM（商汤 SenseNova，OpenAI 兼容接口）做项目分析。

能力模块：服务器/项目管理（含**本地项目**）· 项目文件下载与上传 · 实时主机监控 ·
计划任务(Cron)管理 · 知识库 · Agent 配置管理（防撞车） · 个人资产（SIM/信用卡/邮箱/会员） ·
定时同步调度 · VPS 跑分/采购评估 · 手机访问（Tailscale） · **AI 接入（外部 AI 自动登记项目）** ·
配置备份与恢复。

当前版本：**1.4.51**。完整变更史见 `.workbuddy/memory/` 日记与本文 §11。

---

## 1. 铁律 —— 动手前先确认这几条

1. **仓库是 public**（`github.com/hk124cn/Personal-AI-Dev-Center`）。
   严禁把**真实服务器 IP、SSH 用户名、私钥路径、API Key、密码**写进**任何会被 git 跟踪的文件**，
   包括 `.workbuddy/memory/*.md`（它们**在版本控制里**）。
   → 服务器一律用别名（如「腾讯云_上海」），确需写 IP 时用掩码 `47.xx.xx.xx`。
   → 2026-09-13 曾因写进记忆并推送而泄露，最终靠**删库重建**才彻底清除。别再犯。
2. **`config.json` 是真实用户数据，永不提交、永不进安装包**（已在 `.gitignore`）。
   打包只带脱敏的 `config.example.json`；运行时真实配置读 `%APPDATA%/Personal AI Dev Center/config.json`。
3. **不主动 push 到 GitHub**。用户明确要求：本地 commit 照常做，做完**告知**即可，等用户说推才推。
4. **不要删除 `.workbuddy/` 目录**（存项目记忆与技能，不是缓存）。
5. **不要按进程镜像名 `taskkill`**（会把自己杀掉，见 §6）。

---

## 2. 技术栈 / 环境

| 层 | 技术 |
|---|---|
| 外壳 | Electron 33 + electron-builder 25（`electron/main.js`） |
| 后端 | Python 3 + FastAPI 0.115 + uvicorn + Paramiko + markdown + requests |
| 前端 | 单文件 `index.html`（原生 JS，无框架、无打包） |
| 打包 | electron-builder（前端/整包）+ PyInstaller onefile（后端） |

依赖清单：`backend/requirements.txt`。**无 lint、无 pytest 配置**，测试是仓库里的自写脚本（见 §8）。

---

## 3. 常用命令

```bash
# 本地开发跑后端（浏览器访问 http://127.0.0.1:8765）
pip install -r backend/requirements.txt
python backend/app.py

# 或直接跑 Electron 壳（会自动 spawn 后端）
npm start

# 全量同步所有项目 / 单个项目
python backend/sync.py
python -c "from backend.sync import sync_single; sync_single('<project_id>')"

# —— 构建 ——
build_backend.bat                        # 后端 → backend/dist/devcenter-backend.exe
                                         # （双击即可；内部自建 backend/build_venv 并跑 PyInstaller）
npm run build                            # 整包 → dist/Personal-AI-Dev-Center.exe (portable)
npm run build:setup                      # NSIS 安装版

# —— 校验 ——
python tools/run_checks.py               # 统一回归入口（见 §8），改动后先跑这个
python tools/run_checks.py --fast        # 只跑静态检查（秒级：语法/结构/保密自查）
python tools/verify_build.py             # 打包产物完整校验（见 §8）
python backend/test_cron_manager.py      # cron 后端单测
```

> ⚠️ 需要第三方依赖的校验脚本会自动优先使用 `backend/build_venv` 里的解释器
> （含 paramiko / PyInstaller），所以请先跑过一次 `build_backend.bat` 把它建出来。

---

## 4. 架构地图

### 后端 `backend/`

| 文件 | 职责 |
|---|---|
| `app.py` | FastAPI 应用与**全部 HTTP 路由**；服务 `index.html`；配置与数据读写；下载/上传引擎；主机监控；知识库；资产 |
| `sync.py` | SSH 同步引擎（Paramiko + tar-over-SSH），产出 `data/latest.json` |
| `cron_manager.py` | 远程计划任务读写（三类来源、备份-校验-回写-回滚护栏） |
| `scheduler.py` | 定时同步调度（任务生命周期 + 进度） |
| `llm_analyzer.py` | 项目 Markdown → LLM 分析（OpenAI 兼容） |
| `bench.py` | VPS 跑分采集：预检 → 按预检排段 → 分段执行（每段存盘、可取消、杀远端进程组）→ 清理测试目录；`merge_runs` 多次跑分按维度合并 |
| `bench_agents.py` | 跑分前暂停 / 跑完恢复常驻 AI 助手（OpenClaw / Hermes）：检测 / 暂停 / 恢复三段远端脚本 + 解析；服务器上留恢复脚本和保险进程 |
| `bench_score.py` | 跑分评分引擎（原始值 → 0–100 分 + 评级；五维加权；CPU 粗测刻度） |
| `common_paths.py` | **路径与版本号的唯一解析入口**（区分开发态 / PyInstaller 打包态） |
| `alert_notify.py` | 告警外发通知（企微 / 钉钉加签 / 飞书 / Webhook）：配置归一与校验、消息拼接、请求组装、冷却去重、发送与测试 |
| `test_llm.py` / `test_cron_manager.py` | 诊断与单测脚本（非 pytest） |

### 前端

- `index.html` —— **整个前端就这一个文件**，含 HTML/CSS/JS。无框架、无构建、无 node_modules 依赖（除 lucide 图标 CDN）。
  改样式直接在文件内的 `<style>` 里改。

### 外壳

- `electron/main.js` —— 单实例锁、拉起/关闭后端、窗口、菜单。
- `electron/preload.js` —— 暴露给渲染进程的最小桥。

### 工具 `tools/`

- `run_checks.py` —— **统一回归入口**（改完代码先跑它，见 §8）。当前 48 项。
- `verify_build.py` —— 打包产物完整校验（真启动后端 exe 探 `/openapi.json`，当前 77 条路由）。
- `swap_dist.py` —— **换包一条龙**（守卫 8765+进程名 → 改名 `dist`→`dist_prev_<旧版>`、
  `dist_new`→`dist` → 清旧包 → 自动调 `verify_build.py` 完整模式）。
  ⚠️ 沙箱里它**会"执行两次"**：可见那次常报「找不到 dist_new」，其实前一次已换好 ——
  遇到这个报错**不要重跑**，独立核对 `dist` 版本号 + 关键字 + 后端 MD5 即可。
- `gen_syncbar_variants.py` / `gen_mon_variants.py` / `shot_variants.py` —— 变体页 + 系统 Chrome 无头截图。
- `test_syncbar.mjs` / `test_syncmerge.mjs` / `test_dash_ssh.mjs` —— 从 `index.html` 抽真实函数执行的前端自测。
- `test_r8_r9.py` / `test_security_robustness.py` —— R6–R10 安全加固集成测试。
- `test_asset_modal.py` —— 弹窗草稿回归（Chrome 无头），带 `--source` 可拿旧稿验证测试本身能失败。
- `test_cron_realmachine.py` —— 真机 cron 全链路（用 `/tmp` 探针，不碰真实 crontab）。
- `test_llm_speedup.py` / `test_llm_fallback.py` / `probe_sync_timing.py` / `estimate_llm_tokens.py` —— LLM 提速/降级/计时/token 估算。
- `test_local_project.py` / `test_mobile_access.py` / `test_monitor_pool.py` —— 本地项目字段 / 手机访问 / 监控优化。
- `test_ai_bridge.py` / `test_ai_bridge_ui.py` / `test_ai_bridge_confirm.py` /
  `test_ai_confirm_ui.py` / `test_ai_local_notoken.py` —— AI 接入全链路（令牌、幂等、预检勾选、备份、本地免令牌）。
- `test_bench_score.py` / `test_bench_runner.py` / `test_bench_browser.py` / `test_bench_trend.py` /
  `test_bench_stream.mjs` / `local_speedtest.py` —— 跑分模块。**都不碰真实服务器**：`bench_fake_ssh.py` 提供假 SSH 和假面板
  （`--serve 8790` 手工看界面）；`test_bench_browser.py --real` 才会 SSH 到真机器（先征得用户同意）。
  `test_bench_stream.mjs` 专测进度流断线（读到一半断了不报「连接失败」、后台跑完直接出结果、批量等后台）。
- `test_page_cache.py` —— 页面 / manifest 带 `Cache-Control: no-cache`、Electron 加载页面带 `pragma: no-cache`、
  跑分历史带齐画结果要的字段（v1.4.39，起因是换包后窗口还在用缓存里的旧页面）。
- `test_alert_notify.py` / `test_alert_notify_ui.py` —— 告警外发通知（v1.4.50）：渠道组装含钉钉加签 / 冷却去重 / 接口 / 前端弹窗（Chrome 无头）。
- `test_sync_ignore.py` —— 智能过滤清单回归（v1.4.51）：忽略项 / 假 SFTP / find 带 `-prune` / 全量不过滤。
- `bench_wsl_e2e.py` —— 跑分远端 shell 的**真 Linux** 验证（本机 WSL 冒充 SSH，假 YABS，不访问外网）。
  改了 `bench.py` 里任何一段远端脚本都手动跑一次；不在 run_checks 里。
- `bench_agents_wsl_e2e.py` —— 暂停 / 恢复常驻 AI 助手的**真 systemd / Docker** 验证（WSL 里建 `*devctest*` 假服务，
  有 Docker Desktop 和本机 `python:3.12-slim` 镜像时顺带测容器，不下载镜像、不碰别的容器，跑完全删）。
  改了 `bench_agents.py` 的脚本都手动跑一次；不在 run_checks 里。
- `recreate_repo.py` —— GitHub 删库重建（清未引用对象，需 `GH_TOKEN` + `--confirm-delete`）。
- `clean_issue_features.py` / `count_md.py` —— 历史数据清洗 / Markdown 计数。

### 其他

- `templates/` —— 远端项目的 Markdown 约定样例（`TODO.md` / `PROGRESS.md` / `ISSUES.md`）。
- `docs/` —— 设计与审查文档（`system-review.md` 记录 R1–R10 安全加固，`1panel-analysis.md` 是功能蓝图）。
- `start.bat` —— 仅起后端（不开 Electron）。
- `deploy_key.sh` / `deploy_key.ps1` —— 把本机公钥部署到配置的服务器上。

---

## 5. 打包与发布（最容易踩坑，重点看）

整包产物是**两段式**：Electron 壳 + 内嵌的后端 exe。

### 5.1 先构建后端 exe

`backend/dist/devcenter-backend.exe` 由 **仓库根目录的 `build_backend.bat`** 打出
（pyinstaller --onefile；它会自建 `backend/build_venv` 并装上 requirements + pyinstaller）。
`package.json` 的 `extraResources` 会把它拷进整包的 `resources/backend/`。

> 目标机**无需安装 Python** —— 这个 exe 自带运行时。Electron 启动时优先 spawn 它，
> 找不到才回退用系统 `python backend/app.py`。

> ⚠️ 工作区里的 `build_backend.bat` 如果是 **LF 换行**（git 检出时没转 CRLF），cmd 会把里面的中文注释切碎，
> 报一串 `'xxx' is not recognized`、什么都没打出来。这时直接在仓库根目录执行脚本里那条
> `backend\build_venv\Scripts\python.exe -m PyInstaller --onefile --name devcenter-backend …` 即可（参数原样照抄，
> 可加 `--noconfirm`），产物一样落在 `backend/dist/`。

### 5.2 再构建整包

```bash
npm run build        # → dist/Personal-AI-Dev-Center.exe  (portable, 约 381MB)
```

`extraResources` 打进 `resources/` 的内容：`backend/`（**排除** `__pycache__`、`data/`、`build_venv/`、`dist/`、`build/`）、
后端 exe、`index.html`、`config.example.json`。

### 5.3 三个必踩的坑

1. **app 在运行时锁住 `dist/`** —— 直接重建会失败。
   → 临时把 `package.json` 的 `build.directories.output` 改成 `dist_new`，构建后**务必改回 `dist`**。
2. **electron-builder 会让 `node.exe` 孤儿化**，并锁住 `dist/Personal-AI-Dev-Center.exe`。
   → 重建前先 `tasklist` / `taskkill` 清掉残留的 node.exe，并关掉正在运行的 app。
3. **构建完整命令别和 `rm` 写在同一行**（`rm x && npm run build`）—— 会触发沙箱 safe-delete 拦截。
   → 先单独一条命令删干净并确认，再单独跑构建。**不要**用 `dangerouslyDisableSandbox` 跑构建，
   那会让 portable 的压缩阶段被杀软拖到 15 分钟以上。

### 5.4 换新包的标准姿势（**不要直接删 dist**）

**直接用一条龙**（v1.4.24 起推荐）：

```bash
python tools/swap_dist.py --yes --keep 1 \
  --html-needle <本轮前端关键字> --exe-needle <本轮后端关键字>
```

⚠️ 两个必记的坑：
1. **"执行两次"假象**：沙箱里这个脚本常被跑两遍，可见那次报「找不到 dist_new / 旧包已是新版本号」——
   实际前一遍已换好。**不要重跑**，独立核对 `dist/win-unpacked/resources/index.html` 的
   `APP_VERSION`、新代码关键字、后端 exe MD5 与 `backend/dist/` 一致即可。
2. **pass needle 别带前导 `/`**：Git Bash 会把 `--exe-needle /api/ai/xxx` 改写成
   `C:/…/PortableGit/api/ai/xxx` 导致假 FAIL。用 `api/ai/xxx`（无前导斜杠）。

换包前若 app 正在跑：用 `CloseMainWindow()` **优雅关窗**（按 PID，只关有主窗口的那个），
确认 8765 释放后再换；**绝不按镜像名 taskkill**（见 §6）。

`dist_prev_*/` 已加进 `.gitignore`，`swap_dist.py` 默认留 1 份兜底。

---

## 6. 运行期进程模型（**别乱杀进程**）

正常进程树长这样，**看到两个同名 `devcenter-backend.exe` 是正常的**（PyInstaller onefile 的两段式）：

```
Personal-AI-Dev-Center.exe        启动器（便携版外壳）
└─ Personal AI Dev Center.exe     真实主进程
   ├─ …（渲染等子进程）
   └─ devcenter-backend.exe       onefile 引导父进程
      └─ devcenter-backend.exe    真实后端，LISTENING 8765
```

**启动逻辑（硬约束，勿"优化"）：**
- 启动时**只做检测**：`netstat -ano | findstr ":8765"` 看端口是否被占 + `tasklist` 核对镜像名；
  若已在跑 → `dialog.showErrorBox('已在运行')` 后 `app.quit()`，**把清进程的责任交给使用者**
  （提示框里已附 `Stop-Process -Name "devcenter-backend" -Force`）。
- **绝不**按镜像名 `taskkill`：便携版的启动器是主进程的父进程，`taskkill /T` 会顺树杀回自身。
- 退出时 `killBackend()` 用 `execSync('taskkill /PID <pid> /T /F')` 杀掉**自己 spawn 的后端树**，
  挂在 `before-quit` / `app.on('quit')` / `process.on('exit')` 三处兜底，确保 8765 被释放。

---

## 7. 前端约定（`index.html`）

- **无构建**：改完刷新即可，不需要 webpack/vite。
- **主题系统**：6 套主题（`violet` / `blue` / `emerald` / `amber` / `pink` / `light`），
  由 `applyTheme(name)` 把 CSS 变量写到 `document.documentElement`。
  `light` 是**浅色**主题（`isLight:true`）。
- **颜色一律走 CSS 变量**：`--accent` / `--amber` / `--blue` / `--border` / `--text` / `--text-secondary` 等。
  **不要在 JS 里硬编码深色值** —— 那在浅色主题下会直接看不见。
  canvas 绘图用 `cssVar('--x', fallback)` 取色。
- **CSS 必须写在 `<style>...</style>` 之内**。历史上出过「CSS 被插到 `</style>` 之后被当正文渲染」的事故。
  排查 UI 显示异常先数一下 `<style>` 开闭标签是否配平。
- **两个固定坑**：
  1. `escapeHtml` 会把 `'` 转成 `&#39;`，而 HTML 属性里的 `onclick` 又会把它解析回 `'`，
     从而**截断 JS 字符串** → 文本类参数**不要**塞进 `onclick`，用 `data-*` + 事件委托。
  2. lucide 图标由 `createIcons()` 运行时把 `<i data-lucide>` 替换成 SVG。
     **覆写 `innerHTML` 会让图标消失** → 只改内部 `<span>` 的文字。
- **同步状态条**：首页**已按用户要求不再显示**同步状态条，但 `fetchAPIData()` 仍会写 `state.lastSync`
  （后台查询保留），「定时同步」页仍渲染完整形态。改首页展示时别动管理页的形态。

### 弹窗（modal）三条硬约束 —— 违反任何一条都会「吃掉用户输入」

前端是「整页重绘」式：`render()` 会把 `#app` 的 innerHTML 整个换掉，弹窗内容来自
`state.modal.body`（一个**HTML 字符串**）。由此有三条必须遵守的规则：

1. **弹窗表单的 HTML 必须同步写回 `state.modal.body`。**
   两个渲染器（`renderEditModal()` / `renderAssetEditModal()`）都既写 DOM 也写
   `state.modal.body`。只写 DOM 的后果：`state.modal.body` 停在「载入中…」，
   之后任何一次 `render()` 都会把用户填好的表单打回空白。
2. **`renderEditModal()` 只认 `type === 'server' | 'project'`，其它 type 直接 return。**
   `render()` 里必须按 `editMode.type` 分派（asset → `renderAssetEditModal()`）。
   ⚠️ 历史事故：`render()` 曾无条件 `if(editMode) renderEditModal()`，而 `renderEditModal()`
   对 `type='asset'` 会掉进 else 分支 —— 资产弹窗会被整块换成「**新增项目**」表单
   （标题取 `crud_new_project`），用户输入全丢。回归测试：`tools/test_asset_modal.py`。
3. **后台轮询不得打断弹窗。** `fetchAPIData()`（每 5 分钟 + 同步结束后）在
   `state.modal` 非空时**跳过 `render()`**；关弹窗时 `closeModal()` 会补一次 render，不会漏刷新。

另有「表单草稿」兜底：`_formDraft` 通过 document 级 `input`/`change` 委托，按 `name`
快照弹窗里每个字段，重绘后由 `restoreFormDraft()` 回填；弹窗由「无」变「有」时清空。
新增弹窗表单时**给 input 加 `name` 属性**即可自动获得这层保护。

---

## 8. 怎么验证（视觉回归的既定路线）

### 打包产物

```bash
python tools/verify_build.py
```
校验：源码 ↔ 产物逐一比对（含 index.html 新代码）、版本号一致、
**不含真实 `config.json` / `backend/data` 泄漏**、启动后端 exe 探 `/openapi.json` 数路由。
关键字的检查要**前后端分开传**：`--html-needle` / `--exe-needle`。

### 前端视觉

本机 Electron 在沙箱里**跑不起来**（GPU 进程崩 + `file://` 被拒 + 退出不干净），
所以统一走 **「变体页 + 系统 Chrome 无头」**：

```bash
python tools/gen_mon_variants.py        # 或 gen_syncbar_variants.py
python tools/shot_variants.py --all     # 或列具体变体名
```

生成变体页时**必须**：① 冻结页面自身定时器（否则注入状态会被它的轮询覆盖）；
② 禁用动画（`fade-in` 停在中间帧会让整页发暗）；③ 清掉 modal/toast。

Chrome 无头参数（`shot_variants.py` 已内置）：
`--headless=new --disable-gpu --no-sandbox --allow-file-access-from-files
--force-device-scale-factor=1.5 --virtual-time-budget=9000`

> 变体页注入后会把 `document.title` 设成 `READY-<模块>`；发现 `INJECT_ERR` 说明注入脚本报错。

### 一键回归

```bash
python tools/run_checks.py
```

依次跑（当前 **48 项**）：静态检查（`index.html` 结构/内联 JS 语法、`backend/*.py` 语法、
保密自查、版本号一致）→ `test_syncbar.mjs` / `test_syncmerge.mjs` / `test_dash_ssh.mjs` / `test_bench_stream.mjs` →
LLM 提速/降级 → 跑分（评分 / 分段执行器 / 页面防缓存 / 浏览器端到端 / 趋势）→ 安全 R8/R9 + R6/R7/R10 → 弹窗草稿 → 本地项目 → 手机访问 →
监控连接池 → AI 接入全套（后端、UI、预检勾选、备份恢复、本地免令牌）。
最后汇总通过数。**改完代码先跑它，再谈打包。**

> 跑分的几项（含 `test_bench_browser.py`）v1.4.37 起**默认走假服务器**，不会 SSH 到用户的机器上压测。
> 全量里 `test_bench_browser.py` 会启无头 Chrome，偶发超时（多为前一次被强杀留下的孤儿 Chrome）。
> 遇到时**按 PID 确认 `*headless*` 再清**，别按镜像名杀 —— 用户自己的 Chrome 也在跑。
> 单独重跑该项确认即可，不必因此否定本次改动。

> 其中「`</style>` 之后没有裸 CSS 泄漏」这条是专门盯 §7 那个历史事故的：
> 把 `</style>` 之后的 `<script>` 内容剔掉后，若还残留 `.类名{ 声明 }` 形状的文本即判失败。

### 前端逻辑

`tools/test_syncbar.mjs` —— 从 `index.html` **抽真实函数**执行，不写副本，
避免"测试通过但线上不对"。（新写前端自测请沿用这个做法。）

### 真机

`python tools/test_cron_realmachine.py` —— 连真机跑 cron 全链路，
用 `/tmp` 探针文件走写入分支，**不碰真实 crontab**。

跑分：`python tools/bench_wsl_e2e.py` 在本机 WSL 里验证远端脚本（预检、gzip 粗测、timeout 进程组、
取消后杀干净 + 删测试目录），`python tools/bench_agents_wsl_e2e.py` 验证暂停 / 恢复常驻助手，都不碰真机器。真机器上跑分（`test_bench_browser.py --real`）会占用对方
CPU / 磁盘，**必须用户点头**。

---

## 9. 数据落在哪

| 内容 | 位置 |
|---|---|
| 服务器 / 项目 / Agent / 资产 / LLM 配置 / AI 接入配置 / 手机访问配置 | `config.json`（运行时为 `%APPDATA%/Personal AI Dev Center/config.json`） |
| 同步结果 | `backend/data/latest.json`（运行时在 APPDATA 下） |
| 知识库 | `%APPDATA%/Personal AI Dev Center/knowledge/<分类>/<id>.md` |
| AI 预检草案 | `%APPDATA%/Personal AI Dev Center/ai_pending.json`（check 生成、commit 后删除） |
| 跑分结果 | 数据目录下 `benchmarks/<服务器id>_<时间>.json`（跑的过程中每段原地覆盖） |
| 暂停了还没确认恢复的常驻助手 | 数据目录下 `bench_agents_paused.json`（正常跑完是空的；面板启动时据此自动去恢复） |
| 配置备份 | `%APPDATA%/Personal AI Dev Center/backups/config_YYYYMMDD_HHMMSS_微秒.json`（保留 10 份） |
| 前端偏好（主题、当前页面、分组折叠等） | 浏览器 localStorage |
| AI 协作者的项目记忆 | `.workbuddy/memory/`（**在版本控制里，见 §1**） |

**项目文件同步是手动触发的**（`/api/sync`、`/api/sync/{id}`、CLI）。
「定时同步」走 `scheduler.py`，由前端「定时同步」页管理，只对远端一级 `*.md` 做
解析 + LLM 分析写 `latest.json`，**不下载文件、不进子目录**。
文件下载必须走 `POST /api/sync-download/{id}`（可 `all=true` 全量、SSE 进度、可取消）。

---

## 9.5 三把"钥匙"与安全边界（别混用）

| 凭证 | 字段 | 方向 | 用途 |
|---|---|---|---|
| 云端大模型 API Key | `llm_configs[].api_key` | **面板 → 商汤/OpenAI** | 面板花钱调 AI 做项目分析 |
| AI 接入令牌 | `ai_bridge.token` | **外部 AI → 面板** | 远程访问下授权 AI 写项目 |
| 手机访问令牌 | `remote_access.token` | **手机 → 面板全部 `/api/*`** | Tailscale/局域网访问门禁 |

**方向相反，绝不能互换**：把大模型 API Key 塞进 AI 接入话术 = 把花钱凭证交出去，
而且面板无法用它验证来访者。**本地桌面端三者都不需要** —— 面板只绑 127.0.0.1，
AI 直接调 `/api/ai/check-projects` 即可（v1.4.36 起免令牌、免启用开关）。

AI Bridge 写接口的判断链（`_ai_bridge_guard` → `_ai_token_ok` → `_ai_local_mode`）：
- 本地（无手机令牌）→ 放行
- 远程 → 必须有 `X-AI-Token` 且 `ai_bridge.enabled`；配置接口 `/api/ai/config`、
  草案 `/api/ai/pending`、确认 `/api/ai/commit` 走面板自己的令牌，不锁 AI 令牌

⚠️ **不要把 8765 直接端口转发到公网** —— 令牌挡不住暴力枚举以外的一切，Tailscale 才安全。

## 10. 版本号纪律

版本号只有**两个**地方需要改，且必须一致：

1. `package.json` → `version`
   （Electron 读它做 app 版本；经 `DEV_CENTER_APP_VERSION` 环境变量注入后端；
   同时决定 portable 产物名）
2. `index.html` → `const APP_VERSION = 'x.y.z'`（界面左下角显示的那行）

> 后端**没有**硬编码版本号：`common_paths.py` 优先读 `DEV_CENTER_APP_VERSION`，
> 回退读 `package.json`，再回退 `1.0.0`。

改完两端后再走 §5 的构建流程，并用 `verify_build.py` 确认产物里的版本号一致。

---

## 11. 当前状态速览

- 版本：**1.4.39**（`package.json` 与 `index.html` 的 `APP_VERSION` 必须一致）
- 安全加固 R1–R10 **全部完成**（后端绑 127.0.0.1、流式上传、命令注入防护、
  取消机制、PyInstaller 内置后端、原子写配置、知识库 XSS 消毒、子进程树清理…），
  详见 `docs/system-review.md`。
- v1.4.23：① 「内容更新时间」改用同步自动探测的 `content_updated_at`（远端最新文件 mtime，
  过滤规则同下载），不再依赖没人写的 md「最后更新」行；② 远端「问题」不再混进功能清单
  （走独立 `_issues`，详情弹窗单独成段），并清洗了历史污染的 292 条；③ 首页项目行加
  「待办 done/total」「问题 N」徽标；④ 修 `remote_path` 以 `~` 开头时不被展开的 bug
  （曾导致 2 个项目同步读不到任何内容、`remote_mtime` 变 1970）。
- v1.4.24：同步提速三件套 —— ① LLM 调用加**硬超时**（`ThreadPoolExecutor` +
  `future.result(timeout)`；`requests` 的 timeout 在代理环境下拦不住挂起，实测单项目卡过
  4669s）；② **增量跳过**（md 内容指纹 + `provider|model|base_url` 签名都没变 → 直接复用
  上次结果，一个请求都不发，`llm_status='reused'`）；③ **失败熔断**（一次同步内连续失败
  `LLM_BREAKER_THRESHOLD` 次后本轮不再请求，`skipped_breaker`）。
  另：LLM 配置表单加provider 预设下拉（OpenAI / DeepSeek / 智谱 / Kimi / 硅基流动 /
  商汤 / Claude / 通义 / 自定义），前端把英文 `llm_status` 翻译成人话。
- v1.4.25：① **429 限流不等于 provider 故障** —— 商汤对大项目（29k token）直接
  `HTTP 429 tpm/rpm limit`，熔断原先只看 `status`，一轮限流把 13 个健康项目全跳过了。
  现在 `_call_openai` 遇 429 自动退避重试（`LLM_RATE_LIMIT_RETRIES`/`BACKOFF`），
  `_update_llm_breaker` 增加 `error` 参数，429 不计入熔断；另加项目间节流
  `LLM_PROJECT_SPACING=8s`（`reused` 不等）。② 修`sync_all` 的 `project_entry`
  漏传 `llm_error`（`sync_single` 一直有）→ 失败原因被吞，只剩光秃秃的 `api_failed`。
  ③ **下载分批**（`DL_BATCH_SIZE=600`/`DL_BATCH_GAP=0.5`）：一次性把 9 万文件塞给单个 tar
  会让 SSH 连跑几十分钟、界面只显示「(0 / 95728)」看着像卡死，且一批挂掉全盘皆输。
  现改为每批独立 tar，进度浮窗显示「已传/总量 + 第 N/M 批 + 速率」，每批结束追加一条
  成功信息到日志区。实测 772 文件 / 307MB 分 52 批 91s、3495KB/s、0 失败。
- v1.4.26：**VPS 跑分 / 采购评估模块**（为黑五采购准备）。① `backend/bench.py` 三档采集 ——
  `quick`（零依赖 ~15 秒，/proc + dd + socket）/ `standard`（YABS 全套 ~10 分钟）/
  `full`（+ NextTrace 路由 + IP 质量 + 流媒体解锁）；**低优先级模式**用
  `nice -n 19` + `ionice -c 3` 包裹（会被子进程继承，fio/sysbench 全自动降权），
  且自动跳过 iperf3（nice 管不住带宽）。② `backend/bench_score.py` 评分引擎，维度权重参考
  VPSBenchmarks 官方 v2026.04（CPU 30 / 磁盘 25 / 网络 20 / 内存 15 / 稳定性 10），
  阈值可在 `config.json.bench_thresholds` 配置。③ 前端：服务器详情卡「跑分」按钮 +
  侧边栏「跑分评估」对比视图。④ `tools/local_speedtest.py` **本地侧**测速
  （你 → VPS 的真实延迟，带代理/TUN 检测）。
  ⚠️ **服务器侧延迟 ≠ 用户侧延迟**，采购决策要看后者。
- v1.4.27–1.4.28：**主机监控**增强（历史曲线、多曲线 CPU/内存/磁盘）、**远程 Cron 读写**
  (`backend/cron_manager.py`，备份→校验→回写→读回验证→失败回滚)、**定时同步调度**。
- v1.4.29：**本地项目字段独立化** —— 隐藏远程路径/网页链接，显示本地文件夹 / EXE 启动路径 /
  BAT 启动路径；**界面状态持久化**（当前页面、服务器分组折叠）存 localStorage。
- v1.4.30：**手机访问第一阶段** —— 响应式抽屉导航、PWA manifest、Tailscale 方案、
  `remote_access` 独立令牌层（绑 0.0.0.0 + 全局 `/api/*` 校验）、下载浮窗 EMA 速率、
  目录选择框从当前路径打开。详见 `docs/mobile-access.md`。
- v1.4.31：**监控提速** —— SSH 连接池（per-server 长连接复用 + 失效重建）、
  10 次串行 exec 合并为单命令 marker 分段、`/api/monitor-all` 并行接口、仪表盘单请求刷新。
- v1.4.32：仪表盘监控卡（环形/列表两种视图）加 **SSH 快捷按钮**（阻止冒泡）。
- v1.4.33：**修正 CPU 采集口径** —— `/proc/stat` 取 `parts[1:9]`，iowait/steal 单列且
  不计入 CPU 忙碌（`cpu_percent = 100 - idle - iowait - steal`），新增
  `iowait_percent` / `steal_percent` 在详情弹窗展示。
- v1.4.34：**AI Bridge** —— 外部 AI 扫本地目录自动登记项目。独立 `ai_bridge` 令牌、
  `POST /api/ai/ingest-projects` 按 `id`/`local_path` 幂等 upsert、只写不删、目录白名单、
  来源标记 `agent="ai"`。方向是**外部 AI 调面板**（不是面板调 AI），不绑厂商、不要 API Key。
  附 Skill：`skills/devcenter-project-sync/SKILL.md`（仓库 + 用户级副本）。
- v1.4.35：**预检勾选确认 + 配置备份恢复** —— `POST /api/ai/check-projects`（dry-run，
  四类判断 `new`/`already`/`server_copy`/`out_of_whitelist`）落草案 `ai_pending.json`；
  面板「Agent 中心 → 接入预检」勾选后 `POST /api/ai/commit` 才写入。
  **服务器副本**（已接入服务器、只是下载到本地开发）判为 `server_copy`，只补空的本地字段、
  打 `ai_local_copy_at`，**不改 agent/server/remote_path、不新建重复项**。
  每次写入前自动备份 `config.json`（保留 10 份），提供列表/差异预览/恢复（恢复前再备一次）。
- v1.4.36：**本地直连免令牌** —— `_ai_local_mode()` 读 `_REMOTE_STATE["token"]`，
  空（面板只绑 127.0.0.1）时 AI 写接口直接放行；只有开了手机/Tailscale 远程访问才要
  `X-AI-Token`。本地 AI 接入卡**不渲染令牌框和启用开关**，话术不含令牌/API Key，
  地址跟随 `location.origin`。详见 `docs/ai-bridge.md`。
- v1.4.37：**跑分改成「预检 + 分段」，硬件不够的机器也能跑完**（起因：小内存机跑不完整套 YABS）。
  ① **预检**（架构 / 核数 / MemAvailable / swap / 测试目录剩余 / bash·curl·wget·timeout·gzip）后按门槛排段：
  Geekbench 要可用内存 ≥1536MB 且 x86_64/aarch64；fio 要剩 ≥3GB（ARM 1.5GB）、≥256MB 内存、不在 tmpfs；
  低优先级**三档都不跑 iperf3**（以前 full+低优先级仍会跑，和文档不一致）。门槛可用 `config.json.bench_preflight`
  覆盖；跳过写原因、不算失败。② **分段执行**：基础体检 → YABS 按 `-i -g` / `-f -g -n` / `-f -i -n` 拆成
  fio / iperf3 / Geekbench 三段，各自 `-w` 出 JSON 再合并（ip_info 只查一次）；每段结束 `checkpoint_cb` 原地存盘；
  `status` = complete / partial / cancelled，一段都没测到才报错。standard 也先跑基础体检。
  ③ **真取消**：远端命令包成 `sh -c 'echo $$ > W/.pid; exec "$@"'` + `timeout -k 15 T`（timeout 自建进程组），
  结束 / 取消时校验 `/proc/PID/cmdline` 含测试目录后 TERM→KILL 整组并删测试目录。测试目录 `/var/tmp` → `~` → `/tmp`
  且跳过内存盘（以前直接用 `/tmp`）；超过 6 小时的残留目录下次预检时清掉。
  ④ 跑分线程**不随 SSE 断开而停**（关弹窗照跑）；同一台再跑回 409；history 带 `running`，文件停在 running 又没有
  线程在跑 → `interrupted`；前端「正在后台跑分」面板可取消。趋势图不收已取消 / 中断的记录。
  ⑤ quick 加 **CPU 粗测**（gzip -6 压 18.9MB：单核 3 次中位数 + 全核 N 份并发），刻度按「GB6 单核 ≈ 51 × 粗测单核」
  换算、**未用服务器校准**（±25%）；有 Geekbench 时只参考（权重 0），只靠粗测的维度 `provisional`、可信度算一半。
  ⑥ 对比页改用 `merge_runs`：每个维度取最近一次真测到的数据（quick 不再盖掉 Geekbench / fio），行带 `dim_sources`，
  前端悬停显示来源、粗测加「≈」。⑦ 小修：延迟优先国内组（以前被 iperf3 到欧美节点的延迟覆盖）、YABS `"x": ]`
  空数组修复、wget 测速分支修好、测速目标「apple」其实是 tele2 已改名、steal 采样窗口覆盖 CPU 测试、
  结果文件名带毫秒防同秒覆盖、`test_bench_score.py` 的 steal 检查以前没计入总数。
  ⑧ 测试：新增 `test_bench_runner.py`（假 SSH）/ `bench_fake_ssh.py` / `bench_wsl_e2e.py`（WSL 真 Linux，手动）；
  `test_bench_browser.py` 默认不再 SSH 到真机器。用户文档见 `docs/bench-guide.md`。
- v1.4.38：**标准 / 完整档跑分前暂停常驻 AI 助手（OpenClaw / Hermes），跑完自动恢复**（起因：用户几台服务器上常驻着
  它们接 QQ，占掉的内存让 Geekbench 过不了 1536MB 门槛）。新文件 `backend/bench_agents.py`。
  ① **检测**（只读）：`systemctl [--user] show '*.service'` 一次拿全，单元名有 openclaw / clawdbot / moltbot /
  hermes-gateway / hermes-agent，或名字看不出来但 ExecStart 同时有 openclaw|hermes 和 gateway；容器按名字 / 镜像
  （`docker inspect` 看 `--rm` 和 swarm / k8s 标签）；进程按命令行匹配后只回传 cgroup（**命令行不回传**），
  据此认出其他账号的用户服务（root / 免密 sudo 时 `runuser` 去停）、tmux / nohup / pm2 里的（只报告）。
  ② **暂停**：先写 `~/.devcenter_agents_resume.sh` + `~/.devcenter_agents_paused`（TOKEN / AT / `T=scope|uid|user|name|sudo`），
  再起 `setsid nohup sh -c "sleep 期限; sh 恢复脚本 令牌"` 保险进程（标准 75 / 完整 120 分钟），然后逐个
  `systemctl stop` / `docker stop`；停之前查 `Transient=yes`（不停）和在跑的 `RequiredBy / RequisiteOf / BoundBy /
  ConsistsOf`（不停，写明是谁）；每停一个看一眼记录里有没有 `RESUMING`（重连恢复时两边撞车 → 停手并拉回刚停的）；
  停完等 2 秒再读 MemAvailable（WSL 新内核把释放的页先攒在 per-CPU 列表里，立刻读会少算）。
  ③ **恢复**：先写 `RESUMING`、撤保险进程，倒序 start，3 秒后看状态，没起来的 `reset-failed` 再试一次，
  输出 `WAS=`（恢复前已在跑 = 途中被守护程序拉起来过，结果里提示成绩可能受影响）和 `RESUMED=`。
  ④ 流程：`run_benchmark(pause_agents=)` 在预检**之前**暂停（预检看到腾出来的内存）、`_kill_and_clean` **之后**恢复，
  成功 / 失败 / 取消都恢复，SSH 断了重连；上次没恢复的开头先恢复，恢复不了这次不暂停（免得冲掉旧记录）；
  快速体检只检测。结果 `agents`：detected / others（原因）/ paused / resumed / mem_before_mb / mem_after_mb /
  pending / error / resume_error / resume_note，**不带账号名 / uid / 进程号**。
  ⑤ 台账 `bench_agents_paused.json`：进度事件 `agents.pending=True` 记一笔、`False` 划掉；history 返回 `agents_pending`
  （正在跑时不返回）；新路由 `POST /api/bench/{id}/agents/resume`（「现在恢复」，跑分中 409）；`python backend/app.py`
  启动时台账非空就后台去恢复（测试里 import app 不会触发）。
  ⑥ 前端：勾选框默认开（localStorage `dc-bench-pause-agents`），quick 下变淡；进度和结果里「常驻 AI 助手」一块；
  弹窗顶上「还没确认恢复」提示 + 「现在恢复」；取消后的 40 秒兜底改成**收到后端消息（含心跳）就重新计时**，
  取消中也显示「恢复常驻助手…」。
  ⑦ 测试：`test_bench_runner.py` 86 → 141 项（假 SSH 加 `FakeHost`：状态跟着服务器走、重连还在）；
  新增 `bench_agents_wsl_e2e.py`（WSL 真 systemd + Docker Desktop，73 项，手动）；`bench_fake_ssh.py --serve`
  多两台演示机（带常驻助手 / 恢复失败一次）。新增 1 条路由（64 条）。
- v1.4.39：**页面不再用缓存里的旧版；跑分进度断线不再误报「连接失败」，后台跑完自动出结果**。起因：
  一、12-12 换成 v1.4.38 后，窗口一直显示 v1.4.37 的页面（重启后日志里一条 `GET /` 都没有：`/` 原来只带 ETag /
  Last-Modified、没有 Cache-Control，Chromium 按启发式保质期直接用了缓存），「暂停常驻助手」勾选框根本没出现；
  二、12-13 跑完整档途中电脑进了待机，弹窗报「连接失败：network error」，其实后端线程照常跑完存盘了。
  ① **页面防缓存**：`/` 和 `/manifest.webmanifest` 回 `Cache-Control: no-cache`（保留 ETag）；Electron 改成
  `loadURL(BACKEND_URL, { extraHeaders: 'pragma: no-cache\n' })` —— 升级前缓存的旧页面没有 no-cache 头，
  靠请求头绕过（Chromium 见到这个请求头就不用缓存）。Electron 33 实测：不带头第二次加载不回源；带头、或响应带
  no-cache 都回源。Starlette 0.38 的 FileResponse 不回 304，每次整页 200，本机无所谓。
  **以后换包后新功能没出现，先查日志里启动后有没有 `GET /`。**
  ② **断线 ≠ 连接失败**：`benchStreamSSE` 里 `reader.read()` 中途被拒（不是 AbortError）走 `onEnd(err)`；
  fetch 一开始就失败、非 200（含 409）、前端处理事件时抛错，仍走 `onError`。弹窗的 `onEnd` 提示「进度显示断了……
  跑完自动保存」，转「正在后台跑分」（`_benchState.bgLost` 换提示文字），记下开跑时刻 `bgSince`。
  ③ **后台跑完直接出结果**：`benchShowBg` 看到不再 running，就拿 history 第一条（`saved_at >= 开跑 - 60 秒`，
  免得拿旧结果冒充），经 `benchHistToDone` 转成 done 的形状交给 `benchRenderResult`；没存下新结果就回落到
  「结果见下方历史」。history 每条多带 `preflight` / `notes` / `agents`，分段多带 `elapsed_sec`（done 事件本来
  就发给前端，不算多暴露）。`benchLoadHistory` 拉取失败时，后台在跑就 10 秒后重试。
  ④ **批量跑分**：`benchRunOnce` 断线后用 `benchWaitBg` 每 5 秒问一次 history，等这台跑完拿结果（最多 45 分钟），
  不再算失败，也不会和下一台同时跑；跑完没存下结果报「后台那次跑分结束了，但没有存下结果」。
  ⑤ 测试：新增 `test_bench_stream.mjs`（33 项，从 index.html 抽真实函数；去掉修复会失败）、
  `test_page_cache.py`（14 项）；run_checks 30 → 32 项。假面板里真切断进度流看过：转后台、跑完自动出结果。
- v1.4.40：**L1 本地内容扫描** —— 面板直接读本地项目目录的 `PROGRESS.md / TODO.md / ISSUES.md / README.md`
  （复用 `sync.py` parser），把进度/待办/更新时间写回 config；只写非空、**不碰 features**（历史 292 条脏数据教训）、
  写前自动备份。新文件 `backend/local_scan.py`、`POST /api/local-scan`，「定时同步」页加扫描按钮。
- v1.4.41：**L2 AI 上报扩展** —— 外部 AI 扫盘登记项目时可顺带上报 `progress/todos/features/lastUpdate`，
  仍走预检→勾选→commit，不让 AI 直接写。新文件 `backend/ai_content.py`（纯函数规范化，接受 `["登录"]` / `"60%"` 等自由写法）；
  **features 仅当项目未手填（当前为空）时接受，绝不覆盖**；服务器副本跳过内容字段；来源标记 `ai_content_at`
  与 L1 的 `local_scanned_at` 区分。预检结果带 `l2` 摘要，面板勾选时能看到会附带写入什么。详见 `docs/ai-bridge.md`。
- v1.4.42：**可解释状态** —— 监控卡不只报数字，还说清「为什么是这个数 / 要不要管」。
  新文件 `backend/explain.py`（纯函数规则层，输出 `level/title/why/advice/basis/findings`），
  从已有 `/proc/meminfo` 顺手解析 `swap_used_mb`（零额外 SSH 开销），用于**内存消歧**：
  内存高但 swap 没动 = 缓存占用（info），swap 动了才是真紧张；iowait/steal 单列解释、
  磁盘按 history 估增速预测何时满、采集失败标「联系不上」。单台与批量监控接口都下发 `explain`。
  前端环形卡/列表行加一行摘要（`.explain-chip`，颜色走 CSS 变量适配浅色主题），详情弹窗摊开每条 finding 的
  why/advice/basis。灵感来自 myvps.litneo.com 的 `why()`/`basis`，但剥掉拟人化外壳。
- v1.4.43：**可解释状态文案分层** —— 真机截图暴露"三台 swap 占用的卡都写内存紧张、看不出严重程度"。
  内存规则改为按区间 + swap 趋势分层：≥95% 或 swap 正在涨且 ≥85% 为 bad「内存紧张」；
  ≥90% 为 warn「内存紧张」；75~90% 且 swap 没涨为 warn「内存偏高」；60~75% 且 swap 没涨为 info「内存看着高」，
  并点明"swap 是历史换出的页"。三档标题/why 句式互不相同。前端级别词加 currentColor 边框徽章，与结论词分开。
  `tools/test_explain.py` 47 项，新增分层断言守住"低档不叫内存紧张"。详见 `docs/explain-status.md`。
- v1.4.44：**端口占用不再误报「已在运行」** —— 真机踩坑：Claude 为「流量小网页」起了
  `python -m http.server 8765`，旧 `isAnotherInstanceRunning()` 把任何占 8765 的进程都当本面板，
  弹「已在运行」后退出，用户看不到窗口。修复：`main.js` 用 `listenersOn()`+`tasklist` 核对进程镜像名，
  **只认本程序（`Personal AI Dev Center.exe` / `devcenter-backend.exe`）占 8765 才算已有实例**；
  别的程序占用则 `pickPort()` 顺延到 8766… 并 `applyPort()` 刷新 URL/健康检查/标题（标题标出实际端口）。
  后端 `app.py` 支持 `DEV_CENTER_PORT` 环境变量（默认 8765，非法值回落），CORS 放行动态端口。
  `verify_build.py` 改用随机空闲端口探测，避开 8765 冲突。新测试 `tools/test_port_fallback.py`（24 项）。
- v1.4.45：**阈值告警** —— 扩展侧栏「告警」区，把持续超阈值的监控异常和到期/久未更新并列。
  新文件 `backend/alert.py`（纯函数 `evaluate_alerts()`，复用 `explain.py` 的 findings，不另立阈值）：
  bad 连续 2 次、warn 连续 3 次才触发，info 不告警；带 `since`/`duration_min`/`basis`，恢复进 `recovered`。
  `app.py` 维护 `_ALERT_SAMPLES` 采样窗口，状态持久化到 `data/alerts.json`（跟随 config 目录，重启不归零）；
  `GET /api/alerts` 只读，`/api/monitor-all` 附带 `alerts` 随 10 秒轮询更新侧栏。前端 `computeAlerts()` 合并三类，
  `updateSidebarAlerts()` 局部更新不打断弹窗。新测试 `tools/test_alerts.py`（33 项）。详见 `docs/alerts.md`。
- v1.4.46：**手机访问小收尾** —— 新只读接口 `GET /api/access-info` 返回实际端口 + 本机候选 IP
  （Tailscale `100.64.0.0/10` 优先、局域网次之），拼出手机可点开/复制的 URL；端口回退时明确提示用实际端口。
  「关于 → 手机访问」卡异步填充地址区块；令牌浮层加「令牌可能已更换 / 清除本机令牌重输」入口
  （桌面改令牌后手机不用再清站点数据）。新测试 `tools/test_access_info.py`（34 项）。
- v1.4.47：**卡片悬停选择特效统一** —— 把首页服务器状态卡 `.dash-mon-card:hover` 的「上浮 2px + 强调色描边 + 阴影」
  推广到各页卡片（`.server-card` / `.project-card` / `.domain-card` / `.agent-card` / `.kb-card` / `.kb-doc`），
  首页列表行 `.dash-mon-row:hover` 同步上浮；统一规则置于第二个 `<style>` 末尾，确保覆盖旧 hover。
  新测试 `tools/test_card_hover.py`（22 项，含逗号分组选择器解析）。
- v1.4.48：**四项新功能**：
  ① **历史落盘 + 按天回看** —— 监控历史（`_MONITOR_HISTORY` 60 点）与每日峰值汇总（CPU/内存/磁盘/swap 最大值 + 采样次数）
  落盘到 `<配置目录>/history/monitor-history.json`（保留 14 天），重启/重开面板后趋势图与汇总能接上；告警新触发 / 恢复
  写事件流水 `alert-events.json`（最近 500 条）。新接口 `GET /api/alerts/history?days=7`；顶栏「历史」按钮弹窗按天列出
  事件与各服务器峰值（`openHistoryModal` / `alertHistoryHTML`）。新测试 `tools/test_history.py`（32 项）。
  ② **Web SFTP 文件管理** —— 服务器详情新增「文件管理」按钮（`openSftp`）：浏览 / 预览文本 / 下载 / 上传 / 新建目录 /
  重命名 / 删除。后端 `backend/sftp_ops.py` 做路径护栏：只允许「SSH 家目录 + 该项目 `remote_path` + 可选 `sftp_roots`」，
  软链解析后仍须在根内，删除/重命名不能动根目录，上传走临时文件原子改名（临时文件前缀 `.dc-upload-`，列表隐藏）。
  路由在 `/api/sftp/{server_id}/*`（受 remote_access 令牌守卫），复用监控连接池的 SSH 长连接另开 SFTP 通道。
  上传用原始字节流（`?path=&name=`），不依赖 `python-multipart`。新测试 `tools/test_sftp_web.py`（65 项，假 SFTP）。
  ③ **全局搜索（Ctrl+K）** —— 顶栏搜索按钮 / `Ctrl+K` 弹浮层，检索服务器、项目、域名、资产、Agent、知识库文档
  （异步拉 `/api/kb/docs` 并入）与页面/操作入口；上下键选择、回车跳转、Esc 关闭（不误关底层弹窗）。
  纯函数 `filterSearchItems()` 可从 `index.html` 抽出测试。新测试 `tools/test_global_search.mjs`（35 项）。
  ④ **应用图标 + 系统托盘** —— `package.json` 的 `build.win.icon` 由 `null` 改为 `electron/icon.ico`（不再用默认 Electron
  图标），`BrowserWindow` 带 `icon`；新增 `Tray`（单击切换显示/隐藏、右键菜单显示主窗口/隐藏到托盘/退出、退出时销毁），
  窗口菜单加「最小化到托盘」，`second-instance` 复用 `showMainWindow()`。新测试 `tools/test_icon_tray.py`（19 项）。
  合计 `run_checks.py` 45 项检查（新增 `tools/test_v148_ui.py` 无头 Chrome 烟测）；版本 1.4.48。
- v1.4.49：**新 Logo（B 紫绿双环）** —— `electron/icon.png`（1024 透明圆角）与 `electron/icon.ico`
  （16/24/32/48/64/128/256 七档，32bpp，PNG-in-ICO）换成手绘矢量图标：紫绿双色 ∞ 环 + 中心菱形镂空 +
  立体侧壁/受光/高光 + 深色玻璃圆角底；`BUILD` 托盘/窗口/安装包图标随之更新。自绘源码在
  `designkit-artifacts/round3/`（已 gitignore，不随仓库提交）。界面左上角 `.logo-mark` 本版未换。
- v1.4.50：**告警外发通知** —— 告警「触发 / 恢复」状态迁移时推送到企业微信 / 钉钉（可选加签 secret）/
  飞书群机器人或自定义 Webhook。新模块 `backend/alert_notify.py`（`normalize_config` / `validate_config` /
  `format_message` / `build_request` / `dispatch_events`（可注入 sender）/ `send_test`）；配置存
  `config.json["alert_notify"]`（enabled / notify_recovered / min_level warn|bad / cooldown_sec 0..86400 /
  最多 10 个渠道），冷却台账 + 最近 50 条发送记录存 `<配置目录>/alert-notify-state.json`（不记完整 URL）。
  `_evaluate_alerts` 尾部调 `_dispatch_alert_notifications(trans_events)`（后台 daemon 线程，失败/异常全吞，
  不影响监控主流程）；仅 `ok_any` 才登记冷却。接口 `GET/POST /api/alerts/notify`、
  `POST /api/alerts/notify/test`（传 channel 测单个，不传测已保存启用渠道）。前端顶栏新增铃铛按钮 →
  `openAlertNotifyModal()`（开关/等级/冷却/渠道增删改/单测/测全部/保存/最近发送记录）。新测试
  `tools/test_alert_notify.py`（92 项）+ `tools/test_alert_notify_ui.py`（14 项，Chrome 无头），`run_checks.py` 47 项。
- v1.4.51：**补齐智能过滤清单** —— `backend/sync.py` 的 `DEFAULT_SYNC_IGNORE` 新增
  `.next` / `.nuxt` / `.svelte-kit` / `.turbo` / `.parcel-cache` / `.angular` / `target` / `.gradle` /
  `coverage` / `.nyc_output` / `.pytest_cache` / `.mypy_cache` / `.ruff_cache` / `.tox` / `.nox` /
  `.hypothesis` / `.eggs` / `.cache` / `__MACOSX`。**只影响「智能过滤（推荐）」**；「全部文件」走
  `sync_all=True` 本就不经过任何过滤（`_sftp_stat_tree` / `_remote_stat_tree_fast` / `_local_stat_tree` 均判 `not sync_all`）。
  `dist` / `build` / `out` 名字太通用（可能误伤真源码目录）**仍不列入**。新测试 `tools/test_sync_ignore.py`（48 项：
  清单成员 / `_should_ignore` / 假 SFTP / `find` 命令带 `-prune` / 本地扫描 / 全量不过滤），`run_checks.py` 48 项。
- 参考数据：15 个项目全量重算一次约 12.7 万 input + 3 万 output token（`$0.15/$0.6`
  档位约 ¥0.27），工具 `tools/estimate_llm_tokens.py`。
- 未做（用户未要求）：Web SSH 终端（现有「SSH」按钮只是调本机 ssh.exe 开终端，不是浏览器内终端）、
  手机访问第二阶段、GitHub Release 自动发版。
  GitHub push / Release 需用户明确指令（默认只本地 commit）。
- 待办与历史：见 `.workbuddy/memory/` 下的日记与 `MEMORY.md`。
