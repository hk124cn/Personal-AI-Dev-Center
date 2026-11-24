# -*- coding: utf-8 -*-
"""回归测试：本地项目字段独立化 + 界面状态持久化（v1.4.29）。

覆盖两个需求：
  1. 「新增/编辑项目」表单按「服务器」选择动态切换字段：
     - 本地（仅本机）→ 显示 本地文件夹/EXE/BAT，隐藏 远程路径/网页链接
     - 选回服务器 → 反过来；切换过程中已输入的值（草稿）不丢
     - saveEdit 对没渲染的字段不崩（formVal 兜底），本地项目 remote_path/url 被清空
  2. UI 状态持久化：navigate/toggleGroup 等操作写入 localStorage，
     下次打开（loadUIState）恢复上次的页面与分组折叠状态。

实现：把断言脚本注入 index.html 的副本，用系统 Chrome 无头跑 --dump-dom 取回结果。
（本机 Electron 在沙箱里跑不起来，视觉/交互回归统一走 Chrome 无头，见 AGENTS.md §8。）

用法：
    python tools/test_local_project.py                     # 测当前 index.html（应全 PASS）
    python tools/test_local_project.py --source old.html  # 测旧稿（应出现 FAIL）
"""
import argparse
import io
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shot_variants import find_chrome  # noqa: E402

CHROME_FLAGS = [
    '--headless=new', '--disable-gpu', '--no-sandbox',
    '--allow-file-access-from-files', '--disable-extensions',
    '--virtual-time-budget=9000',
]

