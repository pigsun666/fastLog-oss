import {
  $,
  opts,
  ic,
  esc,
  B,
  xbtn,
  select,
  input,
  field,
  toggle,
  note,
  head,
  badge,
  modal,
  close,
  error,
  loader,
  S,
  admin,
  hasOutput,
  sourceHost,
  localLabel,
  size,
  stamp,
  serviceLabel,
  query,
  api,
  formValue,
  invoke,
  render,
  go,
} from './common.js';

import { alertSummary } from './alerts.js';
import { streams, sourceChoices, streamReader } from './output.js';
const encodings = ['UTF-8', 'UTF-8-SIG', 'GBK', 'GB2312'];
let timer, controller, searchController, work;
const canDownload = () => admin() || S.viewer_download;
const live = (w) => work === w && !controller.signal.aborted;
function active(url, params) {
  return api(query('/api/' + url, params), undefined, controller.signal);
}
export function leaveWorkspace() {
  clearTimeout(timer);
  controller?.abort();
  searchController?.abort();
  work = null;
}
export async function loadWorkspace(id) {
  leaveWorkspace();
  controller = new AbortController();
  if (S.page === 'monitor') {
    work = {};
    render(true);
    return monitor(work);
  }
  const period = id && typeof id === 'object' ? id : null;
  if (period) {
    id = period.source;
    if (!S.sources.some((x) => x.id === id)) throw new Error('此日志来源已变更，请重新选择。');
  }
  const desired = id || S.log;
  const stream =
    streams().find((a) => 'output:' + a.id === desired) ||
    (!S.sources.length ? streams()[0] : null);
  if (stream) {
    S.log = 'output:' + stream.id;
    work = { output: streamReader(stream, controller.signal) };
    render(true);
    return work.output.refresh();
  }
  const src = S.sources.find((x) => x.id === (id || S.log)) || S.sources[0];
  S.log = src?.id;
  work = {
    source: src,
    period,
    file: '',
    files: [],
    encoding: src?.encoding?.toUpperCase() || encodings[0],
    text: '',
    info: '',
    loading: !!src,
    more: null,
    paused: false,
    lines: 500,
  };
  render(true);
  if (src) await list(work);
}
function update(w) {
  if (!live(w)) return;
  const status = $('#syncInfo');
  if (status) status.textContent = w.info;
  if ($('#logText')) {
    const p = $('#logText'),
      stick = p.scrollTop + p.clientHeight >= p.scrollHeight - 45;
    if (p.textContent !== w.text) p.textContent = w.text;
    if (stick || w.justLoaded) p.scrollTop = p.scrollHeight;
    w.justLoaded = false;
  }
}
async function list(w) {
  w.loading = true;
  try {
    const r = await active('files', { source_id: w.source.id, offset: w.more || 0, limit: 100 });
    if (!live(w)) return;
    const names = new Set(w.files.map((f) => f.file));
    w.files.push(...r.files.filter((f) => !names.has(f.file)));
    w.more = r.next_offset;
    w.scanned = r.scanned;
    w.loading = false;
    if (!w.file && w.files.length) return chooseFile(w, w.files[0].file);
    if (w.file) {
      const selectFile = $('[data-key=fileSelect]');
      selectFile.innerHTML = opts(fileChoices(w), w.file);
      selectFile.closest('label').querySelector('span').textContent = fileCount(w);
      $('#moreResults').innerHTML = moreResults(w);
    } else render();
  } catch (e) {
    if (live(w)) {
      w.loading = false;
      if (!w.file) render();
      error(e.message);
    }
  }
}
const fileParams = (w) => ({ source_id: w.source.id, file: w.file, encoding: w.encoding });
async function chooseFile(w, file) {
  clearTimeout(timer);
  searchController?.abort();
  controller.abort();
  controller = new AbortController();
  work = {
    ...w,
    file,
    reading: false,
    catchUp: false,
    text: '',
    info: '正在读取…',
    last: null,
    paused: false,
    search: null,
    truncated: false,
    reset: false,
  };
  render();
  if (work.period) return search(work, 'find');
  await tail(work);
}
function watch(w) {
  clearTimeout(timer);
  if (live(w) && !w.paused && !w.reading && w.file)
    timer = setTimeout(() => tail(w), w.catchUp ? 350 : 2500);
}
async function tail(w) {
  if (w.reading || !live(w) || w.paused) return;
  w.reading = true;
  try {
    const r = await active(w.last ? 'increment' : 'tail', {
      ...fileParams(w),
      lines: w.lines,
      offset: w.last?.next_offset,
      cursor: w.last?.cursor,
    });
    if (!live(w)) return;
    if (!w.last || r.reset) {
      w.text = r.content;
      w.justLoaded = true;
      w.truncated = r.truncated;
      w.reset = !!r.reset;
    } else w.text += r.content;
    if (w.text.length > 1500000) {
      w.text = w.text.slice(-1400000);
      w.truncated = true;
    }
    w.catchUp = !!w.last && !r.reset && r.truncated;
    w.last = r;
    w.since = stamp(Date.now());
    w.info =
      (w.reset ? '文件已轮转或截断，已重新定位 · ' : '') +
      (w.truncated ? '显示最近内容 · ' : '') +
      '读取至 ' +
      size(r.next_offset) +
      ' / ' +
      size(r.file_size) +
      ' · ' +
      w.since;
  } catch (e) {
    if (live(w))
      w.info =
        '读取中断，将自动重试 · ' +
        e.message +
        (w.last ? ' · 已读至 ' + w.last.next_offset + ' 字节，最后成功 ' + w.since : '');
  } finally {
    w.reading = false;
    if (live(w)) {
      update(w);
      watch(w);
    }
  }
}
const fileChoices = (w) =>
  w.files.map((r) => [
    r.file,
    r.file + ' · ' + size(r.size) + (r.log_time ? ' · ' + r.log_time : ''),
  ]);
