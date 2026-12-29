import { dockerNeeded, grantLink } from './permissions.js';
// Configuration shortcuts use the same revisioned checks as the full editor.
// A directory lookup is deliberately separate from creating a saved adoption.
import {
  S,
  deploymentApps,
  legacyMonitor,
  modal,
  B,
  ic,
  esc,
  head,
  prim,
  field,
  select,
  input,
  toggle,
  note,
  rows,
  badge,
  go,
  render,
  sourceHost,
  api,
  config,
  refresh,
  toast,
  close,
  confirmBox,
  loader,
} from './common.js';
import { joinGuide } from './adoption.js';

const goals = {
  publish: ['部署应用', '上线新项目，更新已有项目'],
  logs: ['接入日志', '选日志文件夹，试读几行'],
  status: ['添加监控', '定期检查网址、服务或端口'],
  host: ['添加服务器', '保存连接地址和登录账号'],
};
const probes = { url: '网站网址', http: '服务地址', tcp: '服务器端口' };
const types = {
  java: [
    'Java',
    '运行中的 JAR 程序',
    '程序文件以 .jar 结尾。Windows 请填已注册的服务名，例如通过 WinSW 注册的服务。Linux 可使用系统服务或已有的更新脚本。',
  ],
  site: [
    '静态网页',
    '网站首页和图片',
    '打开这个网站自己的文件夹，应该能直接看到 index.html。别选几个网站共用的上级目录。',
  ],
  python: [
    'Python',
    '单独启动的程序',
    '选放着 main.py、app.py 或 server.py 的文件夹。看到这些文件只能确认程序在这里，能否访问还要另查。',
  ],
  compose: [
    'Docker Compose',
    '一起运行的多个程序',
    '选放着 compose.yaml 等启动文件的目录。看清每个程序的用途，再选要管理的那一个。',
  ],
  auto: [
    '自动识别',
    '',
    '只查指定的文件夹。能识别 Python 和 Docker Compose。Java 和静态网页请返回选择相应类型。',
  ],
  url: ['监控', '', ''],
  file: ['日志', '', ''],
};
const adoptable = (t) => ['auto', 'python', 'compose'].includes(t);
const pressed = (v) => `aria-pressed="${v}"`;
const group = (s) => `<div class="fields">${s}</div>`;
const label = (goal) => goals[goal][0];
const guide = (t, l) => joinGuide({ auto: 'choose', url: 'watch', file: 'watch' }[t] || t, l);
const sub = (s) => `<p class="sub">${s}</p>`;
function trail(q) {
  const labels =
    q.goal === 'logs'
      ? ['填写位置', '确认日志']
      : q.goal === 'status'
        ? ['填写地址', '确认监控']
        : q.mode === 'dir'
          ? ['填写目录', '核对项目', '确认草稿']
          : ['填写位置', '确认设置'];
  const n = q.preview ? labels.length : q.found ? 2 : 1;
  return `<div class="qSteps" aria-label="第 ${n} 步，共 ${labels.length} 步">${labels
    .map(
      (t, i) =>
        `<span class="${i < n ? 'active' : ''}"><b>${i + 1 < n ? ic('check', 14) : i + 1}</b>${t}</span>`
    )
    .join('')}</div>`;
}
function choice(action, art, name, hint) {
  return B(
    action,
    art + `<span class="between"><span><b>${name}</b><small>${hint}</small></span>${ic('next')}</span>`,
    'qProject'
  );
}
export function quickStart() {
  return `<section class="qHome"><div class="qProjects">${Object.entries(goals)
    .map(([k, [name, hint]]) =>
      choice(
        k === 'host' ? 'addHost' : 'qGoal:' + k,
        `<span class="qArt ${k}"><img src="/static/task-${k}.svg" alt=""></span>`,
        name,
        hint
      )
    )
    .join('')}</div></section>`;
}
export function deploymentPage() {
  const isNew = S.scene === 'new';
  const scene = (k, t, h, i) =>
    B(
      'scene:' + k,
      `<span><b>${t}</b><small>${h}</small></span><i>${S.scene === k ? ic('check', 13) : ''}</i>`,
      'qGoal',
      i,
      pressed(S.scene === k)
    );
  const info = {
    java: '准备好 JAR 和启动方式',
    site: '第一次发布网页压缩包',
    python: '准备好 Python 运行环境',
    compose: '准备好已启动的服务',
  };
  return (
    `<div class="breadcrumbs">${B('nav:apps', '配置中心', 'plain', 'back')}${ic('right', 14)}部署应用</div>` +
    head('部署应用', '先保存部署设置。发布时，需在发布控制台单独确认。' + joinGuide('start')) +
    `<section class="card qStart"><h2>项目现在是什么情况？</h2>
      <div class="qGoals">${scene('new', '部署新项目', '从头配置应用和发布方式', 'plus')}${scene('existing', '接入已有项目', '项目已在运行，先核对它的位置', 'folder')}</div>
      ${
        S.scene
          ? `<div class="between qTitle"><h2>选择项目类型</h2>${joinGuide('choose', '怎么分辨项目类型？')}</div>
      <div class="qProjects">${['java', 'site', 'python', 'compose']
        .map((k) =>
          choice(
            (isNew ? 'setup:' : 'qOpen:') + k,
            `<span class="qArt ${k}"><img src="/static/quick-${k}.svg" alt=""></span>`,
            types[k][0],
            isNew ? info[k] : types[k][1]
          )
        )
        .join('')}</div>
      ${
        isNew
          ? sub('静态网页可首次建站。其他类型需先在服务器上准备好对应的运行环境。')
          : `<div class="between qShortcut"><span>${B('inventory', '查找已有项目', 'soft', 'search')} 按服务器和文件夹查找</span></div><div class="between qShortcut"><span>${B('qOpen:auto', '不清楚，自动识别', 'link', 'search')} 仅识别 Python 和 Docker Compose</span><span>${B('adopt', '手动填写或导入接入配置', 'link', 'folder')} ${B('setup:docker', '仅管理已有容器', 'link', 'cube')}</span></div>`
      }`
          : ''
      }
    </section>`
  );
}
export function savedDeployment(a) {
  modal(
    '部署设置已保存',
    `<div class="successMark">${ic('check', 28)}</div><h2 class="centered">${esc(a.name)} 已保存</h2>
    <p class="centered sub">还没有发布文件或重启服务。${a.mode === 'docker' ? '单独容器不支持发布。' : a.publish ? '可前往发布控制台核对版本。' : '需要发布时，在应用设置里开启发布权限。'}</p>
    <div class="qRelated"><h3>还需要什么？（可跳过）</h3><p class="sub">以后也可以在「我的应用」中选择更多操作。</p>
    <div class="tools">${B('appLogs:' + a.id, '关联日志', '', 'logs')}${B('qMonitor:' + a.id, '添加监控', '', 'pulse')}</div></div>`,
    B('close', '暂时跳过', a.publish ? 'plain' : 'primary') +
      (a.publish ? prim('open:' + a.id, '前往发布控制台') : '')
  );
}
function available(q) {
  return S.hosts.filter((h) => {
    if (q.mode === 'dir') return ['Linux', 'macOS'].includes(h.os);
    if (q.mode === 'file' || q.mode === 'url') return true;
    return h.os !== 'Docker';
  });
}
function modeFor(h) {
  return h.os === 'Windows'
    ? 'win'
    : h.os === 'Linux' && (h.transport === 'ssh' || S.systemd)
      ? 'systemd'
      : 'shell';
}
function target(q, h) {
  Object.assign(q, {
    name: '',
    publish: false,
    keepFiles: true,
    keepConfig: true,
    host: h?.id || '',
    account: h?.accounts[0] || '',
    method: modeFor(h || {}),
    path: '',
    unit: '',
    script: '',
    handoff: '',
    port: '',
    health: '',
    version: '',
    found: null,
    entry: '',
    project: '',
    service: '',
    internalPort: 0,
    choice: '',
    demo: false,
    hint: null,
    unitChoice: '',
  });
}
function start(t, edit, appId = '', hint = null) {
  const goal = t === 'file' ? 'logs' : t === 'url' ? 'status' : 'publish';
  const mode = edit?.probe || (adoptable(t) ? 'dir' : t);
  const q = {
    type: t,
    goal,
    mode,
    env: '测试',
    name: '',
    url: '',
    pattern: '*.log',
    encoding: 'UTF-8',
    keepFiles: true,
    keepConfig: true,
    ext: 'zip',
    publish: false,
    editing: edit || null,
    legacy: !!edit && legacyMonitor(edit),
    appId: edit?.appId || appId,
    link: !!appId,
    enabled: edit?.enabled ?? edit?.monitor ?? true,
    origin: S.page,
    fromApp: S.page === 'overview' ? { id: S.overview.id, tab: S.overview.tab } : null,
  };
  const hosts = available(q);
  const preferred = appId
    ? S.apps.find((a) => a.id === appId)?.host
    : mode === 'dir'
      ? S.onboarding?.host
      : '';
  target(q, hosts.find((h) => h.id === preferred) || hosts[0]);
  if (mode === 'dir' && q.host === S.onboarding?.host) q.account = S.onboarding.account;
  if (edit)
    Object.assign(q, {
      name: edit.name,
      url: edit.url || '',
      env: edit.env,
      host: edit.host || q.host,
      account: edit.account || q.account,
      port: edit.port || '',
      health: edit.health || '',
      version: edit.version || '',
    });
  if (hint) {
    target(q, sourceHost(hint.host));
    q.account = hint.account;
    q.name = hint.project.name;
    q.path = hint.project.directory;
    if (t === 'java') q.path += '/' + hint.project.entry;
    q.hint = hint.project;
  }
  S.quick = q;
  go('quick');
}
export function fromInventory(project, {host, account}) {
  if (!['python','compose','java','site'].includes(project.kind)) return;
  return start(project.kind, null, '', {project,host,account});
}
export function editLegacyMonitor(a) {
  start('url', a);
}
function useDemo(q) {
  const d = S.demo.spec;
  target(q, sourceHost(d.host || 'local'));
  Object.assign(q, {
    path: d.directory,
    port: d.port,
    health: d.health,
    version: d.version,
    name: d.name,
    account: d.account || q.account,
    demo: true,
    env: d.env || '测试',
  });
}
function switches(q, list) {
  return `<div class="qSwitch">${Object.entries(list)
    .map(([id, t]) => B('qMode:' + id, t, 'plain', '', pressed(q.mode === id)))
    .join('')}</div>`;
}
function hostFields(q) {
  const h = sourceHost(q.host);
  return group(
    field(
      '服务器',
      select(
        'quick.host',
        available(q).map((h) => [h.id, h.name]),
        q.host
      )
    ) + field('使用账号', select('quick.account', h.accounts, q.account))
  );
}
function f(q, key, name, ph = '', hint = '', extra = '') {
  return field(name, input('quick.' + key, q[key], ph, extra), hint);
}
function httpFields(q) {
  return (
    group(
      f(
        q,
        'port',
        '访问端口',
        '如 8010',
        '程序接收请求用的号码。',
        'type="number" min="1" max="65535"'
      ) +
        f(
          q,
          'health',
          '检查路径',
          '如 /ready',
          q.goal === 'status' ? '填服务实际提供的路径，留空检查首页 /。' : '填服务实际提供的路径。'
        )
    ) +
    `<details class="qExtra" ${q.version ? 'open' : ''}><summary>同时查看版本（可选）</summary>${f(
      q,
      'version',
      '返回版本号的路径',
      '如 /version',
      '没有这个地址就留空。'
    )}</details>`
  );
}
function javaForm(q) {
  const h = sourceHost(q.host),
    canService = modeFor(h) === 'systemd';
  const how = canService
    ? field(
        '现在怎么更新？',
        select(
          'quick.method',
          [
            ['systemd', '由系统服务启动'],
            ['shell', '使用已有的更新脚本'],
          ],
          q.method
        )
      )
    : '';
  return (
    how +
    f(
      q,
      'path',
      '正在使用的程序文件',
      q.method === 'win' ? 'C:\\apps\\orders\\orders.jar' : '/srv/orders/orders.jar'
    ) +
    (q.method === 'shell'
      ? f(q, 'script', '已有的更新脚本', '/srv/orders/update.sh') +
        f(
          q,
          'handoff',
          '单独接收新版文件的位置',
          '/srv/orders/incoming/orders.jar',
          '备份、重启和恢复由更新脚本完成。'
        )
      : f(
          q,
          'unit',
          q.method === 'win' ? 'Windows 服务名' : 'Linux 服务名',
          q.method === 'win' ? 'Orders' : 'orders.service',
          q.method === 'win'
            ? '使用 WinSW 时，填已注册的服务名称。'
            : '填完整的服务名，通常以 .service 结尾。'
        ))
  );
}
function siteForm(q) {
  return (
    f(q, 'path', '网站文件夹', q.host === 'win' ? 'D:\\www\\company' : '/var/www/company') +
    field(
      '网页压缩包格式',
      select(
        'quick.ext',
        [
          ['zip', 'ZIP'],
          ['tar.gz', 'TAR.GZ'],
        ],
        q.ext
      )
    ) +
    '<h3>哪些内容要原样保留？</h3>' +
    toggle('quick.keepFiles', q.keepFiles, '用户上传的文件夹 uploads') +
    toggle('quick.keepConfig', q.keepConfig, '网站设置 env.js') +
    sub('只保留勾选且已存在的内容。要保留其他文件，请使用完整设置。')
  );
}
function entry(q) {
  let text = '';
  if (q.goal === 'status' && !q.editing) text += switches(q, probes);
  if (q.mode === 'url') {
    text += f(
      q,
      'url',
      '平时访问的网址',
      'https://www.example.com/',
      '只填公开域名和路径。请去掉登录信息、问号和井号后面的内容。'
    );
    return text;
  }
  if (!q.host)
    return (
      text +
      note('还没有适合这种方式的服务器。' + B('nav:hosts', '去登记 Linux 服务器', 'link'), 'warn')
    );
  if (q.goal === 'status') {
    text += field(
      '服务器',
      select(
        'quick.host',
        available(q).map((h) => [h.id, h.name]),
        q.host
      )
    );
    return (
      text +
      (q.mode === 'http'
        ? httpFields(q)
        : f(
            q,
            'port',
            '要检查的端口',
            '如 443',
            '只检查连接是否畅通。',
            'type="number" min="1" max="65535"'
          ))
    );
  }
  text += hostFields(q);
  if (q.hint) {
    const names = q.hint.units.map(x => x.unit).join('、');
    text += note('已从查找结果填入位置。' + esc(q.hint.note) +
      (names ? ' 同目录的服务有 ' + esc(names) + '，请核对后手动选择启动方式。' : ''));
  }
  if (q.mode === 'file')
    return (
      text +
      f(q, 'path', '日志文件夹', q.host === 'win' ? 'C:\\apps\\orders\\logs' : '/srv/orders/logs') +
      `<details class="qExtra"><summary>文件名和编码</summary>${group(
        f(q, 'pattern', '文件名规则', '*.log') +
          field('文字编码', select('quick.encoding', ['UTF-8', 'GBK', 'GB2312'], q.encoding))
      )}</details>`
    );
  if (q.mode === 'java') return text + javaForm(q);
  if (q.mode === 'site') return text + siteForm(q);
  const o = S.onboarding;
  const need = q.type === 'compose' && dockerNeeded(sourceHost(q.host));
  const scoped = o?.sourceRoot && q.host === o.host && q.account === o.account;
  return (
    text +
    f(
      q,
      'path',
      '项目文件夹',
      q.type === 'compose' ? '/srv/shop' : '/srv/orders',
      scoped
        ? '已允许查看 ' + esc(o.sourceRoot) + ' 及其子目录。'
        : '首次使用时，需要先确认允许查看的目录。'
    ) +
    (S.demo?.spec && (q.type === 'auto' || S.demo.spec.kind === q.type)
      ? B('qDemo', '填入本机示例', 'soft', 'terminal')
      : '') +
    (need ? note('查看运行中的 Compose 服务需要 Docker 管理权限。' + grantLink(need, q.host), 'warn') : '') +
    (o?.sourceRoot && !scoped
      ? note('当前允许查看的是另一台主机或账号。' + B('onboarding', '核对接入权限', 'link'), 'warn')
      : '')
  );
}
function explain(q) {
  const t = ['python', 'compose'].includes(q.found?.kind) ? q.found.kind : q.type;
  const [title, body] =
    {
      url: [
        '网址填哪个？',
        '填平时打开的完整网址。只检查这个地址能否响应，无法判断背后的程序版本。支持 HTTP 80 和 HTTPS 443，不跟随跳转。',
      ],
      http: [
        '从哪里检查？',
        'FastLog 会从控制台所在的电脑直接访问所选服务器。域名常用的 443 可能只是转发用的号码。',
      ],
      tcp: [
        '端口通了说明什么？',
        'FastLog 能连上这个端口。它不能证明网页或程序工作正常，也不会采集远程服务器的 CPU 和内存。',
      ],
      file: ['日志放在哪里？', '选择存放运行记录的文件夹。试读后再保存，到“日志查看”就能找到。'],
    }[q.mode] ||
    (q.found && t === 'python'
      ? [
          '端口和检查路径怎么找？',
          '例如服务实际使用 http://127.0.0.1:8010/ready，端口填 8010，检查路径填 /ready。不确定就向维护者确认。',
        ]
      : q.found && t === 'compose'
        ? [
            '两个号码有什么区别？',
            '左边是服务器接收访问的号码，右边是程序内部使用的号码。请先确认用途，再选择其中一个。',
          ]
        : ['怎么找这个位置？', types[t][2]]);
  return `<aside class="card qHelp"><h3>${ic('help')}${title}</h3>${sub(body)}
    ${q.mode === 'dir' ? `<p>${B('onboarding', '查看接入权限', 'link', 'shield')}</p>` : ''}
    ${guide(t, types[t][0] + ' 接入指引')}
    ${q.mode === 'dir' && q.type !== 'auto' ? joinGuide('report', '怎么看识别结果？') : ''}
    ${q.mode === 'dir' && !q.item && t === 'auto' && dockerNeeded(sourceHost(q.host)) ? sub('只有列出 Compose 容器才需要 Docker 权限。' + grantLink(dockerNeeded(sourceHost(q.host)), q.host)) : ''}
    </aside>`;
}
function meta(q) {
  return (
    f(
      q,
      'name',
      q.mode === 'file' ? '日志名称' : '在 FastLog 里叫什么？',
      '填一个好记的名字',
      '名称可以修改，内部编号会自动生成。',
      'maxlength="80"'
    ) +
    (q.goal !== 'publish' || q.editing
      ? ''
      : field('使用环境', select('quick.env', ['测试', '预发', '生产'], q.env)))
  );
}
function foundPage(q) {
  const r = q.found;
  if (r.kind === 'mixed')
    return (
      note('这里既有 Python 代码，又有 Compose 启动文件。请选择平时的启动方式。', 'warn') +
      `<div class="tools">${B('qType:python', '单独启动 Python') + B('qType:compose', '用 Docker Compose 启动')}</div>`
    );
  if (r.kind === 'unknown')
    return (
      note('没找到熟悉的启动文件。请确认目录层级，或指定程序类型继续。', 'warn') +
      `<div class="tools">${B('qType:python', 'Python') + B('qType:compose', 'Docker Compose')}</div>`
    );
  const py = r.kind === 'python';
  let text = py
    ? `<h2>${r.entries.length ? '找到 Python 程序文件' : '还没找到启动文件'}</h2>`
    : '<h2>你想接入哪一个程序？</h2>' +
      sub('下列程序正在运行。选中一个访问端口，其他程序不会一起更新。');
  if (py) {
    if (r.entries.length === 1)
      text += rows([
        ['从文件看到', q.entry],
        ['文件标注的版本', r.fileVersion || '没有标注'],
      ]);
    else if (r.entries.length > 1)
      text += field(
        '平时用哪个文件启动？',
        select('quick.entry', [['', '请选择'], ...r.entries], q.entry)
      );
    else
      text += f(q, 'entry', '启动文件（用于发布）', '如 src/main.py', '请填写相对项目文件夹的路径。');
    if (q.hint?.units.length) {
      const choices = q.hint.units.map((u, i) => [String(i),
        u.unit + (u.scope === 'user' ? ' · 当前用户' : ' · 系统') + (u.active ? ' · 已启动' : '')]);
      text += field('从同一文件夹启动的服务里选择（可选）',
        select('quick.unitChoice', [['','先不选择'], ...choices], q.unitChoice),
        '只有核实属于这个程序后才选。稍后仍需确认能否安全接管。');
    }
    text += sub('文件内容不能证明服务在线。请按实际启动记录核对端口和检查路径。');
  } else {
    if (!r.services.length) return text + note('这个目录暂时没有可以选择的程序。', 'warn');
    text += r.services
      .map((s, i) => {
        const title = esc(s.service) + ' · ' + esc(s.project);
        if (!s.ports.length)
          return `<div class="qChoice"><b>${title}</b>${sub('没有对外端口。可以单独接入文件日志。')}</div>`;
        return s.ports
          .map(([outer, inner], j) =>
            B(
              'qService:' + i + ':' + j,
              `<span><b>${title}</b><small>服务器 ${outer} → 程序内 ${inner}</small></span>${q.choice === i + '-' + j ? ic('check') : ic('right')}`,
              'qChoice',
              '',
              pressed(q.choice === i + '-' + j)
            )
          )
          .join('');
      })
      .join('');
    if (!q.service) return text;
    text += sub('只选择了 ' + esc(q.service) + '，还需要核对它实际提供的 HTTP 地址。');
  }
  return (
    text +
    (py
      ? httpFields(q)
      : group(
          f(q, 'health', '检查路径', '如 /ready') + f(q, 'version', '版本路径（可选）', '如 /version')
        )) +
    (q.goal === 'publish' ? sub('可以先保存草稿。正式管理前还要核对运行方式和当前版本。') : '')
  );
}

