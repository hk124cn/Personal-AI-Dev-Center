# AI Bridge — 让外部 AI 自动登记项目

> v1.4.34 新增。解决"本地开发项目要一个一个手动填进面板"的痛点。
> v1.4.41 起支持 **L2 内容上报**：AI 扫盘时可顺带上报进度/待办/功能清单。

## 这是什么

面板原本只支持手动新增/编辑项目。AI Bridge 开了一个**受控的写入口**：你用的任何 AI（Claude / Cursor / WorkBuddy / Codex…）扫描本地目录后，把识别出的项目批量登记进来。

**方向**：外部 AI 调面板（不是面板调 AI）。面板不绑定任何 AI 厂商、不需要 API Key——所以每个人用自己喜欢的 AI 都能用。

## 快速开始（本地桌面端）

1. 打开面板 → **Agent 中心** → 顶部「AI 接入」卡
2. 点「**复制话术**」，把内容发给你的 AI（本地直连**无需令牌 / API Key / 启用开关**）
3. 对 AI 说：「把 `D:\app` 下面所有子项目同步进面板」

AI 会扫描、识别、调用**预检**接口，把每个项目的判断列给你（见下节）。到面板「Agent 中心 → 接入预检」勾选要写入的项，点「确认写入」才真正落库。

本地卡只保留「可扫描目录白名单」（可选，留空=不限制）——它是给 AI 划范围用的，不是门槛。令牌输入框和启用开关在**本地模式下不显示**。

### 只有开了远程访问才需要令牌

当面板开启「手机访问 / Tailscale」（`remote_access.enabled`），AI 接入卡才会显示令牌输入框和启用开关：此时 AI 写入要带 `X-AI-Token`（另外全局 `/api/*` 还要 `X-DevCenter-Token` 手机令牌）。这是为了能单独撤销 AI 写入权而不影响手机访问。

> v1.4.35 起：**AI 只预检，不直接写**。v1.4.36 起：**本地直连免令牌**，不用翻任何 Key。旧的单步写入接口仍保留兼容。

## 两层自动化：L1 与 L2

项目进度/待办的自动化有两条路径，互不冲突：

| 层 | 谁来做 | 数据来源 | 触发 |
|---|---|---|---|
| **L1 本地内容扫描** | 面板自己读 | 本地项目目录的 `PROGRESS.md / TODO.md / ISSUES.md / README.md` | 「定时同步」页 →「扫描本地项目」按钮 |
| **L2 AI 上报扩展** | 外部 AI 读后上报 | AI 读 MD / git / 代码后判断，随项目登记一起报上来 | AI 扫盘 → 预检 → 面板勾选确认 |

L1 只处理**已接入的本地项目**，不碰 features；L2 在登记项目时可带内容字段，同样走预检勾选，不直接写。

### L2 可选字段（v1.4.41）

AI 上报项目时，除基本信息外可带这些字段（没有就省略，别硬编）：

```json
{
  "projects": [{
    "name": "我的项目",
    "local_path": "D:\\app\\my-project",
    "progress": "60%",
    "todos": ["做登录", "修 bug"],
    "features": ["登录", "支付"],
    "lastUpdate": "2026-12-20"
  }]
}
```

| 字段 | 接受的写法 | 写入规则 |
|---|---|---|
| `progress` | `60`、`"60%"` | 0 / 空忽略；非空在勾选确认后覆盖。封顶 100 |
| `todos` | `["甲","乙"]` 或 `[{"name":"甲","done":false}]` | 统一成 `{id,name,done}`；pending id 从 1、done 从 100 起 |
| `features` | `["登录"]` 或 `[{"name":"登录","done":true}]` | **仅当项目还没手填功能清单时写入；已有清单绝不覆盖** |
| `lastUpdate` | 文本 | 非空覆盖 |

features 的特殊保护是因为历史上把自动项塞进功能清单造成过 292 条脏数据。预检结果里会显示每个项目附带的进度/待办/功能摘要；若功能清单会被保留，会标注「功能清单保留(已手填)」。

写入的内容字段打 `ai_content_at` 来源标记，与 L1 的 `local_scanned_at` 区分；服务器项目的本地副本不写任何内容字段。

## 接口

### `GET /api/ai/config` / `PUT /api/ai/config`

读写接入配置。PUT 时若已设令牌，需带 `X-AI-Token: <当前令牌>` 才能改（防篡改）。启用但令牌为空会被拒绝。白名单必须是绝对路径。

### `POST /api/ai/check-projects` — 预检（dry-run）

AI 扫盘后先调这个，**只判断、不写 config.json**。返回每个项目的 `status`：