const fileCount = (w) => '日志文件 · ' + w.files.length + (w.more != null ? ' +' : '');
const moreResults = (w) =>
  w.more != null
    ? note(
        '已扫描 ' + esc(w.scanned) + ' 个目录项，结果不完整。 ' + B('moreFiles', '继续加载', 'link')
      )
    : '';
function logs(w) {
  if (w.output) return w.output.html();
  const add = admin() ? B('qGoal:logs', '接入日志', '', 'plus') : '';
  if (!w.source)
    return `<main class="workspace">${head(
      '日志查看',
      '查看日志文件、定位时间和跟踪实时输出。',
      add
    )}<div class="card empty">${
      admin() ? '请先添加一个日志来源。' : '请联系管理员添加日志来源。'
    }</div></main>`;
  const fileOptions = fileChoices(w);
  return `<main class="workspace reading">
 ${head('日志查看', esc(w.source.name), B('refreshLogs', '刷新列表', '', 'reset') + add)}
 ${w.period ? note('来自发布任务 ' + esc(w.period.task) +
   '。按任务所在时区填入前后各 30 秒，可按文件时间调整。' +
   B('detail:' + w.period.task, '返回任务详情', 'link', 'back')) : ''}
 <section class="card pad logTools"><div class="logSelectors">
 ${field('日志来源', select('source', sourceChoices(), w.source.id))}
 ${field(
   fileCount(w),
   select('fileSelect', fileOptions, w.file, !w.files.length ? 'disabled' : '')
 )}
 ${field('编码', select('encoding', encodings, w.encoding))}
 ${field('尾部行数', select('tailLines', [100, 500, 1000, 2000], w.lines))}
 </div>
 <div id="moreResults">${moreResults(w)}</div>
 ${
   w.loading
     ? loader('正在读取目录…')
     : !w.files.length
     ? '<div class="empty">' + (w.period ? '此时段没有可查文件，日志可能已经轮转或清理。' : '没有找到匹配文件。') + '</div>'
     : ''
 }
 ${
   w.file
     ? `<div class="sep"></div>
 <form id="findLogs" class="findLogs">
 <div class="search">${ic('search', 16)}${input(
         'keyword',
         '',
         '输入关键词，回车搜索',
         'aria-label="关键词" maxlength="256"'
       )}</div>
 ${select(
   'scope',
   [
     ['single', '当前文件'],
     ['all', '所有已加载文件'],
   ],
   w.period ? 'all' : 'single',
   'aria-label="搜索范围"'
 )}
 ${B('find', '搜索', 'primary', 'search')}${B('toggleRange', '时间与选项', 'plain', 'down')}
 </form>
 <div id="range" class="logSelectors" ${w.period ? '' : 'hidden'}>
 ${field('开始时间', input('start', w.period?.from, '', 'type="datetime-local" step="1"'))}
 ${field('结束时间', input('end', w.period?.to, '', 'type="datetime-local" step="1"'))}
 ${toggle('ignoreCase', false, '忽略大小写')}
 <div class="tools">${input('at', '', 'HH:MM:SS', 'aria-label="定位时间"')}${B(
         'locate',
         '定位',
         '',
         'clock'
       )}</div>
 </div>`
     : ''
 }
 <div id="error" class="error" role="alert"></div></section>
 <div id="matches"></div>
 ${
   w.file && !w.period
     ? `<section class="card output"><div class="bar"><h2>${esc(w.file)}</h2><div class="tools">
 ${
   canDownload()
     ? B('download', '下载原文件', 'plain', 'down') + B('export', '导出匹配行', 'plain', 'save')
     : ''
 }
 ${B('pause', w.paused ? '继续跟踪' : '暂停跟踪', 'soft', w.paused ? 'play' : 'clock')}</div></div>
 <div class="console"><pre id="logText" tabindex="0" aria-label="日志内容">${esc(
   w.text
 )}</pre><div class="sync"><span class="dot ${
         w.paused ? 'off' : ''
       }"></span><span id="syncInfo" aria-live="off">${esc(w.info)}</span></div></div></section>`
     : ''
 }
 </main>`;
}
function conditions() {
  return {
    keyword: formValue('keyword'),
    start: formValue('start'),
    end: formValue('end'),
    ignore_case: !!$('[data-key=ignoreCase]')?.checked,
  };
}
function download(url) {
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = '';
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
}
function matchList(w) {
  const s = w.search;
  if (!live(w) || !s || !$('#matches')) return;
  const f = s.files[s.index];
  $('#matches').innerHTML = `<section class="card results">
 <div class="bar"><div><h2>搜索结果 · ${s.hits.length}</h2><small>${
    s.finished ? '搜索完成' : s.running ? '正在搜索' : '搜索暂停'
  } · ${s.index} / ${s.files.length} 个文件 ${
    f ? esc(f.file) + ' · ' + size(s.offset) : ''
  }</small></div>
 <div class="tools">${
   s.finished
     ? ''
     : B(s.running ? 'cancelSearch' : 'resume', s.running ? '暂停' : '继续搜索', 'soft')
 }${xbtn('closeSearch', '关闭结果')}</div></div>
 <div class="hitList">${
   s.hits
     .map((x, i) =>
       B(
         'context:' + i,
         `<small>${esc(x.file)} · 偏移 ${x.offset}</small><code>${esc(x.preview)}</code>`,
         'plain hit'
       )
     )
     .join('') || (s.finished ? '<div class="empty">' +
       (w.period ? '此时段未找到匹配记录。可能已轮转、未加载或时间格式不匹配。' : '没有找到匹配项') +
       '</div>' : '')
 }</div></section>`;
}
async function search(w, mode) {
  if (mode !== 'resume') {
    const opts = mode === 'locate' ? { at: formValue('at') } : conditions();
    if (!(opts.at || opts.keyword || opts.start || opts.end))
      throw new Error(
        mode === 'locate' ? '请输入 HH:MM:SS 格式的时间。' : '请输入关键词或时间范围。'
      );
    searchController?.abort();
    w.search = {
      files: formValue('scope') === 'all' ? [...w.files] : [{ file: w.file }],
      opts,
      hits: [],
      index: 0,
      offset: 0,
    };
  }
  $('#error').textContent = '';
  const s = w.search,
    own = (searchController = new AbortController());
  s.running = true;
  matchList(w);
  const start = s.hits.length;
  try {
    while (s.index < s.files.length && s.hits.length - start < 300) {
      const file = s.files[s.index].file;
      const r = await api(
        query('/api/search', {
          ...fileParams(w),
          file,
          ...s.opts,
          offset: s.offset,
          token: s.token,
          carry: s.carry,
        }),
        undefined,
        own.signal
      );
      if (!live(w) || own.signal.aborted) return;
      s.hits.push(...r.hits.map((hit) => ({ ...hit, file, token: r.token })));
      if (r.next_offset >= r.size || r.next_offset <= s.offset || (s.opts.at && r.hits.length)) {
        s.index++;
        s.offset = 0;
        s.token = '';
        s.carry = '';
      } else {
        s.offset = r.next_offset;
        s.token = r.token;
        s.carry = r.carry;
      }
      matchList(w);
    }
    s.finished = s.index === s.files.length;
  } finally {
    if (own === searchController) {
      s.running = false;
      matchList(w);
    }
  }
}
async function context(w, id) {
  const hit = w.search.hits[id];
  const r = await active('search', {
    ...fileParams(w),
    file: hit.file,
    offset: hit.offset,
    token: hit.token,
    radius: 20,
  });
  if (!live(w)) return;
  modal(
    '上下文 · ' + hit.file,
    `<pre class="context">${esc(r.before)}<mark>${esc(r.match)}</mark>${esc(r.after)}</pre>`,
    B('close', '返回结果') + B('switchFile:' + id, '跟踪该文件', 'primary', 'play'),
    null,
    true
  );
  $('#modal mark')?.scrollIntoView({ block: 'center' });
}
document.addEventListener('submit', (e) => {
  if (e.target.id === 'findLogs') {
    e.preventDefault();
    invoke(() => search(work, 'find'));
  }
});
export function workspaceValue(k, v) {
  if (k === 'source') return go('logs', v);
  if (k.startsWith('output.')) return work.output.change(k.slice(7), v);
  if (k === 'fileSelect') return chooseFile(work, v);
  if (k === 'encoding' || k === 'tailLines') {
    work[k === 'encoding' ? k : 'lines'] = v;
    if (work.file) return chooseFile(work, work.file);
  }
}
export async function workspaceAction(k, id) {
  const w = work;
  switch (k) {
    case 'refreshOutput':
      return w.output.refresh();
    case 'pauseOutput':
      return w.output.pause();
    case 'refreshLogs':
      return go('logs', S.log);
    case 'moreFiles':
      return list(w);
    case 'pause': {
      w.paused = !w.paused;
      const btn = $('[data-act=pause]');
      btn.innerHTML = w.paused ? ic('play') + '继续跟踪' : ic('clock') + '暂停跟踪';
      $('.sync .dot').classList.toggle('off', w.paused);
      if (w.paused) clearTimeout(timer);
      else await tail(w);
      return;
    }
    case 'toggleRange':
      $('#range').hidden = !$('#range').hidden;
      return;
    case 'find':
    case 'locate':
    case 'resume':
      return search(w, k);
    case 'cancelSearch':
      searchController?.abort();
      return;
    case 'closeSearch':
      searchController?.abort();
      w.search = null;
      $('#matches').innerHTML = '';
      return;
    case 'context':
      return context(w, +id);
    case 'switchFile':
      close();
      w.period = null;
      return chooseFile(w, w.search.hits[id].file);
    case 'download':
      return download(query('/api/download', fileParams(w)));
    case 'export': {
      const f = conditions();
      if (!f.keyword && !f.start && !f.end) throw new Error('请先输入关键词或时间范围。');
      return download(query('/api/export', { ...fileParams(w), ...f }));
    }
    case 'showOutput':
      return go('logs', 'output:' + id);
    case 'refreshMonitor':
      return go('monitor');
  }
}

function monitorChart(history, key) {
  const points = history.filter((x) => x[key] != null);
  if (points.length < 2) return '<small>等待后续采样</small>';
  return `<svg viewBox="0 0 240 54" class="chart" preserveAspectRatio="none" aria-hidden="true">
 <path d="M0 27H240 M0 53H240" stroke="#dee7e2" stroke-dasharray="3 3"/>
 <polyline fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="${points
   .map((x, i) => [(240 * i) / (points.length - 1), 52 - Number(x[key]) / 2].join(','))
   .join(' ')}"/></svg>`;
}
function metrics(m) {
  const r = m.resources || {},
    history = m.history || [],
    mem = r.memory;
  const percent = (x) => (x == null ? '未知' : Number(x).toFixed(1) + '%');
  const stat = (label, v, detail, trend = '') =>
    `<section class="card metric"><small>${esc(label)}</small><h1>${percent(v)}</h1><small>${esc(
      detail
    )}</small>${trend}</section>`;
  const amount = (available, total) =>
    total == null ? '暂不可用' : size(available) + ' 可用 / ' + size(total);
  return `<div class="metrics">${stat(
    'CPU 使用率',
    r.cpu_percent,
    '',
    monitorChart(history, 'cpu')
  )}
 ${stat(
   '内存使用率',
   mem?.percent,
   amount(mem?.available, mem?.total),
   monitorChart(history, 'memory')
 )}
 ${(r.disks || [])
   .map((d) =>
     stat(
       '磁盘 · ' + d.drive,
       d.percent,
       amount(d.free, d.total),
       d.percent == null ? '' : `<progress value="${Number(d.percent)}" max="100"></progress>`
     )
   )
   .join('')}</div>`;
}
function monitorViews(m) {
  const status = {
    disabled: '监控采样已关闭',
    pending: '等待首次采样',
    unsupported: '当前平台不支持本机资源监控',
    stale: '采样已过期，请检查采集服务',
  }[m.status];
  return (
    (admin() && m.alerts ? alertSummary(m.alerts) : '') +
    (status ? note(status, m.status === 'pending' ? '' : 'warn') : '') +
    (m.status === 'disabled'
      ? ''
      : `<div class="between actionBar"><span>${esc(m.hostname || localLabel())} · ${esc(
          localLabel()
        )}</span><small>上次采样 · ${esc(stamp(m.sampled_at))}</small></div>
 ${
   m.platform === 'docker'
     ? note('FastLog 在容器内运行，这里显示已配置的监控目标。')
     : m.resources?.memory
     ? metrics(m)
     : ''
 }
 <section class="card watch"><div class="bar"><h2>监控目标</h2><small>由 FastLog 发起探测</small></div>
 ${
   m.services
     .map((s) => {
       const m = s.independent ? S.monitors?.find(x=>x.id===s.id) : null;
       const a = !s.independent ? S.apps.find((x) => x.id === s.id) : null;
       const linked = m?.appId && S.apps.find(x=>x.id===m.appId);
       const target = m || a;
       const info = target ? (target.probe==='url' ? target.url : sourceHost(target.host).name + (m ? ' · '+m.port+(m.health||'') : '')) : s.host;
       const title = esc(s.name) + (info?' · '+esc(info):'') + (linked?' · 关联 '+esc(linked.name):'');
       const pre = `<div><b>${title}</b><small>${esc(stamp(s.sampled_at))}</small></div>`;
       return `<div class="watchItem">${pre}
 <div><small>服务状态</small>${badge(
   s.independent || (a && ['site', 'none'].includes(a.mode)) ? '不适用' : serviceLabel(s.state),
   s.state === 'running' ? 'green' : ''
 )}</div>
 <div><small>检查结果</small>${esc(s.health || '未知')}${
         s.latency_ms == null ? '' : ' · ' + Number(s.latency_ms) + ' ms'
       }</div>
 <div><small>实测版本</small>${esc(s.version || (s.independent && !m?.version?'未检查':'未知'))}</div>
 <div class="tools">${
   m && admin() ? B('qEditMonitor:'+m.id,'编辑监控','link','edit') : a?.logs?.length ? B('log:' + (a.defaultSource || a.logs[0]), '日志', 'link', 'logs') : ''
 }${a && admin() && hasOutput(a) ? B('showOutput:' + a.id, '运行日志', 'link', 'terminal') : ''}${
         a && admin() && a.mode !== 'none' ? B('open:' + a.id, '控制台', 'link', 'release') : ''
       }</div></div>`;
     })
     .join('') || '<div class="empty">还没有启用定期监控的目标</div>'
 }
 </section>
 <section class="card pad watch"><h2>近期状态变化</h2>${
   m.events
     .map(
       (e) =>
         `<div class="historyRow"><b>${esc(e.name)}</b><span>${esc(e.message)}</span><small>${esc(
           stamp(e.at)
         )}</small></div>`
     )
     .join('') || '<div class="empty">暂无变化记录</div>'
 }</section>`)
  );
}
async function monitor(w) {
  try {
    const result = await active('monitor', {});
    if (!live(w)) return;
    $('#monitor').innerHTML = monitorViews(result);
    $('#error').textContent = '';
  } catch (e) {
    if (live(w)) {
      $('#monitor .loader')?.remove();
      error(e.message);
    }
  } finally {
    if (live(w)) timer = setTimeout(() => monitor(w), 30000);
  }
}
export function workspace() {
  if (S.page === 'logs') return logs(work);
  return `<main class="workspace">${head(
    '运维监控',
    '资源、服务与应用探测结果每 30 秒刷新。',
    B('refreshMonitor', '刷新', '', 'reset') +
      (admin() ? B('nav:checks', '监控设置', '', 'config') + B('qGoal:status','添加监控','primary','plus') : '')
  )}
 <div id="error" class="error" role="alert"></div><div id="monitor">${loader(
   '正在获取监控采样…'
 )}</div></main>`;
}
