// Existing projects use a separate server-side record. Only the application ID is
// remembered in this tab, never form values, a confirmation plan or access data.
import {
  $, S, ic, esc, B, select, input, field, toggle, note, head, badge, rows, env,
  toast, modal, close, cancel, confirmBox, error, loader, sourceHost, stamp, clone,
  api, refresh, diffBlock, formValue, render, go,
} from './common.js';

import { dockerNeeded, grantLink, publishAccess } from './permissions.js';

const labels = {
  draft: '接入草稿', review: '待核对', passed: '试运行通过', ready: '当前版本已保存',
  managed: '已接管', manual: '待核实', returned: '已恢复原来的管理方式', detached: '已解除管理',
};
const ops = {
  draft: '保存草稿', scan: '自动识别', observe: '保存为仅观察', trial: '试运行',
  prepare: '保存当前版本', adopt: '正式接管', abandon: '放弃准备',
  undo: '恢复原来的管理方式', detach: '解除管理', reconcile: '核实现场', stop: '停止试运行',
};
const steps = ['选择项目', '检查环境', '准备试运行', '试运行结果', '正式接管'];
const records = () => S.adoptions || [];
export const recordOf = (id) => records().find((r) => r.id === id);
export const activeJoin = () => records().find((r) => r.busy);
const appOf = (id) => S.apps.find((a) => a.id === id);
const finished = (r) => ['managed', 'manual', 'returned', 'detached'].includes(r?.stage);
const isCompose = (s) => s.kind === 'compose';
const hostOf = (s) => sourceHost(s.host);
const docker = (h) => !!S.settings.docker && (h.transport !== 'ssh' || !!h.docker);
const flag = (ok, label) => badge(label + (ok ? '已开启' : '未开启'), ok ? 'green' : '');
const action = (op, title, icon = 'next', disabled = false, cls = 'primary') =>
  B('joinPreview:' + op, title, cls, icon, disabled ? 'disabled' : '');
function stateTag(r) {
  if (r.busy) return badge((ops[r.busy] || '操作') + '中', 'blue');
  if (r.reviewNeeded) return badge(r.reviewNeeded === 'host' ? '需重新识别' : '需重新试运行', 'amber');
  if (r.stage === 'review' && !r.report?.canTrial) return badge('待补条件', 'amber');
  return badge(labels[r.stage] || '待确认',
    r.stage === 'manual' ? 'amber' : ['managed', 'passed'].includes(r.stage) ? 'green' : 'blue');
}
function destination(s) {
  return isCompose(s)
    ? [s.project || '待识别项目', s.service || '待选服务'].join(' / ')
    : s.unit || s.scripts || s.directory || '待指定目录';
}
export function joinGuide(topic = 'choose', text = '接入指引') {
  return `<a class="joinGuide" href="/static/guide.html#${esc(topic)}" target="_blank" rel="noopener noreferrer" title="在新标签页打开，不会清空表单">${esc(text)} <span aria-hidden="true">↗</span></a>`;
}
function guideFor(s, r) {
  if (r?.stage === 'manual' || r?.error) return joinGuide('help', '遇到问题怎么办');
  if (form.step === 1) {
    if (S.demo?.spec?.kind === 'python' && !form.id) return joinGuide('start', '跟着订单示例做');
    if (s.kind === 'auto') return joinGuide('choose', '自动识别先填什么');
    return joinGuide(s.kind === 'compose' ? 'compose' : 'python', '哪些要填，哪些能跳过');
  }
  if (form.step === 2) return joinGuide('report', '看懂识别结果');
  if (form.step === 5 && finished(r)) return joinGuide('release', '回退和交还有什么区别');
  return joinGuide('trial', '哪一步会影响线上');
}
function demoIntro() {
  return S.demo?.spec?.kind === 'python'
    ? '订单示例已启动。先核对并保存接入目录，识别时不用开 Docker 管理。'
    : 'Compose 示例已启动。先在「系统与访问」开启 Docker 管理并保存，再核对接入目录。';
}
export function joinList() {
  if (!records().length) return '';
  return `<section class="card pad joinList"><div class="between"><h2>已有项目接入 <span class="count">${records().length}</span></h2>
    ${B('joinReload', '刷新记录', 'link', 'reset')}</div>
    ${records().map((r) => {
      const s = r.spec;
      const issue = r.error || r.report?.blockers?.[0];
      return `<div class="historyRow"><div class="ident"><span class="appIcon green">${
        ic(isCompose(s) ? 'cube' : s.kind === 'auto' ? 'search' : 'terminal', 20)}</span>
        <div><b>${esc(s.name || s.id)}</b><small>${esc([s.env, hostOf(s).name, destination(s)].join(' · '))}</small>
        ${issue && !finished(r) ? '<small class="attention">' + esc(issue) + '</small>' : ''}</div></div>
        <div class="tools">${stateTag(r)}
          ${B('adopt:' + r.id, r.busy ? '查看进度' : finished(r) ? '接入详情' : '继续接入', 'link', 'right')}
        </div></div>`;
    }).join('')}</section>`;
}
export function joinAccess() {
  const o = S.onboarding || {};
  return `<section class="card pad settings joinAccess"><div class="between"><h2>已有项目接入</h2>
    ${B('onboarding', '配置接入权限', '', 'shield')}</div>
    <div class="tools">${flag(o.trial, '试运行') + flag(o.adopt, '接管')}</div>
    ${S.demo?.spec && !o.sourceRoot ? note(demoIntro() + ' ' + joinGuide(S.demo.spec.kind === 'python' ? 'start' : 'compose')) : ''}
    ${o.sourceRoot ? rows([
      ['操作范围', hostOf(o).name + ' / ' + o.account],
      ['允许查看', o.sourceRoot], ['版本存放范围', o.managedRoot || '未设置'],
    ]) : '<p class="sub">尚未指定允许操作的主机、账号和工作目录。</p>'}
    ${note('两项权限单独生效。接管后，仍需在应用中明确授权发布与独立启停。')}</section>`;
}
export function joinBanner(a) {
  const r = recordOf(a.id);
  if (!r)
    return a.mode === 'none'
      ? note('仅观察 · 可使用当前应用 ID、日志和检查设置。' +
          B('adopt:' + a.id, '接入已有项目', 'link', 'next')) : '';
  const base = r.report?.version || r.spec.release;
  const detail = r.stage === 'managed'
    ? '接管时的版本 ' + (base || '待核实') + (a.publish && S.feature ? ' · 允许发布' : ' · 发布未开启')
    : r.error || r.report?.blockers?.[0] || '可在接入记录中查看识别结果、执行进度和历史。';
  return `<div class="card joinBanner"><div>${stateTag(r)}<span>${esc(detail)}</span></div><div class="tools">

    ${B('adopt:' + a.id, r.busy ? '查看进度' : r.stage === 'managed' ? '接管与交还' :
      finished(r) ? '查看记录' : '继续接入', 'soft', 'right')}</div></div>`;
}
export function joinBlocked(a) {
  const r = recordOf(a.id);
  return r && (r.busy || r.stage === 'manual' || (a.mode === 'none' && r.stage !== 'managed'));
}