INJECT = r'''
<script>
setTimeout(function () {
  var out = [];
  function chk(name, cond) { out.push((cond ? 'PASS' : 'FAIL') + ' ' + name); }
  try {
    for (var i = 1; i < 200000; i++) { clearInterval(i); clearTimeout(i); }
    var st = document.createElement('style');
    st.textContent = '*,*::before,*::after{animation:none!important;transition:none!important}';
    document.head.appendChild(st);

    // ============ 1) 项目表单：本地 / 服务器字段切换 ============
    addProject();

    var b1 = document.querySelector('.modal-body');
    chk('新增项目表单已打开 (有 server 下拉)', !!(b1 && b1.querySelector('[name="server"]')));
    // 默认选了第一个服务器 → 应显示 远程路径/网页链接，不显示本地三件套
    chk('服务器模式显示 远程路径', !!(b1 && b1.querySelector('[name="remote_path"]')));
    chk('服务器模式显示 网页链接', !!(b1 && b1.querySelector('[name="url"]')));
    chk('服务器模式不显示 本地文件夹', !(b1 && b1.querySelector('[name="localPath"]')));
    chk('服务器模式不显示 EXE/BAT', !(b1 && b1.querySelector('[name="launch_exe"]')));

    // 在服务器模式先填一个远程路径（稍后切回来要还在）
    var rp = b1.querySelector('[name="remote_path"]');
    rp.value = '/root/demo';
    rp.dispatchEvent(new Event('input', { bubbles: true }));

    // 切到本地（仅本机）—— 走 onProjectFormServerChange 重绘
    onProjectFormServerChange('');

    var b2 = document.querySelector('.modal-body');
    chk('切换后 editMode.data.server 为空 (本地)', !!(editMode && editMode.type === 'project' && editMode.data.server === ''));
    chk('本地模式显示 本地文件夹', !!(b2 && b2.querySelector('[name="localPath"]')));
    chk('本地模式显示 EXE 路径', !!(b2 && b2.querySelector('[name="launch_exe"]')));
    chk('本地模式显示 BAT 路径', !!(b2 && b2.querySelector('[name="launch_bat"]')));
    chk('本地模式不显示 远程路径', !(b2 && b2.querySelector('[name="remote_path"]')));
    chk('本地模式不显示 网页链接', !(b2 && b2.querySelector('[name="url"]')));

    // 本地模式填值
    var lp = b2.querySelector('[name="localPath"]');
    lp.value = 'D:\\app\\demo';
    lp.dispatchEvent(new Event('input', { bubbles: true }));
    var le = b2.querySelector('[name="launch_exe"]');
    le.value = 'D:\\app\\demo\\run.exe';
    le.dispatchEvent(new Event('input', { bubbles: true }));

    // 切回第一个服务器：字段反转回来 + 之前填的远程路径（草稿）要保留
    var firstSrv = state.servers[0] ? state.servers[0].id : '';
    onProjectFormServerChange(firstSrv);
    var b3 = document.querySelector('.modal-body');
    chk('切回服务器模式显示 远程路径', !!(b3 && b3.querySelector('[name="remote_path"]')));
    chk('切回服务器模式不显示 EXE', !(b3 && b3.querySelector('[name="launch_exe"]')));
    var rp2 = b3 && b3.querySelector('[name="remote_path"]');
    chk('切回服务器后 远程路径草稿保留 (/root/demo)', !!(rp2 && rp2.value === '/root/demo'));

    // 再切回本地：本地三件套的值也要在（localPath 来自 editMode.data + 草稿回填）
    onProjectFormServerChange('');
    var b4 = document.querySelector('.modal-body');
    var lp2 = b4 && b4.querySelector('[name="localPath"]');
    var le2 = b4 && b4.querySelector('[name="launch_exe"]');
    chk('切回本地后 本地文件夹输入保留', !!(lp2 && lp2.value === 'D:\\app\\demo'));
    chk('切回本地后 EXE 输入保留', !!(le2 && le2.value === 'D:\\app\\demo\\run.exe'));

    // ============ 2) saveEdit 数据构造（formVal 兜底 + 本地清空 remote_path/url） ============
    // 本地模式下构造 saveEdit 的 data（不真正发请求：临时改 fetch 拦截）
    var captured = null;
    var _origFetch = window.fetch;
    window.fetch = function (u, opts) {
      captured = { url: String(u), body: opts && opts.body ? JSON.parse(opts.body) : null };
      return Promise.resolve({ ok: true, json: function () { return Promise.resolve({ success: true }); } });
    };
    try { saveEdit(); } catch (e) { out.push('FAIL saveEdit 抛异常: ' + (e && e.message)); }
    window.fetch = _origFetch;

    chk('saveEdit 发出了 POST/PUT', !!(captured && captured.body));
    if (captured && captured.body) {
      var d = captured.body;
      chk('保存为本地项目 (server 为空)', d.server === '');
      chk('本地项目 remote_path 被清空', d.remote_path === '');
      chk('本地项目 url 被清空', d.url === '');
      chk('本地项目 localPath 已带上', d.localPath === 'D:\\app\\demo');
      chk('本地项目 launch_exe 已带上', d.launch_exe === 'D:\\app\\demo\\run.exe');
      chk('本地项目 launch_bat 字段存在', typeof d.launch_bat === 'string');
    }

    editMode = null; state.modal = null; render();

    // ============ 3) UI 状态持久化 ============
    chk('loadUIState 存在', typeof loadUIState === 'function');
    chk('saveUIState 存在', typeof saveUIState === 'function');

    // 模拟上次会话：切页 + 折叠分组 + 切视图模式 → localStorage 应有记录
    navigate('projects');
    toggleGroup(state.servers[0] ? state.servers[0].id : '');
    setProjectViewMode('card');
    var saved = null;
    try { saved = JSON.parse(localStorage.getItem('dc-ui-state') || 'null'); } catch (e) {}
    chk('UI 状态已写入 localStorage', !!saved);
    chk('localStorage 记录了页面 (projects)', !!(saved && saved.view === 'projects'));
    chk('localStorage 记录了折叠分组', !!(saved && saved.collapsedGroups && Object.keys(saved.collapsedGroups).length >= 1));
    chk('localStorage 记录了视图模式 (card)', !!(saved && saved.projectViewMode === 'card'));

    // 模拟“下次打开”：重置 state 再 loadUIState → 应恢复
    state.view = 'dashboard';
    state.collapsedGroups = {};
    state.projectViewMode = 'grouped';
    loadUIState();
    chk('loadUIState 恢复了页面 (projects)', state.view === 'projects');
    chk('loadUIState 恢复了分组折叠', state.collapsedGroups[state.servers[0] ? state.servers[0].id : ''] === true);
    chk('loadUIState 恢复了视图模式 (card)', state.projectViewMode === 'card');

    // 脏数据防御：坏 JSON / 未知页面 不炸、不生效
    try { localStorage.setItem('dc-ui-state', '{oops'); } catch (e) {}
    state.view = 'dashboard';
    loadUIState();
    chk('坏 JSON 不炸且不改变页面', state.view === 'dashboard');
    try { localStorage.setItem('dc-ui-state', JSON.stringify({ view: 'nonexistent-page' })); } catch (e) {}
    state.view = 'dashboard';
    loadUIState();
    chk('未知页面不恢复', state.view === 'dashboard');

    // ============ 4) 本地项目详情：本地徽章 + 启动按钮 ============
    // 造一个本地项目 + 启动路径，检查详情渲染
    state.projects.push({ id: 'test-local-proj', name: '本地测试项目', desc: '', server: '', status: 'dev',
      priority: 'medium', progress: 10, techStack: [], features: [], todos: [], lastUpdate: new Date().toISOString(),
      agent: '-', remote_path: '', localPath: 'D:\\app\\demo', launch_exe: 'D:\\app\\demo\\run.exe', launch_bat: 'D:\\app\\demo\\start.bat', url: '' });
    openProjectDetail('test-local-proj');
    var md = document.querySelector('.modal-body');
    chk('本地项目详情已打开', !!md);
    chk('详情顶部有 启动EXE 按钮', !!(md && md.innerHTML.indexOf("launchLocal('test-local-proj','exe')") >= 0));
    chk('详情顶部有 启动BAT 按钮', !!(md && md.innerHTML.indexOf("launchLocal('test-local-proj','bat')") >= 0));
    chk('详情信息行显示 本地 徽章', !!(md && md.innerHTML.indexOf(t('proj_local_badge')) >= 0));
    chk('本地项目详情不显示 下载 按钮', !(md && md.innerHTML.indexOf("syncDownload('test-local-proj'") >= 0));
    chk('本地项目详情不显示 上传 按钮', !(md && md.innerHTML.indexOf("openUploadModal('test-local-proj'") >= 0));
    chk('本地项目详情有 本地启动 区', !!(md && md.innerHTML.indexOf(t('pd_launch')) >= 0));
  } catch (e) {
    out.push('FAIL 注入异常: ' + (e && e.message));
  }
  var d = document.createElement('div');
  d.id = 'TESTRESULT';
  d.setAttribute('data-result', out.join(' | '));
  document.body.appendChild(d);
  document.title = 'TESTDONE';
}, 1500);
</script>
'''


