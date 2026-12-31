# -*- coding: utf-8 -*-
"""统一回归入口：一条命令跑完本仓库所有不需要真实服务器的检查。

    python tools/run_checks.py            # 全部
    python tools/run_checks.py --fast     # 只跑静态检查（语法/结构），秒级

覆盖：
  1. index.html 结构（<style>/<script> 配平）
  2. index.html 内联 JS 语法（node --check）
  3. backend/*.py 语法编译
  4. 前端逻辑自测 tools/test_syncbar.mjs（从 index.html 抽真实函数）
  5. 同步合并自测 tools/test_syncmerge.mjs（问题不污染功能清单 / 内容时间换源 / 首页徽标）
  6. R8/R9 集成测试   tools/test_r8_r9.py
  7. R6/R7/R10 集成测试 tools/test_security_robustness.py
  8. 保密自查：config.json 未被 git 跟踪
  9. 弹窗草稿回归     tools/test_asset_modal.py（需 Chrome 无头）
  10. 同步提速回归    tools/test_llm_speedup.py（LLM 硬超时 / 增量跳过 / 失败熔断）
  11. 跑分评分回归    tools/test_bench_score.py（评分引擎 / 反向指标 / 延迟分组 / YABS JSON 修复 /
     CPU 粗测 / 多次跑分按维度合并）
  12. 跑分浏览器回归  tools/test_bench_browser.py（真实 Chrome 点一次「开始跑分」，端到端；
     默认走假服务器，不碰真机器）
  13. i18n 完整性   tools/test_i18n_keys.py（缺文案 key 会静默显示裸 key，必须 0）
  14. 下载统计渲染  tools/test_sync_stats.py（浮窗统计不出现裸 key，含总数）
  15. LLM 降级     tools/test_llm_fallback.py（LLM 失败不丢数据 + 超时退避重试）
  16. 跑分趋势图   tools/test_bench_trend.py（首页徽章 / 趋势图 / 超售波动判定）
  17. 本地项目+UI状态 tools/test_local_project.py（表单字段二选一 / 启动入口 / 界面状态持久化）
  18. 手机访问第一阶段 tools/test_mobile_access.py（响应式抽屉 / 令牌层 / 下载速率 / 目录初始路径）
  19. 监控提速三件套 tools/test_monitor_pool.py（SSH 连接池 / 单命令合并采集 / monitor-all 批量接口）
  20. 仪表盘 SSH 按钮 tools/test_dash_ssh.mjs（两种视图渲染 / 阻止冒泡 / 图标重建）
  21. AI 接入后端 tools/test_ai_bridge.py（独立令牌 / 幂等 upsert / 白名单 / 只写不删）
  22. AI 接入前端 tools/test_ai_bridge_ui.py（Agent 中心配置卡 / 话术复制按钮）
  23. 预检勾确认份 tools/test_ai_bridge_confirm.py + test_ai_confirm_ui.py（预检四类判断 /
     勾选提交 / 服务器副本不重复 / 自动+手动备份恢复 / 前端勾选 UI）
  24. 本地免令牌 tools/test_ai_local_notoken.py（本地直连免令牌 / 远程才要 / UI 简化 / 话术无令牌）
  25. 分段跑分执行器 tools/test_bench_runner.py（预检排段 / 部分完成 / 取消杀进程组 / 409 /
     历史状态 / 对比合并；假 SSH，不碰真机器）
  26. 跑分断线自测 tools/test_bench_stream.mjs（读到一半断了不报「连接失败」/ 后台跑完直接出结果 /
     批量跑分等后台跑完；从 index.html 抽真实函数）
  27. 页面防缓存 tools/test_page_cache.py（页面 / manifest 带 no-cache / Electron 加载强制取新页 /
     历史接口带齐画结果的字段）
  28. 本地内容扫描 tools/test_local_scan.py（L1 / 进度待办写回 / 只写非空 / 不碰 features / 备份）
  29. L2 AI 上报 tools/test_ai_l2.py（规范化 / features 保护 / 预检摘要 / 来源标记 / 服务器副本跳过）
  30. 可解释状态 tools/test_explain.py（内存消歧 / swap / iowait / steal / 磁盘增速 / basis / 接口下发）
  31. 端口回退 tools/test_port_fallback.py（8765 被别的程序占用时自动换备用端口 / 精确识别本程序实例）
  32. 阈值告警 tools/test_alerts.py（连续 N 次判定 / 恢复 / 持续时长 / 接口与持久化）
  33. 告警前端 tools/test_alerts_ui.mjs（computeAlerts 真实函数 / 级别映射 / 点击跳转）
  34. 访问地址 tools/test_access_info.py（/api/access-info / Tailscale IP 识别 / 端口回退 / 令牌提示）
  35. 卡片悬停特效 tools/test_card_hover.py（各页卡片 hover 对齐首页 dash-mon-card）
  36. 历史落盘回看 tools/test_history.py（监控历史 / 每日峰值 / 告警事件落盘 / 按天回看接口）
  37. Web SFTP      tools/test_sftp_web.py（路径护栏 / 软链逃逸 / 原子上传 / 增删改 / 令牌守卫）
  38. 全局搜索      tools/test_global_search.mjs（Ctrl+K 索引 / 过滤排序 / 跳转 / 快捷键）
  39. 图标与托盘    tools/test_icon_tray.py（应用图标 / 窗口 icon / Tray 菜单 / 退出清理）
  40. v1.4.48 界面  tools/test_v148_ui.py（Chrome 无头：顶栏按钮 / 历史弹窗 / Ctrl+K 搜索 / SFTP 弹窗）
  41. 告警外发通知   tools/test_alert_notify.py（渠道组装含钉钉加签 / 冷却去重 / 接口 / 前端弹窗）
  42. 告警通知界面   tools/test_alert_notify_ui.py（Chrome 无头：弹窗渲染 / 钉钉 Secret / 增删渠道 / 保存 / 测试）
  43. 智能过滤清单   tools/test_sync_ignore.py（新增构建/缓存目录忽略 / 全量 sync_all 不过滤 / find 与本地扫描）

依赖：6/7 需要 fastapi / paramiko 等，优先用 backend/build_venv 的解释器。
"""
import argparse
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, 'tools')