const memoryKey = 'fastlog.join.id';
function remember(id) {
  try {
    if (id) sessionStorage.setItem(memoryKey, id);
    else sessionStorage.removeItem(memoryKey);
  } catch { /* Saving on the server remains available without browser storage. */ }
}
export function resumeJoin() {
  let id;
  try { id = sessionStorage.getItem(memoryKey); } catch { /* Optional. */ }
  return activeJoin()?.id || (recordOf(id) ? id : '');
}
let form, scopeDraft, pollTimer;
function nextStage(r) {
  if (!r || r.stage === 'draft') return 1;
  if (r.busy === 'trial') return 4;
  if (r.busy || r.stage === 'ready' || finished(r)) return 5;
  return r.stage === 'passed' || r.trial ? 4 : 2;
}
function defaults() {
  const o = S.onboarding || {};
  const h = S.hosts.find((x) => x.id === o.host) ||
    S.hosts.find((x) => ['Linux', 'macOS'].includes(x.os)) || S.hosts[0];
  return {
    id: '', name: '', env: '测试', kind: 'auto', host: h.id,
    account: h.accounts.includes(o.account) ? o.account : h.accounts[0],
    directory: '', port: 0, health: '/ready', version: '/version', release: '',
    timeout: 60, logs: [], stateless: false,
    python: '/usr/bin/python3', entry: '', root: '', scripts: '', managedScripts: '',
    unit: '', managedUnit: '', scope: 'system', strategy: 'stdlib', wheel_dir: '',
    passPort: false, allowStatus: false, runner: 'python:3.12-slim',
    project: '', service: '', files: [], profiles: [], env_file: '',
    managed_override: 'compose.fastlog.yaml', repository: '', platform: '', internalPort: 0,
  };
}
function initial(id) {
  const a = appOf(id);
  if (!a) return defaults();
  return {
    ...defaults(), id, name: a.name, env: a.env, host: a.host, account: a.account,
    port: Number(a.port) || 8000, health: a.health || '/ready', version: a.version || '',
    logs: [...a.logs], timeout: Number(a.timeout) || 60,
  };
}
function resetForm(id, step) {
  const r = recordOf(id);
  form = { id, spec: r ? { ...defaults(), ...clone(r.spec) } : initial(id),
    step: step || nextStage(r), dirty: false };
  remember(r?.id);
}
export function openJoin(id) {
  resetForm(id || '');
  if (!id && S.demo?.spec && !recordOf(S.demo.spec.id) && !appOf(S.demo.spec.id)) {
    Object.assign(form.spec, clone(S.demo.spec));
    form.demo = true;
  }
  render(true);
  pollJoin();
}
export function leaveJoin(done) {
  if (form?.dirty) {
    confirmBox('离开项目接入', note('尚未保存的修改将丢失，可先保存为接入草稿。', 'warn'),
      '放弃修改', () => { form.dirty = false; close(); done(); }, true);
    return false;
  }
  form = null;
  remember('');
  return true;
}
export function pollJoin() {
  clearTimeout(pollTimer);
  const job = activeJoin();
  if (!job || !S.role) return;
  pollTimer = setTimeout(async () => {
    if (!S.role) return;
    try {
      if (await refresh()) {
        if (S.page === 'adopt' && form?.id === job.id && !form.dirty) {
          resetForm(job.id);
          render();
        } else if (!activeJoin() && (['apps','myApps','release'].includes(S.page))) {
          render();
        }
      }
    } catch (e) {
      if (S.page === 'adopt') error('接入进度读取中断，将自动重试。' + e.message);
    }
    pollJoin();
  }, 1500);
}

function accessEditor() {
  const o = scopeDraft, h = hostOf(o), rev = S.rev;
  modal('已有项目接入权限',
    `<div class="formcontent">
    <div class="fields">${field('目标主机', select('onboard.host', S.hosts.map((v) =>
      [v.id, v.name + ' · ' + v.os]), h.id))}${field('操作账号', select('onboard.account', h.accounts, o.account))}</div>
    ${field('允许查看的项目文件夹', input('onboard.sourceRoot', o.sourceRoot, '/srv/legacy'),
      '指定现有目录。应用源码、原脚本或 Compose 项目必须在此范围内。')}
    ${field('FastLog 存放版本的文件夹', input('onboard.managedRoot', o.managedRoot, '/srv/managed'),
      'Python 受管目录与新脚本的允许范围。两个根目录不得相互嵌套，Compose 可留空。')}
    ${toggle('onboard.trial', o.trial, '允许试运行', '使用空数据，关闭外发，完成后自动回收试验资源。')}
    ${toggle('onboard.adopt', o.adopt, '允许接管当前版本', '只授权本范围，仍需逐项预览和确认。')}
    ${note('修改授权目录会清除两项勾选。此主机的 Docker 管理' + (docker(h) ? '已获授权。' : '尚未开启，可在试运行页面核对。') +
      '试运行需要 Docker。此处单独保存，不会开启发布。', docker(h) ? '' : 'warn')}
    </div>`,
    cancel + B('accept', '保存接入权限', 'primary', 'check'),
    async () => {
      await api('/api/onboarding', { ...o, rev });
      close();
      await refresh();
      render();
      toast('接入权限已保存');
    }, true);
}
function openAccess() {
  const d = form?.spec || defaults();
  const o = S.onboarding || {};
  const h = sourceHost(o.sourceRoot ? o.host : d.host);
  scopeDraft = { host: h.id, account: o.sourceRoot && h.accounts.includes(o.account) ? o.account :
      (h.accounts.includes(d.account) ? d.account : h.accounts[0]),
    sourceRoot: o.sourceRoot || S.demo?.sourceRoot || '',
    managedRoot: o.managedRoot || (!o.sourceRoot && S.demo?.managedRoot) || '',
    trial: !!o.trial, adopt: !!o.adopt };
  accessEditor();
}

const pyKeys = ['python', 'entry', 'root', 'scripts', 'managedScripts', 'unit', 'managedUnit',
  'scope', 'strategy', 'wheel_dir', 'passPort', 'allowStatus', 'runner'];
const composeKeys = ['project', 'service', 'files', 'profiles', 'env_file', 'managed_override',
  'repository', 'platform', 'internalPort'];