def run(src_path, chrome, tmpdir):
    src = io.open(src_path, encoding='utf-8').read()
    if '</body>' not in src:
        print('ERROR: 源文件里找不到 </body>', file=sys.stderr)
        return None
    page = os.path.join(tmpdir, 'local_project_test.html')
    io.open(page, 'w', encoding='utf-8').write(src.replace('</body>', INJECT + '</body>', 1))

    prof = os.path.join(tmpdir, 'chrome_prof')
    cmd = [chrome] + CHROME_FLAGS + [
        '--user-data-dir=' + prof,
        '--dump-dom',
        'file:///' + page.replace('\\', '/'),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=180)
    dom = r.stdout or ''
    m = re.search(r'data-result="([^"]*)"', dom)
    if not m:
        return ['FAIL 没取到测试结果（注入未执行？）'] + \
               (['DETAIL ' + dom[-300:]] if 'TESTDONE' not in dom else [])
    return [x.strip() for x in m.group(1).split('|') if x.strip()]


def static_checks():
    """静态断言：后端字段/路由 + 前端关键挂点（不需要 Chrome）。"""
    lines = []
    app_py = io.open(os.path.join(ROOT, 'backend', 'app.py'), encoding='utf-8').read()
    idx = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()

    def chk(name, cond):
        lines.append(('PASS' if cond else 'FAIL') + ' ' + name)

    chk('后端 ProjectModel 有 launch_exe 字段', 'launch_exe: str = ""' in app_py)
    chk('后端 ProjectModel 有 launch_bat 字段', 'launch_bat: str = ""' in app_py)
    chk('后端有启动路由 /api/projects/{project_id}/launch',
        'def launch_project(project_id: str, req: LaunchRequest)' in app_py
        and '@app.post("/api/projects/{project_id}/launch")' in app_py)
    chk('启动路由做扩展名白名单校验', '".exe", ".bat", ".cmd", ".lnk"' in app_py)
    chk('add_project 写入 launch 字段', '"launch_exe": project.launch_exe, "launch_bat": project.launch_bat' in app_py)
    chk('update_project 写入 launch 字段（防字段被整体重建丢弃）',
        '"launch_exe": project.launch_exe' in app_py)
    chk('GET /api/config 返回 launch 字段', '"launch_exe": p.get("launch_exe", "")' in app_py)

    chk('前端有 onProjectFormServerChange（表单动态切换）', 'function onProjectFormServerChange' in idx)
    chk('前端 saveEdit 用 formVal 兜底缺字段', 'var formVal = function(name, fallback)' in idx)
    chk('saveEdit 本地项目清空 remote_path', 'remote_path: isLocal ? \'\' : formVal' in idx)
    chk('saveEdit 本地项目清空 url', 'url: isLocal ? \'\' : formVal' in idx)
    chk('前端有 launchLocal 函数', 'async function launchLocal' in idx)
    chk('详情弹窗顶部有启动按钮入口', idx.count("launchLocal('") >= 4)
    chk('cloneProject 清空启动路径', 'clone.launch_exe' in idx and 'clone.launch_bat' in idx)
    chk('前端有 UI 状态持久化 saveUIState', 'function saveUIState' in idx)
    chk('前端有 UI 状态持久化 loadUIState', 'function loadUIState' in idx)
    chk('启动时 loadUIState + navigate 恢复', 'loadUIState();\nnavigate(state.view);' in idx)
    chk('navigate 保存 UI 状态', "document.body.classList.remove('nav-open');saveUIState();render();if(v===" in idx)
    chk('toggleGroup 保存 UI 状态', 'toggleGroup(id){state.collapsedGroups[id]=!state.collapsedGroups[id];saveUIState();render()}' in idx)
    chk('setProjectViewMode 存在并保存', 'function setProjectViewMode(m){state.projectViewMode=m;saveUIState();render()}' in idx)
    # i18n：新 key zh/en 必须齐（test_i18n_keys.py 也会查全量，这里抽查关键 key）
    for key in ('form_local_dir', 'form_launch_exe', 'form_launch_bat', 'pd_launch', 'launch_exe_btn', 'launch_bat_btn', 'form_local_hint'):
        chk('i18n key %s 存在' % key, (key + ':{zh:') in idx)
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', default=os.path.join(ROOT, 'index.html'))
    ap.add_argument('--keep', action='store_true', help='保留临时页面')
    ap.add_argument('--static-only', action='store_true', help='只跑静态断言（不找 Chrome）')
    args = ap.parse_args()

    all_lines = static_checks()
    static_fail = sum(1 for x in all_lines if x.startswith('FAIL'))
    print('—— 静态断言 ——')
    for line in all_lines:
        print('  ' + line)

    if args.static_only:
        print()
        print('结果(静态): %d 通过 / %d 失败' % (len(all_lines) - static_fail, static_fail))
        return 0 if static_fail == 0 else 1

    chrome = find_chrome()
    if not chrome:
        print('ERROR: 找不到 Chrome/Edge', file=sys.stderr)
        return 2

    import tempfile
    tmpdir = os.path.join(os.environ.get('TEMP', '.'), 'padc_localproj_test')
    os.makedirs(tmpdir, exist_ok=True)

    print()
    print('源文件: %s' % args.source)
    print('chrome: %s' % chrome)
    print()
    print('—— 无头 Chrome 端到端 ——')
    lines = run(args.source, chrome, tmpdir)
    if lines is None:
        return 2
    for line in lines:
        print('  ' + line)

    ok = sum(1 for x in all_lines + lines if x.startswith('PASS'))
    fail = sum(1 for x in all_lines + lines if x.startswith('FAIL'))
    print()
    print('结果: %d 通过 / %d 失败' % (ok, fail))
    return 0 if (fail == 0 and ok > 0) else 1


if __name__ == '__main__':
    sys.exit(main())