| 状态 | 含义 | 默认勾选 |
|---|---|---|
| `new` | 未接入，将新建本地项目 | 是 |
| `already` | 已接入本地项目，将更新填写的字段 | 是 |
| `server_copy` | **已在服务器接入、只是下载到本地开发**：只在原项目补本地字段，不新建、不改来源 | 否（需你确认） |
| `out_of_whitelist` / `invalid` | 白名单外 / 缺字段，跳过 | 否 |

预检结果落草案（`%APPDATA%/Personal AI Dev Center/ai_pending.json`），你在面板勾选后由 `POST /api/ai/commit` 写入：

```
POST /api/ai/commit
Body: {"keys": ["k0", "k1"]}     # keys 来自预检返回的 item.key
```

需要 AI 令牌的接口只有 `check-projects` / `ingest-projects`；`pending`（读草案）和 `commit`（面板确认）走面板自己的令牌。

### `POST /api/ai/ingest-projects` — 旧的单步写入（兼容保留）

批量登记项目，**按 `id` / `local_path` 幂等 upsert**：

```http
POST http://127.0.0.1:8765/api/ai/ingest-projects
（本地无需令牌；远程访问时才加 X-AI-Token: <你的令牌>）
Content-Type: application/json

{
  "projects": [
    {
      "name": "我的项目",
      "local_path": "D:\\app\\my-project",
      "desc": "一句话简介",
      "tech_stack": ["Python", "FastAPI"],
      "status": "dev",
      "priority": "medium",
      "launch_exe": "D:\\app\\my-project\\dist\\app.exe",
      "launch_bat": "",
      "url": ""
    }
  ]
}
```

返回：

```json
{
  "success": true, "created": 1, "updated": 0, "skipped": 0,
  "detail": [{"id": "ai-xxxx", "name": "我的项目", "path": "...", "result": "created"}]
}
```

令牌也可放 query：`?ai_token=<令牌>`（兼容不支持自定义 header 的客户端）。

## 安全设计

| 机制 | 说明 |
|---|---|
| **独立令牌** | 与手机访问的 `remote_access` 令牌完全隔离，可单独撤销 AI 权限不影响手机 |
| **只锁写接口** | 中间件只保护 `/api/ai/ingest-projects`；配置接口自身靠"带旧令牌才能改"防篡改 |
| **目录白名单** | AI 只能登记白名单目录下的项目，挡住乱扫 |
| **只写不删** | 接口没有删除能力；AI 上报的空字段不覆盖用户手填内容 |
| **来源标记** | AI 登记的项目打 `agent: "ai"` + `ai_updated_at`；L2 内容字段另打 `ai_content_at`，与 L1 的 `local_scanned_at` 区分 |
| **幂等** | 同路径重复登记只更新不新建 |
| **预检确认分离** | `check-projects` 只生成草案；`commit` 按勾选写入；服务器副本默认不勾选 |
| **写入前备份** | 每次 commit / ingest 前自动备份 config.json（保留最近 10 份），恢复前再备一次 |

⚠️ 和手机访问一样：**不要把 8765 直接端口转发到公网**。Tailscale 等组网环境下用才安全。

## 配置备份与恢复（v1.4.35）

Agent 中心「配置备份与恢复」卡提供：

- **自动备份**：每次 `commit` / `ingest-projects` 写入前自动快照 `config.json`，保留最近 10 份
- **立即备份**：手动触发一次
- **预览差异**：恢复前看到"哪些项目/服务器/Agent 会新增、删除、修改哪些字段"
- **恢复**：用备份覆盖当前配置；恢复前先给当前配置再留一份安全快照，可二次回滚

备份存在 `%APPDATA%/Personal AI Dev Center/backups/`，文件名 `config_YYYYMMDD_HHMMSS_微秒.json`。备份名后端做白名单校验，杜绝路径穿越。

## 与现有"AI 配置"的区别

面板里有三个容易混淆的 AI 相关配置：

| 配置 | 位置 | 用途 |
|---|---|---|
| Agent 中心（Agent 卡片） | Agent 中心下半 | 记录 agent 用的厂商/模型/Key，做撞车检测 |
| LLM 配置 | 设置 | 同步项目时调 API 做摘要/架构分析（面板调 AI） |
| **AI 接入**（本功能） | Agent 中心顶部 | 外部 AI 写项目进面板（AI 调面板） |

三者互不干扰。AI 接入不需要任何 API Key。

## Skill（可选）

仓库 `skills/devcenter-project-sync/SKILL.md` 是一份给 AI 看的操作说明。支持 skill 的 AI 加载后能自动按标准流程扫描+登记；不支持的 AI 直接复制面板生成的「接入话术」即可。