function summary(q) {
  const result = q.preview,
    r = result.url_result,
    logs = q.mode === 'file',
    watch = q.goal === 'status';
  const draft = q.mode === 'dir' && !watch;
  let body = '';
  if (draft) {
    body =
      '<h2>找到' +
      (q.found.kind === 'python' ? ' Python 项目' : '运行中的 Compose 服务') +
      '</h2>' +
      rows([
        ['项目文件夹', q.path],
        ...(q.service
          ? [
              ['这次只选', q.project + ' / ' + q.service],
              ['访问端口', q.port + ' → ' + q.internalPort],
            ]
          : [
              ['启动文件', q.entry],
              ...(q.item.unit ? [['待核对的服务', q.item.unit + (q.item.scope === 'user' ? ' · 当前用户' : ' · 系统')]] : []),
              ['文件标注的版本', q.found.fileVersion || '未找到'],
            ]),
      ]) +
      (!q.health.trim()
        ? note('没有填写检查路径。草稿会暂填 /ready，识别前请确认实际路径。', 'warn')
        : '') +
      note('仅保存接入草稿。下一步还要核对运行中的版本和启动方式，不会直接接管或发布。');
  } else if (logs) {
    body =
      '<h2>' +
      (result.files?.length ? '找到了日志文件' : '文件夹可读，暂时没有匹配的日志') +
      '</h2>' +
      rows([
        ['日志位置', q.path],
        ['匹配规则', q.pattern],
        ...(result.files || []).slice(0, 3).map((x) => ['文件', x.file]),
      ]) +
      (result.content ? `<pre class="terminal qSample">${esc(result.content)}</pre>` : '') +
      sub('这里只显示部分记录。保存后可以到“日志查看”继续阅读。') +
      (q.appId
        ? toggle(
            'quick.link',
            q.link,
            '同时关联到 ' + esc(S.apps.find((a) => a.id === q.appId)?.name),
            '只会增加这一条日志来源，不会启用监控。'
          )
        : '');
  } else if (watch) {
    const tcp = q.mode === 'tcp';
    const title = tcp
      ? r.ok
        ? '端口可以连接'
        : '端口暂时连不上'
      : r.ok
        ? '这个地址能打开'
        : '这个地址暂时打不开';
    body =
      `<h2>${title}</h2>` +
      rows([
        [
          '检查位置',
          q.mode === 'url'
            ? q.url
            : sourceHost(q.host).name + ' · ' + q.port + (tcp ? '' : q.health || '/'),
        ],
        ['检查结果', r.health],
        ...(q.mode === 'http' && q.version ? [['运行版本', r.version || '未确认']] : []),
      ]) +
      (r.ok
        ? note('保存后可在「运维监控」查看结果。', 'good')
        : note('可以返回修改地址，或先保存，稍后再查看。', 'warn')) +
      toggle('quick.enabled', q.enabled, '定期检查', '关闭后只保留设置。') +
      (!q.legacy && (deploymentApps().length || q.appId)
        ? field(
            '关联应用（可选）',
            select(
              'quick.appId',
              [
                ['', '单独使用'],
                ...deploymentApps().map((a) => [a.id, a.name + ' · ' + a.env + ' / ' + a.id]),
              ],
              q.appId
            ),
            '仅用于标明监控对应的应用，不改变发布设置。'
          )
        : '');
  } else {
    body =
      '<h2>' +
      (q.mode === 'site' ? '已找到网站首页' : '已核对程序文件和更新方式') +
      '</h2>' +
      rows([
        ['位置', q.path],
        ...(q.mode === 'site'
          ? [
              ['原样保留', q.item.keep.map((x) => x.path).join('、') || '无'],
              ['压缩包格式', q.ext],
            ]
          : [['更新方式', q.method === 'shell' ? q.script : q.unit]]),
      ]) +
      note(
        q.mode === 'site'
          ? '发布时，旧目录中未保留、新包里也没有的文件会被删除。'
          : '正式更新会短暂中断服务。保存设置不重启程序。',
        'warn'
      ) +
      toggle(
        'quick.publish',
        q.publish,
        '允许以后发布这个项目',
        '只保存规则，不会立即发布。全局发布开关仍单独生效。'
      );
  }
  return (
    body +
    (result.warnings || [])
      .filter((x) => x !== r?.health)
      .map((w) => note(esc(w), 'warn'))
      .join('') +
    meta(q) +
    (result.checks?.length
      ? `<details class="qExtra"><summary>查看核对详情</summary>
      ${result.checks.map((c) => sub(esc(c))).join('')}</details>`
      : '')
  );
}
export function quickPage() {
  const q = S.quick,
    found = q.found,
    preview = q.preview;
  const dir = q.mode === 'dir',
    last = !!(preview || found);
  const name = types[q.found?.kind]?.[0] || types[q.type][0];
  const labelCheck = found
    ? '核对草稿'
    : dir
      ? '开始识别'
      : q.mode === 'file'
        ? '试读日志'
        : q.goal === 'status'
          ? { url: '检查网址', http: '检查服务', tcp: '检查端口' }[q.mode]
          : '核对位置';
  const labelSave =
    q.goal === 'status'
      ? '保存监控'
      : q.goal === 'logs'
        ? '保存并看日志'
        : dir
          ? '保存草稿，继续核对'
          : '保存设置';
  const task = q.editing ? '编辑监控' : q.goal === 'publish' ? '接入已有项目' : label(q.goal);
  const desc =
    q.goal === 'logs'
      ? '先试读几行日志，不需要新建应用。'
      : q.goal === 'status'
        ? '只检查可用性，不会创建应用或执行部署。'
        : '只查看你指定的位置，不会改文件或重启程序。';
  const canContinue = !found || found.kind === 'python' || !!q.service;
  const form = preview ? summary(q) : found ? foundPage(q) : entry(q);
  return `<main class="wizard qWizard"><div class="breadcrumbs">${B('nav:apps', '配置中心', 'plain', 'back')}${ic('right', 14)}${task}</div>
    ${head(
      preview
        ? q.goal === 'status'
          ? '确认监控'
          : q.goal === 'logs'
            ? '确认日志来源'
            : dir
              ? '确认接入草稿'
              : '确认部署设置'
        : found
          ? '核对找到的项目'
          : task,
      preview ? '确认后才会保存。' : desc,
      trail(q)
    )}
    <div class="wizLayout"><section class="card form"><div class="formTitle between"><h2>${q.goal === 'status' ? (q.editing || preview ? probes[q.mode] : '要检查什么？') : q.mode === 'file' ? '日志放在哪里？' : esc(name)}</h2>${q.goal === 'publish' ? badge('部署应用', 'green') : ''}</div>
    <div class="formcontent">${form}<div id="error" role="alert" class="error"></div>
    <div aria-live="polite">${q.busy ? loader('正在核对，请稍候…') : ''}</div></div>
    <div class="formFoot">${B('qBack', '上一步', 'plain', 'back')}${
      preview
        ? prim('qSave', labelSave)
        : canContinue && (q.host || q.mode === 'url')
          ? prim('qCheck', labelCheck)
          : ''
    }</div>
    </section>${explain(q)}</div></main>`;
}
function idFor(q) {
  if (q.editing) return q.editing.id;
  const raw =
    q.mode === 'url'
      ? q.url.split('/')[2]
      : q.goal === 'status'
        ? q.mode + '-' + q.port
        : q.path.split(/[\\/]/).pop();
  const stem =
    (raw || '')
      .replace(/\.jar$/i, '')
      .replace(/[^a-zA-Z0-9_-]+/g, '-')
      .replace(/^[-_]+|[-_]+$/g, '')
      .slice(0, 39) || 'project';
  const used = new Set(
    [...S.apps, ...(S.monitors || []), ...S.sources, ...(S.adoptions || [])].map((x) =>
      x.id.toLowerCase()
    )
  );
  let id = stem,
    n = 2;
  while (used.has(id.toLowerCase())) id = stem + '-' + n++;
  return id;
}
function base(q) {
  const id = idFor(q);
  return {
    id,
    name: q.name.trim() || id,
    host: q.host,
    account: q.account,
  };
}
const resourceKind = (q) =>
  q.mode === 'file' ? 'sources' : q.goal === 'status' && !q.legacy ? 'monitors' : 'apps';