PY_CANDIDATES = [
    os.path.join(ROOT, 'backend', 'build_venv', 'Scripts', 'python.exe'),
    os.path.join(ROOT, 'backend', 'build_venv', 'bin', 'python'),
]
NODE_CANDIDATES = [
    # 用 current 软链，避免 managed node 升到 22.22.2-6 之类就把写死的旧路径打空
    os.path.join(os.path.expanduser('~'), '.workbuddy', 'binaries', 'node',
                 'versions', 'current', 'node.exe'),
    r'C:\Users\qw_20\.workbuddy\binaries\node\versions\22.22.2-6\node.exe',
    r'C:\Program Files\nodejs\node.exe',
]


def pick(cands, name, fallback=None):
    for c in cands:
        if os.path.exists(c):
            return c
    w = shutil.which(name)
    return w or fallback


GIT_CANDIDATES = [
    r'C:\Program Files\Git\cmd\git.exe',
    r'C:\Program Files (x86)\Git\cmd\git.exe',
]

PY = pick(PY_CANDIDATES, 'python', sys.executable)
NODE = pick(NODE_CANDIDATES, 'node', None)
GIT = pick(GIT_CANDIDATES, 'git', None)

RESULTS = []


def record(name, ok, detail=''):
    RESULTS.append((name, ok, detail))
    print('  %-5s %s%s' % ('PASS' if ok else 'FAIL', name, ('  — ' + detail) if detail else ''))
    return ok


def run(cmd, cwd=ROOT, timeout=300):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=timeout)
    return r.returncode, (r.stdout or '') + (r.stderr or '')


# ---------- 1. index.html 结构 ----------
def check_html_structure():
    src = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    # 注意：开始标签可能带属性（如 <script src=...>），所以只数前缀 <script / <style
    pairs = [('style', src.count('<style'), src.count('</style>')),
             ('script', src.count('<script'), src.count('</script>'))]
    for tag, o, c in pairs:
        record('index.html <%s> 配平' % tag, o == c, '%d/%d' % (o, c))

    # 历史上出过「CSS 被插到 </style> 之后」的事故：CSS 文本漏在正文里会被当文字渲染出来。
    # 判据：把最后一个 </style> 之后的 <script>…</script> 内容剔掉，若还残留
    # 「.类名{ … 声明 }」形状的文本，说明确实有裸 CSS 泄漏到了正文。
    tail = src[src.rfind('</style>'):]
    tail = re.sub(r'<script\b[^>]*>.*?</script>', '', tail, flags=re.S)
    leaked = re.findall(r'\.[a-zA-Z][\w-]*\s*\{[^{}]*:', tail)
    record('</style> 之后没有裸 CSS 泄漏', not leaked,
           ('疑似泄漏: ' + ', '.join(leaked[:3])) if leaked else '')


