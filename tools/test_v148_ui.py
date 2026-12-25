# -*- coding: utf-8 -*-
"""v1.4.48 新界面真实浏览器烟测（Chrome 无头，不联网、用假接口响应）。

覆盖：
  1. 顶栏「全局搜索」「事件历史」按钮已渲染
  2. 事件历史弹窗：按天卡片、事件、服务器峰值正常渲染
  3. Ctrl+K 全局搜索浮层：输入过滤命中服务器、选中后打开详情、Esc/选择后关闭
  4. 服务器详情出现「文件管理」入口；SFTP 弹窗列表/文本预览/新建目录请求正常
  5. 全程无 JS 异常

用法：python tools/test_v148_ui.py
"""
import io
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shot_variants import find_chrome  # noqa: E402

CHROME_FLAGS = [
    '--headless=new', '--disable-gpu', '--no-sandbox',
    '--allow-file-access-from-files', '--disable-extensions',
    '--virtual-time-budget=12000',
]

INJECT = r'''
<script>
setTimeout(function () {
  var out = [];
  function chk(name, cond) { out.push((cond ? 'PASS' : 'FAIL') + ' ' + name); }
  function resp(obj) { return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve(obj); } }); }
  var NET = [];
  try {
    for (var i = 1; i < 200000; i++) { clearInterval(i); clearTimeout(i); }
    var st = document.createElement('style');
    st.textContent = '*,*::before,*::after{animation:none!important;transition:none!important}';
    document.head.appendChild(st);

    window.confirm = function () { return true; };
    window.prompt = function () { return 'newdir'; };
    window.fetch = function (url) {
      var u = String(url);
      NET.push(u);
      if (u.indexOf('/api/alerts/history') >= 0) {
        return resp({ today: '2026-12-25', keep_days: 14, days: [
          { date: '2026-12-25', triggered: 1, recovered: 0, bad: 1, warn: 0,
            events: [{ ts: '2026-12-25T10:05:00', kind: 'triggered', server_id: 'tx',
                       server_name: '腾讯云_上海', level: 'bad', title: '内存紧张', why: '内存快满了' }],
            servers: { tx: { cpu_max: 88.5, mem_max: 91.2, disk_max: 60.0, swap_max: 300, samples: 12 } } },
          { date: '2026-12-24', triggered: 0, recovered: 0, bad: 0, warn: 0, events: [], servers: {} }
        ]});
      }
      if (u.indexOf('/api/kb/docs') >= 0) {
        return resp([{ id: 'kb1', title: 'Nginx 反代笔记', category: '运维笔记', tags: ['nginx'], excerpt: '' }]);
      }
      if (u.indexOf('/api/sftp/tx/list') >= 0) {
        return resp({ server_id: 'tx', path: '/home/tester', parent: null,
          roots: ['/home/tester', '/opt/app'], home: '/home/tester', entries: [
            { name: 'a.txt', path: '/home/tester/a.txt', is_dir: false, size: 12, mtime: 1700000000 },
            { name: 'notes', path: '/home/tester/notes', is_dir: true, size: 0, mtime: 1700000000 }
          ] });
      }
      if (u.indexOf('/api/sftp/tx/read') >= 0) {
        return resp({ path: '/home/tester/a.txt', size: 12, truncated: false, binary: false, text: 'hello world\n' });
      }
      if (u.indexOf('/api/sftp/tx/mkdir') >= 0) return resp({ success: true, path: '/home/tester/newdir' });
      return Promise.resolve({ ok: false, status: 404, json: function () { return Promise.resolve({}); } });
    };
    function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

    (async function () {
      try {
        // 用 demo 初始 state，别让启动时的 404 轮询覆盖掉
        state.view = 'dashboard';
        render();
        var topBtns = document.querySelectorAll('.topbar-right .btn-icon');
        var titles = Array.prototype.map.call(topBtns, function (b) { return b.getAttribute('title') || ''; });
        chk('顶栏有全局搜索按钮', titles.some(function (x) { return x.indexOf('全局搜索') >= 0; }));
        chk('顶栏有事件历史按钮', titles.some(function (x) { return x.indexOf('事件历史') >= 0; }));

        // ---------- 事件历史 ----------
        await openHistoryModal();
        await sleep(50);
        var dayCards = document.querySelectorAll('.hist-day');
        chk('历史弹窗按天卡片渲染 (2 天)', dayCards.length === 2, String(dayCards.length));
        var histText = document.querySelector('.modal-body').textContent;
        chk('历史弹窗显示服务器名/告警标题', histText.indexOf('腾讯云_上海') >= 0 && histText.indexOf('内存紧张') >= 0);
        chk('历史弹窗显示服务器峰值', histText.indexOf('88.5%') >= 0 && histText.indexOf('采样 12 次') >= 0);
        chk('历史弹窗含「今天」标记', histText.indexOf('今天') >= 0);
        chk('历史接口使用 7 天参数', NET.some(function (u) { return u.indexOf('/api/alerts/history?days=7') >= 0; }));
        closeModal();

        // ---------- 全局搜索 ----------
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }));
        await sleep(30);
        chk('Ctrl+K 打开搜索浮层', !!document.getElementById('dc-search-overlay'));
        var inp = document.getElementById('dc-search-input');
        inp.value = '腾讯';
        inp.dispatchEvent(new Event('input', { bubbles: true }));
        await sleep(20);
        var items = document.querySelectorAll('#dc-search-list .gs-item');
        chk('输入过滤命中服务器', items.length >= 1 &&
            document.querySelector('#dc-search-list .gs-item .gs-item-title').textContent.indexOf('腾讯') >= 0,
            String(items.length));
        pickGlobalSearch();
        await sleep(30);
        chk('选中结果后关闭浮层', !document.getElementById('dc-search-overlay'));
        chk('选中服务器打开详情弹窗', !!(state.modal && /腾讯/.test(state.modal.title || '')), state.modal && state.modal.title);
        closeModal();

        // Esc 关闭搜索且不误关底层弹窗
        openGlobalSearch();
        await sleep(10);
        document.getElementById('dc-search-input').dispatchEvent(
          new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
        await sleep(10);
        chk('Esc 关闭搜索浮层', !document.getElementById('dc-search-overlay'));

        // ---------- 服务器详情 + SFTP ----------
        openServerDetail('tx');
        var bodyTxt = document.querySelector('.modal-body').textContent;
        chk('服务器详情有「文件管理」入口', bodyTxt.indexOf('文件管理') >= 0);
        closeModal();

        openSftp('tx');
        await sleep(80);
        chk('SFTP 弹窗已打开', !!(state.modal && /文件管理/.test(state.modal.title || '')));
        var rows = document.querySelectorAll('.sftp-list .sftp-row');
        chk('SFTP 列表渲染 2 项', rows.length === 2, String(rows.length));
        chk('SFTP 显示允许访问根目录', document.querySelector('.sftp-roots').textContent.indexOf('/opt/app') >= 0);
        chk('SFTP 显示当前路径', document.querySelector('.sftp-path').textContent === '/home/tester');
        // 文本预览
        await sftpPreview({ dataset: { name: 'a.txt' } });
        await sleep(30);
        var pre = document.querySelector('.sftp-preview pre');
        chk('SFTP 文本预览显示内容', !!(pre && pre.textContent.indexOf('hello world') >= 0));
        // 新建目录
        await sftpMkdir();
        await sleep(60);
        chk('SFTP 新建目录发出 mkdir 请求', NET.some(function (u) { return u.indexOf('/api/sftp/tx/mkdir') >= 0; }));
        closeModal();
        chk('关闭弹窗清空 SFTP 状态', _sftp === null);
      } catch (e) {
        out.push('FAIL 注入异常: ' + (e && e.message));
      }
      var d = document.createElement('div');
      d.id = 'TESTRESULT';
      d.setAttribute('data-result', out.join(' | '));
      document.body.appendChild(d);
      document.title = 'TESTDONE';
    })();
  } catch (e) {
    out.push('FAIL 注入异常: ' + (e && e.message));
    var d0 = document.createElement('div');
    d0.id = 'TESTRESULT';
    d0.setAttribute('data-result', out.join(' | '));
    document.body.appendChild(d0);
    document.title = 'TESTDONE';
  }
}, 600);
</script>
'''


def main():
    chrome = find_chrome()
    if not chrome:
        print('ERROR: 找不到 Chrome/Edge', file=sys.stderr)
        return 2
    src = io.open(os.path.join(ROOT, 'index.html'), encoding='utf-8').read()
    tmpdir = os.path.join(tempfile.gettempdir(), 'padc_v148_ui')
    os.makedirs(tmpdir, exist_ok=True)
    page = os.path.join(tmpdir, 'ui_test.html')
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
        print('FAIL 没取到测试结果（注入未执行？）')
        print((dom or r.stderr or '')[-500:])
        return 1
    items = [x.strip() for x in m.group(1).split('|') if x.strip()]
    passed = sum(1 for x in items if x.startswith('PASS'))
    for x in items:
        if not x.startswith('PASS'):
            print(x)
    print('结果: %d/%d 通过' % (passed, len(items)))
    return 0 if passed == len(items) and items else 1


if __name__ == '__main__':
    sys.exit(main())