function importSpec() {
  modal('导入项目参数',
    field('接入配置 JSON',
      '<textarea data-key="adoptJSON" rows="10" spellcheck="false" placeholder="粘贴示例中的项目 JSON"></textarea>',
      '只填入当前表单，不运行识别。请勿粘贴令牌、密码或环境文件内容。') +
    note('导入会替换未保存字段。请逐项核对账号、目录、端口和服务入口。'),
    cancel + B('accept', '填入表单', 'primary', 'check'), () => {
      let parsed;
      try { parsed = JSON.parse(formValue('adoptJSON')); }
      catch { throw new Error('请输入有效的 JSON 对象。'); }
      fillSpec(parsed?.spec || parsed);
    }, true);
}
function fillSpec(spec) {
  if (!spec || typeof spec !== 'object' || Array.isArray(spec))
    throw new Error('请粘贴包含项目字段的 JSON 对象。');
  const data = defaults();
  for (const [key, value] of Object.entries(spec)) {
    if (!Object.hasOwn(data, key)) throw new Error('不支持导入字段 ' + key);
    if (Array.isArray(data[key])
      ? !Array.isArray(value) || value.some((v) => typeof v !== 'string')
      : typeof data[key] !== typeof value)
      throw new Error('字段格式不正确 · ' + key);
    data[key] = value;
  }
  if (form.id && form.id !== data.id) throw new Error('已有记录的应用 ID 不能替换。');
  if (!['auto', 'python', 'compose'].includes(data.kind)) throw new Error('请检查项目类型。');
  if (!['测试', '预发', '生产'].includes(data.env)) throw new Error('请检查应用环境。');
  if (!hostOf(data).accounts.includes(data.account)) throw new Error('主机或账号未登记。');
  if (data.logs.some((id) => !S.sources.some((s) => s.id === id)))
    throw new Error('存在未登记的日志来源。');
  form.spec = data;
  form.demo = spec === S.demo?.spec;
  form.dirty = true;
  close();
  render(true);
  toast('已填入项目参数，请核对后再识别');
}
function specForm(s) {
  const h = hostOf(s);
  const f = (key, title, hint = '', ph = '', extra = '') =>
    field(title, input('join.' + key, Array.isArray(s[key]) ? s[key].join(', ') : s[key], ph, extra), hint);
  const opt = (key, title, values) => field(title, select('join.' + key, values, s[key]));
  const check = (key, title, hint) => toggle('join.' + key, s[key], title, hint);
  const group = (content) => '<div class="fields">' + content + '</div>';
  const python = `<details class="joinFields" ${s.kind === 'python' ? 'open' : ''}>
    <summary>Python 怎么启动，更新后放在哪里？</summary>
    ${group(
      f('entry', '项目入口', '启动的文件名，如 server.py，不填整行命令。') +
      (s.kind === 'python' && !s.python ? '' : f('python', '解释器路径', '运行代码的 Python 程序，如 /usr/bin/python3。请核对实际路径。')) +
      opt('strategy', '依赖策略', [['stdlib', '仅标准库'], ['pip_locked', '哈希锁定清单']]) +
      f('wheel_dir', '离线 wheel 目录', '使用锁定依赖时核对该目录。') +
      f('scripts', '原固定脚本目录', '放着 start、stop、status 的目录。用 systemd 时留空。') +
      f('managedScripts', '接管后用的脚本文件夹', '位于版本存放范围内。') +
      f('unit', '当前 Linux 服务', 'Linux 中原来的服务名。脚本启动时留空。', 'orders.service') +
      f('managedUnit', '接管后用的 Linux 服务', '接管后使用的服务名，只识别可先留空。', 'orders-managed.service') +
      opt('scope', '服务归属', [['system', '系统级'], ['user', '当前账号用户级']]) +
      f('root', '应用版本文件夹', '以后存放新版本的独立目录，只识别可先留空。') +
      f('runner', '试运行用的 Docker 镜像', '使用本机已备妥的 Python 镜像。')
    )}
    ${check('passPort', '入口接收端口参数', '请按现有启动协议确认。')}
    ${check('allowStatus', '单独允许读取脚本状态', '仅在已审阅固定 status 脚本后授权。关闭时不执行状态脚本。')}
    </details>`;
  const compose = `<details class="joinFields" ${isCompose(s) ? 'open' : ''}>
    <summary>Docker Compose 只更新哪个服务？</summary>
    ${group(
      f('project', '项目名', '', 'shop') + f('service', '目标服务', '仅限一个已运行的服务。', 'api') +
      f('files', '原文件顺序', '相对路径，以逗号分隔。留空从运行容器识别。') +
      f('managed_override', '末位覆盖文件', '最后加载、用来固定镜像的文件，不重复填入原文件顺序。') +
      f('env_file', '环境文件引用', '只填原先指定的文件名，不粘贴内容。') +
      f('profiles', 'Profiles', '原来指定过额外服务组才填，多个用逗号分隔。') +
      f('repository', '允许的镜像仓库', '不含标签和摘要。') + f('platform', '镜像平台') +
      f('internalPort', '容器内 HTTP 端口', '填 0 自动识别。', '', 'type="number" min="0" max="65535"')
    )}
    ${note('识别只检查已授权的引擎、声明和运行服务。不会拉取镜像或改写项目。')}
    </details>`;
  const kind = isCompose(s) ? 'Docker Compose' : s.kind === 'python' ? 'Python' : '自动识别';
  const name = s.name || '未命名项目';
  return `<div class="between"><b>${esc(name)}</b>${badge(kind)}</div>
    ${group(opt('host', '服务器', S.hosts.map(x => [x.id, x.name])) + opt('account', '账号', h.accounts))}
    ${f('directory', '项目文件夹', s.unit && !s.directory ? '已指定系统服务，按服务设置查找。' : '', '/srv/orders')}
    ${s.service ? rows([['这次只选', s.project + ' / ' + s.service]]) : ''}
    ${group(
      f('port', '访问端口', isCompose(s) ? '填 0 时按正在运行的程序查找。' : '按实际启动记录填写。', '', 'type="number" min="0" max="65535"') +
      f('health', '检查路径', '请核对实际地址，默认值未经验证。', '/ready')
    )}
    ${s.kind === 'python' && !s.python ? f('python','运行项目用的 Python 在哪里？','请填写可信的 Python 程序路径。','/usr/bin/python3') : ''}
    <details class="joinFields qIdentity"  ${form.identity ? 'open' : ''}>
      <summary>名称、环境和版本信息</summary>
      ${group(
        f('name', '应用名称', '留空时按项目目录取名。', '订单 API') +
        f('id', '内部编号', form.id ? '已保存，不可修改。' : '留空时自动生成。', 'orders-api', form.id ? 'disabled' : 'maxlength="48"') +
        opt('kind', '项目类型', [['auto', '自动识别'], ['python', 'Python'], ['compose', 'Docker Compose']]) +
        opt('env', '环境', ['测试', '预发', '生产']) +
        f('release', '当前版本', '填写正在使用的版本。', '1.4.2') +
        f('version', '返回版本号的路径', '没有就留空。管理 Python 项目前需要提供。') +
        f('timeout', '最长等待秒数', '', '', 'type="number" min="5" max="600"')
      )}
    </details>
    <details class="joinFields qRuntime" ${form.more ? 'open' : ''}><summary>更多设置 · 启动方式和试运行条件</summary>
    ${s.kind !== 'compose' ? python : ''}${s.kind !== 'python' ? compose : ''}
    ${check('stateless', '确认重启或另开一份不会丢数据或重复处理业务', '例如程序不在本机保存订单，也不会重复发消息、定时执行任务或修改数据。不确定就先不勾。')}
    </details>
    ${form.id && recordOf(form.id)?.report ? note('重新识别或另存草稿后，需依据新证据重新试运行。', 'warn') : ''}`;
}
function scopeSummary(s) {
  const h = hostOf(s), o = S.onboarding || {};
  const inScope = o.host === s.host && o.account === s.account;
  return `<div class="joinScope"><div class="between"><h3>接入权限</h3>${B('onboarding', '配置', 'link', 'settings')}</div>
    <div class="tools">${flag(inScope && o.trial, '试运行') + flag(inScope && o.adopt, '接管') + flag(docker(h), 'Docker')}</div>
    <small>${inScope && o.sourceRoot ? '允许查看 · ' + esc(o.sourceRoot) : '当前主机和账号尚未指定操作范围。'}</small>
    ${inScope && o.managedRoot ? '<small>版本存放范围 · ' + esc(o.managedRoot) + '</small>' : ''}
  </div>`;
}
function aside(s, r) {
  if (form.step <= 2) {
    const o = S.onboarding || {};
    const ok = o.host === s.host && o.account === s.account && o.sourceRoot;
    return `<aside class="card summary joinSummary" id="joinAside">
      <h3>这一步会影响服务吗？</h3>
      <p class="sub">原程序继续运行。识别会保存核对记录，不切换版本。核对后可以先停在这里，稍后继续。</p>
      ${ok ? rows([['允许查看', o.sourceRoot]]) : note('第一次使用，请先指定允许查看的项目目录。', 'warn')}
      ${B('onboarding', ok ? '查看接入权限' : '配置接入权限', 'link', 'shield')}
      ${r ? B('joinEvents', '查看操作记录', 'link', 'history') : ''}
      ${guideFor(s, r)}</aside>`;
  }
  return `<aside class="card summary joinSummary" id="joinAside">
    <div class="between"><h3>影响范围</h3>${r ? stateTag(r) : badge('未保存')}</div>
    ${rows([
      ['主机 / 账号', hostOf(s).name + ' / ' + s.account],
      ['原入口', destination(s)],

      ['目标入口', isCompose(s) ? s.managed_override : s.managedUnit || s.managedScripts || s.root || '待确认'],

      ['是否会停服', form.step < 5 ? '试运行不影响原服务' : finished(r) ? '查看记录不会停服' : '正式接管可能短暂中断'],
    ])}
    ${scopeSummary(s)}
    ${B('onboarding', '查看接入权限', 'link', 'shield')}
    ${r ? B('joinEvents', '接入记录 · ' + (r.events?.length || 0), 'link', 'history') : ''}
  </aside>`;
}
function issueList(r) {
  const list = r.report?.blockers || [];
  return list.length ? note('<b>需要补充的条件</b><ul>' +
    list.map((x) => '<li>' + esc(x) + '</li>').join('') + '</ul>', 'warn') : '';
}
function report(r) {
  const d = r.report;
  if (!d) return note('缺少识别报告，请返回选择来源后重新识别。', 'warn');
  const proof = (d.evidence || []).map((x) => {
    return `<div><span>${esc(x.name)}</span><b>${esc(x.value)}</b>${
      badge(x.source || '待确认')}</div>`;
  }).join('');
  const evidence = d.evidence || [];
  const online = evidence.some(x => x.name === '运行版本' && x.source === '运行中核实');
  const running = evidence.some(x => x.name === '运行服务' && x.source === 'Compose 标签');
  const candidates = evidence.some(x => x.source === '运行容器' && x.name.includes(' / ') && !d.fingerprint);
  const scanned = (r.events || []).filter(e => e.op === 'scan').pop();
  const entry = evidence.find(x => x.name === '源码入口');
  const title = online ? '服务可以访问，运行版本 ' + esc(d.version) :
    running ? '已确认 ' + esc(r.spec.service) + ' 容器正在运行' :
    candidates ? '发现多个可能的服务，请选择一个' :
    r.spec.kind === 'auto' ? '还需要确认启动方式' : '已查看项目，运行状态还需核对';
  const next = r.reviewNeeded === 'host' ? '服务器或账号配置已改动，原检查结果不能继续使用。' :
    candidates ? '选择服务后再检查一次。' :
    !r.spec.port ? '补充实际访问端口，才能检查是否在线。' :
    d.canTrial ? (online ? '运行版本已核实。下一步检查试运行权限。' :
      '可以试运行副本，原服务的运行版本还没核实。请先核对下方提示。') :
    '核对结果已记录。试运行前，请先解决下面的问题。';
  const choices = evidence.map((x, i) => {
    if (!candidates || x.source !== '运行容器' || !x.name.includes(' / ')) return '';
    const ports = [...x.value.matchAll(/(\d+) → (\d+)\/tcp/g)];
    return ports.length ? ports.map((m, n) => B('joinService:' + i + ':' + n,
      esc(x.name) + ' · 服务器 ' + m[1] + ' → 程序内 ' + m[2], 'qChoice', 'right')).join('') :
      note(esc(x.name) + ' 没有对外端口，可单独查看日志。');
  }).join('');
  return `<div class="joinProof"><h2>${title}</h2></div>${note(next)}
    ${rows([['项目名称', r.spec.name],
      ['运行版本', online ? d.version + ' · 程序实际返回' : '未确认'],
      ['识别时间', scanned?.at ? stamp(scanned.at) : '未记录'],
      ['服务端口', r.spec.port || '待填写'],
      ['启动方式', isCompose(r.spec) ? 'Docker Compose' : r.spec.unit || (r.spec.scripts ? 'Python 脚本' : '待核对')],
      ...(entry ? [['从文件看到', entry.value]] : []),
      ...(!online && d.version ? [['待核对的版本', d.version]] : []),
      ['下一步', r.reviewNeeded === 'host' ? '重新识别项目' : d.canTrial ? '可以试运行当前版本' : '先核对项目信息']])}
    ${choices}
    ${d.blockers?.length ? '<details class="qExtra" '+((!d.canTrial || !online) && !candidates?'open':'')+'><summary>发布前还要确认什么？</summary>' + issueList(r) + B('joinComplete','去补充设置','link','edit') + '</details>' : ''}
    <details class="qExtra"><summary>查看技术细节和识别依据</summary>
    ${rows([
      ['原业务版本', d.version || r.spec.release || '待确认'],
      ['正在运行的程序', d.identity || '待确认'],
      ...(isCompose(r.spec) ? [
        ['项目 / 服务', destination(r.spec)],
        ['启动文件顺序', r.spec.files.join(' → ') || '待确认'],
        ['末位覆盖文件', r.spec.managed_override],
        ['预计动作', d.bindingOnly ? '仅登记现有版本，不重建容器' : '核对单服务同版本重建条件'],
      ] : r.spec.kind === 'python' ? [
        ['启动方式', r.spec.unit
          ? (r.spec.scope === 'user' ? '当前账号用户级' : '系统级') + ' · ' + r.spec.unit
          : r.spec.scripts || '尚未绑定恢复入口'],
        ['受管目录', r.spec.root || '待确认'],
      ] : []),
    ])}
    <div class="joinEvidence">${proof}</div>
    <details class="diff"><summary>识别指纹</summary><pre>${esc(d.fingerprint || '待核实')}</pre></details></details>`;
}
function requirements(r, op) {
  const o = S.onboarding || {}, s = r.spec, h = hostOf(s);
  const trial = op === 'trial', grant = trial ? 'trial' : 'adopt';
  if (r.reviewNeeded === 'host')
    return note('服务器或账号配置已改动，先回到「选择项目」重新识别。' +
      (r.stage === 'ready' ? '请先放弃本次准备。' : B('joinStep:1','回去核对','link')), 'warn');
  if (!trial && r.reviewNeeded === 'trial') return note('试运行已过期，或范围、检查设置有变化。' +
    (r.stage === 'ready' ? '请先放弃本次准备。' : B('joinStep:3','重新试运行','link')), 'warn');
  const need = (trial || isCompose(s)) && dockerNeeded(h);
  const scope = o.sourceRoot && o.host === s.host && o.account === s.account &&
    (s.directory === o.sourceRoot || s.directory.startsWith(o.sourceRoot + '/'));
  const folder = !trial && !isCompose(s) && !o.managedRoot;
  if (!scope || folder)
    return note((folder ? '请指定 FastLog 存放版本的文件夹。' : '请重新核对服务器、账号和允许查看的项目文件夹。') +
      B('onboarding', '配置接入权限', 'link', 'shield'), 'warn');
  if (!need && o[grant]) return '';
  const todo = [];
  if (need) todo.push(need === 'docker' ? '系统的 Docker 管理' : '此服务器的 Docker 管理');
  if (!o[grant]) todo.push(trial ? '此目录的试运行权限' : '此目录的接管权限');
  return note('还需要开启' + todo.join('、') + '。每项单独确认。' +
    grantLink(need || grant, need ? s.host : r.id, '核对' + todo[0]), 'warn');
}
function trialPlan(r) {
  const s = r.spec;
  return requirements(r, 'trial') + note('只启动一份临时副本。原程序照常运行，完成后自动清理副本。') +
    rows([['要试的版本', s.name + ' · ' + (r.report?.version || s.release || '待核对')],
      ['使用的数据', '空数据，不连接正式数据库和消息队列'],
      ['怎样算通过', '连续 ' + (S.policy?.checks || 3) + ' 次通过 ' + s.health + ' 检查' +
        (s.version ? '，并核对 ' + s.version + ' 返回的版本' : '')]]) +
    '<details class="qExtra"><summary>运行环境与资源限制</summary>' +
    rows([['Docker 镜像', isCompose(s) ? '当前服务使用的镜像' : s.runner],
      ['网络', '只在容器内访问，关闭外发，不使用正式域名或端口'],
      ['检查间隔', (S.policy?.interval || 2) + ' 秒，限时 ' + s.timeout + ' 秒'],
      ['资源上限', '1 核 · 512 MB 内存 · 80 个进程 · 临时空间 320 MB'],
      ['清理时间', '完成后自动释放，最长 15 分钟。可提前停止。']]) +
    '</details>' + issueList(r);
}
function events(r, limit = 100) {
  return `<div class="joinEvents">${(r.events || []).slice(-limit).reverse().map((e) =>
    `<div><time>${esc(stamp(e.at))}</time><div><b>${esc(ops[e.op] || e.op)}</b>
    <p>${esc(e.text)}</p></div></div>`).join('') || '<small>暂无操作记录。</small>'}</div>`;
}
function trialResult(r) {
  const expired = !!r.reviewNeeded || r.trialAt && Date.now() >= (r.trialAt + 86400) * 1000;
  const passed = !expired && ['passed', 'ready'].includes(r.stage);
  return `${r.reviewNeeded ? requirements(r, 'prepare') : note(expired ? '试运行报告已到期，请重新试运行。若已保存当前版本，请先放弃准备。' :
    passed ? '试运行通过。可检查同版本接管条件。' :
    '尚未取得有效的试运行结果，请核对记录后重新试运行。', passed ? 'good' : 'warn')}
    ${rows([['验收版本', r.report?.version || r.spec.release || '待核实'],
      ['试验时间', r.trialAt ? stamp(r.trialAt) : '尚未验证'], ['测试数据', '仅空数据，未验证数据迁移']])}
    ${r.trial ? rows([
      ['试验 HTTP', r.trial.checks ? '连续 ' + r.trial.checks + ' 次通过' : '以任务记录为准'],
      ['试验入口', r.trial.port ? '容器回环 · ' + r.trial.port : '未记录'],
      ['原入口', r.trial.originalUnchanged ? '已复核，保持不变' : '以任务记录为准'],
      ['运行环境', [r.trial.pythonVersion, r.trial.platformMachine].filter(Boolean).join(' / ') || '未记录'],
      ['镜像 ID', r.trial.imageId || '未记录'],
      ['报告有效期', r.trialAt ? stamp(r.trialAt + 86400) + ' 前，配置变化后需重新验证' : '未记录'],
    ]) : ''}
    ${events(r, 5)}${issueList(r)}`;
}