# ---------- 2. 内联 JS 语法 ----------
def check_js_syntax():
    if not NODE:
        return record('内联 JS 语法', False, '找不到 node')
    src = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    blocks = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', src, re.S)
    tmp = os.path.join(os.environ.get('TEMP', '.'), '_run_checks_inline.js')
    bad = []
    for i, b in enumerate(blocks):
        io.open(tmp, 'w', encoding='utf-8').write(b)
        rc, out = run([NODE, '--check', tmp])
        if rc != 0:
            bad.append('block%d: %s' % (i, out.strip().splitlines()[:2]))
    record('index.html 内联 JS 语法 (%d 块)' % len(blocks), not bad, '; '.join(bad)[:200])


# ---------- 3. backend 语法 ----------
def check_backend_syntax():
    files = sorted(glob.glob(os.path.join(ROOT, 'backend', '*.py')))
    rc, out = run([PY, '-m', 'py_compile'] + files)
    record('backend/*.py 语法 (%d 个文件)' % len(files), rc == 0, out.strip().splitlines()[-1] if rc else '')


# ---------- 7. 保密自查 ----------
def check_secrets():
    if not GIT:
        record('config.json 未被 git 跟踪', False, '找不到 git')
    else:
        rc, out = run([GIT, 'ls-files', '--error-unmatch', 'config.json'])
        record('config.json 未被 git 跟踪', rc != 0)
    gi = os.path.join(ROOT, '.gitignore')
    txt = io.open(gi, encoding='utf-8').read() if os.path.exists(gi) else ''
    miss = [k for k in ('config.json', 'dist', 'backend/data') if k not in txt]
    record('.gitignore 覆盖关键项', not miss, ('缺: ' + ','.join(miss)) if miss else '')

    # 版本号一致性：package.json 与 index.html 必须相同。
    # ⚠️ 2026-11-03 踩坑：连续几次改动都**忘了 bump 版本号**，
    #    结果用户启动新版 app 看到的还是旧版本号 → 完全看不出有没有更新。
    #    这条检查就是为了防这个。
    try:
        pkg = json.load(io.open(os.path.join(ROOT, 'package.json'), encoding='utf-8'))
        pkg_v = pkg.get('version', '')
        idx = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
        m = re.search(r"const APP_VERSION\s*=\s*'([^']+)'", idx)
        idx_v = m.group(1) if m else ''
        record('版本号一致（package.json == index.html）',
               bool(pkg_v) and pkg_v == idx_v, 'package=%s index=%s' % (pkg_v, idx_v))
    except Exception as e:
        record('版本号一致（package.json == index.html）', False, str(e)[:80])


