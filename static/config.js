import {
  $,
  ic,
  esc,
  B,
  prim,
  select,
  input,
  field,
  toggle,
  note,
  head,
  badge,
  rows,
  env,
  mname,
  staged,
  managed,
  deploymentApps,
  legacyMonitor,
  mark,
  appName,
  actor,
  probeText,
  recovery,
  toast,
  modal,
  close,
  cancel,
  confirmBox,
  error,
  filterBar,
  filtered,
  loader,
  S,
  sourceHost,
  localLabel,
  target,
  size,
  stamp,
  clone,
  refresh,
  config,
  diffBlock,
  render,
  go,
} from './common.js';
import { quickStart, savedDeployment, editLegacyMonitor } from './quick.js';
import { joinList, joinAccess, joinGuide, recordOf } from './adoption.js';
import { evidenceAction, evidenceValue, policyCard, policyText, minimumTimeout } from './evidence.js';
import {
  allowedHost,
  managedDefaults,
  updateManagedDefaults,
  managedRule,
  managedData,
  permissions,
  managedRuntime,
  managedDelivery,
  managedError,
  discover,
  bindService,
  managedValue,
  userScripts,
  userScriptPreview,
} from './delivery.js';

function suggested(id, mode, host, ext = 'zip') {
  const win = host === 'win',
    site = mode === 'site',
    n = id || 'app',
    sep = win ? '\\' : '/',
    dir = win ? (site ? 'D:\\www' : 'D:\\apps') : site ? '/srv/www' : '/srv';
  const root = dir + sep + n;
  return {
    path: site ? root : root + sep + 'app.jar',
    unit: win ? n + 'Svc' : n + '.service',
    handoff: root + '/incoming/app.jar',
    script: root + '/update.sh',
    parent: dir,
    leaf: n,
    pattern: n + '-*.' + (site ? ext : 'jar'),
    filename: n + '.' + (site ? ext : 'jar'),
    port: site ? '80' : '8080',
    health: site ? '/' : '/health',
    ...managedDefaults(id, mode, host),
  };
}
function systemd(h) {
  return h.os === 'Linux' && (h.transport === 'ssh' || S.systemd);
}
const javaMode = (h) => (h.os === 'Windows' ? 'win' : systemd(h) ? 'systemd' : 'shell');
function model() {
  const h = S.hosts.find((x) => x.os !== 'Docker') || S.hosts[0],
    mode = h.os === 'Docker' ? 'none' : javaMode(h);
  return {
    name: '',
    id: '',
    mode,
    host: h.id,
    env: '测试',
    account: h.accounts[0],
    ...suggested('', mode, h.id),
    publish: false,
    control: false,
    matched: 'wild',
    ext: 'zip',
    rootMode: 'auto',
    entry: 'dist',
    keep: [],
    first: false,
    scripts: false,
    sudo: false,
    logs: [],
    defaultSource: '',
    monitor: false,
    probe: mode === 'none' ? 'none' : 'http',
    timeout: '60',
    version: '',
  };
}
export function applications() {
  const start = S.page === 'apps',
    count = deploymentApps().length;
  const intro = start
    ? head(
        '你想做什么？',
        '四个入口可以单独使用。选择一项开始。' + joinGuide('start', '查看接入指引')
      ) + quickStart()
    : head(
        '我的应用',
        '管理部署设置，继续未完成的接入。' + joinGuide('choose'),
        B('nav:deploy', '部署应用', 'primary', 'plus')
      );
  return (
    intro +
    (joinList() +
      (S.draft
        ? `<div class="draftBar">${ic('edit')}<span>未完成的草稿 · ${esc(
            S.draft.name || '新建应用'
          )}</span>${B('draft', '继续编辑', 'link')}${B('dropDraft', '删除草稿', 'plain')}</div>`
        : '') +
      (count || !start
        ? `<section class="card listing"><div class="bar"><h2>我的应用 <span class="count">${count}</span></h2>${count ? `<div class="tools">${filterBar()}</div>` : ''}</div><div id="appRows">${appRows()}</div></section>`
        : ''))
  );
}
export function appRows() {
  return (
    `<div class="gridRow tHead"><span>应用名称</span><span>环境</span><span>管理方式</span><span>目标主机</span><span>上次发布</span><span>操作</span></div>` +
    filtered()
      .map(
        (a) =>
          `<div class="gridRow"><div><button type="button" class="ovLink" data-act="overview:${esc(a.id)}" aria-label="应用详情 · ${esc(a.name)}">${appName(a)}</button></div><div>${env(a)}</div><div>${mname(
            a
          )}</div><div class="hostText">${esc(a.probe === 'url' ? a.url : sourceHost(a.host).name)}</div><div>${
            a.needs
              ? badge('待核实', 'amber')
              : a.publish
                ? a.candidate
                  ? badge('新版已准备', 'green')
                  : esc(a.current || '尚未发布')
                : badge('未启用')
          }</div><div class="tools rowActions">${B('edit:' + a.id, '编辑', 'link')}${B(
            a.probe === 'url' ? 'nav:monitor' : (a.mode === 'none' ? 'adopt:' : 'open:') + a.id,
            a.probe === 'url'
              ? '查看状态'
              : a.mode === 'none'
                ? recordOf(a.id)
                  ? '接入详情'
                  : '继续接入'
                : a.mode === 'docker'
                  ? '查看状态'
                  : a.candidate
                    ? '继续发布'
                    : '去发布',
            'link'
          )}${B('extra:' + a.id, '', 'icon', 'more', 'aria-label="更多应用操作"')}</div></div>`
      )
      .join('') +
    (!filtered().length
      ? '<div class="empty">' +
        (deploymentApps().length
          ? '没有找到匹配的应用，请调整搜索条件。'
          : '配置生效后，应用会显示在这里。') +
        '</div>'
      : '')
  );
}
const steps = ['应用与目标', '服务与路径', '发布文件', '发布验证', '检查并生效'];
const descs = [
  '选择要管理的应用和主机。',
  '只配置已有的服务或站点，不会在服务器上安装程序。',
  '确认可接受的上传文件名和最终部署位置。',
  '只在发布时检查新版能否使用，不会开启定期监控。',
  '核对目标信息，检查通过后才能保存到应用列表。',
];
const setupNames = {
  java: 'Java',
  site: '静态网页',
  python: 'Python',
  compose: 'Docker Compose',
  docker: 'Docker 容器',
};
const setupTips = {
  java: '准备好 JAR 文件和启动方式。可用 Windows 服务（含 WinSW）、Linux 系统服务或已有的更新脚本。',
  site: '首次建站会在已有文件夹里新建网站目录。域名和 HTTPS 仍由网站服务器配置。',
  python: '发布前需要可运行的 Python 环境和当前版本。已有运行中的项目，可以返回选择「接入已有项目」。',
  compose: '需要已经启动的 Compose 项目。发布时只更新你选中的一个服务。',
  docker: '只配置已有容器的启停和输出查看，不能用来发布新版本。',
};
function startWizard(a, stage = 1, yes = false, setup = '') {
  if (!yes && S.draft && S.draft !== a && !S.w)
    return confirmBox(
      '已有未完成的草稿',
      '<p>保存新的配置会替换「' +
        esc(S.draft.name || '未命名应用') +
        '」草稿。可取消并从应用列表继续编辑。</p>',
      '替换草稿',
      () => startWizard(a, stage, true, setup)
    );
  close();
  S.pageVersion++;
  S.search = '';
  S.filter = '全部环境';
  S.setupType = setup;
  S.w = Object.assign(model(), clone(a));
  delete S.w._stage;
  delete S.w.management;
  delete S.w.candidate;
  delete S.w.previous;
  S.stage = Math.max(1, Math.min(Number(stage) || 1, 5));
  S.page = 'wizard';
  S.configOK = false;
  S.checking = false;
  render(true);
  if (stage === 5) checkConfig();
}
function hostSelect(key, val, all = true, extra = '', setup = '') {
  return select(
    key,
    S.hosts
      .filter((h) => (setup ? h.os !== 'Docker' && allowedHost(setup, h) : all || h.os === 'Linux'))
      .map((h) => [h.id, h.name + ' · ' + (['win', 'local'].includes(h.id) ? '本机' : 'SSH')]),
    val,
    extra
  );
}
function tile(key, title, sub, icon, on) {
  return B(
    'mode:' + key,
    `<div><b>${title}</b><small>${sub}</small></div><span class="radio"></span>`,
    'tile ' + (on ? 'checked' : ''),
    icon,
    'aria-pressed="' + on + '"'
  );
}
function wizBody(a) {
  const win = a.host === 'win',
    site = a.mode === 'site',
    shell = a.mode === 'shell',
    h = sourceHost(a.host);
  const F = (title, key, ph = '', note = '', cls = '', extra = '') =>
    field(title, input('w.' + key, a[key], ph, extra), note, cls);
  const L = (title, key, arr, note = '', cls = '') =>
    field(title, select('w.' + key, arr, a[key]), note, cls);
  const block = (t, c) => `<div class="formblock"><h3>${t}</h3>${c}</div>`;
  if (managed(a) && S.stage === 2) return managedRuntime(a);
  if (staged(a) && S.stage === 3) return managedDelivery(a);
  switch (S.stage) {
    case 1:
      return `<div class="fields">${F('应用名称 *', 'name', '例如 订单服务')}${F(
        '应用 ID *',
        'id',
        '例如 orders',
        '仅限英文、数字、短横线、下划线。生效后固定。',
        '',
        a.editing ? 'disabled' : 'maxlength="48"'
      )}</div>
 ${
   S.setupType
     ? note(setupTips[S.setupType] + joinGuide(S.setupType === 'docker' ? 'compose' : S.setupType))
     : `<div class="sectionLabel">应用类型</div><div class="tiles appKinds">${
         tile('python', 'Python 项目', '源码包与独立环境', 'terminal', a.mode === 'python') +
         tile('compose', 'Docker Compose', '更新单个服务', 'cube', a.mode === 'compose') +
         tile('jar', 'Java 服务', '发布 JAR 文件', 'cube', !site && a.mode !== 'none' && !managed(a)) +
         tile('site', '静态网页', '发布网页压缩包', 'site', site) +
         tile('docker', 'Docker 容器', '只查看输出和启停', 'cube', a.mode === 'docker') +
         (a.mode === 'none' ? tile('none', '旧版观察设置', '保留原有设置', 'pulse', true) : '')
       }</div>`
 }
 <div class="fields">${L('部署环境 *', 'env', ['测试', '预发', '生产'])}${field(
   '目标主机 *',
   hostSelect('w.host', a.host, true, '', S.setupType)
 )}</div>
 <div class="hostInfo">${ic('host', 18)}<div><b>${esc(h.name)}</b><small>${esc(h.os)} · ${esc(
   h.ip
 )} · ${win || a.host === 'local' ? 'FastLog 所在主机' : 'SSH / SFTP'}</small></div>${B(
   'addHost',
   '新增主机',
   'link',
   'plus'
 )}</div>
 ${
   win || a.host === 'local'
     ? ''
     : L('操作账号 *', 'account', h.accounts, '日志来源可以使用独立的只读账号。')
 }
 <div class="sep"></div>${
   managed(a)
     ? permissions(a)
     : h.os === 'Docker'
       ? note('容器本机仅支持文件日志，请添加远程 Linux 主机来发布。')
       : a.mode === 'none'
         ? note('保留原有配置，发布和独立启停均关闭。')
         : toggle(
             'w.publish',
             a.publish,
             '启用此应用的发布功能',
             '关闭后仅保存设置。开启后仍需到发布控制台确认发布。'
           )
 }`;
    case 2:
      return site
        ? `<div class="sectionLabel">部署方式</div><div class="tiles">${tile(
            'exists',
            '替换已有站点',
            '保留指定的环境文件',
            'folder',
            !a.first
          )}${tile('first', '首次建站', '只创建最后一级目录', 'plus', a.first)}</div>
 ${
   a.first
     ? `<div class="fields">${F('已有父目录 *', 'parent')}${F('新建子目录名 *', 'leaf')}</div>`
     : F('站点目录 *', 'path', '', '目标为专用站点目录，发布时整体替换。')
 }
 ${note('静态站点通过目录切换发布，无需配置服务名，也不会重启 Web 服务器。')}`
        : `<div class="sectionLabel">服务管理方式</div><div class="tiles ${
            win || !systemd(h) ? 'single' : ''
          }">${
            win
              ? tile('win', 'Windows 服务', '包括 WinSW 托管的已有服务', 'win', true)
              : (systemd(h) ? tile('systemd', 'systemd', '由 FastLog 控制服务', 'host', !shell) : '') +
                tile('shell', 'Shell 脚本', '调用已有的更新脚本', 'terminal', shell)
          }</div>
 ${
   shell
     ? F('在线 JAR 绝对路径 *', 'path') +
       F('独立收包路径 *', 'handoff', '', '必须与在线 JAR 不同，FastLog 只传到此处。') +
       F('已有更新脚本 *', 'script', '/srv/app/update.sh', '使用带有解释器声明的可执行 .sh 文件。') +
       note('脚本负责备份、启停、替换与恢复。超时或失联后需人工核实。', 'warn')
     : F(
         win ? '已注册的 Windows 服务名 *' : 'systemd 单元名称 *',
         'unit',
         win ? 'OrdersSvc' : 'orders.service',
         win ? '填写系统服务名，无需提供 WinSW XML。' : '需要已安装的服务单元。'
       ) + F('在线 JAR 绝对路径 *', 'path', '', '发布前会检查旧包，切换前先进行备份。')
 }
 ${
   shell
     ? toggle('w.scripts', a.scripts, '配置独立启停脚本') +
       (a.scripts
         ? `<div class="fields">${F('启动脚本', 'startScript', '/srv/app/start.sh')}${F(
             '停止脚本',
             'stopScript',
             '/srv/app/stop.sh'
           )}${F('重启脚本', 'restartScript', '/srv/app/restart.sh')}${F(
             '状态脚本',
             'statusScript',
             '/srv/app/status.sh',
             '退出码 0 表示运行，3 表示停止。'
           )}</div>`
         : '')
     : ''
 }
 ${toggle('w.publish', a.publish, '允许发布', '切换服务管理方式后需要重新授权。')}
 ${
   a.mode === 'systemd'
     ? toggle('w.sudo', a.sudo, '通过 sudo -n 控制服务', '仅适用于已授予非交互式控制权限的账号。')
     : ''
 }${
   !shell || a.scripts
     ? toggle('w.control', a.control, '允许独立启停', '同时受系统与访问中的全局开关控制。')
     : ''
 }`;
    case 3:
      return `${
        site
          ? (S.githubImport ? note('发布时可选择本地文件或 GitHub 公开仓库。网页需已有 index.html，FastLog 不会帮你打包前端工程。') : '') +
            L('归档格式 *', 'ext', [
              ['zip', 'ZIP'],
              ['tar.gz', 'TAR.GZ'],
            ])
          : ''
      }
 <div class="fields">${L('文件名规则', 'matched', [
   ['wild', '通配符'],
   ['exact', '精确文件名'],
 ])}${
   a.matched === 'wild'
     ? F('允许的文件名 *', 'pattern', 'orders-*.jar')
     : F('指定文件名 *', 'filename', 'orders.jar')
 }</div>
 ${
   a.matched === 'wild'
     ? F('固定保存名 *', 'filename', '', '仅用于本次制品存档。实际部署路径见右侧或下方摘要。')
     : ''
 }
 <div class="matchLine" id="matchPreview">${matchExample(a)}</div>
 ${
   site
     ? block(
         '站点入口',
         `<div class="fields">${L('入口识别', 'rootMode', [
           ['auto', '自动查找 index.html'],
           ['fixed', '指定包内目录'],
         ])}${a.rootMode === 'fixed' ? F('包内目录 *', 'entry', 'dist 或 .') : ''}</div>`
       ) +
       block(
         '保留文件和目录',
         `<p class="sub">保留项优先使用服务器现有内容。路径相对于站点根目录。</p>${a.keep
           .map(
             (r, i) =>
               `<div class="keepRow">${input(
                 'keep.' + i + '.path',
                 r.path,
                 'config.js',
                 'aria-label="保留路径"'
               )}${select(
                 'keep.' + i + '.kind',
                 ['文件', '目录'],
                 r.kind,
                 'aria-label="保留类型"'
               )}<label><input type="checkbox" data-key="keep.${i}.must" ${
                 r.must ? 'checked' : ''
               }>必需</label>${B(
                 'removeKeep:' + i,
                 '',
                 'icon',
                 'trash',
                 'aria-label="删除保留项"'
               )}</div>`
           )
           .join('')}${B('addKeep', '加一项', 'link', 'plus')}`
       )
     : note('仅接受符合规则的 JAR 文件。上传阶段不会直接修改业务目录。')
 }`;
    case 4: {
      return `${
        h.os === 'Docker'
          ? note('容器本机只读取挂载的日志，应用检查请配置远程主机。')
          : block(
              a.mode === 'none' ? '原有检查方式' : '怎样判断发布成功？',
              (staged(a) && a.publish
                ? note(
                    '实例策略要求 HTTP ' +
                      policyText() +
                      '。本应用超时须至少 ' +
                      minimumTimeout() +
                      ' 秒。请使用控制台能直连且只指向这一实例的地址。'
                  )
                : '') +
                `<div class="fields">${L(
                  '检查方式',
                  'probe',
                  staged(a) && a.publish
                    ? [['http', 'HTTP 2xx']]
                    : [
                        ['http', 'HTTP 2xx'],
                        ['tcp', 'TCP 端口'],
                        ['none', '跳过访问检查'],
                      ]
                )}${F(a.probe === 'none' ? '版本接口端口' : '端口 *', 'port', '8080')}</div>
 ${
   a.probe !== 'none'
     ? `<div class="fields">${a.probe === 'http' ? F('检查路径 *', 'health', '/health') : ''}${F(
         '等待超时（秒）*',
         'timeout',
         '60'
       )}</div>`
     : ''
 }
 ${F(
   '版本接口路径（可选）',
   'version',
   '/version',
   '留空时运行版本显示未知。检查从 FastLog 所在网络发起。'
 )}
 ${a.editing && (a.monitor || a.mode === 'none') ? toggle('w.monitor', a.monitor, '保留原有定期监控', '新监控请在「监控设置」单独添加。') : ''}`
            )
      }`;
    }
    case 5:
      return `${rows([
        ['应用', a.name + ' · ' + a.id],
        ['目标', a.env + ' · ' + h.name + ' · ' + a.account],
        ['管理方式', mname(a) + ' · ' + actor(a)],
        ['目标路径', target(a)],
        ...(shell ? [['交接文件', a.handoff]] : []),
        [
          '制品规则',
          managed(a)
            ? managedRule(a)
            : a.publish
              ? (a.matched === 'wild' ? a.pattern + ' → ' : '') + a.filename
              : '不启用发布',
        ],
        ['业务发布', a.publish ? (S.feature ? '已授权' : '已授权，全局关闭') : '未授权'],
        ['独立启停', a.control ? (S.manual ? '已授权' : '已授权，全局关闭') : '未授权'],
        ...(a.logs.length ? [['已关联日志', a.logs.length + ' 个']] : []),
        [a.mode === 'none' ? '检查方式' : '发布验证', probeText(a)],
        ...(staged(a) && a.publish
          ? [
              ['实例策略', policyText()],
              ['应用超时', a.timeout + ' 秒'],
            ]
          : []),
        ['失败处理', a.publish ? recovery(a) : '不涉及发布'],
      ])}
 <div class="sep"></div><div class="between"><h3>只读检查</h3>${B(
   'checkConfig',
   S.checking ? '检查中…' : '重新检查',
   'link',
   'reset'
 )}</div>

 ${
   S.checking
     ? loader('正在核对主机、路径及关联项…')
     : S.configOK
       ? upgradeWarning(S.configOK) + diffBlock(S.configOK)
       : note('检查通过后才能生效。请修改配置，或重试检查。', 'warn') +
         (managed(a) && (a.publish || a.control)
           ? B('observeOnly', '关闭发布与启停后重检', 'soft', 'pulse')
           : '')
 }
 ${note('本次只保存配置，不会启停服务或发布制品。写入与启停权限将在实际执行阶段复核。')}`;
  }
}
function matchExample(a) {
  return ic('check', 15) + ' 匹配示例 <code>' + esc(packageName(a)) + '</code>';
}
function packageName(a) {
  return a.matched === 'wild'
    ? a.pattern.replaceAll('*', nextVersion(a)).replaceAll('?', '1')
    : a.filename;
}
function nextVersion(a) {
  let m = (a.current || '').match(/^(\d+)\.(\d+)\.(\d+)$/);
  return m ? m[1] + '.' + m[2] + '.' + (+m[3] + 1) : '1.0.0';
}
function wizAside(a) {
  return `<h3>配置预览</h3><div class="wIdentity">${mark(a)}<div><b>${esc(
    a.name || '未命名应用'
  )}</b><small>${esc(a.id || '待填写 ID')}</small></div></div>${rows([
    ['环境', a.env],
    ['目标主机', sourceHost(a.host).name],
    ['管理方式', mname(a)],
    ['部署位置', target(a) || '待配置'],
    ...(a.mode === 'shell' ? [['交接位置', a.handoff]] : []),
    [
      '发布规则',
      managed(a)
        ? managedRule(a)
        : a.publish
          ? a.matched === 'wild'
            ? a.pattern
            : a.filename
          : '已关闭',
    ],
    ['独立启停', a.control ? '已授权' : '未授权'],
    [a.mode === 'none' ? '检查方式' : '发布验证', probeText(a)],
  ])}
 <div class="sep"></div><p class="footnote">${ic('shield', 16)}${
   a.publish ? recovery(a) : a.control ? '允许独立启停，禁止发布' : '尚未授权发布或启停'
 }</p>`;
}
export function wizard() {
  let a = S.w;
  return `<main class="wizard"><div class="breadcrumbs">${B('exitW', '应用', 'plain', 'back')}${ic(
    'right',
    14
  )}${a.editing ? '编辑应用' : '新建应用'}</div>
 ${head(a.editing ? '编辑应用' : S.setupType ? '部署新项目 · ' + setupNames[S.setupType] : '新建应用', '', B('saveDraft', '保存草稿', '', 'save'))}
 <div class="stepper">${steps
   .map(
     (n, i) =>
       `<button data-act="step:${i + 1}" class="${
         S.stage === i + 1 ? 'now' : S.stage > i + 1 ? 'done' : ''
       }" ${
         i + 1 > S.stage || (i === 2 && !a.publish) || (i === 1 && a.mode === 'none') ? 'disabled' : ''
       }><i>${S.stage > i + 1 ? ic('check', 15) : i + 1}</i><span>${n}</span></button>`
   )
   .join('')}</div>
 <div class="wizLayout"><section class="card form"><div class="formTitle"><h2>${
   steps[S.stage - 1]
 }</h2><p>${
   managed(a) && S.stage === 3
     ? a.mode === 'compose'
       ? '登记允许的镜像及目标平台。'
       : '确认制品结构、依赖策略与保留版本。'
     : descs[S.stage - 1]
 }</p></div><div class="formcontent">${wizBody(
   a
 )}<div class="error" id="error" role="alert"></div></div><div class="formFoot">${B(
   'prev',
   S.stage === 1 ? '取消' : '上一步',
   'plain',
   S.stage === 1 ? '' : 'back'
 )}<div class="tools"><span class="hint">${S.stage} / 5</span>${
   S.stage === 5
     ? B('apply', '确认生效', 'primary', 'check', S.configOK && !S.checking ? '' : 'disabled')
     : prim('next', '下一步')
 }</div></div></section>
 <div class="card summary" id="wizSummary">${wizAside(a)}</div></div></main>`;
}
function validate(a, n) {
  const abs = (p) => (a.host === 'win' ? /^[A-Za-z]:[\\/][^\r\n]+/.test(p) : /^\/[^/]/.test(p));
  const safe = (p) => !!p && !p.split(/[\\/]/).includes('..') && !/[\0\r\n]/.test(p);
  const rel = (p) => safe(p) && !/^[\\/]/.test(p) && !/[\\:]/.test(p);
  if (managed(a)) {
    const msg = managedError(a, n);
    if (msg || n === 2 || n === 3) return msg;
  }
  if (n === 1) {
    if (sourceHost(a.host).os === 'Docker' && a.mode !== 'none')
      return '容器本机仅可接入日志，请选择远程主机。';
    if (!sourceHost(a.host).accounts.includes(a.account)) return '请检查目标主机和操作账号。';
    if (!a.name.trim() || !/^[-_a-zA-Z0-9]{1,48}$/.test(a.id))
      return '请填写名称和应用 ID。ID 仅支持英文字母、数字、短横线和下划线。';
    if (!a.editing && S.apps.some((x) => x.id.toLowerCase() === a.id.toLowerCase()))
      return '应用 ID 已存在，请换一个。';
  }
  if (n === 2 && a.mode !== 'none') {
    if (!abs(target(a)) || !safe(target(a))) return '请输入正确的绝对路径，不能包含上级目录。';
    if (a.mode === 'site') {
      if (a.first && (!a.leaf.trim() || /[\\/:]/.test(a.leaf) || ['.', '..'].includes(a.leaf)))
        return '请填写有效的末级文件夹名。';
    } else {
      if (!a.path.endsWith('.jar')) return '在线文件必须使用 .jar 扩展名。';
      if (a.mode === 'shell') {
        if (
          !abs(a.handoff) ||
          !safe(a.handoff) ||
          !a.handoff.endsWith('.jar') ||
          a.handoff.replace(/\/+/g, '/') === a.path.replace(/\/+/g, '/')
        )
          return '交接路径须为独立的 JAR 文件，不能与在线文件相同。';
        if (
          [
            a.script,
            ...(a.scripts
              ? [a.startScript, a.stopScript, a.restartScript, a.statusScript].filter(Boolean)
              : []),
          ].some((s) => !/^\/[a-zA-Z0-9_./-]+\.sh$/.test(s) || !safe(s))
        )
          return '请填写已有 .sh 脚本绝对路径，不接受命令或附加参数。';
      } else if (
        !a.unit.trim() ||
        (a.mode === 'systemd' && !/^[a-zA-Z0-9_@.-]+\.service$/.test(a.unit))
      )
        return '请输入已注册的服务名，systemd 单元应以 .service 结尾。';
    }
  }
  if (n === 3 && a.publish) {
    const ext = '.' + (a.mode === 'site' ? a.ext : 'jar');
    if (
      !a.filename.endsWith(ext) ||
      /[\\/:*?]/.test(a.filename) ||
      (a.matched === 'wild' && (!a.pattern.endsWith(ext) || /[\\/:]/.test(a.pattern)))
    )
      return '请检查文件名与匹配规则，扩展名应为 ' + ext + '。';
    if (
      a.mode === 'site' &&
      ((a.rootMode === 'fixed' && !rel(a.entry)) ||
        a.keep.some(
          (r, i) =>
            !rel(r.path) ||
            r.path === '.' ||
            a.keep.some((v, j) => i !== j && (v.path === r.path || r.path.startsWith(v.path + '/')))
        ))
    )
      return '请填写有效的相对路径，保留项不能重复或重叠。';
  }
  if (n === 4) {
    if (staged(a) && a.publish && +a.timeout < minimumTimeout())
      return '按当前实例策略，应用超时至少需要 ' + minimumTimeout() + ' 秒。';
    if (
      (a.probe !== 'none' || a.version) &&
      (!/^\d+$/.test(a.port) ||
        +a.port < 1 ||
        +a.port > 65535 ||
        !/^\d+$/.test(a.timeout) ||
        +a.timeout < 1 ||
        +a.timeout > 600)
    )
      return '请输入有效端口与等待超时（1 到 600 秒）。';
    if ([a.probe === 'http' ? a.health : '/', a.version || '/'].some((v) => !/^\/(?!\/)\S*$/.test(v)))
      return '检查路径和版本接口请输入以 / 起始的相对路径。';
  }
}

