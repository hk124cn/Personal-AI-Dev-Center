# -*- coding: utf-8 -*-
"""回归测试：手机访问第一阶段 + 下载速度显示 + 目录选择初始路径（v1.4.30）。

覆盖：
  1. 移动端响应式：≤768px 时汉堡按钮出现、侧栏变抽屉（fixed + translateX）、
     网格单列；>768px 桌面形态不变（汉堡隐藏）。
  2. 抽屉交互：toggleMobileNav 开/关 body.nav-open。
  3. 令牌层：fetch 补丁已挂载；401 → 弹出 #dc-token-gate；dcToken 读写 localStorage。
  4. 远程访问配置卡：关于弹窗含「手机访问」（ra_enabled/ra_token + saveRemoteAccess）。
  5. 下载速度：源码含 noteTransferBytes/speedSuffix/renderStats（EMA 平滑速率）。
  6. 目录选择初始路径：preload 带参 / main.js defaultPath / HTTP fallback 带 initial_dir。

实现：断言脚本注入 index.html 副本，用系统 Chrome 无头跑 --dump-dom 取回结果。
分别以桌面 / 手机窗口宽度各跑一次（同一份断言按 innerWidth 分支）。

用法：
    python tools/test_mobile_access.py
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
setTimeout(async function () {
  var out = [];
  function chk(name, cond) { out.push((cond ? 'PASS' : 'FAIL') + ' ' + name); }
  try {
    for (var i = 1; i < 200000; i++) { clearInterval(i); clearTimeout(i); }
    var st = document.createElement('style');
    st.textContent = '*,*::before,*::after{animation:none!important;transition:none!important}';
    document.head.appendChild(st);

    var mobile = window.innerWidth <= 768;
    var tag = mobile ? '[手机 ' + window.innerWidth + 'px] ' : '[桌面 ' + window.innerWidth + 'px] ';

    var burger = document.querySelector('.mobile-nav-btn');
    var burgerVisible = burger && getComputedStyle(burger).display !== 'none';
    chk(tag + '汉堡按钮' + (mobile ? '可见' : '隐藏(桌面)'), mobile ? !!burgerVisible : !burgerVisible);

    var sb = document.querySelector('.sidebar');
    var sbPos = sb ? getComputedStyle(sb).position : '';
    var sbTransform = sb ? getComputedStyle(sb).transform : '';
    if (mobile) {
      chk(tag + '侧栏 fixed 定位(抽屉)', sbPos === 'fixed');
      chk(tag + '侧栏初始隐藏(translateX 非零)', !!sbTransform && sbTransform !== 'none' && sbTransform !== 'matrix(1, 0, 0, 1, 0, 0)');
      toggleMobileNav();
      var sbOpen = sb ? getComputedStyle(sb).transform : '';
      chk(tag + 'toggleMobileNav 后抽屉滑出', sbOpen === 'matrix(1, 0, 0, 1, 0, 0)' || sbOpen === 'none');
      chk(tag + 'body.nav-open 已置位', document.body.classList.contains('nav-open'));
      toggleMobileNav();
      chk(tag + '再点一次抽屉收起', !document.body.classList.contains('nav-open'));
      // 首页没有 server-grid，先去服务器页再查网格
      navigate('servers');
      var grid = document.querySelector('.server-grid');
      var cols = grid ? getComputedStyle(grid).gridTemplateColumns.split(' ').length : 0;
      chk(tag + '服务器网格单列', cols === 1);
      var formRow = document.createElement('div'); formRow.className = 'form-row';
      document.body.appendChild(formRow);
      var fcols = getComputedStyle(formRow).gridTemplateColumns.split(' ').length;
      chk(tag + '表单行单列', fcols === 1);
    } else {
      chk(tag + '侧栏正常流式布局(非抽屉)', sbPos !== 'fixed');
    }

    // ============ 令牌层 ============
    chk('fetch 补丁已挂载 (__dcFetchPatched)', window.__dcFetchPatched === true);
    chk('dcToken 读写 localStorage', (function () {
      try { localStorage.setItem('dc-access-token', 'tok-123'); } catch (e) { return false; }
      var v = dcToken();
      try { localStorage.removeItem('dc-access-token'); } catch (e) {}
      return v === 'tok-123';
    })());
    chk('showTokenGate 弹出令牌浮层', (function () {
      showTokenGate();
      var g = document.getElementById('dc-token-gate');
      var ok = !!g && !!g.querySelector('#dc-token-input');
      if (g) g.remove();
      return ok;
    })());
    // fetchConfig 收到 401 → 弹令牌浮层（必须 await，fetchConfig 是异步的）
    var _f401 = window.fetch;
    window.fetch = function () {
      return Promise.resolve({ status: 401, ok: false, json: function () { return Promise.resolve({}); } });
    };
    await fetchConfig();
    window.fetch = _f401;
    var g401 = document.getElementById('dc-token-gate');
    chk('fetchConfig 收到 401 时弹令牌浮层', !!g401);
    if (g401) g401.remove();

    // ============ 关于弹窗的手机访问卡 ============
    openAboutModal();
    var ab = document.querySelector('.modal-body');
    chk('关于弹窗已打开', !!ab);
    chk('关于弹窗含手机访问卡 (ra_enabled)', !!(ab && ab.querySelector('[name="ra_enabled"]')));
    chk('关于弹窗含令牌输入 (ra_token)', !!(ab && ab.querySelector('[name="ra_token"]')));
    chk('genRemoteToken 生成 24 位 hex', (function () {
      genRemoteToken();
      var el = document.querySelector('[name="ra_token"]');
      return !!el && /^[0-9a-f]{24}$/.test(el.value.trim());
    })());
    chk('saveRemoteAccess 拒绝空令牌启用', (function () {
      var en = document.querySelector('[name="ra_enabled"]');
      var tok = document.querySelector('[name="ra_token"]');
      if (!en || !tok) return false;
      var wasChecked = en.checked, wasTok = tok.value;
      en.checked = true; tok.value = '';
      var called = '';
      var _f = window.fetch;
      window.fetch = function (u, o) { called = String(u); return Promise.resolve({ ok: false, status: 400, json: function () { return Promise.resolve({ detail: 'x' }); } }); };
      var r = saveRemoteAccess();
      window.fetch = _f;
      en.checked = wasChecked; tok.value = wasTok;
      return called === '';  // 没发请求 = 前端就拦住了
    })());
    closeModal();

    // ============ manifest link（PWA） ============
    chk('head 含 manifest link', !!(document.querySelector('link[rel="manifest"]')));
    chk('viewport meta 存在', !!(document.querySelector('meta[name="viewport"]')));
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


def run(src_path, chrome, tmpdir, window_size):
    src = io.open(src_path, encoding='utf-8').read()
    if '</body>' not in src:
        print('ERROR: 源文件里找不到 </body>', file=sys.stderr)
        return None
    page = os.path.join(tmpdir, 'mobile_access_test.html')
    io.open(page, 'w', encoding='utf-8').write(src.replace('</body>', INJECT + '</body>', 1))

    prof = os.path.join(tmpdir, 'chrome_prof_%s' % window_size.replace('x', '_'))
    cmd = [chrome] + CHROME_FLAGS + [
        '--user-data-dir=' + prof,
        '--window-size=' + window_size,
        '--dump-dom',
        'file:///' + page.replace('\\', '/'),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=180)
    dom = r.stdout or ''
    m = re.search(r'data-result="([^"]*)"', dom)
    if not m:
        return ['FAIL 没取到测试结果（注入未执行？window=%s）' % window_size] + \
               (['DETAIL ' + dom[-300:]] if 'TESTDONE' not in dom else [])
    return [x.strip() for x in m.group(1).split('|') if x.strip()]


def static_checks():
    lines = []

    def chk(name, cond):
        lines.append(('PASS' if cond else 'FAIL') + ' ' + name)

    app_py = io.open(os.path.join(ROOT, 'backend', 'app.py'), encoding='utf-8').read()
    idx = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    main_js = io.open(os.path.join(ROOT, 'electron', 'main.js'), encoding='utf-8').read()
    preload = io.open(os.path.join(ROOT, 'electron', 'preload.js'), encoding='utf-8').read()

    # —— 后端远程访问层 ——
    chk('后端有 remote_access 中间件', '@app.middleware("http")' in app_py and '_remote_access_guard' in app_py)
    chk('后端 401 令牌校验', '需要访问令牌' in app_py)
    chk('后端 PUT /api/remote-access', '@app.put("/api/remote-access")' in app_py)
    chk('后端默认只绑回环(未启用时)', 'host = "0.0.0.0" if want_external else "127.0.0.1"' in app_py)
    chk('后端空令牌拒绝对外绑定', '拒绝对外绑定' in app_py)
    chk('启动时动态绑定 host', 'uvicorn.run(app, host=_REMOTE_STATE["host"], port=APP_PORT)' in app_py)
    chk('进程已外绑后旧令牌兜底', '_STARTUP_EXTERNAL' in app_py)
    chk('PWA manifest 路由', '@app.get("/manifest.webmanifest")' in app_py)
    chk('/api/config/full 返回 remote_access', 'result["remote_access"]' in app_py)

    # —— 前端令牌层 ——
    chk('API_BASE 动态 (location.origin)', "const API_BASE = (location.protocol === 'http:'" in idx)
    chk('fetch 令牌补丁', 'patchFetchForToken' in idx and '__dcFetchPatched' in idx)
    chk('令牌浮层 showTokenGate', 'function showTokenGate' in idx)
    chk('fetchConfig 401 → 令牌浮层', "if (res.status === 401) { showTokenGate(); return; }" in idx)
    chk('轮询 401 → 令牌浮层', idx.count("showTokenGate(); return;") >= 2)

    # —— 响应式 ——
    chk('移动端媒体查询存在', '@media (max-width: 768px)' in idx)
    chk('汉堡按钮渲染', 'mobile-nav-btn' in idx and 'toggleMobileNav' in idx)
    chk('抽屉样式 (body.nav-open)', 'body.nav-open .sidebar' in idx)
    chk('navigate 收起抽屉', "document.body.classList.remove('nav-open');saveUIState();" in idx)
    chk('点遮罩关抽屉', "closest('.sidebar')" in idx)
    chk('viewport-fit cover', 'viewport-fit=cover' in idx)

    # —— 手机访问设置卡 ——
    chk('genRemoteToken 生成器', 'function genRemoteToken' in idx)
    chk('saveRemoteAccess 保存', 'function saveRemoteAccess' in idx)
    chk('render() 通用草稿回填', 'restoreFormDraft();\n  // 按 editMode.type' in idx or idx.count('restoreFormDraft();') >= 4)

    # —— 下载速度 ——
    chk('EMA 速率计算 noteTransferBytes', 'function noteTransferBytes' in idx)
    chk('速度后缀 speedSuffix', 'function speedSuffix' in idx)
    chk('速率常驻统计条 speedStatPart', 'function speedStatPart' in idx)
    chk('统计条可重渲染 renderStats', 'function renderStats' in idx)
    chk('完成摘要含平均速度', "t('sync_avg_speed')" in idx)
    chk('file 事件也显示速率', "speedSuffix() + ' — ' + elapsedStr())" in idx)

    # —— 目录选择初始路径 ——
    chk('preload pickDirectory 带参', "pickDirectory: (initialDir) => ipcRenderer.invoke('dialog:pickDirectory', initialDir)" in preload)
    chk('main.js defaultPath', 'opts.defaultPath = initialDir' in main_js)
    chk('前端传 initial_dir', "initial_dir: initialDir" in idx)
    chk('后端 askdirectory initialdir', 'initialdir=initial or None' in app_py)
    chk('后端 PickDirRequest', 'class PickDirRequest' in app_py)

    # —— i18n ——
    for key in ('token_gate_title', 'token_gate_hint', 'ra_title', 'ra_hint', 'ra_enable', 'ra_save',
                'ra_saved_restart', 'ra_need_token', 'sync_speed', 'sync_eta', 'sync_avg_speed'):
        chk('i18n key %s 存在' % key, (key + ':{zh:') in idx)
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', default=os.path.join(ROOT, 'index.html'))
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

    tmpdir = os.path.join(os.environ.get('TEMP', '.'), 'padc_mobile_test')
    os.makedirs(tmpdir, exist_ok=True)

    browser_lines = []
    for ws in ('1440,900', '412,900'):
        print()
        print('—— 无头 Chrome 视口 %s ——' % ws)
        lines = run(args.source, chrome, tmpdir, ws)
        if lines is None:
            return 2
        browser_lines += lines
        for line in lines:
            print('  ' + line)

    ok = sum(1 for x in all_lines + browser_lines if x.startswith('PASS'))
    fail = sum(1 for x in all_lines + browser_lines if x.startswith('FAIL'))
    print()
    print('结果: %d 通过 / %d 失败' % (ok, fail))
    return 0 if (fail == 0 and ok > 0) else 1


if __name__ == '__main__':
    sys.exit(main())
