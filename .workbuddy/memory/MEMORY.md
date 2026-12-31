# Personal AI Dev Center — 项目长期记忆

## 定位
本地「多服务器/多项目管理面板」：Electron 33 + FastAPI(127.0.0.1:8765) + 纯静态 SPA(index.html，无构建) + Paramiko SSH 同步 + 可选 LLM(商汤 SenseNova)。owner=千问老大(qw_20)，2026-07-26 由 WorkBuddy 接手。

## ⚠️ 本目录入库且仓库 public → 禁写真实基础设施信息
`.workbuddy/memory/*.md` 被 git 跟踪，远程仓库是 **public**。**严禁**写真实 IP / SSH 用户名 / 私钥路径 / API Key / 密码；服务器用别名（「腾讯云_上海」），IP 一律掩码 `47.xx.xx.xx`。
2026-09-13 误推真实 IP：脱敏 + filter-branch + 强推**清不掉 GitHub 未引用对象**（旧 SHA 的 API/raw 仍可访问）；2026-09-19 靠**删库重建**才彻底解决。**同类事件直接删库重建**，别求 Support。判读懂看**具体 SHA**：脱敏**之后**的提交本该 200（是 main 祖先），只有被丢掉的旧对象必须 422/404。
扫全历史用 `git log --all -p --no-color -- .workbuddy/memory docs` 一次性拿 diff 再正则（别逐 commit 读对象，会超时）；改史前 `cp -r .git` 备份。

