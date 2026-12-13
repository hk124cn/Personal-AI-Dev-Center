// 跑分进度流断线自测（v1.4.39）：读到一半断了 ≠ 连接失败
//
// 起因（2026-12-13 真实情况）：电脑 11:55 进待机，跑分弹窗显示「连接失败：network error」，
// 段列表停在「进行中」、历史也不刷新 —— 其实后端跑分线程照跑，11:59 正常跑完存盘。
//
// 直接从 index.html 抽真实函数（benchStreamSSE / benchFreshItem / benchHistToDone / benchWaitBg /
// benchRunOnce / benchShowBg / benchRun），套最小 stub 运行，避免手写副本与源码漂移。
// 不连任何后端：fetch 全是假的。
//
// 用法: node tools/test_bench_stream.mjs

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import vm from 'node:vm';

const here = dirname(fileURLToPath(import.meta.url));
const html = readFileSync(join(here, '..', 'index.html'), 'utf8');

// ---- 1. 抽取源码 --------------------------------------------------------- //
function grab(name) {
  const i = html.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('index.html 里找不到 function ' + name);
  let depth = 0, started = false;
  for (let j = i; j < html.length; j++) {
    const c = html[j];
    if (c === '{') { depth++; started = true; }
    else if (c === '}') { depth--; if (started && depth === 0) return html.slice(i, j + 1); }
  }
  throw new Error('花括号配不平：' + name);
}
const NAMES = ['benchStreamSSE', 'benchFreshItem', 'benchHistToDone', 'benchWaitBg',
               'benchRunOnce', 'benchShowBg', 'benchRun'];
const snippet = NAMES.map(grab).join('\n');

// ---- 2. 最小 stub -------------------------------------------------------- //
const ZH = {
  bench_stream_lost: 'LOST', bench_bg_nodata: 'NODATA', bench_bg_tip: 'BGTIP',
  bench_bg_running: 'BGRUN', bench_bg_done: 'BGDONE', bench_min: '分钟', bench_lowprio_tag: '低优先级',
  bench_bg_refresh: '刷新', bench_bg_cancel: '取消', bench_busy: 'BUSY',
  bench_pre_title: '预检',
};
const elements = {};
const rendered = [], loads = [], progress = [];
const sb = {
  _benchState: {},
  API_BASE: 'http://test',
  t: (k) => ZH[k] ?? k,
  icon: (n) => `<i data-lucide="${n}"></i>`,
  escapeHtml: (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;'),
  TextDecoder, AbortController, console,
  // 轮询间隔（5 秒 / 10 秒）压到几毫秒，测试不用真等
  setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms || 0, 5)),
  clearTimeout,
  fetch: (...a) => sb.__fetch(...a),
  window: {},
  document: { getElementById: (id) => elements[id] || null },
  benchRenderResult: (d) => rendered.push(d),
  benchLoadHistory: (sid) => loads.push(sid),
  benchSetProgress: (msg, done) => progress.push([msg, !!done]),
  benchFinishRun: () => { sb._benchState.running = false; sb._benchState.es = null; },
  benchArmCancelTimer: () => {},
  benchSegsHTML: () => '', benchPreText: () => '', benchAgentsHTML: () => '',
};
vm.createContext(sb);
vm.runInContext(snippet, sb);

const enc = new TextEncoder();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// 一个「200 + 流式 body」的假响应：先吐 chunks，再按 endWith 收尾（'done' = 正常结束；Error = 读的时候抛）
function streamResponse(chunks, endWith) {
  let i = 0;
  return {
    ok: true, status: 200, json: async () => ({}),
    body: { getReader() { return { read() {
      if (i < chunks.length) return Promise.resolve({ done: false, value: enc.encode(chunks[i++]) });
      if (endWith === 'done') return Promise.resolve({ done: true });
      return Promise.reject(endWith);
    } }; } },
  };
}
const ev = (o) => 'data: ' + JSON.stringify(o) + '\n\n';
const netErr = () => new TypeError('network error');
const abortErr = () => { const e = new Error('The user aborted a request.'); e.name = 'AbortError'; return e; };