function baseline(r) {
  const s = r.spec, base = r.report?.version || s.release || '待核实';
  const ready = r.stage === 'ready';
  return requirements(r, ready ? 'adopt' : 'prepare') + issueList(r) +
    (r.trialAt && Date.now() >= (r.trialAt + 86400) * 1000
      ? note('试运行报告已到期。请先放弃准备好的版本，再重新试运行。', 'warn') : '') +
    `<div class="versionPair"><div><small>现有服务</small><b>${esc(base)}</b></div>
    ${ic('next', 20)}<div><small>接管后的版本</small><b>${esc(base)}</b></div></div>` +
    rows([
      ['原入口', destination(s)],
      ['受管入口', isCompose(s) ? s.managed_override : s.managedUnit || s.managedScripts || s.root],
      ['当前操作', ready ? '确认后由 FastLog 管理，程序版本保持不变。' : '先保存当前版本，方便以后恢复。原服务继续运行。'],
      ['作用范围', isCompose(s) ? r.report?.bindingOnly ? '只核对并登记当前版本，不重建容器。' :
        '仅指定服务。是否重建以接管确认单为准。' : '同端口切换可能短暂停服，原目录和启动方式保留用于恢复。'],
      ['外部资源', '域名、代理和防火墙保持不变。数据库与外部写入不会随撤销恢复。'],
    ]) + note('接管与升级分开执行。完成接管后，新版本发布和独立启停仍需另行授权。');
}
function conclusion(r) {
  const app = appOf(r.id), managed = r.stage === 'managed', manual = r.stage === 'manual';
  const base = r.report?.version || r.spec.release;
  const blocked = managed && (app?.candidate || app?.needs || app?.previous || (app?.current && base && app.current !== base));
  const expired = r.undoUntil && Date.now() > r.undoUntil * 1000;
  const intro = {
    managed: '接管已完成。后续发布在发布控制台中操作。',
    manual: '当前现场待核实。核实前禁止重复执行接管或切换。请先核对服务入口和最后一条记录。',
    returned: '已交还给原启动方式，请核对下方记录。',
    detached: '管理权已交还。保留当前运行入口和业务版本，由维护者负责后续变更。',
  }[r.stage];
  return note(intro, manual ? 'warn' : 'good') +
    rows([
      ['接管时的版本', base || '未知'],
      ['当前登记版本', app?.current || (managed ? base : '') || '请核对运行现场'],
      ['原入口', destination(r.spec)],
      ...(managed ? [
        ['业务发布', !app?.publish ? '未授权' : S.feature ? '允许发布' : '应用已授权，全局关闭'],
        ['独立启停', !app?.control ? '未授权' : S.manual ? '允许启停' : '应用已授权，全局关闭'],
        ['快速撤销截止', r.undoUntil ? stamp(r.undoUntil) : '以现场复核为准'],
      ] : []),
    ]) +
    (managed ? publishAccess(app) + `<div class="qRelated"><h3>可选设置</h3><div class="tools">${B('appLogs:' + r.id, '关联日志', '', 'logs')}${B('qMonitor:' + r.id, '添加监控', '', 'pulse')}</div></div><div class="joinExit">
      <h3>交还管理权</h3>
      ${blocked ? note('请先处理待发布的新版、核实异常或退回接管时的版本。恢复原来的管理方式不会自动降版。', 'warn') :
        expired ? note('快速撤销窗口已过期。可保留当前入口解除管理。', 'warn') : ''}
      <p>选择恢复时，改用接管前的启动方式。只解除管理时，程序继续按目前的方式运行。</p>
      <div class="tools">${action('undo', '恢复原来的管理方式', 'history', !!(blocked || expired), '')}
      ${action('detach', '解除管理，保留运行', 'shield', !!(app?.candidate || app?.needs), '')}</div>
    </div>` : '') + events(r, 5);
}
function content(s, r) {
  if (r?.busy) return loader(esc(ops[r.busy] || '接入操作') + '进行中，可离开后继续查看…') +
    note('进度自动刷新。请勿重复执行当前操作。') + events(r, 8);
  switch (form.step) {
    case 1: return specForm(s);
    case 2: return report(r);
    case 3: return trialPlan(r);
    case 4: return trialResult(r);
    case 5: return finished(r) ? conclusion(r) : baseline(r);
  }
}
function joinFooter(r) {
  const step = form.step, back = (to, label = '上一步') => B('joinStep:' + to, label, 'plain', 'back');
  let left = '', right = '';
  if (r?.busy) {
    left = B('joinReload', '刷新进度', 'plain', 'reset');
    if (r.busy === 'trial') right = B('joinStop', '停止试运行', 'red');
  } else if (step === 1) {
    left = B('joinDraft', '保存草稿', '', 'save');
    right = B('joinScan', '自动识别', 'primary', 'search');
  } else if (step === 2) {
    left = back(1, '修改来源');
    right = r.reviewNeeded === 'host' ? B('joinStep:1','回去重新识别','primary','reset') : B('nav:myApps', '稍后继续', 'plain') +
      B('joinStep:3', '准备试运行', 'primary', 'next', r.report?.canTrial ? '' : 'disabled');
  } else if (step === 3) {
    left = back(2, '返回检查结果');
    right = action('trial', '预览试运行', 'play', !r.report?.canTrial || !!requirements(r, 'trial'));
  } else if (step === 4) {
    left = r.stage === 'ready' || r.reviewNeeded ? '' : back(3, '重新试运行');
    right = r.reviewNeeded && r.stage !== 'ready' ? '' : B('joinStep:5', '检查接管条件', 'primary', 'next',
      r.stage === 'ready' || (r.stage === 'passed' && r.report?.canAdopt) ? '' : 'disabled');
  } else if (r.stage === 'managed') {
    left = B('edit:' + r.id, '配置应用权限', '', 'shield');
    right = B('overview:' + r.id, '应用详情', 'soft', 'apps') + B('open:' + r.id, '发布控制台', 'primary', 'release');
  } else if (r.stage === 'manual') {
    left = B('joinEvents', '查看证据', '', 'history');
    right = action('reconcile', '核实现场', 'shield');
  } else if (finished(r)) {
    left = B('joinStep:1', '重新接入', 'plain', 'reset');
    right = B('joinEvents', '查看交还记录', 'primary', 'history');
  } else {
    const ready = r.stage === 'ready';
    left = ready ? action('abandon', '放弃准备', 'trash', false, 'plain') : back(4, '查看试运行结果');
    right = action(ready ? 'adopt' : 'prepare', ready ? '预览正式接管' : '保存当前版本',
      'shield', !!requirements(r, 'adopt') || !r.report?.canAdopt ||
      !!(r.trialAt && Date.now() >= (r.trialAt + 86400) * 1000));
  }
  return `<div class="formFoot">${left}<div class="tools">${right}</div></div>`;
}
function stepEnabled(r, n) {
  if (r?.busy || ['managed', 'manual'].includes(r?.stage)) return n === form.step;
  if (['returned', 'detached'].includes(r?.stage)) return n === 1 || (!form.dirty && n === 5);
  if (r?.stage === 'ready') return n === 4 || n === 5;
  if (n === 1) return true;
  if (form.dirty || !r?.report) return false;
  if (n === 2) return true;
  if (n === 3) return r.reviewNeeded !== 'host' && r.report.canTrial;
  if (n === 4) return !!r.trial || r.stage === 'passed';
  return r.stage === 'passed' && r.report.canAdopt;
}
export function joinPage() {
  const s = form.spec, r = recordOf(form.id);
  const title = r?.busy ? (ops[r.busy] || '操作') + '中' :
    finished(r) && form.step === 5 ? labels[r.stage] : form.step === 5 && r?.stage === 'ready' ? '当前版本已保存' : steps[form.step - 1];
  const actions = (form.step === 1 ? B('importAdoption', '导入 JSON', '', 'upload') : '') +
    (r ? B('joinReload', '刷新', '', 'reset') : '') +
    (r && ['draft', 'review', 'passed'].includes(r.stage) && !r.busy
      ? B('joinDelete', '删除接入记录', 'plain', 'trash') : '');
  return `<main class="wizard joinWizard">
    <div class="breadcrumbs">${B('nav:myApps', '我的应用', 'plain', 'back')}${ic('right', 14)}接入已有项目</div>
    ${head(esc(s.name || '接入已有项目'), '先试运行当前版本，再决定是否交给 FastLog 管理。' + guideFor(s, r), actions)}
    ${S.demo?.spec && !form.id && form.step === 1 ?
      note((form.demo ? '已填好本机示例。' : '') + demoIntro() + ' ' +
        B('joinDemo', '填入本机示例', 'soft', 'terminal') +
        B('onboarding', '配置接入权限', 'link', 'shield')) : ''}
    <div class="stepper">${[1, 2, form.step === 4 || (form.step === 5 && r?.trial) ? 4 : 3, 5].map((n, i) => {
      const name = ['选择项目', '检查环境', '试运行', finished(r) ? '接管记录' : '正式接管'][i];
      const active = n === form.step;
      return `<button data-act="joinStep:${n}" class="${active ? 'now' : n < form.step ? 'done' : ''}"
        ${stepEnabled(r, n) && !active ? '' : 'disabled'}><i>${n < form.step ? ic('check', 15) : i + 1}</i><span>${name}</span></button>`;
    }).join('')}</div>
    <div class="wizLayout"><section class="card form">
      <div class="formTitle between"><h2>${esc(title)}</h2>${env(s)}</div>
      <div class="formcontent">
        ${r?.error ? note(esc(r.error), 'warn') : ''}
        ${r?.outcome && !r.busy ? note(esc(r.outcome)) : ''}
        ${r && !r.busy && form.step > 1 && isCompose(s) && s.service && s.files.length && r.report
          ? B('composeView:' + (r.stage === 'managed' ? 'app:' : 'record:') + r.id, '项目服务与数据', 'soft', 'cube') : ''}
        ${content(s, r)}
        <div id="joinPending" aria-live="polite"></div><div id="error" class="error" role="alert"></div>
      </div>${joinFooter(r)}
    </section>${aside(s, r)}</div>
  </main>`;
}