## 推送 / 构建
- **推送规则**：不主动推 GitHub，用户明说才推；本地 commit 照常做、做完告知。
- Electron **优先 spawn `resources/backend/devcenter-backend.exe`**（PyInstaller 自包含，免装 Python），否则回退 `python backend/app.py`。真实 `config.json` 不进包（运行时读 `%APPDATA%/Personal AI Dev Center/config.json`）。
- **换包姿势（别直接删 dist）**：**直接跑 `python tools/swap_dist.py --yes --keep 1 [--html-needle X --exe-needle Y]`**（v1.4.24 新增，一条龙：守卫 8765+进程名 → 同盘改名 `dist`→`dist_prev_<旧版>`、`dist_new`→`dist` → 清理旧包 → 自动调 `verify_build.py` **完整模式**，真启动 exe 探 `/openapi.json`，46 路由 + 6 核心路由）。app 运行时它**只检测不杀进程**，rc=3 退出。备份目录名带点号：`dist_prev_1.4.23`。
- **构建坑**：孤儿 `node.exe` 会锁 `dist/*.exe`，重建前清残留 + 关 live app；**app 运行时锁 dist/** → `build.directories.output` 临时改 `dist_new`，**完事必须还原 `dist`**。先独立命令 rm 旧 exe，再单独 `NODE_OPTIONS= npm run build`（`rm && build` 同行会被 safe-delete 拦）。
- 校验：`win-unpacked/resources/` 是未压缩真源，核对 index.html 新代码、backend exe **MD5 与 `backend/dist/` 一致**、无真实 config.json / data 泄漏。
- **本机 shell**：bash PATH 偶发整段丢失 → 一律**绝对路径**；构建命令**不接管道**；`wmic` 不存在。**`grep -o "a|b"` 的 alternation 在这台机不可靠**（管道符会被吃掉、返回假空），要 alternation 就跑多个 `grep -n <单个词>` 或用 Grep 工具 —— 曾因此差点把「已实现」误判成「未实现」去做重复劳动。
- **正常进程树（勿当残留杀）**：启动器 `Personal-AI-Dev-Center.exe` → 主 `Personal AI Dev Center.exe` → 同名 `devcenter-backend.exe` 两段（onefile 引导父 + 真实后端 LISTENING 8765）。

## 启动/退出硬约束（便携版）
- **绝不**启动时按镜像名 `taskkill`：便携版进程树＝启动器(父)→主(子)，按启动器名 `/T` 会顺树杀回自身（自杀根因，已踩）。只**检测**：`netstat -ano | findstr ":8765"` + `tasklist` → `showErrorBox('已在运行')` → `app.quit()`，清进程交使用者。
- 退出清理：`killBackend()` 同步 `taskkill /PID <pid> /T /F` 杀自己 spawn 的后端树，挂 `before-quit`/`quit`/`exit` 三处兜底。只杀自己 spawn 的子进程。

## 前端硬约束
- **弹窗模型**：正文取自 `state.modal.body`(HTML 字符串)，`render()` 整页重绘。① 弹窗 HTML 必须**同步写回** `state.modal.body`；② `render()` 必须按 `editMode.type` **分派**，`renderEditModal()` 只认 server/project、其它 type 直接 return —— 历史事故：它曾无条件被调，`type='asset'` 掉进 else，资产弹窗变「新增项目」且**输入全丢**（2026-09-19 用户报）；③ 后台 `fetchAPIData()` 在 `state.modal` 非空时**跳过 render**。`_formDraft` 草稿（input/change 按 `name` 快照 + 重绘后回填）兜底。回归 `tools/test_asset_modal.py`。
- `escapeHtml` 把 `'`→`&#39;`，onclick 里被解析回 `'` 会截断 JS → 文本参数**不要**塞 onclick；lucide 图标由 `createIcons()` 替换 `<i data-lucide>`，覆写 `innerHTML` 会让图标消失 → 只改内部 `<span>` 文字。
- 加 CSS 必须在 `<style>...</style>` **之内**（曾插到外面被当正文渲染，整页走形）；UI 异常先 `grep -c` 查 style 配平。
- 首页同步状态条已按要求**不再展示**（`viewDashboard()` 不调 `renderLastSyncBar`），但 `fetchAPIData()` 仍写 `state.lastSync`，「定时同步」页形态不变。改首页别动管理页。

## 关键业务约束
- `config.json` = 服务器/项目 source of truth；`backend/data/latest.json` = 同步结果。同步**手动触发**，无自动调度；`sync_all` 绕过全部过滤。
- **⚠️ 「定时同步」≠「下载文件」**（两个常被混淆的概念）：`scheduler.run_schedule()` 只调 `sync_all/sync_single`，它们对每个项目**只跑 `find <remote_path> -maxdepth 1 -name '*.md'`** → 解析 TODO/进度/问题 + LLM 分析 → 写 `latest.json` 喂首页卡片与预警；**子目录一个都不进、不产生任何本地文件、也从不写项目的 `lastUpdate`**。文件下载必须**手动**触发 `POST /api/sync-download/{id}`（`all=true` 才不过滤），跑在 daemon 线程 + SSE 推进度，可取消，**不占 `_write_lock`**，流式解包不随包大小吃内存。默认过滤 `DEFAULT_SYNC_IGNORE`(含 .git/node_modules/venv) + `_EXT`(.csv/.log/.pyc/.exe/.zip…) 能砍掉 90%+ 量级。
- **cron**：`backend/cron_manager.py` 持一个已连接 SSHClient；写回护栏＝备份→校验→回写→读回验证→失败回滚。⚠️ `_spool_users` 必须用 `id -u` 复核（Debian `/var/spool/cron` 只有 crontabs/atjobs/atspool，直接 `ls` 会造出假用户），且**哨兵在就必须完全信任结果（哪怕为空）**，写成「空就退回」bug 会复发。前端入口＝服务器详情卡「计划任务」(`openServerCron`)。
- **知识库**：`%APPDATA%/…/knowledge/<分类>/<id>.md`，API `/api/kb/*`；AI 可写(`author:"ai"`)，但**绝不自动灌**，经用户点头才写。
- **资产**：四类存 `config.json.assets`，跨类关联 `linked_phone_id`/`linked_email_id`（删时清悬空）；点击出 `viewAsset` 详情卡而非直接编辑。
- **主机监控**：`_MONITOR_HISTORY[server_id]` 上限 60 点，`/api/monitor/{id}` 带 `history`；v1.4.22 起 `drawMonChart()` 多曲线（CPU/内存默认开、磁盘默认关），颜色走 `cssVar()` 读 CSS 变量以适配浅色主题。
- **历史落盘 / 按天回看 + Web SFTP（v1.4.48）**：监控历史与每日峰值落 `<配置目录>/history/monitor-history.json`（保留 14 天，重启自动读回），告警触发/恢复事件写 `alert-events.json`（上限 500）；接口 `GET /api/alerts/history?days=7`（days 上限 14）。SFTP 纯逻辑在 `backend/sftp_ops.py`，接口 `/api/sftp/{server_id}/*`（受 remote_access 令牌守卫）：允许根＝SSH 家目录 + 该项目 `remote_path` + 服务器可选 `sftp_roots`，软链 realpath 后仍须在根内；上传走原始字节流 `?path=&name=`（**不依赖 python-multipart**），临时文件 `.dc-upload-` 前缀、原子改名、列表隐藏。前端 SFTP 状态在全局 `_sftp`（关闭/切页清空），`state.modal.body` 每次变更同步重写。测试 `test_sftp_web.py` 用内存假 SFTP；`test_monitor_pool.py` 已隔离临时 CONFIG_PATH，别再让测试写真实 `%APPDATA%`。
- **全局搜索 Ctrl+K（v1.4.48）**：顶栏按钮/快捷键打开 body 独立浮层（不走 `state.modal`）；`buildSearchIndex` 汇总各实体 + 异步 `/api/kb/docs`，`filterSearchItems` 纯函数打分；输入框内 Esc 需 `stopPropagation`，文档级 keydown 先看 `_gsState` 再关弹窗。
- **应用图标 + 托盘（v1.4.48）**：`build.win.icon = electron/icon.ico`；`electron/main.js` 有 `getIconPath()`、`createWindow` 带 `icon`、`createTray()`（显示主窗口/隐藏到托盘/退出）、`showMainWindow()`、`destroyTray()`；退出仍走原有 killBackend 流程。
- R1–R10 风险项**全部完成**（绑定收紧 / 流式 tar / shlex.quote / 上传取消 / 内置 exe / 原子写 / sanitize_html / 超时杀进程树 / 扫描可取消 / 取消表加锁），详见 `docs/system-review.md`。
- **LLM 同步提速三件套（v1.4.24）**：① `llm_analyzer.analyze_project` 用 `ThreadPoolExecutor` + `future.result(timeout=LLM_HARD_TIMEOUT=180)` 硬超时，`pool.shutdown(wait=False)` **不 join**（join 等于没超时）；`requests` 的 timeout 只管连接建立/两次读取间隔，对 DNS/TLS/代理下半开挂死不生效。② `sync._md_fingerprint`（md 内容 md5）+ `_llm_signature`（`provider|model|base_url`）都没变且上轮 `llm_analyzed` → 复用结果 `llm_status='reused'`，**一个请求都不发**（换模型/改 md 自动重算）。③ `_update_llm_breaker`：一次 `sync_all` 内连续 `api_failed` 达 2 → 熔断，后续 `skipped_breaker`；**`reused` 不算成功**（没发请求不能证明 provider 恢复），只有真 `analyzed` 才归零并撤销熔断。**仅 `sync_all` 熔断，`sync_single` 不熔断。**
- **LLM provider 分发（`call_llm_api`）**：`anthropic` → 原生协议；`qwen` → 阿里云百炼；**其余任意值 → OpenAI 兼容**（`base_url.rstrip('/') + '/chat/completions'`）→ 接任何付费模型后端早就支持，缺的只是 UI 入口（v1.4.24 加了 `LLM_PRESETS` 预设下拉）。⚠️ 商汤预设的 provider 必须填 `商汤科技`（与现有配置一致），否则签名变了触发一轮全量重算。
- **⚠️ 429 限流 ≠ provider 故障**（2026-10-14 真实事故）：v1.4.24 上线后第一次同步 15 个项目里 2 个 `api_failed` + 13 个 `skipped_breaker`，看似熔断误伤。真因是商汤 `HTTP 429 inference exceeds tpm/rpm limit`（AUTO-STOCK 46k 字符 / 29k token 一次撞 TPM 上限）。修法三件：① `_call_openai` 遇 429 退避重试（`LLM_RATE_LIMIT_RETRIES=3` / `LLM_RATE_LIMIT_BACKOFF=20`，读服务端 `Retry-After`）；② `_update_llm_breaker` 增加第 4 参 `error`，含 `429`+`limit` 时**不计入熔断**（原来只看 status，任何 api_failed 一律熔断）；③ `sync_all` 项目间节流 `LLM_PROJECT_SPACING=8` 秒，且只对真发过请求的（`analyzed`/`api_failed`）等，`reused` 不等。
- **`sync_all` 的 project_entry 曾漏 `llm_error`**（`sync_single` 一直有）→ 失败原因被吞，只剩光秃秃的 `api_failed`，排查时看不出哪一步挂的。已补，注释标注别再删。
- **下载 ≠ 同步**：浮窗 `sync_phase_transferring` = 「正在传输文件」，与同步提速无关。**实测 AUTO-STOCK 远端 95,728 文件 / 3,191 MB，其中 `node_modules` 35,977 + `venv` 8,282 + `.git` 6,474 + `__pycache__` 3,731 + `dist` 3,517**；「智能过滤」后只剩 **2,329 个 / 212.7 MB（砍 98%）**。扫描本身很快（find 3.26s / 本地 0s），慢的是传输。
- **⚠️ 过滤清单只作用于「智能过滤」，跟全量无关**（2026-10-17 用户纠正）：下载弹窗两个选项 =「智能过滤(推荐)」/「全部文件」。**「全部文件」走 `all=true` → `sync_all=True` → `_remote_stat_tree_fast` 与 `_sftp_stat_tree` 两条扫描路径都直接跳过所有过滤判断，一个文件都不漏。**
  → 所以：**用户要全量镜像时，别再建议「补过滤清单」** —— 那是给智能过滤用的优化，对全量零影响，纯属答非所问。被用户当场点出过一次。
- **过滤清单已补一批构建/缓存目录（v1.4.51，仅影响「智能过滤」）**：`DEFAULT_SYNC_IGNORE` 新增 `.next` / `.nuxt` / `.svelte-kit` / `.turbo` / `.parcel-cache` / `.angular` / `target` / `.gradle` / `coverage` / `.nyc_output` / `.pytest_cache` / `.mypy_cache` / `.ruff_cache` / `.tox` / `.nox` / `.hypothesis` / `.eggs` / `.cache` / `__MACOSX`。⚠️ `dist`/`build`/`out` 名字太通用，有「源码真的放在 src/dist 下被误伤」的边缘风险，**仍不列入**。测试 `tools/test_sync_ignore.py`（48 项）。
- **下载分批（v1.4.25）**：`DL_BATCH_SIZE=600`（`DEV_CENTER_DL_BATCH`）+ `DL_BATCH_GAP=0.5`。每批独立 tar，某批失败不连坐后面；事件 `phase='batch'`（传输中，带 bytes → 前端显示速率）与 `phase='batch_done'`（每批成功信息）。**取消逻辑已改**：`sync_download` 不再 raise `_DownloadCancelled`（会穿出 finally），改 `cancelled` 标志 + break；该异常类只剩 `sync_upload` 在用。
- **跑分（v1.4.37 预检 + 分段）**：`bench.run_benchmark` = 预检 → `plan_segments` → 分段跑（每段 `checkpoint_cb` 原地存盘）→ `_kill_and_clean`。门槛 `DEFAULT_LIMITS`（Geekbench 可用内存 ≥1536MB；fio 空间 ≥3GB / ARM 1.5GB、内存 ≥256MB），`config.json.bench_preflight` 可覆盖。**新加的远端命令都要经 `_runner`**（写 `.pid` + `timeout -k 15`），否则取消杀不掉。测试目录真实路径带 SSH 用户名，**只在内存里用**，结果里只写种类（/var/tmp｜~｜/tmp）。对比页走 `merge_runs`（各维度取最近一次真测到的）。**测跑分一律用假 SSH（`tools/bench_fake_ssh.py`）或本机 WSL（`tools/bench_wsl_e2e.py`），不在用户服务器上跑**；CPU 粗测刻度是换算的、未校准。
- **跑分前暂停常驻 AI 助手（v1.4.38）**：`backend/bench_agents.py`，标准 / 完整档在预检**之前**停 OpenClaw / Hermes、`_kill_and_clean` **之后**恢复（快速体检只检测）。只停 systemd 服务（含其他账号的用户服务）和 Docker 容器，用 stop/start（它们 `Restart=always`，杀进程没用）；`--rm` 容器、临时服务、被依赖的、tmux/nohup 里的只报告。服务器上留恢复脚本 + 保险进程，本机台账 `bench_agents_paused.json` 记着没确认恢复的、启动时自动去恢复。**改了里面的远端脚本要手动跑 `tools/bench_agents_wsl_e2e.py`**（WSL 真 systemd + Docker）。
- **页面缓存 + 跑分断线（v1.4.39）**：`/` 和 manifest 回 `Cache-Control: no-cache`，Electron 用 `loadURL(BACKEND_URL, { extraHeaders: 'pragma: no-cache\n' })` 强制取新页 —— 12-12 换包后窗口一直是缓存里的旧页面（启动后日志里没有 `GET /`）。**换包后新功能没出现，先查日志启动后有没有 `GET /`**，临时救急 Ctrl+R。跑分 SSE 读到一半被拒（电脑待机 / 换网，Chromium 报 `TypeError: network error`）走 onEnd 不走 onError → 转「正在后台跑分」，跑完拿 history 第一条（`saved_at >= 开跑 - 60 秒`）直接画结果；批量跑分断线后等这台跑完再跑下一台。回归 `tools/test_bench_stream.mjs` + `tools/test_page_cache.py`。
- **LLM token 消耗实测**（`tools/estimate_llm_tokens.py`）：15 个项目全量重算 = **127,434 输入 + 30,000 输出上限** ≈ **¥0.27/次**，每周一次约 ¥1/月；上了增量跳过后常态更低。

## 验证与工具
- **截图别用 Electron**（沙箱 GPU 崩、`file://` ERR_FAILED、退出不干净）→ 用**「变体页 + 系统 Chrome 无头」**：`--headless=new --disable-gpu --no-sandbox --allow-file-access-from-files --force-device-scale-factor=1.5 --virtual-time-budget=9000`。注入前必须**冻结页面定时器**、**禁动画**、**清 modal/toast**。
- `tools/`：`verify_build.py`（打包校验，前后端关键字**分开传**）｜`swap_dist.py`（**换包一条龙**，守卫+改名+清旧包+调 verify 完整模式）｜`test_asset_modal.py`、`test_cron_realmachine.py`、`test_syncbar.mjs`、`test_llm_speedup.py`（LLM 提速 29 项）｜`probe_sync_timing.py`（只读分段计时，区分 SSH 慢 vs LLM 慢）｜`estimate_llm_tokens.py`｜`gen_*_variants.py`（变体页，`--source` 可传 `git show HEAD:index.html` 对照）｜`run_checks.py`（一键静态+回归，13 项）｜`recreate_repo.py`（删库重建）。多数需 `backend/build_venv`。
- **managed node 别写死小版本号**（`versions/` 从 `22.22.2-3` 升到 `22.22.2-6` 过）→ 一律用 `versions/current/node.exe` 软链。
- `腾讯云_上海` SSH 握手偏慢(4~12s) + 偶发 `AuthenticationException` —— 连接稳定性问题，非程序 bug。