function appData(a) {
  let x = clone(a);
  for (let k of ['editing', 'needs', 'current', 'rev', 'running', '_stage', 'management']) delete x[k];
  if (x.mode === 'none') {
    x.publish = x.control = false;
  }
  if (!x.logs.includes(x.defaultSource)) x.defaultSource = x.logs[0] || '';
  if (managed(x)) return managedData(x);
  delete x.delivery;
  delete x.runtime;
  delete x.previous;
  delete x.candidate;
  if (x.mode !== 'shell' || !x.scripts) {
    x.scripts = false;
    for (const key of ['startScript', 'restartScript', 'stopScript', 'statusScript']) delete x[key];
  }
  if (x.mode !== 'shell') {
    x.handoff = '';
    x.script = '';
  }
  if (x.mode !== 'win' && x.mode !== 'systemd') x.unit = '';
  if (x.mode !== 'systemd') x.sudo = false;
  if (x.mode !== 'site') {
    x.keep = [];
    x.first = false;
    x.parent = '';
    x.leaf = '';
    x.entry = '';
  }
  if (x.mode === 'none') x.path = '';
  return x;
}
async function checkConfig() {
  const a = S.w,
    sequence = ++S.checkNumber;
  S.checking = true;
  S.configOK = null;
  render();
  try {
    const r = await config('check', 'apps', appData(a), { creating: !a.editing });
    if (S.w === a && S.stage === 5 && sequence === S.checkNumber) {
      S.configOK = r;
      S.checking = false;
      render();
    }
  } catch (e) {
    if (S.w === a && S.stage === 5 && sequence === S.checkNumber) {
      S.checking = false;
      render();
      error(e.message);
    }
  }
}

