// 阈值告警前端行为测试（v1.4.45）：从 index.html 抽真实 computeAlerts() 执行
import fs from 'fs';

const html = fs.readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const start = html.indexOf('function computeAlerts(){');
const end = html.indexOf('\nfunction updateSidebarAlerts()', start);
if (start < 0 || end < 0) throw new Error('computeAlerts not found');
const code = html.slice(start, end);

const state = {
  monAlerts: [
    { server_id: 'ali', server_name: '阿里云_成都', level: 'bad', title: '内存紧张',
      why: '内存用了 96.0%，已经快满了', duration_min: 5 },
    { server_id: 'tx', server_name: '腾讯云_上海', level: 'warn', title: '内存偏高',
      why: '内存用了 79.1%，swap 有 1533MB 占用但没继续涨', duration_min: 2 },
  ],
  servers: [],
  projects: [],
};
const t = (k) => k;
const daysUntil = () => null;
const escapeHtml = (s) => String(s);
const computeAlerts = new Function('state', 't', 'daysUntil', 'escapeHtml',
  code + '\nreturn computeAlerts;')(state, t, daysUntil, escapeHtml);

let pass = 0, fail = 0;
const check = (name, cond, extra = '') => {
  if (cond) pass++; else { fail++; console.log('FAIL  ' + name + (extra ? ' -> ' + extra : '')); }
};

const a = computeAlerts();
check('监控告警并入侧栏列表', a.length === 2, String(a.length));
check('bad 映射 high', a[0].level === 'high', a[0] && a[0].level);
check('warn 映射 medium', a[1].level === 'medium', a[1] && a[1].level);
check('显示服务器名与结论', a[0].name.includes('阿里云_成都') && a[0].name.includes('内存紧张'), a[0] && a[0].name);
check('显示持续时长', a[0].sub.includes('已持续 5 分钟'), a[0] && a[0].sub);
check('显示归因摘要', a[1].sub.includes('swap 有 1533MB'), a[1] && a[1].sub);
check('点击跳到对应服务器监控', a[0].action === "openServerMonitor('ali')", a[0] && a[0].action);

// 无监控告警时和原有一致（空列表）
state.monAlerts = [];
check('无监控告警时不产生多余项', computeAlerts().length === 0);

console.log(`结果: ${pass} PASS / ${fail} FAIL`);
process.exit(fail ? 1 : 0);