function appItem(q) {
  if (q.mode === 'file')
    return { ...base(q), path: q.path, pattern: q.pattern.trim(), encoding: q.encoding };
  if (q.goal === 'status') {
    const id = idFor(q);
    const target =
      q.mode === 'url'
        ? { url: q.url }
        : {
            host: q.host,
            port: Number(q.port),
            ...(q.mode === 'http' ? { health: q.health.trim() || '/', version: q.version.trim() } : {}),
          };
    const fields = { id, name: q.name.trim() || id, probe: q.mode, ...target };
    if (!q.legacy) return { ...fields, enabled: q.enabled, appId: q.appId };
    const { host, logs, defaultSource, env, timeout, version, port, health } = q.editing;
    return {
      host,
      account: q.account,
      logs,
      defaultSource,
      env,
      timeout,
      version,
      port,
      health,
      ...fields,
      mode: 'none',
      monitor: q.enabled,
      publish: false,
      control: false,
    };
  }
  const item = { ...base(q), env: q.env };
  const site = q.mode === 'site',
    ext = site ? q.ext : 'jar';
  return {
    ...item,
    path: q.path,
    mode: site ? 'site' : q.method,
    publish: q.publish,
    control: false,
    monitor: false,
    filename: item.id + '.' + ext,
    pattern: '*.' + ext,
    matched: 'wild',
    ...(site
      ? {
          ext,
          keep: [
            ...(q.keepFiles ? [{ path: 'uploads', kind: '目录' }] : []),
            ...(q.keepConfig ? [{ path: 'env.js', kind: '文件' }] : []),
          ],
        }
      : q.method === 'shell'
        ? { handoff: q.handoff.trim(), script: q.script.trim() }
        : { unit: q.unit.trim() }),
  };
}
function draftSpec(q) {
  const kind = q.found.kind;
  const seed =
    q.demo &&
    S.demo?.spec?.kind === kind &&
    S.demo.spec.directory === q.path &&
    (kind === 'python' || S.demo.spec.service === q.service)
      ? S.demo.spec
      : {};
  const data = {
    ...seed,
    ...base(q),
    env: q.env,
    kind,
    directory: q.path,
    port: Number(q.port) || 0,
    version: q.version.trim(),
    health: q.health.trim() || '/ready',
  };
  if (kind === 'python') {
    const picked = q.unitChoice !== '' && q.hint?.units[Number(q.unitChoice)];
    return {...data, entry:q.entry.trim(), python:seed.python || '',
      ...(picked ? {unit:picked.unit,scope:picked.scope} : {})};
  }
  return { ...data, project: q.project, service: q.service, internalPort: q.internalPort };
}
const live = (q) => S.page === 'quick' && q === S.quick;
async function locate(q, kind = q.type) {
  const rev = S.rev,
    location = { host: q.host, account: q.account, directory: q.path, kind };
  const r = await api('/api/adopt', { action: 'locate', location, rev });
  if (!live(q)) return;
  if (rev !== S.rev) throw new Error('允许查看的范围已改变，请重新核对。');
  Object.assign(q, {
    found: r,
    revision: rev,
    entry: r.entries?.length === 1 ? r.entries[0] : '',
    project: '',
    service: '',
    choice: '',
    internalPort: 0,
  });
}
function authorize(q) {
  const o = S.onboarding;
  if (o?.sourceRoot) return false;
  const directory = q.demo ? S.demo.sourceRoot : q.path;
  const request = {
    host: q.host,
    account: q.account,
    sourceRoot: directory,
    managedRoot: q.demo ? S.demo.managedRoot : '',
    trial: false,
    adopt: false,
    rev: S.rev,
  };
  confirmBox(
    '允许查看这个项目目录？',
    rows([
      ['服务器', sourceHost(q.host).name],
      ['账号', q.account],
      ['允许查看', directory],
      ...(request.managedRoot ? [['演练备用目录', request.managedRoot]] : []),
    ]) + note('这会保存允许查看的范围，包括子目录。试运行和接管仍关闭。'),
    '允许查看并识别',
    () => pending(q, async () => {
      await api('/api/onboarding', request);
      close();
      await refresh();
      if (live(q)) await locate(q);
    })
  );
  return true;
}
function requireHttp(q) {
  if (!/^[0-9]+$/.test(q.port) || +q.port < 1 || +q.port > 65535)
    throw new Error('请填写实际访问端口，从 1 到 65535。');
  if (q.mode === 'http' && q.health.trim() && !/^\/(?!\/)/.test(q.health.trim()))
    throw new Error('请填写以 / 开头的实际检查路径，例如 /ready。');
}
async function check(q) {
  q.path = q.path.trim();
  q.url = q.url.trim();
  if (q.mode === 'dir' && !q.found) {
    if (
      !q.path.startsWith('/') ||
      q.path.split('/').filter(Boolean).length < 2 ||
      q.path.split('/').includes('..')
    )
      throw new Error('请填项目自己的完整文件夹路径，例如 /srv/orders。');
    if (authorize(q)) return;
    return locate(q);
  }
  if (q.found && q.revision !== S.rev) throw new Error('配置已改变，请返回重新识别。');
  if (q.mode === 'dir' && q.goal === 'publish') {
    if (q.found.kind === 'python' && !q.entry.trim()) throw new Error('请先选择或填写启动文件。');
    if (q.port && (!Number.isInteger(Number(q.port)) || Number(q.port) < 1 || Number(q.port) > 65535))
      throw new Error('请填写有效的端口，或先留空。');
    q.item = draftSpec(q);
    q.preview = {};
  } else {
    if (q.goal === 'status' && q.mode !== 'url') requireHttp(q);
    if (q.mode === 'url' && !q.url) throw new Error('请先填一个网址。');
    if (q.goal !== 'status' && !q.path) throw new Error('请先填写文件或文件夹的位置。');
    if (q.mode === 'java' && !q.path.toLowerCase().endsWith('.jar'))
      throw new Error('请选择以 .jar 结尾的程序文件。');
    const kind = resourceKind(q);
    const item = appItem(q);
    const rev = S.rev;
    const r = await config('check', kind, item, {
      creating: !q.editing,
      check_address: q.goal === 'status',
    });
    if (!live(q)) return;
    if (S.rev !== rev) throw new Error('配置已经变化，请重新核对。');
    if (q.goal === 'status' && !r.url_result) throw new Error('没有收到检查结果，请重新核对。');
    Object.assign(q, { item, preview: r, revision: rev });
  }
  q.name = q.name.trim() || q.item.name;
}
async function save(q) {
  if (!q.preview || !q.name.trim()) throw new Error('请填写名称。');
  if (q.revision !== S.rev) throw new Error('配置发生了变化，请返回重新核对。');
  const item = { ...q.item, name: q.name.trim() };
  if (q.goal === 'publish') item.env = q.env;
  const draft = q.mode === 'dir' && q.goal === 'publish';
  if (draft) {
    await api('/api/adopt', {
      action: 'draft',
      rev: q.revision,
      id: item.id,
      spec: item,
      creating: true,
    });
  } else {
    if (q.goal === 'publish') item.publish = q.publish;
    if (q.legacy) item.monitor = q.enabled;
    if (resourceKind(q) === 'monitors') Object.assign(item, { enabled: q.enabled, appId: q.appId });
    await config('apply', resourceKind(q), item, {
      creating: !q.editing,
      rev: q.revision,
    });
  }
  await refresh();
  if (!live(q)) return;
  if (q.goal === 'logs' && q.link && q.appId) {
    const app = S.apps.find((a) => a.id === q.appId);
    try {
      if (!app) throw new Error('找不到所选应用。请到「我的应用」重新选择。');
      await config('apply', 'app_logs', {
        id: app.id,
        logs: [...app.logs, item.id],
        defaultSource: app.defaultSource || item.id,
      });
      await refresh();
    } catch (err) {
      if (!live(q)) return;
      go('myApps');
      modal('日志已保存，关联未完成', note(esc(err.message), 'warn'), B('close', '关闭'));
      return;
    }
  }
  if (!live(q)) return;
  S.quick = null;
  toast(
    draft
      ? '草稿已保存。核对后再识别运行方式。'
      : q.goal === 'publish'
        ? '设置已保存，尚未发布。'
        : '已保存'
  );
  if (draft) go('adopt', item.id);
  else if (q.goal === 'logs') go('logs', item.id);
  else if (q.goal === 'status') go(q.enabled && S.monitor && !q.editing ? 'monitor' : 'checks');
  else {
    go('myApps');
    savedDeployment(item);
  }
}
async function pending(q, fn) {
  if (q.busy) return;
  q.busy = true;
  const version = S.pageVersion;
  const box = document.querySelector('.qWizard .form');
  if (box) {
    box.inert = true;
    box.setAttribute('aria-busy', 'true');
    box.querySelector('[aria-live]').innerHTML = loader('正在核对，请稍候…');
  }
  try {
    await fn();
    if (live(q) && version === S.pageVersion) {
      q.busy = false;
      render(true);
    }
  } finally {
    q.busy = false;
    if (box?.isConnected) {
      box.inert = false;
      box.removeAttribute('aria-busy');
      box.querySelector('[aria-live]').innerHTML = '';
    }
  }
}
export function quickValue(k, v) {
  if (!k.startsWith('quick.') || !S.quick) return false;
  const q = S.quick,
    key = k.slice(6);
  if (q.busy) return;
  if (key === 'host' || key === 'account') {
    const h = sourceHost(key === 'host' ? v : q.host);
    const name = q.name;
    target(q, h);
    if (q.editing) q.name = name;
    if (key === 'account') q.account = v;
  } else {
    if (key === 'path' && v !== q.path) {
      q.demo = false;
      q.hint = null;
      q.unitChoice = '';
      q.name = '';
      q.port = '';
      q.health = '';
      q.version = '';
      q.choice = '';
      q.service = '';
      q.project = '';
      q.internalPort = 0;
    }
    if (['path', 'unit', 'method', 'handoff', 'script', 'keepFiles', 'keepConfig', 'ext'].includes(key))
      q.publish = false;
    if (key === 'method') {
      q.unit = '';
      q.handoff = '';
      q.script = '';
    }
    q[key] = v;
  }
  if (['host', 'method', 'account'].includes(key)) render();
}
export function quickAction(k, id, param) {
  if (k === 'qGoal') {
    if (id === 'publish') return go('deploy');
    return start(id === 'logs' ? 'file' : 'url');
  }
  if (k === 'qLinkFile') return start('file', null, id);
  if (k === 'qMonitor') return start('url', null, id);
  if (k === 'qEditMonitor')
    return start(
      'url',
      S.monitors.find((m) => m.id === id)
    );
  if (k === 'scene') return go('deploy', id);
  if (k === 'qOpen') return start(id);
  const q = S.quick;
  if (!q || !k.startsWith('q')) return false;
  if (q.busy) return;
  switch (k) {
    case 'qMode': {
      if (q.mode === id) return;
      q.mode = id;
      const hosts = available(q);
      target(q, hosts.find((h) => h.id === q.host) || hosts[0]);
      break;
    }
    case 'qDemo':
      useDemo(q);
      break;
    case 'qType':
      return pending(q, () => locate(q, id));
    case 'qService': {
      const service = q.found.services[Number(id)],
        [port, internalPort] = service.ports[Number(param)];
      if (q.choice !== id + '-' + param) {
        const d = q.demo && S.demo?.spec;
        const preset =
          d && d.project === service.project && d.service === service.service && d.port === port;
        q.health = preset ? d.health : '';
        q.version = preset ? d.version : '';
        q.name = preset ? d.name : service.service;
      }
      Object.assign(q, {
        project: service.project,
        service: service.service,
        port,
        internalPort,
        choice: id + '-' + param,
      });
      break;
    }
    case 'qCheck':
      return pending(q, () => check(q));
    case 'qSave':
      return pending(q, () => save(q));
    case 'qBack':
      if (q.preview) {
        q.preview = null;
        q.item = null;
      } else if (q.found) {
        q.found = null;
        q.choice = '';
        q.service = '';
      } else if (q.fromApp) return go('overview', q.fromApp);
      else if (q.origin === 'inventory') return go('inventory', { resume: true });
      else if (q.goal === 'publish') return go('deploy', 'existing');
      else return go(q.origin === 'adopt' ? 'myApps' : q.origin || 'apps');
      break;
    default:
      return false;
  }
  render(k === 'qBack');
}