function shiftStage(n) {
  S.stage = n;
  S.configOK = null;
  S.checking = false;
  window.scrollTo(0, 0);
  if (n === 5) return checkConfig();
  render();
}
function modeTo(m, h) {
  const a = S.w,
    newHost = a.host !== h;
  if (a.mode === m && !newHost) return render();
  function set() {
    close();
    if (newHost) {
      a.account = sourceHost(h).accounts[0];
      a.monitor = false;
      a.logs = [];
      a.defaultSource = '';
    }
    if (a.mode === 'none' || m === 'none') {
      a.probe = m === 'none' ? 'none' : 'http';
    }
    if (sourceHost(h).os === 'Docker') a.monitor = false;
    delete a.delivery;
    delete a.runtime;
    if (managed({ mode: m }) || managed(a)) {
      a.probe = m === 'docker' || m === 'none' ? 'none' : 'http';
    }
    Object.assign(a, suggested(a.id, m, h), {
      matched: 'wild',
      ext: 'zip',
      host: h,
      mode: m,
      publish: false,
      control: false,
      first: m === 'site' && S.setupType === 'site',
      keep: [],
      scripts: false,
      sudo: false,
      version: '',
      entry: 'dist',
      rootMode: 'auto',
      startScript: '',
      stopScript: '',
      restartScript: '',
      statusScript: '',
    });
    render();
  }
  const defaults = suggested(a.id, a.mode, a.host, a.ext);
  if (
    a.editing ||
    a.keep.length ||
    a.publish ||
    a.control ||
    a.sudo ||
    a.ext !== 'zip' ||
    a.matched !== 'wild' ||
    a.rootMode !== 'auto' ||
    a.first ||
    a.scripts ||
    a.version ||
    (newHost && a.logs.length) ||
    Object.keys(defaults).some((k) => a[k] && JSON.stringify(a[k]) !== JSON.stringify(defaults[k]))
  ) {
    render();
    return confirmBox(
      '切换目标或管理方式',
      note(
        '将关闭发布和独立启停，清空提权授权、部署路径、服务与脚本、制品规则、保留项和探测路径，按新类型填入建议值。取消后保留原配置。' +
          (newHost ? '同时重置操作账号和日志关联。' : ''),
        'warn'
      ),
      '确认切换',
      set
    );
  }
  set();
}
function upgradeWarning(result) {
  return result.upgrade
    ? note(
        '此变更需要将配置从 v1 升级至 v2。生效前将保留升级前的配置快照，旧版程序不能直接读取新格式。请先核对差异。',
        'warn'
      )
    : '';
}
async function apply(accepted = false) {
  if (!S.configOK || S.checking) return;
  const a = S.w;
  if (S.configOK.upgrade && !accepted)
    return confirmBox(
      '升级配置并生效',
      upgradeWarning(S.configOK) + diffBlock(S.configOK),
      '确认升级并生效',
      () => apply(true)
    );
  await config('apply', 'apps', appData(a), { creating: !a.editing, upgrade: accepted });
  S.w = null;
  S.stage = 1;
  S.active = a.id;
  S.page = 'myApps';
  await refresh();
  if (legacyMonitor(a)) return go('checks');
  render(true);
  if (a.editing) toast('部署设置已保存');
  else savedDeployment(a);
}
export function discardWizard(done) {
  confirmBox(
    '离开应用配置',
    '<p>未保存的修改将会丢失。可以先保存草稿，再离开向导。</p>',
    '放弃修改',
    () => {
      close();
      S.w = null;
      done();
    },
    true
  );
}
async function saveDraft() {
  const draft = { ...S.w, _stage: S.stage };
  for (const key of ['candidate', 'previous', 'current', 'needs', 'running', 'rev'])
    delete draft[key];
  await config('draft', 'apps', draft);
  S.w = null;
  await refresh();
  go('apps');
  toast('草稿已保存');
}
function linkLogs(id) {
  const a = S.apps.find((x) => x.id === id);
  const rev = S.rev;
  const choices = S.sources
    .map(
      (l) => `<label class="logOption">
    <input type="checkbox" data-key="linked.${esc(l.id)}" value="${esc(l.id)}" ${a.logs.includes(l.id) ? 'checked' : ''}>
    <span><b>${esc(l.name)} ${l.host !== a.host ? badge('其他服务器', 'amber') : ''}</b>
    <small>${esc(sourceHost(l.host).name)} · ${esc(l.path)}</small></span></label>`
    )
    .join('');
  modal(
    '关联日志 · ' + a.name,
    choices
      ? note('选中已有的日志来源。取消勾选只会解除关联，日志文件仍保留。') +
          `<div class="sourceChecks">${choices}</div>` +
          (S.sources.length > 1
            ? field(
                '默认打开',
                select(
                  'linkDefault',
                  [['', '第一个选中的来源'], ...S.sources.map((l) => [l.id, l.name])],
                  a.defaultSource
                ),
                '未勾选的来源不会被关联。'
              )
            : '')
      : note('还没有日志来源。先选择日志文件夹并试读，保存后即可关联。'),
    B('qLinkFile:' + id, '接入新日志', 'link', 'plus') +
      cancel +
      (choices ? B('accept', '核对关联', 'primary') : ''),
    () => {
      const logs = Array.from(
        document.querySelectorAll('#modal .sourceChecks input:checked'),
        (el) => el.value
      );
      const selected = $('#modal [data-key="linkDefault"]')?.value;
      return checkChange(
        'app_logs',
        { id, logs, defaultSource: logs.includes(selected) ? selected : logs[0] || '' },
        { rev }
      );
    }
  );
}
function extraApps(id) {
  const a = S.apps.find((x) => x.id === id);
  const names = (S.monitors || []).filter(m => m.appId === id).map(m => m.name);
  modal(
    '应用操作',
    appName(a) +
      rows([
        ['主机', sourceHost(a.host).name],
        ['部署位置', target(a)],
        ['关联日志', a.logs.length ? a.logs.map(key => S.sources.find(s => s.id === key)?.name || key).join('、') : '无'],
        ['关联监控', names.join('、') || '无'],
        [
          '业务发布',
          !a.publish ? '未授权' : !S.feature ? '已配置，全局关闭' : a.needs ? '待核实' : '已授权',
        ],
        ['独立启停', !a.control ? '未授权' : !S.manual ? '已配置，全局关闭' : '已授权'],
      ]),
    B('overview:' + id, '应用详情', '', 'apps') +
      B('edit:' + id, '编辑', '', 'edit') +
      B('appLogs:' + id, '关联日志', '', 'logs') +
      B('qMonitor:' + id, '添加监控', '', 'pulse') +
      (names.length ? B('nav:checks', '监控设置', '', 'config') : '') +
      (recordOf(id) ? B('adopt:' + id, '接入记录', '', 'history') : '') +
      (a.adoption
        ? ''
        : B('copy:' + id, '复制', '', 'copy') + B('remove:apps:' + id, '删除', 'red', 'trash'))
  );
}
// Editing an adopted app must preserve its service binding and immutable baseline.
function editPermissions(a) {
  const item = clone(a);
  for (const k of ['management', 'current', 'needs', 'candidate', 'previous', 'running', 'rev'])
    delete item[k];
  modal(
    '应用权限 · ' + a.name,
    rows([
      ['应用 ID', a.id],
      ['目标主机', sourceHost(a.host).name + ' / ' + a.account],
      ['受管入口', mname(a) + ' · ' + actor(a)],
    ]) +
      note('接入记录会保留原来的启动方式和版本。发布和独立启停分别受全局与应用授权控制。') +
      toggle(
        'w.publish',
        a.publish,
        '允许发布',
        S.feature ? '全局发布已开启。' : '全局发布关闭，当前只能保存应用授权。'
      ) +
      toggle(
        'w.control',
        a.control,
        '允许独立启停',
        S.manual ? '全局独立启停已开启。' : '全局独立启停已关闭。'
      ) +
      (a.monitor ? toggle('w.monitor', true, '保留原有定期监控') : ''),
    cancel + B('accept', '核对配置', 'primary', 'check'),
    () => {
      for (const key of ['publish', 'control', ...(a.monitor ? ['monitor'] : [])])
        item[key] = $('#modal [data-key="w.' + key + '"]').checked;
      return checkChange('apps', item, { creating: false });
    },
    true
  );
}
function syncWiz() {
  const a = S.w;
  if ($('#wizSummary')) $('#wizSummary').innerHTML = wizAside(a);
  if ($('#matchPreview')) $('#matchPreview').innerHTML = matchExample(a);
  if ($('#error')) $('#error').textContent = '';
}
export function configValue(k, v, el) {
  const [group, key, sub] = k.split('.'),
    a = S.w;
  if (evidenceValue(k, v) !== false) return;
  if (k === 'userUnit') return userScriptPreview();
  if (['delivery', 'dependencies', 'runtime'].includes(group) && a) {
    managedValue(a, group, key, v);
    return syncWiz();
  }
  if (group === 'w') {
    if (!a) return;
    if (key === 'host') {
      let h = sourceHost(v);
      return modeTo(
        managed(a)
          ? a.mode
          : h.os === 'Docker' || a.mode === 'none'
            ? 'none'
            : a.mode === 'site'
              ? 'site'
              : a.mode === 'shell' && h.os !== 'Windows'
                ? 'shell'
                : javaMode(h),
        v
      );
    }
    if (key === 'id' && managed(a)) {
      updateManagedDefaults(a, v);
      a.id = v;
      return syncWiz();
    }
    if (key === 'id' || key === 'ext') {
      const prev = suggested(a.id, a.mode, a.host, a.ext);
      a[key] = v;
      const after = suggested(a.id, a.mode, a.host, a.ext);
      Object.keys(after).forEach((k) => {
        if (prev[k] === a[k] || (!a[k] && ['path', 'script', 'unit', 'handoff'].includes(k)))
          a[k] = after[k];
      });
    } else a[key] = v;
    if (key === 'publish' && v && staged(a)) a.probe = 'http';
    if (key === 'scripts' && !v) a.control = false;
    if (['matched', 'ext', 'rootMode', 'scripts', 'probe'].includes(key)) return render();
    return syncWiz();
  }

  if (group === 'keep') {
    a.keep[+key][sub] = v;
    return syncWiz();
  }
  if (group === 'admin') {
    S.settingsDraft[key] = v;
    return;
  }
  if (group === 'setting' && key === 'docker') {
    S.settingsDraft.settings.docker = v;
    return;
  }
  if (group === 'setting') {
    S.settingsDraft.settings[key] =
      key === 'listen' || key === 'python_index'
        ? v
        : key === 'disks'
          ? v
              .split('\n')
              .map((x) => x.trim())
              .filter(Boolean)
          : Number(v);
    return;
  }
  if (group === 'resource') {
    editor.item[key] = v;
    if ($('#sampleRead')) $('#sampleRead').innerHTML = '';
    if (key === 'host') {
      editor.item.account = sourceHost(v).accounts[0];
      resourceForm();
    }
    return;
  }
  if (group === 'account') {
    editor.accounts[+key][sub] = v;
    if ($('#sampleRead')) $('#sampleRead').innerHTML = '';
    if (sub === 'auth') resourceForm();
    return;
  }
  return false;
}
export async function configAction(k, id, param) {
  const a = S.w;
  switch (k) {
    case 'appLogs':
      return linkLogs(id);
    case 'setup': {
      const h = S.hosts.find((t) => t.os !== 'Docker' && allowedHost(id, t));
      if (!h)
        return modal(
          '先添加服务器',
          note('当前没有适合这种方式的服务器。可先添加一台 Linux 服务器，再回来配置。'),
          cancel + B('addHost', '添加服务器', 'primary', 'host')
        );
      const mode = id === 'java' ? javaMode(h) : id;
      return startWizard(
        {
          ...model(),
          ...suggested('', mode, h.id),
          mode,
          host: h.id,
          account: h.accounts[0],
          first: mode === 'site',
          probe: mode === 'docker' || mode === 'site' ? 'none' : 'http',
          monitor: false,
        },
        1,
        false,
        id
      );
    }
    case 'userScripts':
      return userScripts(a);
    case 'discover':
      return discover(a);
    case 'bindService':
      return bindService(a, +id);
    case 'observeOnly':
      a.publish = false;
      a.control = false;
      return checkConfig();
    case 'edit': {
      const item = S.apps.find((x) => x.id === id);
      if (item && legacyMonitor(item)) return editLegacyMonitor(item);
      const record = recordOf(id);
      if (record?.busy || ['manual', 'ready'].includes(record?.stage)) return go('adopt', id);
      if (item?.adoption) return editPermissions(item);
      return startWizard({ ...item, editing: true });
    }
    case 'copy': {
      const item = S.apps.find((x) => x.id === id);
      return startWizard({
        ...appData(item),
        name: item.name + ' 副本',
        monitor: false,
        logs: [],
        defaultSource: '',
        id: '',
        publish: false,
        control: false,
        sudo: false,
      });
    }
    case 'extra':
      return extraApps(id);
    case 'draft':
      return startWizard(S.draft, S.draft._stage || 1);
    case 'dropDraft':
      return confirmBox(
        '删除草稿',
        '<p>删除后无法恢复这份未生效的配置。</p>',
        '删除草稿',
        async () => {
          await config('discard', 'apps', {});
          close();
          await refresh();
          render();
        },
        true
      );
    case 'saveDraft':
      return saveDraft();
    case 'prev':
      if (S.stage > 1)
        return shiftStage(S.stage === 4 && !a.publish ? (a.mode === 'none' ? 1 : 2) : S.stage - 1);
      return discardWizard(() => go('apps'));
    case 'exitW':
      return discardWizard(() => go('apps'));
    case 'step':
      return shiftStage(+id);
    case 'next': {
      const msg = validate(a, S.stage);
      if (msg) return error(msg);
      return shiftStage(
        (a.mode === 'none' && S.stage === 1) || (S.stage === 2 && !a.publish) ? 4 : S.stage + 1
      );
    }
    case 'checkConfig':
      return checkConfig();
    case 'apply':
      return apply();
    case 'mode': {
      if (id === 'exists' || id === 'first') {
        a.first = id === 'first';
        return render();
      }
      if (managed({ mode: id })) {
        const host = allowedHost(id, sourceHost(a.host))
          ? a.host
          : S.hosts.find((h) => allowedHost(id, h))?.id || a.host;
        return modeTo(id, host);
      }
      if (sourceHost(a.host).os === 'Docker' && id !== 'none') return toast('请先选择远程主机');
      return modeTo(
        id === 'jar' ? (a.mode === 'shell' ? 'shell' : javaMode(sourceHost(a.host))) : id,
        a.host
      );
    }
    case 'addKeep':
      a.keep.push({ path: '', kind: '文件', must: true });
      return render();
    case 'removeKeep':
      a.keep.splice(+id, 1);
      return render();
    case 'addHost':
      return editResource('hosts');
    case 'resource':
      return editResource(id, param);
    case 'accountAdd':
      editor.accounts.push({ auth: 'key_file' });
      return resourceForm();
    case 'accountRemove':
      editor.accounts.splice(+id, 1);
      return resourceForm();
    case 'testResource':
      return testResource();
    case 'resourceCheck':
      return checkChange(editor.kind, resourceItem(), { creating: editor.creating });
    case 'backResource':
      return resourceForm();
    case 'test':
      return testResource(id, param);
    case 'toggleMonitor': {
      const m = S.monitors.find((x) => x.id === id);
      return checkChange('monitors', { ...m, enabled: !m.enabled }, { creating: false });
    }
    case 'remove':
      return checkChange(
        id,
        S[id].find((x) => x.id === param),
        { delete: true }
      );
    case 'auditDetail': {
      const item = S.audit[+id];
      return modal(
        '配置变更',
        rows([
          ['操作', item.text],
          ['时间', stamp(item.time)],
          [
            '操作会话',
            item.actor?.session ? '管理员 · ' + item.actor.session + ' · ' + item.actor.client : '—',
          ],
          ['影响范围', item.affected?.join('、') || '未涉及应用'],
        ]) + diffBlock(item),
        B('close', '关闭') + (item.snap ? B('restore:' + id, '恢复为草稿', 'primary', 'history') : ''),
        null,
        true
      );
    }
    case 'restore': {
      const snap = S.audit[+id].snap;
      const original = S.apps.find((x) => x.id === snap.id);
      const item = { ...snap, editing: !!original, _stage: 1 };
      if (!original || original.mode !== item.mode || original.host !== item.host)
        item.publish = item.control = item.sudo = false;
      return confirmBox(
        '恢复应用配置为草稿',
        rows([
          ['应用', snap.name],
          ['配置记录', S.audit[+id].text],
        ]) +
          note(
            '生效前需在向导中重新检查。' + (S.draft ? '此操作会替换当前未完成的草稿。' : ''),
            'warn'
          ),
        '恢复为草稿',
        async () => {
          await config('draft', 'apps', item);
          close();
          await refresh();
          go('apps');
          toast('已保存为草稿，请继续编辑');
        }
      );
    }
    case 'saveSettings':
      return checkChange('settings', clone(S.settingsDraft), {});
    case 'external':
      return checkChange(undefined, undefined, {}, true);
    case 'cleanup':
      return cleanup();
    default:
      return evidenceAction(k, id);
  }
}