async function runStream() {
  const out = { events: [], ends: [], errors: [] };
  sb.benchStreamSSE('http://test/api/bench/s1', {
    onEvent: (d) => { out.events.push(d.phase); if (d.phase === 'boom') throw new Error('render bug'); },
    onEnd: (e) => out.ends.push(e === undefined ? 'clean' : String(e && e.message)),
    onError: (m, s) => out.errors.push([m, s]),
  });
  await sleep(40);
  return out;
}

let pass = 0, fail = 0;
function check(label, cond, extra = '') {
  if (cond) { pass++; console.log(`  PASS  ${label}`); }
  else { fail++; console.log(`  FAIL  ${label}${extra ? '  <- ' + extra : ''}`); }
}

// ---- 3. benchStreamSSE：四种收尾 ------------------------------------------ //
console.log('benchStreamSSE');
sb._benchState = {};
sb.__fetch = async () => streamResponse([ev({ phase: 'start' }), ev({ phase: 'progress' })], netErr());
let r = await runStream();
check('读到一半断网 → 走「流断了」（onEnd），不报连接失败',
  r.ends.length === 1 && r.ends[0] === 'network error' && r.errors.length === 0, JSON.stringify(r));
check('断之前的事件照常收到', r.events.join(',') === 'start,progress', r.events.join(','));

sb.__fetch = async () => { throw new TypeError('Failed to fetch'); };
r = await runStream();
check('一开始就连不上（后端没开）→ 仍是连接失败（onError）',
  r.errors.length === 1 && r.errors[0][0] === 'Failed to fetch' && r.ends.length === 0, JSON.stringify(r));

sb.__fetch = async () => ({ ok: false, status: 409, json: async () => ({ detail: '这台服务器正在跑分' }), body: null });
r = await runStream();
check('409（这台正在跑）→ onError 带状态码',
  r.errors.length === 1 && r.errors[0][0] === '这台服务器正在跑分' && r.errors[0][1] === 409 && r.ends.length === 0,
  JSON.stringify(r));

sb.__fetch = async () => streamResponse([ev({ phase: 'start' })], abortErr());
r = await runStream();
check('主动取消（AbortError）→ 不出声', r.ends.length === 0 && r.errors.length === 0, JSON.stringify(r));

sb.__fetch = async () => streamResponse([ev({ phase: 'start' })], 'done');
r = await runStream();
check('流正常结束但没收到 done → onEnd（和以前一样）',
  r.ends.length === 1 && r.ends[0] === 'clean' && r.errors.length === 0, JSON.stringify(r));

sb.__fetch = async () => streamResponse([ev({ phase: 'start' }), ev({ phase: 'boom' })], 'done');
r = await runStream();
check('前端自己处理事件时抛错 → 仍报出来（onError），不被当成断线吞掉',
  r.errors.length === 1 && /render bug/.test(r.errors[0][0]) && r.ends.length === 0, JSON.stringify(r));

// ---- 4. 历史里认出「刚跑完的那条」 ------------------------------------------ //
console.log('benchFreshItem / benchHistToDone');
const since = Math.floor(Date.now() / 1000);
const fresh = {
  status: 'complete', saved_at: since + 420, collected_at: since + 420, profile: 'full', low_priority: true,
  score: { total_score: 46.7, total_grade: '一般' }, raw: { cpu_cores: 2 }, latency_groups: {},
  segments: [{ key: 'base', label: '基础体检', status: 'ok', elapsed_sec: 77.9 },
             { key: 'yabs_net', label: '带宽', status: 'skipped', reason: '低优先级不压带宽' }],
  preflight: { mem_avail_mb: 334, cores: 2 }, notes: ['n1'], agents: { pending: false, detected: [] },
};
const stale = { ...fresh, saved_at: since - 86400 * 10, collected_at: since - 86400 * 10, score: { total_score: 67.8 } };
check('开跑之后存的 → 认得出', sb.benchFreshItem([fresh, stale], since) === fresh);
check('最新一条是更早的旧结果（这次一段都没存）→ 不拿旧的冒充', sb.benchFreshItem([stale], since) === null);
check('允许 60 秒时钟差（手机访问）', sb.benchFreshItem([{ ...fresh, saved_at: since - 30 }], since) !== null);
check('没有开跑时刻 → 不认', sb.benchFreshItem([fresh], 0) === null && sb.benchFreshItem([], since) === null);
const d0 = sb.benchHistToDone(fresh);
check('历史一条 → done 形状（分数、分段用时、预检、备注、常驻助手都在）',
  d0.phase === 'done' && d0.status === 'complete' && d0.score.total_score === 46.7
  && d0.result.segments[0].elapsed_sec === 77.9 && d0.result.preflight.mem_avail_mb === 334
  && d0.result.notes[0] === 'n1' && d0.result.agents.pending === false
  && d0.result.collected_at === fresh.collected_at && d0.result.profile === 'full' && d0.result.low_priority === true,
  JSON.stringify(d0).slice(0, 200));