# ---------- 4/5/6. 脚本 ----------
def run_script(name, cmd, label):
    try:
        rc, out = run(cmd)
    except subprocess.TimeoutExpired:
        return record(label, False, '超时')
    tail = [l for l in out.strip().splitlines() if l.strip()][-1:] or ['']
    record(label, rc == 0, tail[0][:160])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fast', action='store_true', help='只跑静态检查')
    args = ap.parse_args()

    print('repo : %s' % ROOT)
    print('py   : %s' % PY)
    print('node : %s' % (NODE or '(未找到)'))
    print()

    print('== 静态检查 ==')
    check_html_structure()
    check_js_syntax()
    check_backend_syntax()
    check_secrets()

    if not args.fast:
        print()
        print('== 行为测试 ==')
        if NODE:
            run_script('test_syncbar', [NODE, os.path.join(TOOLS, 'test_syncbar.mjs')],
                       'tools/test_syncbar.mjs')
            run_script('test_syncmerge', [NODE, os.path.join(TOOLS, 'test_syncmerge.mjs')],
                       'tools/test_syncmerge.mjs (问题不污染功能清单 / 内容时间换源)')
            run_script('test_dash_ssh', [NODE, os.path.join(TOOLS, 'test_dash_ssh.mjs')],
                       'tools/test_dash_ssh.mjs (仪表盘监控卡 SSH 按钮 / 两种视图 / 阻止冒泡)')
            run_script('test_bench_stream', [NODE, os.path.join(TOOLS, 'test_bench_stream.mjs')],
                       'tools/test_bench_stream.mjs (跑分进度断线不误报 / 后台跑完直接出结果 / 批量等后台)')
        else:
            record('tools/test_syncbar.mjs', False, '找不到 node')
        run_script('test_llm_speedup',
                   [PY, os.path.join(TOOLS, 'test_llm_speedup.py')],
                   'tools/test_llm_speedup.py (LLM 硬超时 / 增量跳过 / 失败熔断)')
        run_script('test_bench_score',
                   [PY, os.path.join(TOOLS, 'test_bench_score.py')],
                   'tools/test_bench_score.py (跑分评分引擎 / 反向指标 / 延迟分组)')
        run_script('test_bench_runner',
                   [PY, os.path.join(TOOLS, 'test_bench_runner.py')],
                   'tools/test_bench_runner.py (分段跑分 / 预检跳过 / 部分完成 / 取消 / 对比合并)')
        run_script('test_page_cache',
                   [PY, os.path.join(TOOLS, 'test_page_cache.py')],
                   'tools/test_page_cache.py (页面 no-cache / Electron 强制取新页 / 历史带齐结果字段)')
        # 真实浏览器回归：跑分弹窗真点一次按钮（EventSource 发 POST 那类 bug 只有它能抓）
        # v1.4.37 起默认走假服务器（tools/bench_fake_ssh.py）；要测真机器手动加 --real
        run_script('test_bench_browser',
                   [PY, os.path.join(TOOLS, 'test_bench_browser.py')],
                   'tools/test_bench_browser.py (跑分弹窗真实浏览器端到端)')
        run_script('test_i18n_keys',
                   [PY, os.path.join(TOOLS, 'test_i18n_keys.py')],
                   'tools/test_i18n_keys.py (i18n key 完整性 / 缺 key 会静默显示裸 key)')
        run_script('test_sync_stats',
                   [PY, os.path.join(TOOLS, 'test_sync_stats.py')],
                   'tools/test_sync_stats.py (下载浮窗统计渲染 / 不出现裸 i18n key)')
        run_script('test_llm_fallback',
                   [PY, os.path.join(TOOLS, 'test_llm_fallback.py')],
                   'tools/test_llm_fallback.py (LLM 失败不丢分析数据 / 超时退避重试)')
        run_script('test_bench_trend',
                   [PY, os.path.join(TOOLS, 'test_bench_trend.py')],
                   'tools/test_bench_trend.py (首页跑分徽章 / 跑分历史趋势图 / 超售波动)')
        run_script('test_r8_r9', [PY, os.path.join(TOOLS, 'test_r8_r9.py')],
                   'tools/test_r8_r9.py (R8/R9)')
        run_script('test_security', [PY, os.path.join(TOOLS, 'test_security_robustness.py')],
                   'tools/test_security_robustness.py (R6/R7/R10)')
        # 需要 Chrome 无头；没有 Chrome 就跳过而不是判失败
        run_script('test_asset_modal', [PY, os.path.join(TOOLS, 'test_asset_modal.py')],
                   'tools/test_asset_modal.py (弹窗草稿不回丢)')
        run_script('test_local_project',
                   [PY, os.path.join(TOOLS, 'test_local_project.py')],
                   'tools/test_local_project.py (本地项目字段二选一 / 启动入口 / UI 状态持久化)')
        run_script('test_mobile_access',
                   [PY, os.path.join(TOOLS, 'test_mobile_access.py')],
                   'tools/test_mobile_access.py (手机访问第一阶段 / 下载速率 / 目录选择初始路径)')
        run_script('test_monitor_pool',
                   [PY, os.path.join(TOOLS, 'test_monitor_pool.py')],
                   'tools/test_monitor_pool.py (监控 SSH 连接池 / 单命令合并采集 / monitor-all)')
        run_script('test_ai_bridge',
                   [PY, os.path.join(TOOLS, 'test_ai_bridge.py')],
                   'tools/test_ai_bridge.py (AI 接入：独立令牌 / 幂等 upsert / 白名单 / 只写不删)')
        run_script('test_ai_bridge_ui',
                   [PY, os.path.join(TOOLS, 'test_ai_bridge_ui.py')],
                   'tools/test_ai_bridge_ui.py (AI 接入配置卡 / 复制话术按钮)')
        run_script('test_ai_bridge_confirm',
                   [PY, os.path.join(TOOLS, 'test_ai_bridge_confirm.py')],
                   'tools/test_ai_bridge_confirm.py (预检四类判断 / 勾选提交 / 服务器副本 / 备份恢复)')
        run_script('test_ai_confirm_ui',
                   [PY, os.path.join(TOOLS, 'test_ai_confirm_ui.py')],
                   'tools/test_ai_confirm_ui.py (预检勾选 UI / 备份管理 UI)')
        run_script('test_ai_local_notoken',
                   [PY, os.path.join(TOOLS, 'test_ai_local_notoken.py')],
                   'tools/test_ai_local_notoken.py (本地直连免令牌 / 远程才要 / UI 简化)')
        run_script('test_local_scan',
                   [PY, os.path.join(TOOLS, 'test_local_scan.py')],
                   'tools/test_local_scan.py (本地内容扫描 L1 / 只写非空 / 不碰 features / 备份)')
        run_script('test_ai_l2',
                   [PY, os.path.join(TOOLS, 'test_ai_l2.py')],
                   'tools/test_ai_l2.py (L2 AI 上报 / 规范化 / features 保护 / 预检摘要 / 来源标记)')
        run_script('test_explain',
                   [PY, os.path.join(TOOLS, 'test_explain.py')],
                   'tools/test_explain.py (可解释状态 / 内存消歧 / swap / iowait / 磁盘增速 / basis)')
        run_script('test_port_fallback',
                   [PY, os.path.join(TOOLS, 'test_port_fallback.py')],
                   'tools/test_port_fallback.py (端口被占自动换备用端口 / 精确识别本程序实例)')
        run_script('test_alerts',
                   [PY, os.path.join(TOOLS, 'test_alerts.py')],
                   'tools/test_alerts.py (阈值告警 / 连续判定 / 恢复 / 接口与持久化)')
        run_script('test_alerts_ui',
                   [NODE, os.path.join(TOOLS, 'test_alerts_ui.mjs')],
                   'tools/test_alerts_ui.mjs (computeAlerts 真实函数 / 级别映射 / 跳转)')
        run_script('test_access_info',
                   [PY, os.path.join(TOOLS, 'test_access_info.py')],
                   'tools/test_access_info.py (访问地址接口 / Tailscale IP / 端口回退 / 令牌提示)')
        run_script('test_card_hover',
                   [PY, os.path.join(TOOLS, 'test_card_hover.py')],
                   'tools/test_card_hover.py (卡片悬停选择特效统一 / 对齐首页)')
        run_script('test_history',
                   [PY, os.path.join(TOOLS, 'test_history.py')],
                   'tools/test_history.py (历史落盘 / 每日峰值 / 告警事件 / 按天回看)')
        run_script('test_sftp_web',
                   [PY, os.path.join(TOOLS, 'test_sftp_web.py')],
                   'tools/test_sftp_web.py (Web SFTP 路径护栏 / 上传 / 增删改 / 令牌)')
        run_script('test_global_search',
                   [NODE, os.path.join(TOOLS, 'test_global_search.mjs')],
                   'tools/test_global_search.mjs (Ctrl+K 全局搜索 索引/过滤/跳转)')
        run_script('test_icon_tray',
                   [PY, os.path.join(TOOLS, 'test_icon_tray.py')],
                   'tools/test_icon_tray.py (应用图标 / Tray / 窗口 icon)')
        run_script('test_v148_ui',
                   [PY, os.path.join(TOOLS, 'test_v148_ui.py')],
                   'tools/test_v148_ui.py (新界面无头浏览器烟测)')
        run_script('test_alert_notify',
                   [PY, os.path.join(TOOLS, 'test_alert_notify.py')],
                   'tools/test_alert_notify.py (告警外发通知 / 渠道组装 / 冷却去重 / 接口 / 前端)')
        run_script('test_alert_notify_ui',
                   [PY, os.path.join(TOOLS, 'test_alert_notify_ui.py')],
                   'tools/test_alert_notify_ui.py (Chrome 无头：告警通知弹窗 / 渠道增删 / 保存 / 测试)')
        run_script('test_sync_ignore',
                   [PY, os.path.join(TOOLS, 'test_sync_ignore.py')],
                   'tools/test_sync_ignore.py (智能过滤清单 / 全量不过滤 / find 命令与本地扫描)')

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print()
    print('结果: %d/%d 通过' % (passed, total))
    for n, ok, d in RESULTS:
        if not ok:
            print('   FAILED: %s %s' % (n, d))
    return 0 if passed == total else 1


if __name__ == '__main__':
    sys.exit(main())
