const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)];
const paths = {
  logo: 'M3 4h18M3 11h12M3 18h6m4 2 7-7m-5 0h5v5',
  config: 'M3 6h4m4 0h10M3 18h10m4 0h4M9 4v4m6 8v4M3 12h12m4 0h2m-4-2v4',
  apps: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  host: 'M4 3h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1zM4 14h16a1 1 0 0 1 1 1v5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-5a1 1 0 0 1 1-1zM7 6.5h.6M7 17.5h.6',
  logs: 'M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h4',
  bell: 'M18 9a6 6 0 0 0-12 0c0 6-3 6-3 8h18c0-2-3-2-3-8M10 21h4',
  monitor: 'M3 4h18v14H3zM1 12h6l2-4 4 7 2-4h8M9 21h6',
  release:
    'M13 5c2-2 5-3 8-3 0 3-1 6-3 8l-6 6-5-5zM8 10H3l4-4 5 .2M13 15v5l4-4-.2-5m-9 5c0 3-3 4-6 5 1-3 2-6 5-6m8-7a1 1 0 1 0 2 0 1 1 0 1 0-2 0',
  history: 'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v6l4 2',
  settings:
    'M9 3l.5-1h5l.5 3 3 1 2-.5 2 4-2 2v2l2 2-2 4-3-1-2 1-.5 3h-5L9 19l-3-1-2 .5-2-4 2-2v-2l-2-2 2-4 3 1 2-1zM9 12a3 3 0 1 1 6 0 3 3 0 1 1-6 0',
  folder: 'M3 6h7l2 2h9v12H3zM3 11h18',
  plus: 'M12 5v14M5 12h14',
  search: 'M11 3a8 8 0 1 0 0 16 8 8 0 1 0 0-16m6 14 5 5',
  reset: 'M3 10a9 9 0 1 1 2 8M3 4v6h6',
  close: 'M6 6l12 12M18 6 6 18',
  next: 'M4 12h16m-6-6 6 6-6 6',
  back: 'M20 12H4l6-6m-6 6 6 6',
  right: 'm9 5 7 7-7 7',
  down: 'm5 9 7 7 7-7',
  check: 'm4 12 5 5L20 6',
  help: 'M3 12a9 9 0 1 1 18 0 9 9 0 1 1-18 0m6-3a3 3 0 1 1 5 2l-2 2v1m0 3h.01',
  info: 'M3 12a9 9 0 1 1 18 0 9 9 0 1 1-18 0M12 11v5m0-9h.01',
  terminal: 'M3 4h18v16H3zM7 9l3 3-3 3m6 0h4',
  site: 'M3 4h18v16H3zM3 9h18M6 6.5h.2m2.8 0h.2M8 9v11',
  win: 'M3 5l8-1v7H3zM14 3.6 21 3v8h-7zM3 14h8v7l-8-1zm11 0h7v8l-7-.7z',
  cube: 'm12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5m-9 5v10M7.5 4.5l9 5',
  copy: 'M8 8h12v13H8zM4 16V3h12',
  edit: 'm4 16 13-13 4 4L8 20l-5 1zm10-10 4 4',
  branch: 'M6 8a3 3 0 1 0 0-6 3 3 0 0 0 0 6m0 0v8m0 6a3 3 0 1 0 0-6 3 3 0 0 0 0 6m12-12a3 3 0 1 0 0-6 3 3 0 0 0 0 6m0 0c0 6-8 2-11 7',
  upload: 'M3 15v5h18v-5M12 3v13M6 9l6-6 6 6',
  play: 'M6 4l14 8-14 8z',
  save: 'M4 3h13l4 4v14H4zM8 3v6h8V3M8 21v-8h9v8',
  trash: 'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
  warn: 'M12 3 2 21h20zM12 10v4m0 3v.2',
  clock: 'M3 12a9 9 0 1 1 18 0 9 9 0 1 1-18 0M12 7v5l3 2',
  bolt: 'M14 2 4 14h7l-1 8 10-13h-7z',
  lock: 'M5 10h14v11H5zM8 10V7a4 4 0 1 1 8 0v3M12 14v3',
  pulse: 'M2 12h5l3-8 4 16 3-8h5',
  more: 'M5 12h.1M12 12h.1M19 12h.1',
  dots: 'M3 5h18M3 12h18M3 19h18',
  shield: 'M12 2l8 3v7q0 6-8 10-8-4-8-10V5zM8 12l3 3 5-6',
};
function ic(k, size = 17) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="${
    k === 'more' ? 3.8 : k === 'logo' ? 2.9 : 1.75
  }" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[k] || paths.cube}"/></svg>`;
}
const esc = (x) =>
  String(x ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
  );
const B = (a, t, cls = '', i = '', extra = '') =>
  `<button type="button" class="btn ${cls}" data-act="${esc(a)}" ${extra}>${
    i ? ic(i) : ''
  }${t}</button>`;
const prim = (a, t, extra = '') => B(a, t + ic('next'), 'primary', '', extra);
const xbtn = (a = 'close', title = '关闭') => B(a, '', 'icon', 'close', `aria-label="${title}"`);
const opts = (arr, val) =>
  arr
    .map((r) => {
      let [v, t] = Array.isArray(r) ? r : [r, r];
      return `<option value="${esc(v)}" ${String(v) === String(val) ? 'selected' : ''}>${esc(
        t
      )}</option>`;
    })
    .join('');
const select = (key, arr, val, extra = '') =>
  `<select data-key="${key}" ${extra}>${opts(arr, val)}</select>`;
const input = (key, val, place = '', extra = '') =>
  `<input data-key="${key}" value="${esc(val)}" placeholder="${esc(
    place
  )}" autocomplete="off" ${extra}>`;
