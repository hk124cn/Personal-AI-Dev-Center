# -*- coding: utf-8 -*-
"""告警外发通知界面烟测（v1.4.50，Chrome 无头 + 假接口响应）。

覆盖：
  1. 顶栏「告警通知」铃铛按钮
  2. openAlertNotifyModal 拉配置并渲染（开关 / 等级 / 冷却 / 渠道 / 最近发送记录）
  3. 渠道类型切换为钉钉 → 出现加签 Secret 输入
  4. 添加渠道 / 保存（POST 载荷为新渠道 + enabled）
  5. 单渠道测试 / 测试已保存渠道（POST /api/alerts/notify/test）
  6. 全程无 JS 异常

用法：python tools/test_alert_notify_ui.py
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
  function chk(name, cond, extra) { out.push((cond ? 'PASS' : 'FAIL') + ' ' + name + (extra ? ' -> ' + extra : '')); }
  function resp(obj) { return Promise.resolve({ ok: true, status: 200, json: function () { return Promise.resolve(obj); } }); }
  var POSTS = [];
  var CFG = {
    enabled: true, notify_recovered: true, min_level: 'warn', cooldown_sec: 300,
    channels: [{ id: 'ch-w1', name: '运维群', type: 'webhook', url: 'https://example.com/hook', secret: '', enabled: true }]
  };
  var LOG = [{ ts: '2026-12-27T10:05:30', channel_id: 'ch-w1', channel: '运维群', type: 'webhook',
               ok: true, status: 200, detail: '', events: 1, text: '触发告警' }];
  try {
    for (var i = 1; i < 200000; i++) { clearInterval(i); clearTimeout(i); }
    var st = document.createElement('style');
    st.textContent = '*,*::before,*::after{animation:none!important;transition:none!important}';
    document.head.appendChild(st);

    window.fetch = function (url, opts) {
      var u = String(url);
      var method = (opts && opts.method) || 'GET';
      if (u.indexOf('/api/alerts/notify/test') >= 0) {
        var body = JSON.parse((opts && opts.body) || '{}');
        POSTS.push({ url: u, body: body });
        if (body.channel) return resp({ ok: true, status: 200, detail: '', success: true });
        return resp({ success: true, results: [{ ok: true, status: 200, detail: '', channel: '运维群' }] });
      }
      if (u.indexOf('/api/alerts/notify') >= 0) {
        if (method === 'POST') {
          var b = JSON.parse((opts && opts.body) || '{}');
          POSTS.push({ url: u, body: b });
          return resp({ success: true, config: b.config });
        }
        return resp({ config: CFG, types: [
          { key: 'wecom', label: '企业微信机器人' }, { key: 'dingtalk', label: '钉钉机器人' },
          { key: 'feishu', label: '飞书机器人' }, { key: 'webhook', label: '自定义 Webhook' }], log: LOG });
      }
      return Promise.resolve({ ok: false, status: 404, json: function () { return Promise.resolve({}); } });
    };
    function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

    (async function () {
      try {
        state.view = 'dashboard';
        render();
        var topBtns = document.querySelectorAll('.topbar-right .btn-icon');
        var titles = Array.prototype.map.call(topBtns, function (b) { return b.getAttribute('title') || ''; });
        chk('顶栏有告警通知铃铛按钮', titles.indexOf('告警通知') >= 0, titles.join(','));

        await openAlertNotifyModal();
        await sleep(30);
        chk('弹窗标题为告警通知', !!(state.modal && String(state.modal.title).indexOf('告警通知') >= 0));
        var mb = document.querySelector('.modal-body');
        var txt = mb.textContent;
        chk('弹窗渲染开关与说明', txt.indexOf('启用告警外发通知') >= 0 && txt.indexOf('最低通知级别') >= 0);
        var urlInput = mb.querySelector('input[name="an_url_ch-w1"]');
        chk('回显已保存渠道 URL', !!(urlInput && urlInput.value === 'https://example.com/hook'));
        chk('回显最近发送记录', txt.indexOf('运维群') >= 0 && mb.querySelectorAll('.tag-green').length >= 1);

        // 切换成钉钉 → 出现加签 Secret 输入
        var sel = mb.querySelector('select[onchange^="anSetChanType"]');
        sel.value = 'dingtalk';
        sel.dispatchEvent(new Event('change', { bubbles: true }));
        await sleep(20);
        mb = document.querySelector('.modal-body');
        var sec = mb.querySelector('input[name="an_secret_ch-w1"]');
        chk('切钉钉后显示加签 Secret 输入', !!(sec && sec.getAttribute('placeholder').indexOf('加签') >= 0));

        // 添加渠道
        var addBtn = Array.prototype.find.call(mb.querySelectorAll('button'), function (b) { return b.textContent.indexOf('添加渠道') >= 0; });
        chk('有添加渠道按钮', !!addBtn);
        addBtn.click();
        await sleep(20);
        mb = document.querySelector('.modal-body');
        var rows = mb.querySelectorAll('input[name^="an_url_"]');
        chk('添加后出现 2 个渠道', rows.length === 2, String(rows.length));
        var newUrl = rows[1];
        newUrl.value = 'https://example.com/new-hook';
        newUrl.dispatchEvent(new Event('input', { bubbles: true }));
        chk('新渠道输入同步进草稿', AN.draft.channels.length === 2 && AN.draft.channels[1].url === 'https://example.com/new-hook');

        // 保存
        await anSave();
        await sleep(20);
        var savePost = POSTS.filter(function (x) { return x.url.indexOf('/api/alerts/notify') >= 0 && x.url.indexOf('/test') < 0; })[0];
        chk('保存 POST /api/alerts/notify', !!savePost && savePost.body.config.channels.length === 2,
            savePost ? JSON.stringify(savePost.body.config.channels.map(function (c) { return c.url; })) : 'none');
        chk('保存载荷保留启用开关', !!savePost && savePost.body.config.enabled === true && savePost.body.config.cooldown_sec === 300);

        // 测试单渠道 / 全部
        await anTestChan(0);
        await sleep(10);
        var tPost = POSTS.filter(function (x) { return x.url.indexOf('/api/alerts/notify/test') >= 0; });
        chk('单渠道测试带上 channel', tPost.length === 1 && tPost[0].body.channel && tPost[0].body.channel.url === 'https://example.com/hook');
        await anTestSaved();
        await sleep(10);
        tPost = POSTS.filter(function (x) { return x.url.indexOf('/api/alerts/notify/test') >= 0; });
        chk('测试已保存渠道发空对象', tPost.length === 2 && Object.keys(tPost[1].body).length === 0);
        closeModal();
        chk('关闭弹窗后 state.modal 清空', state.modal === null);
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
    tmpdir = os.path.join(tempfile.gettempdir(), 'padc_alert_notify_ui')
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
