# 快速开始（v1.4.36）

## 1. 跑起来

**最省事**：从 Releases 下载 `Personal-AI-Dev-Center.exe`，双击即用（portable，免安装，无需 Python）。

**源码模式**：

```bash
pip install -r backend/requirements.txt
python backend/app.py          # 浏览器打开 http://127.0.0.1:8765
# 或
npm install && npm start       # Electron 外壳，会自动拉起后端
```

首次运行会把 `config.example.json`（纯演示数据）复制到
`%APPDATA%/Personal AI Dev Center/config.json`，之后在界面里改成你自己的服务器即可。

## 2. 加一台服务器

1. 左侧「服务器」→ 右上角新增，填名称/别名、IP、SSH 端口、用户、私钥路径
2. SSH 免密：用 `deploy_key.ps1` / `deploy_key.sh` 把本机公钥部署到服务器
3. 卡片上的测速按钮是并行 TCP 端口探测；监控卡可看 CPU/内存/磁盘/网络实时曲线

> 文档里服务器一律用别名，真实 IP 不要写进任何入库文件（见 `AGENTS.md` §1）。

## 3. 加一个项目并同步

1. 左侧「项目」→ 新增，选它属于哪台服务器，填远程路径 `remote_path`
2. 点「同步」：SSH 读取远端一级 `*.md`（`TODO.md` / `PROGRESS.md` / `ISSUES.md`），
   解析后写 `backend/data/latest.json`，首页卡片和预警随之更新
3. **同步只解析 md、不下载文件**。要拉文件到本地开发，用项目的「下载」按钮
   （SSE 进度、可取消、可选智能过滤或全部文件）

## 4. 可选：启用 LLM 智能分析

1. 右上角设置 → LLM 配置 → 新增一套：填厂商预设 / `base_url` / `api_key` / 模型，设为启用
2. 再点「同步」，`latest.json` 里会出现 `llm_summary` / `llm_features` / `llm_status` 等字段

支持任何 OpenAI 兼容接口（商汤、DeepSeek、智谱、Kimi、硅基流动、通义、Claude、自定义）。
md 内容指纹未变且模型未换时会**复用上次分析结果**（`llm_status='reused'`，一个请求都不发），
所以反复同步不会重复烧钱。

## 5. 让 AI 帮你批量登记本地项目（v1.4.34+）

1. 左侧「Agent 中心」→ 顶部「AI 接入」卡 → 点「**复制话术**」
2. 把话术发给你的 AI（Claude / Cursor / WorkBuddy…），说「把 `D:\app` 下的项目同步进面板」
3. AI 扫描并**预检**，面板「接入预检」卡列出判断（新项目 / 已接入 / 服务器副本 / 白名单外）
4. 你勾选要写入的项，点「确认写入」—— 才真正落库

**本地桌面端无需令牌 / API Key / 启用开关**（面板只绑 127.0.0.1）。只有开了手机/Tailscale
远程访问才需要 `X-AI-Token`。详见 [AI Bridge 文档](ai-bridge.md)。

## 6. 数据在哪 / 出问题看什么

| 内容 | 位置 |
|---|---|
| 服务器 / 项目 / 资产 / 配置 | `%APPDATA%/Personal AI Dev Center/config.json` |
| 同步结果 | `%APPDATA%/Personal AI Dev Center/backend/data/latest.json` |
| 知识库 | `%APPDATA%/Personal AI Dev Center/knowledge/<分类>/<id>.md` |
| AI 预检草案 | `%APPDATA%/Personal AI Dev Center/ai_pending.json` |
| 配置备份 | `%APPDATA%/Personal AI Dev Center/backups/` |

常见问题：

| 现象 | 处理 |
|---|---|
| 面板打不开 / 提示已在运行 | 已经有一个实例在跑，看 8765 端口占用；不要按镜像名强杀 |
| 同步报 SSH 失败 | 检查私钥路径、服务器免密、`sshUser`/`sshPort` |
| LLM 一直 `api_failed` | 核对 `base_url` / 模型名 / Key；429 是限流会自动退避，不是 provider 坏了 |
| 误改了配置想回滚 | Agent 中心 →「配置备份与恢复」→ 预览差异 → 恢复 |

更多：[使用指南](USAGE_GUIDE.md) · [LLM 分析说明](LLM_ANALYSIS.md) ·
[手机访问](mobile-access.md) · [权威上下文 `AGENTS.md`](../AGENTS.md)