const field = (name, control, note = '', cls = '') =>
  `<label class="field ${cls}"><span>${name.replace('*', '<em>*</em>')}</span>${control}${
    note ? `<small>${note}</small>` : ''
  }</label>`;
const toggle = (key, on, title, note = '') =>
  `<label class="toggle"><input type="checkbox" data-key="${key}" ${
    on ? 'checked' : ''
  }><i></i><span>${title}${note ? `<small>${note}</small>` : ''}</span></label>`;
const note = (str, cls = '') =>
  `<div class="notice ${cls}">${ic(
    cls === 'warn' || cls === 'danger' ? 'warn' : cls === 'good' ? 'check' : 'info'
  )}<div>${str}</div></div>`;
const head = (title, desc, act = '') =>
  `<div class="sectionHead"><div><h1>${title}</h1>${
    desc ? `<p>${desc}</p>` : ''
  }</div><div class="tools">${act}</div></div>`;
const badge = (str, cls = '') => `<span class="badge ${cls}">${esc(str)}</span>`;
const rows = (data) =>
  `<dl class="kv">${data
    .map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`)
    .join('')}</dl>`;

const env = (a) => badge(a.env, a.env === '生产' ? 'prod' : a.env === '预发' ? 'blue' : 'green');
const modeInfo = {
  python: ['Python 项目', 'terminal', 'green'],
  compose: ['Docker Compose', 'cube', 'blue'],
  docker: ['Docker 容器', 'cube', 'purple'],
  none: ['未开启部署', 'pulse', 'green'],
  systemd: ['systemd', 'host', 'green'],
  win: ['Windows 服务', 'win', 'blue'],
  shell: ['Shell 脚本', 'terminal', 'purple'],
  site: ['静态站点', 'site', 'amber'],
};
const staged = (a) => a.mode === 'python' || a.mode === 'compose';
const managed = (a) => staged(a) || a.mode === 'docker';
const hasOutput = (a) =>
  a.mode === 'compose' ||
  a.mode === 'docker' ||
  a.mode === 'systemd' ||
  (a.mode === 'python' && a.runtime?.kind === 'systemd');
const mname = (a) =>
    a.probe === 'url' ? '只看网址' : a.mode === 'python'
      ? 'Python · ' + (a.runtime?.kind === 'shell' ? '脚本' :
          a.runtime?.scope === 'user' ? '用户级 systemd' : '系统级 systemd')
      : modeInfo[a.mode][0],
  mark = (a) =>
    `<span class="appIcon ${modeInfo[a.mode][2]}">${ic(modeInfo[a.mode][1], 20)}</span>`;
const appName = (a) =>
  `<div class="ident">${mark(a)}<div><b>${esc(a.name)}</b><small>${esc(a.id)}</small></div></div>`;
// Pre-0.3.2 monitors were stored under apps. Keep their original IDs and config intact.
export const legacyMonitor = (a) => a.mode === 'none' && (a.probe === 'url' ||
  (['http', 'tcp'].includes(a.probe) && !a.logs?.length && !S.adoptions?.some(r => r.id === a.id)));
export const deploymentApps = () => S.apps.filter(a => !legacyMonitor(a));
const current = () => {
  const apps = deploymentApps();
  return apps.find(a => a.id === S.active) || apps[0];
};
const busy = () => S.run?.status === 'running' || !!S.activeTask;
const actor = (a) =>
  a.mode === 'python'
    ? a.runtime.kind === 'systemd'
      ? a.runtime.unit
      : a.runtime.scripts
    : a.mode === 'compose'
    ? a.runtime.project + ' / ' + (a.runtime.service || '待选服务')
    : a.mode === 'docker'
    ? a.runtime.container
    : a.mode === 'none'
    ? '不发布'
    : a.mode === 'site'
    ? '站点目录'
    : a.mode === 'shell'
    ? a.script
    : a.unit;
const probeText = (a) =>
  a.probe === 'url' ? a.url : a.probe === 'none'
    ? '仅检查执行结果'
    : a.probe === 'tcp'
    ? 'TCP · ' + a.port
    : 'HTTP · ' + a.port + a.health;
const recovery = (a) =>
  a.mode === 'python'
    ? '切回已核实的旧目录和虚拟环境，重启后复验'
    : a.mode === 'compose'
    ? '恢复旧镜像声明，只重建目标服务并复验'
    : a.mode === 'shell'
    ? '已有脚本负责备份、启停与恢复'
    : a.mode === 'site' && a.first
    ? '首次建站无旧版，失败时隔离新目录'
    : a.mode === 'site'
    ? '切回原目录并复核首页'
    : '恢复旧 JAR 与原服务状态，再次探测';
function toast(text) {
  const el = $('#toast');
  el.textContent = text;
  el.classList.add('on');
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => el.classList.remove('on'), 2950);
}
function close() {
  if ($('#modal').open) $('#modal').close();
  modalAction = null;
}
function modal(title, body, buttons, cb, wide = false) {
  const el = $('#modal');
  el.className = wide ? 'wide' : '';
  el.setAttribute('aria-label', title);
  el.innerHTML = `<div class="modalH"><h2>${esc(
    title
  )}</h2>${xbtn()}</div><div class="modalB">${body}<div class="error" id="merror" role="alert"></div></div><div class="modalF">${buttons}</div>`;
  modalAction = cb;
  if (!el.open) el.showModal();
  el.querySelector('.modalB').scrollTop = 0;
}
const cancel = B('close', '取消');
function confirmBox(title, body, btn, cb, red = false) {
  modal(title, body, cancel + B('accept', btn, red ? 'red' : 'primary'), cb);
}
function error(s) {
  let e = $('#modal').open ? $('#merror') : $('#error');
  if (e) {
    e.textContent = s;
    e.scrollIntoView({ block: 'center' });
  } else toast(s);
}
const mainTabs = [
  ['logs', '日志查看', 'logs'],
  ['release', '发布控制台', 'release'],
  ['monitor', '运维监控', 'pulse'],
  ['apps', '配置中心', 'config'],
];
const settings = [
  ['apps', '快速开始', 'plus'],
  ['myApps', '我的应用', 'apps'],
  ['hosts', '服务器与账号', 'host'],
  ['sources', '日志来源', 'folder'],
  ['checks', '监控设置', 'pulse'],
  ['alerts', '告警与通知', 'bell'],
  ['system', '系统与访问', 'settings'],
  ['backups', '备份与恢复', 'save'],
  ['audit', '配置历史', 'history'],
];
function filterBar(ph = '搜索应用名称或 ID') {
  return `<div class="search">${ic(
    'search',
    16
  )}<input aria-label="搜索" data-key="search" value="${esc(
    S.search
  )}" placeholder="${ph}"></div>${select(
    'envfilter',
    ['全部环境', '测试', '预发', '生产'],
    S.filter,
    'aria-label="按环境筛选"'
  )}`;
}
const filtered = () =>
  deploymentApps().filter(
    (a) =>
      (S.filter === '全部环境' || a.env === S.filter) &&
      [a.name, a.id, sourceHost(a.host).name]
        .join(' ')
        .toLowerCase()
        .includes(S.search.toLowerCase())
  );
function art() {
  return `<svg viewBox="0 0 285 125" width="285" height="125" fill="none" aria-hidden="true"><g stroke="#75a896" stroke-linejoin="round"><path d="M4 100l56-32 23 13 59-34 53 30 68-40m-9 64-29-17-43 25-52-31-79 45" stroke-dasharray="4 4"/>