// ---- 5. 批量跑分：流断了 → 等后台跑完拿结果 -------------------------------- //
console.log('benchRunOnce（批量）');
function histFetch(script) {
  let polls = 0;
  const f = async (url) => {
    if (url.includes('/history')) { polls++; return { ok: true, json: async () => script(polls) }; }
    return f.stream();
  };
  f.polls = () => polls;
  return f;
}
const nowItem = () => ({ ...fresh, saved_at: Date.now() / 1000 + 1, collected_at: Date.now() / 1000 + 1 });
let hf = histFetch((n) => (n < 3 ? { running: { profile: 'quick', started_at: since }, items: [] }
                                 : { running: null, items: [nowItem(), stale] }));
hf.stream = () => streamResponse([ev({ phase: 'start' })], netErr());
sb.__fetch = hf;
let got = null, err = null;
try { got = await sb.benchRunOnce('s1', 'quick', true, false); } catch (e) { err = e; }
check('断线后等到后台跑完 → 拿到这次的分数（不再算失败）',
  !err && got && got.score.total_score === 46.7 && got.result.segments.length === 2, String(err && err.message));
check('等的时候问了历史、跑完就停（3 次）', hf.polls() === 3, String(hf.polls()));

hf = histFetch(() => ({ running: null, items: [stale] }));
hf.stream = () => streamResponse([ev({ phase: 'start' })], netErr());
sb.__fetch = hf;
got = null; err = null;
try { got = await sb.benchRunOnce('s1', 'quick', true, false); } catch (e) { err = e; }
check('后台那次没存下结果 → 报「没有存下结果」，不拿旧分数冒充',
  !got && err && err.message === 'NODATA', String(err && err.message));

hf = histFetch(() => { throw new Error('不该问历史'); });
hf.stream = () => streamResponse([ev({ phase: 'start' }), ev({ phase: 'done', score: { total_score: 80 } })], 'done');
sb.__fetch = hf;
got = null; err = null;
try { got = await sb.benchRunOnce('s1', 'quick', true, false); } catch (e) { err = e; }
await sleep(20);
check('正常收到 done → 直接用，不去问历史',
  !err && got && got.score.total_score === 80 && hf.polls() === 0, String(err && err.message));

hf = histFetch(() => { throw new Error('不该问历史'); });
hf.stream = () => streamResponse([ev({ phase: 'error', message: 'SSH 连接失败' })], 'done');
sb.__fetch = hf;
got = null; err = null;
try { got = await sb.benchRunOnce('s1', 'quick', true, false); } catch (e) { err = e; }
await sleep(20);
check('后端报错 → 照旧算失败，不去问历史',
  !got && err && err.message === 'SSH 连接失败' && hf.polls() === 0, String(err && err.message));

// ---- 6. 跑分弹窗：后台跑分的显示和跑完自动出结果 ---------------------------- //
console.log('benchShowBg（弹窗）');
function resetDom() {
  elements['bench-run-btn'] = { disabled: false, title: '' };
  elements['bench-body'] = { innerHTML: '' };
  elements['bench-hist'] = {};
  rendered.length = 0;
}
const info = { profile: 'full', low_priority: true, started_at: since - 5, message: '磁盘深度测试（fio）…' };

