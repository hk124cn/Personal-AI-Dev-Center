---
name: devcenter-project-sync
description: 扫描本地目录并把开发项目登记到 Personal AI Dev Center 管理面板。当用户说「把某个文件夹下的项目同步/登记/录入到面板」「扫描 D:\app 下的项目」或提到 devcenter 项目同步时使用。需要面板已启用 AI 接入并提供令牌。
---

# Dev Center 项目同步

把本地文件夹里的开发项目自动登记到 Personal AI Dev Center 面板。适用于单个项目目录，或一个含多个子项目的大目录（如 `D:\app`）。

## 前置条件

用户需要在面板里开启接入：**Agent 中心 → AI 接入卡 → 设置令牌 + 目录白名单 → 保存 → 复制接入话术**。话术里带令牌和接口地址。若用户没给令牌，主动询问；不要猜测。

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
4. **调用接口**：
   ```
   POST http://127.0.0.1:8765/api/ai/ingest-projects
   Header: X-AI-Token: <用户给的令牌>
   Body: {"projects": [ ...上面那些对象... ]}
   ```
   也可把令牌放 query：`?ai_token=<令牌>`（给不支持自定义 header 的客户端）。
5. **汇报结果**：接口返回 `{created, updated, skipped, detail}`。告诉用户新建/更新/跳过各几个，以及被跳过的原因（如路径不在白名单）。

## 重要约束

- **幂等**：接口按 `local_path` 匹配，重复同步同一目录只会更新，不会建重复项。可以放心让用户反复说"再同步一次"。
- **只写不删**：接口没有任何删除能力；AI 上报的空字段也不会覆盖用户手填内容。
- **白名单**：面板只接受白名单目录内的项目，白名单外的会被 skipped。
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