function exportEvents(r) {
  const data = { id: r.id, name: r.spec.name, stage: r.stage, report: r.report, trial: r.trial,
    events: r.events, outcome: r.outcome, error: r.error };
  const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = r.id + '-onboarding.json';
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
}
function showEvents(r) {
  modal('接入记录 · ' + r.spec.name, events(r),
    B('joinExport', '导出接入报告', '', 'save') + B('close', '关闭', 'primary'), null, true);
}
function validate(s, action) {
  if (!s.name.trim() || !/^[-_a-zA-Z0-9]{1,48}$/.test(s.id)) {
    const box = $('.qIdentity');
    if (box) box.open = true;
    throw new Error('请填写名称。内部编号只支持字母、数字、短横线和下划线。');
  }
  if (!form.id && recordOf(s.id)) throw new Error('该 ID 已有接入记录，请从应用页继续接入。');
  if (!form.id && appOf(s.id)) throw new Error('应用已登记，请从原应用的「继续接入」进入。');
  if (!hostOf(s).accounts.includes(s.account)) throw new Error('请核对目标主机和操作账号。');
  if (action === 'draft') return;
  if (!s.directory.startsWith('/') && !(s.kind === 'python' && s.unit && !s.directory))
    throw new Error('请填写原项目的绝对目录，或选择 Python 并指定已有 systemd 单元。');
  if (!S.onboarding?.sourceRoot) throw new Error('请先在接入权限中指定目标主机、账号和允许查看。');
}
async function submitJoin(action, extra = {}, rev = S.rev) {
  const current = form, page = S.pageVersion;
  if (current.posting) return;
  if (!current.id && ['scan','draft'].includes(action)) {
    const s = current.spec;
    const base = s.directory.split('/').filter(Boolean).pop() || s.service || s.unit || 'project';
    if (!s.name.trim()) s.name = base;
    if (!s.id.trim()) {
      const stem = base.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 40) || 'project';
      let n = 1;
      s.id = stem;
      while (recordOf(s.id) || appOf(s.id)) s.id = stem + '-' + ++n;
    }
  }
  const id = current.id || current.spec.id;
  const spec = ['scan', 'draft'].includes(action) ? clone(current.spec) : undefined;
  if (spec) validate(spec, action);
  current.posting = true;
  const pending = $('#joinPending');
  if (pending) pending.innerHTML = loader('正在提交并核对接入记录…');
  try {
    await api('/api/adopt', { rev, id, action, spec, creating: !current.id, ...extra });
    if (page === S.pageVersion) close();
    await refresh();
    pollJoin();
    if (page !== S.pageVersion || current !== form) return;
    if (action === 'delete') {
      current.dirty = false;
      return go('apps');
    }
    resetForm(id);
    render(true);
    if (action === 'draft') toast('接入草稿已保存');
  } finally {
    if (pending?.isConnected) pending.innerHTML = '';
    current.posting = false;
  }
}
async function preview(op) {
  const rev = S.rev, r = recordOf(form.id), page = S.pageVersion, current = form;
  const q = await api('/api/adopt', { rev, action: 'preview', id: r.id, op });
  if (page !== S.pageVersion || current !== form) return;
  const prod = r.spec.env === '生产' && ['adopt', 'undo', 'detach', 'reconcile'].includes(op);
  const message = {
    trial: '只启动临时试验容器，使用空数据，关闭外发。完成后自动回收。',
    prepare: '保存当前版本以便恢复，原服务继续运行。',
    adopt: r.report?.bindingOnly
      ? '只登记当前版本，不重建容器。配置将升级到 v3，后续写入仍须单独授权。'
      : '只接管原业务版本，并升级至 v3 配置。目标可能短暂停服，请核对维护窗口、唯一入口及恢复条件。',
    undo: '交还给原启动方式。不会恢复数据库、共享文件或外部写入。',
    detach: '保留当前版本和现有入口，交还后续维护责任，关闭 FastLog 对该目标的写操作。',
    abandon: '撤销本次版本的切换资格，原服务继续运行，已暂存文件保留。',
    reconcile: '先核对当前运行状态与最新证据。只按本次确认单处理，不重复执行上次操作。',
  }[op];
  const ack = op === 'adopt' ? '我已核对目标、受影响的服务、维护窗口、唯一启动入口和恢复条件' :
    op === 'detach' ? '我已接收当前入口与后续维护责任' : '我已核对上述范围、影响和处理方式';
  modal('确认' + ops[op],
    rows([
      ['应用', r.spec.name + ' · ' + r.id],
      ['环境与账号', r.spec.env + ' · ' + hostOf(r.spec).name + ' / ' + r.spec.account],
      ['原入口', destination(r.spec)], ['确认单有效至', stamp(q.expires)],
    ]) + note(message, ['adopt', 'undo', 'detach'].includes(op) ? 'warn' : '') +
    diffBlock(q) +
    (op === 'reconcile' ? field('核实说明 *', input('joinReason', '', '核实依据及结论', 'maxlength="500"')) : '') +
    (prod ? field('生产环境 · 输入应用 ID ' + esc(r.id), input('joinConfirm', '', r.id)) : '') +
    toggle('joinAck', false, ack),
    cancel + B('accept', '确认' + ops[op], ['undo', 'detach', 'abandon'].includes(op) ? 'red' : 'primary'),
    () => {
      if (Date.now() >= q.expires * 1000) throw new Error('确认单已过期，请重新预览。');
      const confirm = formValue('joinConfirm'), reason = formValue('joinReason');
      if (prod && confirm !== r.id) throw new Error('请输入正确的生产应用 ID。');
      if (!$('[data-key=joinAck]').checked) throw new Error('请先核对范围并勾选确认。');
      if (op === 'reconcile' && reason.length < 2) throw new Error('请补充核实依据与结果。');
      return submitJoin('execute', { plan: q.plan, confirm, ack: true, reason }, rev);
    }, true);
}

