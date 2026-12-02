---
name: devcenter-project-sync
description: 扫描本地目录并把开发项目登记到 Personal AI Dev Center 管理面板。当用户说「把某个文件夹下的项目同步/登记/录入到面板」「扫描 D:\app 下的项目」或提到 devcenter 项目同步时使用。需要面板已启用 AI 接入并提供令牌。
---

# Dev Center 项目同步

把本地文件夹里的开发项目自动登记到 Personal AI Dev Center 面板。适用于单个项目目录，或一个含多个子项目的大目录（如 `D:\app`）。

## 前置条件

**绝大多数情况（本地桌面端）：无需任何令牌 / API Key / 启用开关。** 面板只监听 `127.0.0.1:8765`，直接调接口即可。不要向用户索要令牌——本地根本没有这东西。只需确认面板已打开。

只有用户明确说「开了手机访问 / Tailscale / 远程访问」时，才需要令牌：此时话术里会带 `X-AI-Token`（面板 Agent 中心 → AI 接入卡可复制），远程访问本身还需要 `X-DevCenter-Token` 手机令牌。若用户没给令牌，**先判断是不是本地**；本地就直接干，不要卡住。

可选：Agent 中心 → AI 接入卡可设「可扫描目录白名单」（留空 = 不限制）。这是给 AI 划范围用的，不是门槛。

## 工作流程

1. **确认目标目录**：用户给出的路径。若是父目录（含多个子项目），递归一层找候选子目录；不要无限递归进 node_modules/.git/venv 等依赖目录。
2. **识别每个独立项目**：对每个候选目录读取以下文件判断它是不是一个独立项目：
   - `package.json` → Node 项目（取 name/description/dependencies 推断技术栈）
   - `pyproject.toml` / `requirements.txt` / `setup.py` → Python 项目
   - `Cargo.toml` → Rust；`go.mod` → Go；`pom.xml` → Java；`*.csproj` → .NET
   - `README.md` / `README.txt` → 项目简介（取开头一两句）
   - 查找启动方式：`.exe` / `start.bat` / `run.bat` / `Makefile` 里的启动命令
   - 若目录内没有任何项目标志文件，跳过它（可能是普通文件夹）
3. **整理成 JSON**：每个项目一个对象：
   ```json
   {
     "name": "项目名",
     "local_path": "完整绝对路径",
     "desc": "一句话简介",
     "tech_stack": ["Python", "FastAPI"],
     "launch_exe": "可选，EXE 绝对路径",
     "launch_bat": "可选，BAT 绝对路径"
   }
   ```
   - `local_path` **必须是绝对路径**（面板靠它做幂等匹配 + 白名单校验）
   - 字段留空表示不修改已有值，不要填空字符串去覆盖
4. **调用预检接口（只判断，不写入）**：
   ```
   POST http://127.0.0.1:8765/api/ai/check-projects
   （本地无需任何 Header / 令牌 / API Key）
   Body: {"projects": [ ...上面那些对象... ]}
   ```
   仅远程访问场景才加 `X-AI-Token: <用户给的令牌>`（或 query `?ai_token=`），且还要带 `X-DevCenter-Token` 手机令牌。
   返回每个项目的判断结果，状态共四类：
   - `new`：未接入，会新建本地项目
   - `already`：已接入本地项目，会更新填写的字段
   - `server_copy`：**已在服务器上接入、只是下载到本地开发**的项目 —— 不会重复建项，只在原服务器项目上补本地路径/启动方式，保留原来源与服务器关联
   - `out_of_whitelist` / `invalid`：跳过（不在白名单 / 缺字段）

5. **停下来让用户确认**：**不要直接调用 `ingest-projects` 写入**。把判断结果列成表汇报给用户，说明每项会被怎么处理，然后请他打开面板的 **Agent 中心 → 接入预检**，勾选要写入的项目并点「确认写入」。只有这一步才真正落库。
   - 面板侧调用 `POST /api/ai/commit`，body `{"keys": ["k0", "k1"]}`（keys 来自预检返回的 `item.key`）。
   - 用户若明确说「你直接写吧 / 不用确认」，才可用 `POST /api/ai/ingest-projects` 一次性写入（旧入口保留兼容，写入前同样自动备份）。

6. **写入前会自动备份** config.json（保留最近 10 份），面板 Agent 中心 →「配置备份与恢复」可预览差异、手动备份或恢复。

## 重要约束

- **幂等**：接口按 `id` / `local_path` 匹配，重复同步同一目录只会更新，不会建重复项。可以放心让用户反复说"再同步一次"。
- **服务器副本不重复**：已在服务器接入、下载到本地开发的项目判为 `server_copy`，只在原项目上补本地字段（且仅填空字段），不改 `agent`、不改 `server` / `remote_path`、不新建本地项目。
- **预检与确认分离**：`check-projects` 只生成草案不改配置；真正写入必须经面板勾选后 `commit`，避免误把服务器副本或白名单外项目写进去。
- **只写不删**：接口没有任何删除能力；AI 上报的空字段也不会覆盖用户手填内容。
- **白名单**：面板只接受白名单目录内的项目，白名单外的会被 skipped。
- **可回滚**：每次写入前自动备份配置，恢复前再备一次，支持差异预览。
- **不要读敏感文件**：只读项目标志文件（README/package.json 等），不要读 `.env`、密钥、config.json 里的私有字段。
- **不要执行项目代码**：只扫描文件，不要运行 npm install / pip install / 启动 EXE。
- **路径含反斜杠**：JSON 里 Windows 路径要正确转义（`D:\\app\\proj`）。

## 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| 401「需要 AI 接入令牌」 | 面板没启用 AI 接入，或令牌不对 | 请用户在 Agent 中心检查开关和令牌 |
| 项目全 skipped | 路径不在白名单 | 请用户把目标目录加进白名单 |
| 连不上 127.0.0.1:8765 | 面板没启动 | 请用户打开 Personal AI Dev Center |
| 远程访问 | 面板绑定了 0.0.0.0 + Tailscale | 把地址换成对方的 Tailscale IP，令牌不变 |
