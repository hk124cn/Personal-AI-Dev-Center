// 仪表盘监控卡 SSH 按钮回归（v1.4.32）
// 从 index.html 抽真实函数执行，守住：两种视图都渲染 SSH 按钮 / stopPropagation /
// 无 sshUser 不显示 / 切视图重建 lucide 图标（否则按钮里图标消失）。
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const HTML = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');

const grab = (name) => {
  const i = HTML.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('missing fn ' + name);
  let d = 0, started = false, j = i;
  for (; j < HTML.length; j++) {
    if (HTML[j] === '{') { d++; started = true; }
    else if (HTML[j] === '}') { d--; if (started && d === 0) { j++; break; } }
  }
  return HTML.slice(i, j);
};

const parts = [grab('dashSshBtn'), grab('renderDashMonRingGrid'), grab('renderDashMonBarList')];
const stub = `const t=(k)=>k, icon=(n)=>'<i data-lucide="'+n+'"></i>', benchScoreBadge=()=>'',
  escapeHtml=(s)=>String(s), statusText=(s)=>s, dotClass=(s)=>s, pctColor=()=>'#0f0',
  explainChipHTML=()=>'';  // v1.4.42 新增：本用例只测 SSH 按钮，摘要不参与
  let state={servers:[], _mon:{}, dashMonMode:'ring'};`;
const body = stub + '\n' + parts.join('\n') + `
const srv={id:'gcp',name:'GCP',ip:'35.x.x.x',sshPort:22,sshUser:'qinwei129',sshKey:'/k/id',cpu:2,ram:1,region:'us',status:'online'};
const local={id:'local',name:'本地',ip:'',sshPort:22,sshUser:'',sshKey:'',cpu:4,ram:16,region:'',status:'local'};
state.servers=[srv,local];
return {
  'SSH 按钮含 SSH 文案': dashSshBtn(srv).includes('SSH'),
  'SSH 按钮阻止冒泡（防误开监控弹窗）': dashSshBtn(srv).includes('event.stopPropagation()'),
  'SSH 按钮调用 sshLogin': dashSshBtn(srv).includes('sshLogin('),
  'SSH 按钮带 terminal 图标': dashSshBtn(srv).includes('data-lucide="terminal"'),
  '环形卡视图渲染 SSH 按钮': renderDashMonRingGrid().includes('dash-mon-ssh'),
  '列表行视图渲染 SSH 按钮': renderDashMonBarList().includes('dash-mon-ssh'),
  '无 sshUser 的服务器不显示按钮': dashSshBtn(local)==='',
  '环形卡只渲染一次（不多余重复）': (renderDashMonRingGrid().match(/sshLogin/g)||[]).length===1,
  '列表行只渲染一次': (renderDashMonBarList().match(/sshLogin/g)||[]).length===1,
  '切换视图后重建 lucide 图标': ${/if\(window\.lucide\) lucide\.createIcons\(\);\s*\n\s*document\.querySelectorAll\('\.dash-mon-toggle/.test(HTML)}
};`;
const out = new Function(body)();
let pass = 0, total = 0;
for (const [k, v] of Object.entries(out)) {
  total++;
  if (v) pass++;
  console.log((v ? 'PASS  ' : 'FAIL  ') + k);
}
console.log('----');
console.log(`结果: ${pass} PASS / ${total - pass} FAIL`);
process.exit(pass === total ? 0 : 1);
