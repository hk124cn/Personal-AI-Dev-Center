// 全局搜索（Ctrl+K，v1.4.48）前端自测：从 index.html 抽真实函数执行
import fs from 'fs';

const html = fs.readFileSync(new URL('../index.html', import.meta.url), 'utf8');
function extract(startMarker, endMarker) {
  const s = html.indexOf(startMarker);
  if (s < 0) throw new Error('start not found: ' + startMarker);
  const e = html.indexOf(endMarker, s + 1);
  if (e < 0) throw new Error('end not found: ' + endMarker);
  return html.slice(s, e);
}

let pass = 0, fail = 0;
const check = (name, cond, extra = '') => {
  if (cond) pass++; else { fail++; console.log('FAIL  ' + name + (extra ? ' -> ' + extra : '')); }
};

const filterCode = extract('function filterSearchItems(index, q){', '\nfunction buildSearchIndex(');
const filterSearchItems = new Function(filterCode + '\nreturn filterSearchItems;')();

// ---------- 1) filterSearchItems ----------
const sample = [
  {type:'page', typeLabel:'页面', title:'服务器管理', sub:'跳转到 服务器管理', keywords:['servers']},
  {type:'server', typeLabel:'服务器', title:'腾讯云_上海', sub:'124.222.231.224 · 腾讯云 · 上海', keywords:['tx','腾讯云','上海','Ubuntu']},
  {type:'project', typeLabel:'项目', title:'AI 客服系统', sub:'基于 LLM 的智能客服 · Claude Code', keywords:['ai-chatbot','Claude Code','React']},
  {type:'asset', typeLabel:'资产', title:'日本手机号', sub:'SIM · 尾号 1234', keywords:['sim','povo']},
  {type:'kb', typeLabel:'知识库', title:'Nginx 反代笔记', sub:'运维笔记 #nginx', keywords:['nginx','运维']},
];

check('空查询返回全部（≤40）', filterSearchItems(sample, '').length === sample.length);
check('纯空格查询按空处理', filterSearchItems(sample, '   ').length === sample.length);
check('按标题命中', filterSearchItems(sample, '腾讯').some(x => x.title === '腾讯云_上海'));
check('按关键词/副标题命中', filterSearchItems(sample, 'claude').some(x => x.type === 'project'));
check('按 keywords 命中', filterSearchItems(sample, 'povo').some(x => x.type === 'asset'));
check('大小写不敏感', filterSearchItems(sample, 'NGINX').length === 1);
check('多词全部命中', filterSearchItems(sample, '项目 客服').some(x => x.type === 'project'));
check('多词有一项不命中则过滤', filterSearchItems(sample, '腾讯 不存在').length === 0);
check('无匹配返回空', filterSearchItems(sample, 'zzz-no-match').length === 0);
check('精确标题优先于子串', (() => {
  const items = [
    {type:'page', title:'服务器管理', sub:'', keywords:[]},
    {type:'page', title:'服务器', sub:'', keywords:[]},
  ];
  return filterSearchItems(items, '服务器')[0].title === '服务器';
})());
check('同标题时数据类排在页面类前', (() => {
  const items = [
    {type:'page', typeLabel:'页面', title:'设置', sub:'', keywords:[]},
    {type:'server', typeLabel:'服务器', title:'设置', sub:'', keywords:[]},
  ];
  return filterSearchItems(items, '设置')[0].type === 'server';
})());
check('结果上限 40', (() => {
  const many = Array.from({length: 60}, (_, i) => ({type:'page', title:'项目' + i, sub:'', keywords:[]}));
  return filterSearchItems(many, '项目').length === 40;
})());
check('空查询也截断到 40', (() => {
  const many = Array.from({length: 60}, (_, i) => ({type:'page', title:'x' + i, sub:'', keywords:[]}));
  return filterSearchItems(many, '').length === 40;
})());
check('非数组索引不崩', filterSearchItems(null, 'x').length === 0);