export function joinAction(k, id, param) {
  switch (k) {
    case 'adopt': return go('adopt', id);
    case 'importAdoption': return importSpec();
    case 'joinDemo': if (S.demo?.spec && !form.id) return fillSpec(S.demo.spec);
      return;
    case 'onboarding': return openAccess();
    case 'joinRecords':
      return modal('已有项目接入', joinList() || note('尚无接入记录。'),
        B('close', '关闭') + B('scene:existing', '接入已有项目', 'primary', 'plus'), null, true);
    case 'joinReload': {
      const reload = async () => {
        close();
        await refresh();
        if (S.page === 'adopt') resetForm(form.id);
        render();
        pollJoin();
      };
      if (form?.dirty) return confirmBox('重新加载接入记录',
        note('未保存的修改将被服务器记录覆盖。', 'warn'), '重新加载', reload);
      return reload();
    }
    case 'joinComplete':
      form.more = form.identity = true;
      form.step = 1;
      render(true);
      return;
    case 'joinService': {
      const x = recordOf(form.id).report.evidence[Number(id)];
      const [project, service] = x.name.split(' / ');
      const ports = [...x.value.matchAll(/(\d+) → (\d+)\/tcp/g)];
      if (!project || !service) throw new Error('请手工核对项目和服务名。');
      Object.assign(form.spec, { project, service, kind: 'compose',
        port: Number(ports[Number(param)]?.[1]) || 0,
        internalPort: Number(ports[Number(param)]?.[2]) || 0 });
      form.step = 1;
      form.dirty = true;
      render(true);
      toast('已填入候选服务，核对端口后重新识别');
      return;
    }
    case 'joinStep':
      if (stepEnabled(recordOf(form.id), Number(id))) {
        form.step = Number(id);
        render(true);
      }
      return;
    case 'joinEvents': return showEvents(recordOf(form.id));
    case 'joinExport': return exportEvents(recordOf(form.id));
    case 'joinPreview': return preview(id);
    case 'joinDraft': return submitJoin('draft');
    case 'joinScan': {
      const s = form.spec;
      if (!S.onboarding?.sourceRoot) return openAccess();
      if (s.allowStatus && s.scripts && s.kind !== 'compose')
        return confirmBox('检查固定脚本状态',
          rows([['操作账号', hostOf(s).name + ' / ' + s.account], ['脚本目录', s.scripts],
            ['受管脚本目录', s.managedScripts || '未设置']]) +
          note('此项目允许执行固定 status 脚本。请确认已经审阅这些文件，仅检查服务状态。', 'warn'),
          '确认并识别', () => submitJoin('scan'));
      return submitJoin('scan');
    }
    case 'joinStop':
      return confirmBox('停止试运行', note('仅请求停止本次试验，系统随后会核实并回收临时容器。'),
        '确认停止', () => submitJoin('stop'), true);
    case 'joinDelete':
      return confirmBox('删除接入记录', note('移除此项目尚未接管的记录。保留已登记的观察应用与原业务文件。', 'warn'),
        '删除记录', () => submitJoin('delete'), true);
    default: return false;
  }
}
export function joinValue(k, v) {
  if (k.startsWith('onboard.')) {
    const key = k.slice(8);
    if (['managedRoot', 'sourceRoot'].includes(key) && scopeDraft[key] !== v) {
      scopeDraft.trial = scopeDraft.adopt = false;
      for (const name of ['trial','adopt']) $('#modal [data-key="onboard.' + name + '"]').checked = false;
    }
    scopeDraft[key] = v;
    if (key === 'host' || key === 'account') {
      if (key === 'host') scopeDraft.account = hostOf(scopeDraft).accounts[0];
      scopeDraft.trial = scopeDraft.adopt = false;
      scopeDraft.sourceRoot = scopeDraft.managedRoot = '';
      accessEditor();
    }
    return;
  }
  if (!form) return false;
  const s = form.spec;
  if (!k.startsWith('join.')) return false;
  const key = k.slice(5);
  const set = () => {
    form.dirty = true;
    form.more = !!document.querySelector('.qRuntime[open]');
    form.identity = !!document.querySelector('.qIdentity[open]');
    if (['host','account'].includes(key)) {
      const empty = defaults();
      form.demo = false;
      for (const name of [...pyKeys, ...composeKeys, 'directory', 'port', 'release', 'stateless', 'logs'])
        s[name] = empty[name];
    }
    if (key === 'kind') {
      s.stateless = false;
      s.allowStatus = false;
      const empty = defaults();
      const reset = v === 'compose' ? pyKeys : v === 'python' ? composeKeys : [];
      for (const name of reset) s[name] = empty[name];
    }
    if (key === 'host') {
      s.account = sourceHost(v).accounts[0];
      s.logs = [];
      s.allowStatus = false;
    }
    if (key === 'directory' && s.directory !== v) {
      s.allowStatus = false;
      s.stateless = false;
      form.demo = false;
    }
    if (key === 'account') s.allowStatus = false;
    if (key === 'files' || key === 'profiles') v = v.split(',').map((x) => x.trim()).filter(Boolean);
    if (['port', 'internalPort', 'timeout'].includes(key)) v = Number(v);
    s[key] = v;
    if (['host', 'account', 'kind', 'env'].includes(key)) render();
    else if ($('#joinAside')) $('#joinAside').outerHTML = aside(s, recordOf(form.id));
  };
  if (key === 'kind' && s.kind !== v && (s.kind !== 'auto' || recordOf(form.id)?.report)) {
    render();
    return confirmBox('切换识别方式', note('将清空不适用的运行入口和部署字段。原识别结果与试运行报告需重新核对。名称与观察配置会保留。', 'warn'),
      '切换类型', () => { close(); set(); });
  }
  set();
}