${[
  [45, 32, 1],
  [129, 5, 3],
  [217, 48, 2],
]
  .map(([x, y, n]) =>
    Array.from(
      { length: n },
      (_, i) =>
        `<g transform="translate(${x} ${
          y + 17 * (n - i - 1)
        })"><path d="M0 18l31-18 31 18-31 18Z" fill="#fff"/><path d="M0 18v14l31 18V36Z" fill="#91d4ae"/><path d="M31 36v14l31-18V18Z" fill="#d7f0e1"/><path d="M38 39l14-8m3-1.5 2-1M7 29l2 1 4 2" stroke="#136a51" stroke-width="2"/></g>`
    ).join('')
  )
  .join('')}
<g fill="#138863"><circle cx="84" cy="81" r="3"/><circle cx="194" cy="77" r="3"/><circle cx="115" cy="87" r="3"/></g></g></svg>`;
}
function checks(arr) {
  return `<div class="checks">${arr
    .map((t) => `<div>${ic('check', 16)}${esc(t)}</div>`)
    .join('')}</div>`;
}
const loader = (t) => `<div class="loader"><i></i>${t}</div>`;

// Server snapshots live in memory only. Every config update includes the last reviewed revision.
const S = {
  page: 'logs',
  role: '',
  apps: [],
  hosts: [],
  sources: [],
  pkgs: Object.create(null),
  active: '',
  stage: 1,
  search: '',
  filter: '全部环境',
  subtab: 'pending',
  pkg: '',
  view: 'pick',
  tasks: [],
  audit: [],
  pageVersion: 0,
  sequence: 0,
  checkNumber: 0,
  remote: Object.create(null),
  settings: {},
};
let toastTimeout, modalAction;
const admin = () => S.role === 'admin';
const sourceHost = (id) =>
  S.hosts.find((h) => h.id === id) || {
    id: '',
    name: '未选择主机',
    accounts: [],
    os: '',
    ip: '',
    transport: '',
  };
const localLabel = () =>
  ({ win: 'Windows 本机', mac: 'macOS 本机', linux: 'Linux 本机', docker: 'Docker 容器' }[
    S.runtime
  ] || '本机');
const target = (a) =>
  a.mode === 'python'
    ? a.delivery.root
    : a.mode === 'compose'
    ? a.runtime.directory
    : a.mode === 'docker'
    ? a.runtime.container
    : a.mode === 'none'
    ? '未设置'
    : a.mode === 'site' && a.first
    ? a.parent.replace(/[\\/]$/, '') + (a.host === 'win' ? '\\' : '/') + a.leaf
    : a.path;
const size = (n) =>
  n == null
    ? '—'
    : n < 1024
    ? n + ' B'
    : n < 1048576
    ? (n / 1024).toFixed(1) + ' KB'
    : n < 1073741824
    ? (n / 1048576).toFixed(1) + ' MB'
    : (n / 1073741824).toFixed(1) + ' GB';
const stamp = (t) => {
  if (!t) return '—';
  const d = new Date(typeof t === 'number' && t < 1e12 ? t * 1000 : t);
  return Number.isNaN(d.getTime()) ? String(t) : d.toLocaleString('sv-SE', { hour12: false });
};
const serviceLabel = (s) =>
  ({
    running: '运行中',
    stopped: '已停止',
    starting: '启动中',
    stopping: '停止中',
    missing: '服务不存在',
    unknown: '未知',
  }[s] || '未知');
const accept = () => modalAction?.();
const query = (url, fields) =>
  url +
  '?' +
  new URLSearchParams(Object.entries(fields).filter(([, v]) => v !== undefined && v !== null));
const encode = encodeURIComponent;
const clone = (x) => JSON.parse(JSON.stringify(x));
function requireLogin() {
  close();
  S.role = '';
  S.pageVersion++;
  window.dispatchEvent(new Event('fastlog:login'));
}
async function api(url, data, signal) {
  const opts = {
    credentials: 'same-origin',
    cache: 'no-store',
    headers: { 'X-FastLog': '1' },
    signal,
  };
  if (data !== undefined) {
    opts.method = 'POST';
    if (data instanceof FormData) opts.body = data;
    else {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(data);
    }
  }
  let res;
  try {
    res = await fetch(url, opts);
  } catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new Error('无法连接 FastLog，请检查网络或服务状态。');
  }
  let result;
  try {
    result = await res.json();
  } catch {
    throw new Error('服务器没有返回有效数据 · ' + res.status);
  }
  if (!res.ok) {
    if (res.status === 401 && url !== '/api/login') requireLogin();
    throw new Error(typeof result.detail === 'string' ? result.detail : '请求失败 · ' + res.status);
  }
  return result;
}
async function refresh() {
  const seq = ++S.sequence;
  const state = await api('/api/state');
  if (seq !== S.sequence || !S.role) return false;
  Object.assign(S, state);
  S.active = current()?.id || '';
  return true;
}

async function config(action, kind, item, extra = {}) {
  return api('/api/config', { action, kind, item, rev: S.rev, ...extra });
}
function diffBlock(r) {
  return (
    (r.checks?.length ? checks(r.checks) : '') +
    (r.warnings || []).map((w) => note(esc(w), 'warn')).join('') +
    (r.diff
      ? `<details class="diff"><summary>查看配置差异</summary><pre>${esc(r.diff)}</pre></details>`
      : '')
  );
}
function formValue(k) {
  const e = document.querySelector('[data-key="' + k + '"]');
  return e?.value.trim() || '';
}
async function invoke(fn) {
  try {
    return await fn();
  } catch (e) {
    if (e.name !== 'AbortError') error(e.message);
  }
}
const render = (move) => window.dispatchEvent(new CustomEvent('fastlog:render', { detail: move }));
const go = (page, id) =>
  window.dispatchEvent(new CustomEvent('fastlog:go', { detail: { page, id } }));
export {
  $,
  $$,
  ic,
  esc,
  B,
  prim,
  xbtn,
  opts,
  select,
  input,
  field,
  toggle,
  note,
  head,
  badge,
  rows,
  env,
  modeInfo,
  managed,
  staged,
  hasOutput,
  mname,
  mark,
  appName,
  current,
  busy,
  actor,
  probeText,
  recovery,
  toast,
  modal,
  close,
  cancel,
  confirmBox,
  error,
  mainTabs,
  settings,
  filterBar,
  filtered,
  art,
  checks,
  loader,
  S,
  admin,
  sourceHost,
  localLabel,
  target,
  size,
  stamp,
  serviceLabel,
  accept,
  query,
  encode,
  clone,
  api,
  refresh,
  config,
  diffBlock,
  formValue,
  invoke,
  render,
  go,
};