// ---------- 2) buildSearchIndex ----------
const buildCode = extract('function buildSearchIndex(kbDocs){', '\nfunction closeGlobalSearch(');
const calls = [];
const mkStub = (name) => (...args) => calls.push([name, ...args]);
const state = {
  servers: [
    {id:'tx', name:'腾讯云_上海', ip:'124.222.231.224', provider:'腾讯云', region:'上海', os:'Ubuntu'},
    {id:'future', name:'计划中机器', ip:'', provider:'', region:'', os:''},
  ],
  projects: [{id:'p1', name:'AI 客服系统', desc:'智能客服', agent:'Claude Code', server:'tx', techStack:['React'], remote_path:'/opt/a'}],
  domains: [{id:'d1', name:'auto-claw.cn', registrar:'阿里云', expiry:'2027-01-01', note:'品牌站', subdomains:[{name:'www', value:'1.2.3.4'}]}],
  assets: [{id:'a1', name:'日本手机号', category:'sim', provider:'povo', phone_number:'08012341234', note:'保号', email:'', last_four:''}],
  agents: [{id:'ag1', name:'Claude Code', desc:'编码', llm_provider:'商汤', llm_model:'deepseek', icon:'bot'}],
};
const buildSearchIndex = new Function(
  'state', 'setTimeout', 'openServerDetail', 'openProjectDetail', 'editDomain', 'viewAsset',
  'navigate', 'openKbEditor', 'openHistoryModal', 'addProject', 'addServer', 'openSettingsModal', 'openLogViewer',
  buildCode + '\nreturn buildSearchIndex;'
)(
  state, (fn) => fn(),
  mkStub('openServerDetail'), mkStub('openProjectDetail'), mkStub('editDomain'), mkStub('viewAsset'),
  mkStub('navigate'), mkStub('openKbEditor'), mkStub('openHistoryModal'), mkStub('addProject'),
  mkStub('addServer'), mkStub('openSettingsModal'), mkStub('openLogViewer')
);

const index = buildSearchIndex([{id:'kb1', title:'Nginx 反代笔记', category:'运维笔记', tags:['nginx'], excerpt:'', body:''}]);
const byType = (t) => index.filter(x => x.type === t);
check('索引不含 future 占位服务器', !index.some(x => x.title === '计划中机器'));
check('服务器入索引', byType('server').length === 1 && byType('server')[0].keywords.includes('tx'));
check('项目入索引（含技术栈关键词）', byType('project').length === 1 && byType('project')[0].keywords.includes('React'));
check('域名入索引（含二级域名关键词）', byType('domain').length === 1 &&
  byType('domain')[0].keywords.some(k => String(k).includes('www')));
check('资产入索引（手机号尾号）', byType('asset')[0].sub.includes('1234'));
check('Agent 入索引', byType('agent').length === 1);
check('知识库文档入索引', byType('kb').length === 1 && byType('kb')[0].title === 'Nginx 反代笔记');
check('页面入口 9 个', byType('page').length === 9, String(byType('page').length));
check('操作入口含事件历史', byType('action').some(x => x.title.includes('事件历史')));

byType('server')[0].run();
check('服务器 run 打开详情', calls.some(c => c[0] === 'openServerDetail' && c[1] === 'tx'));
byType('project')[0].run();
check('项目 run 打开详情', calls.some(c => c[0] === 'openProjectDetail' && c[1] === 'p1'));
byType('domain')[0].run();
check('域名 run 打开编辑', calls.some(c => c[0] === 'editDomain' && c[1] === 'd1'));
byType('asset')[0].run();
check('资产 run 打开详情', calls.some(c => c[0] === 'viewAsset' && c[1] === 'a1'));
byType('kb')[0].run();
check('知识库 run 先跳知识库再打开文档', calls.some(c => c[0] === 'navigate' && c[1] === 'knowledge') &&
  calls.some(c => c[0] === 'openKbEditor' && c[1] === 'kb1'));
byType('action').find(x => x.title.includes('事件历史')).run();
check('事件历史操作可执行', calls.some(c => c[0] === 'openHistoryModal'));

// ---------- 3) 静态接入 ----------
check('Ctrl/Cmd+K 快捷键绑定', html.includes("e.key==='k'||e.key==='K'"));
check('顶栏有全局搜索按钮', html.includes('onclick="openGlobalSearch()"'));
check('搜索弹层存在', html.includes("el.id = 'dc-search-overlay'"));
check('键盘上下选择与回车', html.includes('function moveGlobalSearch') && html.includes('function pickGlobalSearch'));
check('异步并入知识库文档', html.includes("fetch(API_BASE + '/api/kb/docs')"));
check('搜索时 Esc 不再关底层弹窗', html.includes('if(_gsState){closeGlobalSearch();return}'));

console.log(`结果: ${pass} PASS / ${fail} FAIL`);
process.exit(fail ? 1 : 0);
