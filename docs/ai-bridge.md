# AI Bridge — 让外部 AI 自动登记项目

> v1.4.34 新增。解决"本地开发项目要一个一个手动填进面板"的痛点。

## 这是什么

面板原本只支持手动新增/编辑项目。AI Bridge 开了一个**受控的写入口**：你用的任何 AI（Claude / Cursor / WorkBuddy / Codex…）扫描本地目录后，把识别出的项目批量登记进来。

**方向**：外部 AI 调面板（不是面板调 AI）。面板不绑定任何 AI 厂商、不需要 API Key——所以每个人用自己喜欢的 AI 都能用。

## 快速开始

1. 打开面板 → **Agent 中心** → 顶部「AI 接入」卡
2. 设置：
   - **启用**开关
   - **令牌**：点「生成」自动出随机 24 位，或自己填
   - **可扫描目录白名单**：每行一个绝对路径（如 `D:\app`），留空 = 不限制
3. 保存
4. 点「**复制话术**」，把内容发给你的 AI
5. 对 AI 说：「把 `D:\app` 下面所有子项目同步进面板」

AI 会扫描、识别、调用接口登记，最后告诉你新建/更新/跳过几个。

## 接口

### `GET /api/ai/config` / `PUT /api/ai/config`

读写接入配置。PUT 时若已设令牌，需带 `X-AI-Token: <当前令牌>` 才能改（防篡改）。启用但令牌为空会被拒绝。白名单必须是绝对路径。

### `POST /api/ai/ingest-projects`

批量登记项目，**按 `local_path` 幂等 upsert**：

```http
POST http://127.0.0.1:8765/api/ai/ingest-projects
X-AI-Token: <你的令牌>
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
| **来源标记** | AI 登记的项目打 `agent: "ai"` + `ai_updated_at`，一眼可筛 |
| **幂等** | 同路径重复登记只更新不新建 |

⚠️ 和手机访问一样：**不要把 8765 直接端口转发到公网**。Tailscale 等组网环境下用才安全。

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