resetDom();
sb._benchState = { sid: 's1', running: false, bgRunning: true, bgLost: true, bgSince: since };
sb.benchShowBg('s1', info, []);
let body = elements['bench-body'].innerHTML;
check('断线后还在跑 → 显示「正在后台跑分」+ 当前进度 + 为什么断了',
  body.includes('BGRUN') && body.includes('磁盘深度测试') && body.includes('LOST') && !body.includes('BGTIP'),
  body.slice(0, 160));
check('后台在跑时「开始跑分」按钮锁住', elements['bench-run-btn'].disabled === true);
check('开跑时刻改用后端记的', sb._benchState.bgSince === since - 5, String(sb._benchState.bgSince));

sb.benchShowBg('s1', null, [nowItem(), stale]);
check('后台跑完 → 直接画出这次的结果', rendered.length === 1 && rendered[0].score.total_score === 46.7,
  String(rendered.length));
check('画出来的结果记进 _benchState.result', sb._benchState.result === rendered[0]);
check('跑完后按钮解锁、不再轮询', elements['bench-run-btn'].disabled === false
  && sb._benchState.bgRunning === false && sb._benchState.bgLost === false);

resetDom();
sb._benchState = { sid: 's1', running: false, bgRunning: true, bgSince: since };
sb.benchShowBg('s1', null, [stale]);
check('跑完了但没存下新结果 → 回落到「结果见下方历史」，不画旧的',
  rendered.length === 0 && elements['bench-body'].innerHTML.includes('BGDONE'));

resetDom();
sb._benchState = { sid: 's1', running: false };
sb.benchShowBg('s1', info, []);
body = elements['bench-body'].innerHTML;
check('弹窗重新打开时看到后台在跑（不是断线）→ 照旧的提示文字', body.includes('BGTIP') && !body.includes('LOST'));
sb.benchShowBg('s1', null, [nowItem()]);
check('……这种情况跑完也直接出结果', rendered.length === 1);

resetDom();
sb._benchState = { sid: 's1', running: true, bgRunning: true, bgSince: since };
sb.benchShowBg('s1', null, [nowItem()]);
check('弹窗里又开了一次新跑分 → 不拿历史盖掉', rendered.length === 0);

// ---- 7. 跑分弹窗：开始跑分后进度流断了 -------------------------------------- //
console.log('benchRun（弹窗）');
resetDom();
progress.length = 0; loads.length = 0;
sb._benchState = { sid: 's1', profile: 'full', lowPrio: true, pauseAgents: true, running: false };
sb.__fetch = async () => streamResponse([ev({ phase: 'start', message: '开始跑分' }),
  ev({ phase: 'progress', message: '磁盘深度测试（fio）…' })], netErr());
sb.benchRun();
await sleep(40);
const msgs = progress.map((p) => p[0]);
check('不再显示「连接失败」', !msgs.some((m) => String(m).startsWith('连接失败')), msgs.join(' | '));
check('显示「进度显示断了、后台继续」', msgs.includes('LOST'), msgs.join(' | '));
check('转去等后台那次（拉历史 + 记下开跑时刻）', loads.includes('s1') && sb._benchState.bgRunning === true
  && sb._benchState.bgLost === true && typeof sb._benchState.bgSince === 'number'
  && Math.abs(sb._benchState.bgSince - Date.now() / 1000) < 60, JSON.stringify(sb._benchState).slice(0, 160));
check('本次跑分在这个弹窗里收尾（按钮可再点）', sb._benchState.running === false);

resetDom();
progress.length = 0; loads.length = 0;
sb._benchState = { sid: 's1', profile: 'full', lowPrio: true, pauseAgents: true, running: false };
sb.__fetch = async () => { throw new TypeError('Failed to fetch'); };
sb.benchRun();
await sleep(40);
check('后端根本没开 → 仍显示「连接失败」', progress.some((p) => String(p[0]).startsWith('连接失败')),
  progress.map((p) => p[0]).join(' | '));
check('……而且不会去等后台', sb._benchState.bgRunning !== true);

console.log(`\n结果: ${pass}/${pass + fail} 通过`);
process.exit(fail ? 1 : 0);