const settingFields = [
  ['listen', '监听地址'],
  ['port', '监听端口'],
  ['session_minutes', '会话有效期（分钟）'],
  ['max_mb', '单个制品上限（MB）'],
  ['staged_days', '待发布制品（天）'],
  ['published_days', '已发布制品（天）'],
  ['keep', '各应用发布包、各类备份至少保留（最低 2 份）'],
  ['backup_days', '配置和文件备份（天）'],
  ['work_hours', '临时工作文件（小时）'],
  ['output_days', '任务输出（天）'],
];
export function configuration() {
  const p = S.page;
  if (p === 'hosts' || p === 'sources') {
    let h = p === 'hosts';
    return (
      head(
        h ? '服务器与账号' : '日志来源',
        h
          ? '运行位置为 ' + localLabel() + '，其他 Linux 主机通过 SSH 连接。' +
            (S.batchRelease ? joinGuide('release','多台服务器怎么更新') : '')
          : '独立添加日志来源，无需开启业务发布。',
        (h && S.caddyView ? B('caddy', '查看 Caddy 域名', '', 'branch') : '') +
        B(h ? 'addHost' : 'qGoal:logs', h ? '添加服务器' : '接入日志', 'primary', 'plus')
      ) +
      `<section class="card pad">${
        (h ? S.hosts : S.sources)
          .map(
            (x) =>
              `<div class="historyRow"><div class="ident"><span class="appIcon green">${ic(
                h ? 'host' : 'folder',
                20
              )}</span><div><b>${esc(x.name)}</b><small>${esc(
                h
                  ? x.os + ' · ' + x.ip + ' · ' + x.accounts.join(' / ') +
                    (S.batchRelease ? ' · ' + deploymentApps().filter(a => a.host === x.id).length + ' 个部署应用' : '')
                  : sourceHost(x.host).name + ' · ' + x.path + ' · ' + x.pattern + ' · ' + x.encoding
              )}</small></div></div><div class="tools">${
                h
                  ? (['Linux', 'macOS'].includes(x.os) ? B('inventory:' + x.id, '查找已有项目', 'link', 'search') : '') + B('diagnostics:' + x.id, '检测环境', 'link', 'pulse')
                  : B('log:' + x.id, '查看日志', 'link', 'logs')
              }${
                x.transport === 'local'
                  ? badge('运行位置', 'green')
                  : B('test:' + p + ':' + x.id, h ? '测试连接' : '试读', 'link')
              }${
                x.transport === 'local'
                  ? ''
                  : B('resource:' + p + ':' + x.id, '编辑', 'link') +
                    B('remove:' + p + ':' + x.id, '', 'icon', 'trash', 'aria-label="删除"')
              }</div></div>`
          )
          .join('') || '<div class="empty">暂无日志来源</div>'
      }</section>`
    );
  }
  if (p === 'audit')
    return (
      head('配置历史', '这里可以把单个应用的旧设置恢复为草稿。整份设置请在「备份与恢复」中查看。',
        S.backupCenter ? B('nav:backups','备份与恢复','','save') : '') +
      `<section class="card pad">${
        S.audit
          .map(
            (x, i) =>
              `<div class="historyRow"><div><b>${esc(x.text)}</b><small>${esc(
                stamp(x.time)
              )}</small></div>${B('auditDetail:' + i, '变更详情', 'link', 'history')}</div>`
          )
          .join('') || '<div class="empty">暂无变更，确认应用配置后会生成记录。</div>'
      }</section>`
    );

  const d = (S.settingsDraft ??= clone({
    feature: S.feature,
    manual: S.manual,
    monitor: S.monitor,
    viewer_download: S.viewer_download,
    settings: S.settings,
  }));
  const save = B('saveSettings', '检查并保存', 'primary', 'check');
  if (p === 'checks') {
    const old = S.apps.filter((a) => legacyMonitor(a) || a.monitor);
    const monitors = (S.monitors || [])
      .map((m) => {
        const linked = S.apps.find((a) => a.id === m.appId);
        const destination =
          m.probe === 'url' ? m.url : sourceHost(m.host).name + ' · ' + m.port + (m.health || '');
        return `<div class="historyRow"><div class="ident"><span class="appIcon green">${ic('pulse')}</span>
        <div><b>${esc(m.name)}</b><small>${esc(destination)}${linked ? ' · 关联 ' + esc(linked.name) : ''}</small></div></div>
        <div class="tools">${badge(m.enabled ? (S.monitor ? '已启用' : '全局关闭') : '已暂停', m.enabled && S.monitor ? 'green' : '')}
        ${B('qEditMonitor:' + m.id, '编辑', 'link')}${B('toggleMonitor:' + m.id, m.enabled ? '暂停' : '启用', 'link')}
        ${B('remove:monitors:' + m.id, '删除', 'link')}</div></div>`;
      })
      .join('');
    return (
      head(
        '监控设置',
        '单独管理网址、服务和端口。' + joinGuide('watch'),
        (S.alertCenter ? B('nav:alerts', '告警与通知', '', 'bell') : '') +
        B('nav:monitor', '查看监控', '', 'pulse') + B('qGoal:status', '添加监控', 'primary', 'plus')
      ) +
      `<section class="card pad"><div class="between">${toggle('admin.monitor', d.monitor, '开启定期监控', '同时控制本机资源采样。关闭后仍会执行发布验证。')}${save}</div>
      <div class="sep"></div><h2>监控列表</h2>${monitors || '<div class="empty">还没有单独添加的监控</div>'}</section>` +
      (old.length
        ? `<section class="card pad qLegacy"><h2>原有监控</h2>${old
            .map(
              (a) =>
                `<div class="historyRow">${appName(a)}<div class="tools">${badge(a.monitor ? probeText(a) : '未开启', a.monitor ? 'green' : '')}
        ${B('edit:' + a.id, '编辑', 'link')}${legacyMonitor(a) ? B('remove:apps:' + a.id, '删除', 'link') : ''}</div></div>`
            )
            .join('')}</section>`
        : '')
    );
  }
  return (
    head('系统与访问', '修改前可查看配置差异。访问口令由服务端管理。', save) +
    joinAccess() +
    policyCard() +
    `<section class="card pad settings"><h2>业务操作</h2>
 ${toggle(
   'admin.feature',
   d.feature,
   '业务发布',
   '允许上传、发布、应用文件备份、恢复和清理。仅在应用也开启发布时生效。'
 )}
 ${toggle(
   'admin.manual',
   d.manual,
   '独立服务启停',
   '需要应用同时授权。发布流程中必要的启停随发布单独授权。'
 )}
 ${toggle(
   'setting.docker',
   d.settings.docker,
   '允许 Docker 管理',
   '通过 Docker 引擎可获得很高的主机权限。只在可信环境开启，SSH 主机还需逐台授权。'
 )}
 ${toggle(
   'admin.viewer_download',
   d.viewer_download,
   '允许只读用户下载和导出日志',
   '关闭后，只读用户仍然可以在线查看、搜索日志。'
 )}
 ${field('Python 在线包源', input('setting.python_index', d.settings.python_index || '', 'https://pypi.org/simple'), '留空使用 PyPI。仅允许一个 HTTPS 地址，不要填写凭据。修改后只影响新准备的环境。')}
 <div class="sep"></div><h2>运行参数</h2><div class="fields">${settingFields
   .map(([key, label]) =>
     field(
       label,
       input('setting.' + key, d.settings[key], '', key === 'listen' ? '' : 'type="number" min="0"')
     )
   )
   .join('')}</div>
 ${
   ['win', 'linux'].includes(S.runtime)
     ? field(
         '磁盘挂载点',
         `<textarea rows="2" data-key="setting.disks">${esc(
           (d.settings.disks || []).join('\n')
         )}</textarea>`,
         '每行填写一个本机挂载点。留空使用自动发现。'
       )
     : ''
 }
 ${note('修改监听地址或端口后需重启 FastLog。保存保留期限不会触发清理。')}
 ${B('storage', '资源占用', '', 'folder')}
 ${
   S.feature
     ? B('cleanup', '按已生效的规则预览清理', '', 'trash')
     : note('业务发布已关闭，暂停清理发布数据。')
 }
 <div class="sep"></div><h2>当前实例</h2>${rows([
   ['运行位置', localLabel()],
   ['版本', 'FastLog OSS v' + S.version],
   ['配置格式', 'v' + S.schema_version],
   ['配置文件', S.paths?.config],
   ['数据目录', S.paths?.data],
 ])}
 ${B('external', '检查外部配置变更', '', 'reset')}
 <div class="sep"></div><h2>升级与回退</h2>
 ${note(
   '先等待任务完成，停止 FastLog 并备份完整实例目录。' +
     (S.runtime === 'docker'
       ? '保留状态卷，用新版本镜像重建容器。'
       : '在新目录安装同版本依赖，指向原实例目录启动。') +
     '检查健康接口和日志。回退时使用原程序及对应的数据备份。'
 )}</section>`
  );
}
let editor;
function editResource(kind, id) {
  const host = S.w?.host || S.hosts[0].id;
  const item = id
    ? clone(S[kind].find((x) => x.id === id))
    : kind === 'hosts'
    ? { name: '', id: '', os: 'Linux', transport: 'ssh', ip: '', port: 22, known_hosts: '' }
    : {
        name: '',
        id: '',
        host,
        account: sourceHost(host).accounts[0],
        path: '',
        pattern: '*.log',
        encoding: 'UTF-8',
      };
  const accounts = item.accounts?.map((k) => ({
    id: k,
    ...item.credentials?.[k],
    auth: item.credentials?.[k]?.key_file ? 'key_file' : 'password_env',
  })) || [{ auth: 'key_file' }];
  editor = { kind, item, accounts, creating: !id };
  resourceForm();
}
function resourceForm() {
  const { kind, item, accounts, creating } = editor,
    h = kind === 'hosts';
  const F = (k, t, ph = '') =>
    field(t, input('resource.' + k, item[k], ph, k === 'id' && !creating ? 'disabled' : ''));
  const a = sourceHost(item.host);
  modal(
    (creating ? '新增' : '编辑') + (h ? ' Linux 主机' : '日志来源'),
    `<div class="formcontent">
 ${h && creating ? note('只登记连接信息，不会安装程序、部署应用或添加监控。' + joinGuide('watch', '填写说明')) : ''}
 <div class="fields">${F('name', h ? '主机名称 *' : '来源名称 *')}${F(
   'id',
   'ID *',
   '英文、数字、短横线或下划线'
 )}</div>
 ${
   h
     ? `<div class="fields">${F('ip', '主机地址 *', 'IP 或主机名')}${F('port', 'SSH 端口 *')}</div>
 ${F('known_hosts', '主机指纹文件 *', '例如 /home/ops/.ssh/known_hosts')}
 ${toggle(
   'resource.docker',
   item.docker,
   '授权访问目标 Docker 引擎',
   '仅对信任的主机和账号开启。同时需要全局授权。'
 )}
 ${note('请预先核实目标主机指纹。私钥和密码只在服务端存放，此处填写文件路径或环境变量名。')}
 ${accounts
   .map((c, i) => {
     const A = (k, t, ph = '') => field(t, input('account.' + i + '.' + k, c[k], ph));
     return `<div class="between"><h3>SSH 账号 ${i + 1}</h3>${
       accounts.length > 1 ? B('accountRemove:' + i, '删除账号', 'link', 'trash') : ''
     }</div><div class="fields">${A('id', '账号 ID *', '如 reader')}${A('username', '登录用户名 *', '服务器上的用户名')}
 ${field(
   '认证方式',
   select(
     'account.' + i + '.auth',
     [
       ['key_file', '私钥文件'],
       ['password_env', '密码环境变量'],
     ],
     c.auth
   )
 )}
 ${
   c.auth === 'key_file'
     ? A('key_file', '私钥绝对路径 *')
     : A('password_env', '环境变量名 *', 'FASTLOG_OSS_SSH_…')
 }</div>`;
   })
   .join('')}${B('accountAdd', '添加账号', 'link', 'plus')}`
     : `<div class="fields">${field('目标主机 *', hostSelect('resource.host', item.host))}${field(
         '读取账号 *',
         select('resource.account', a.accounts, item.account)
       )}</div>
 ${F('path', '日志目录 *', '目标主机上的绝对路径')}<div class="fields">${F(
   'pattern',
   '文件名规则 *',
   '*.log'
 )}${field(
   '文件编码 *',
   select(
     'resource.encoding',
     ['UTF-8', 'GBK', 'GB2312', 'UTF-8-SIG'],
     (item.encoding || 'UTF-8').toUpperCase()
   )
 )}</div>`
 }
 <div id="sampleRead"></div></div>`,
    cancel +
      B('testResource', h ? '测试连接' : '试读', '', 'pulse') +
      prim('resourceCheck', '检查配置'),
    null,
    true
  );
}
function resourceItem() {
  const { item, kind, accounts } = editor;
  if (kind === 'sources') return clone(item);
  const ids = accounts.map((x) => x.id);
  if (new Set(ids).size !== ids.length || ids.some((k) => !k))
    throw new Error('请为每个账号填写不同的 ID。');
  return {
    ...item,
    port: Number(item.port),
    accounts: ids,
    credentials: Object.fromEntries(
      accounts.map((x) => [x.id, { username: x.username, [x.auth]: x[x.auth] }])
    ),
  };
}
async function testResource(kind, id) {
  const item = kind ? S[kind].find((x) => x.id === id) : resourceItem(),
    h = (kind || editor.kind) === 'hosts';
  const out = $('#modal').open ? $('#sampleRead') : null;
  if (out) out.innerHTML = loader('正在检查…');
  let r;
  try {
    r = await config('test', h ? 'hosts' : 'sources', item, { creating: !kind && editor.creating });
  } finally {
    if (out) out.innerHTML = '';
  }
  if (
    out &&
    (!out.isConnected ||
      !$('#modal').open ||
      JSON.stringify(item) !== JSON.stringify(resourceItem()))
  )
    return;
  const content =
    diffBlock(r) +
    (r.files?.length ? rows(r.files.map((x) => ['匹配文件', x.file + ' · ' + size(x.size)])) : '') +
    (r.content ? `<pre class="terminal">${esc(r.content)}</pre>` : '') +
    (r.truncated ? note('仅显示部分样本。') : '');
  if (out) {
    out.innerHTML = content;
    out.scrollIntoView({ block: 'nearest' });
    return;
  }
  modal(h ? '连接测试' : '试读日志', content, B('close', '完成', 'primary'), null, true);
}
async function checkChange(kind, item, extra, external = false) {
  const reviewedRev = S.rev;
  const seq = S.pageVersion;
  const dialog = $('#modal').open ? $('#modal .modalB') : null;
  const r = await config(external ? 'external_check' : 'check', kind, item, extra);
  if (seq !== S.pageVersion || (dialog && (!dialog.isConnected || !$('#modal').open))) return;
  const remove = extra.delete,
    resource = !remove && ['hosts', 'sources'].includes(kind);
  const title = remove ? '删除配置 · ' + item.name : external ? '确认外部变更' : '核对配置';
  const body =
    (remove ? note('仅移除 FastLog 中的配置，业务文件保留在原位置。', 'warn') : '') +
    upgradeWarning(r) +
    diffBlock(r);
  modal(
    title,
    body,
    (resource ? B('backResource', '返回修改', 'plain', 'back') : cancel) +
      B(
        'accept',
        remove ? '确认删除' : r.upgrade ? '确认升级并生效' : '确认生效',
        remove ? 'red' : 'primary'
      ),
    async () => {
      await config(external ? 'external_apply' : 'apply', kind, item, {
        ...extra,
        rev: reviewedRev,
        upgrade: !!r.upgrade,
      });
      close();
      await refresh();
      S.settingsDraft = null;
      if (resource && extra.creating) {
        if (S.w) {
          if (kind === 'hosts') {
            modeTo(
              managed(S.w) || S.w.mode === 'site' ? S.w.mode : javaMode(sourceHost(item.id)),
              item.id
            );
            return;
          }
          if (item.host === S.w.host) {
            S.w.logs.push(item.id);
            S.w.defaultSource ||= item.id;
          }
        } else if (kind === 'hosts') return go('hosts');
        else if (kind === 'sources') {
          go('logs', item.id);
          return;
        }
      }
      if (remove && kind === 'apps') {
        go(S.page === 'checks' ? 'checks' : 'myApps');
        return;
      }
      render();
      toast('配置已生效');
    },
    true
  );
}
async function cleanup() {
  const r = await config('cleanup_preview');
  confirmBox(
    '预览清理范围',
    rows([
      ['待清理文件', r.count + ' 个'],
      ['占用空间', size(r.bytes)],
    ]) + note('只清理过期发布包、临时文件与任务输出。配置和应用备份需在「备份与恢复」中单独清理。删除后不可恢复。', 'warn'),
    '确认清理',
    async () => {
      const result = await config('cleanup');
      close();
      toast('已清理 ' + result.count + ' 个文件 · ' + size(result.bytes));
    },
    true
  );
}
