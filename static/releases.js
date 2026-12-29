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
  hasOutput,
  mark,
  current,
  busy,
  actor,
  probeText,
  recovery,
  toast,
  modal,
  close,
  confirmBox,
  error,
  filterBar,
  filtered,
  loader,
  S,
  sourceHost,
  target,
  size,
  stamp,
  serviceLabel,
  query,
  encode,
  api,
  refresh,
  diffBlock,
  formValue,
  render,
  go,
  deploymentApps,
} from './common.js';
import { activeJoin, joinBanner, joinBlocked, joinList, recordOf } from './adoption.js';
import { dependencyReport, elapsed } from './evidence.js';
import { progress, expectedVersion, stagedPicker, review, resultActions } from './rollout.js';
import { missingDocker, publishAccess } from './permissions.js';

import { githubLine, githubRows, importing, openGithub } from './github.js';

const packages = (a) => S.pkgs[a.id] || [],
  chosen = (a) => packages(a).find((x) => x.id === S.pkg);
function releaseRail() {
  return `<aside class="sidebar releaseRail"><div class="sTitle">选择应用</div><div class="railTools">${filterBar(
    '搜索应用或主机'
  )}${select(
    'statusFilter',
    [
      ['all', '全部状态'],
      ['pending', '待核实'],
      ['authorized', '已配置发布'],
      ['disabled', '未开启发布'],
    ],
    S.statusFilter,
    'aria-label="按状态筛选"'
  )}</div><div id="railList">${railList()}</div>${B('nav:deploy', '部署应用', 'plain', 'plus')}</aside>`;
}
export function railList() {
  return (
    filtered()
      .filter((a) =>
        S.statusFilter === 'pending'
          ? a.needs
          : S.statusFilter === 'authorized'
          ? a.publish
          : S.statusFilter === 'disabled'
          ? !a.publish
          : true
      )
      .map((a) =>
        B(
          'open:' + a.id,
          `<div class="ident">${mark(a)}<div><b>${esc(a.name)}${
            a.needs ? ' ' + badge('待核实', 'amber') : ''
          }</b><small>${esc(a.env)} · ${esc(sourceHost(a.host).name)}</small></div></div>`,
          'appSelect ' + (a.id === S.active ? 'sel' : '')
        )
      )
      .join('') || '<p class="sub">没有匹配的应用</p>'
  );
}
// Display labels are distinct from server-side task action and state codes.
const actions = {
  publish: '发布制品',
  prepare: '准备新版本',
  switch: '发布新版',
  rollback: '退回上一版',
  snapshot: '备份当前文件',
  restore: '恢复历史备份',
  start: '启动',
  stop: '停止',
  restart: '重启',
};
const status = (r) =>
  ({ running: '执行中', success: '执行成功', failed: '执行失败', interrupted: '执行中断' }[
    r.status
  ] || '未知');
const outcomes = {
  unchanged: '线上文件未替换',
  restored: '已恢复原状态',
  isolated: '首次发布失败，已隔离新目录',
  manual: '需要人工核实',
};
const taskPath = (id) => '/api/tasks/' + encode(id);
function statusData(a) {
  const s = S.remote[a.id],
    unknown = a.mode === 'shell' && (!a.scripts || !a.statusScript);
  const svc =
    a.mode === 'site' || a.mode === 'none' ? '不适用' : unknown ? '未配置' : serviceLabel(s?.state);
  return [
    [staged(a) ? '当前登记版本' : '上次成功发布', a.current || '暂无记录'],
    ['实测运行版本', s?.version || '未知'],
    ['服务状态', a.needs ? '待核实' : svc],
    [
      '应用健康',
      a.needs
        ? '待核实'
        : s?.healthText || s?.health || (!a.monitor || !S.monitor ? '未监控' : '等待采样'),
    ],
  ];
}
function controls(a) {
  if (missingDocker(a) || !S.manual || !a.control || a.needs || a.candidate || ['site', 'none'].includes(a.mode))
    return '';
  const commands = ['start', 'stop', 'restart'].filter(
    (op) => a.mode !== 'shell' || (a.scripts && a[op + 'Script'])
  );
  return commands
    .map((op) =>
      B(
        'control:' + op,
        actions[op],
        '',
        op === 'start' ? 'play' : op === 'restart' ? 'reset' : '',
        busy() ? 'disabled' : ''
      )
    )
    .join('');
}
function stats(a) {
  return `<div class="statLine">${statusData(a)
    .map(
      ([k, v], i) =>
        `<div><small>${k}</small><b class="${
          a.needs && i > 1
            ? 'attention'
            : ['HTTP 200', '运行中', '端口可达'].includes(v)
            ? 'goodText'
            : ''
        }">${esc(v)}</b></div>`
    )
    .join('')}</div>`;
}
export function release() {
  let a = current();
  let view = S.view;
  if (!a)
    return `<main class="workspace">${head(
      '发布控制台',
      '接入已有的服务或站点，完成配置后再选择制品。',
      (S.batchRelease ? B('batchHistory','分批记录','','host') : '') + B('nav:deploy', '部署应用', 'primary', 'plus')
    )}${joinList() || '<section class="card empty">尚未配置应用</section>'}<div class="error" id="error" role="alert"></div></main>`;
  return `<div class="layout releaseLayout">${releaseRail()}<main class="content releaseContent"><div class="mobilePick">${select(
    'appPick',
    deploymentApps().map((x) => [x.id, x.name + ' · ' + x.env]),
    a.id,
    'aria-label="选择应用"'
  )}</div>
 ${head(
   esc(a.name) + ' ' + env(a),
   esc([sourceHost(a.host).name, mname(a), actor(a)].join('  /  ')),
   B('overview:' + a.id, '应用详情', '', 'apps') +
   (a.mode === 'compose' ? B('composeView:app:' + a.id,'项目服务与数据','','cube') : '') +
   B('joinRecords', '接入记录', '', 'folder') +
   (S.backupCenter && ['site','systemd','win'].includes(a.mode) ? B('fileCenter:' + a.id, '备份与恢复', '', 'save') : '') +
   (S.batchRelease ? B('batchHistory', '分批记录', '', 'host') : '') +
   B('history', '发布历史', '', 'history') +
     (hasOutput(a)
       ? B(
           'serviceOutput',
           a.mode === 'compose' || a.mode === 'docker' ? '容器日志' : '服务日志',
           '',
           'terminal'
         )
       : '') +
     (a.logs.length ? B('openLogs', '查看日志', '', 'logs') : !hasOutput(a) ? B('appLogs:' + a.id, '关联日志', '', 'logs') : '') +
     B('extra:' + a.id, '', 'icon', 'more', 'aria-label="应用操作"')
 )}

 ${joinBanner(a)}
 <div id="liveStatus">${stats(a)}</div>
 <div class="between actionBar"><div class="tools">${B(
   'probe',
   '主动检查',
   'link',
   'reset'
 )}<span class="sub" id="lastProbe">${
    S.remote[a.id]?.sampled_at
      ? '采样于 ' + esc(stamp(S.remote[a.id]?.sampled_at))
      : '未获得最新状态'
  }</span></div><div class="tools">
 ${
   managed(a) ? B('storage:' + a.id, '资源占用', 'link', 'folder') : ''
 }
 ${
   a.mode === 'python' && S.feature && a.publish
     ? B('cleanVersions', '清理旧版本', 'link', 'trash', allowed(a) ? '' : 'disabled')
     : ''
 }
 ${controls(a)}</div></div>
 ${
   activeJoin() ? note('接入操作正在执行。' + B('adopt:' + activeJoin().id, '查看进度', 'link'), 'warn') :
   S.activeTask && S.run?.id !== S.activeTask
     ? note('有任务正在执行。' + B('task:' + S.activeTask, '查看任务', 'link'), 'warn')
     : ''
 }
 ${
   a.needs && view !== 'task' && !joinBlocked(a)
     ? note('上次任务结果需要核实，已暂停新的写操作。 ' + B('resolve', '核实现场', 'link'), 'warn')
     : ''
 }
 ${
   (missingDocker(a) || !a.publish || !S.feature) && !joinBlocked(a) && a.mode !== 'none'
     ? publishAccess(a)
     : ''
 }
 ${!joinBlocked(a) && (!recordOf(a.id) || (S.feature && a.publish) || view === 'task') ? progress(a, view) : ''}

 ${
   S.releaseError
     ? note(esc(S.releaseError) + ' ' + B('backPick', '重新加载', 'link'), 'danger')
     : ''
 }
 ${
   joinBlocked(a) ? '' : view === 'loading'
     ? loader('正在获取制品和任务记录…')
     : view === 'task' && S.run
     ? taskView(a, S.run)
     : view === 'plan' && S.plan
     ? staged(a)
       ? review(a, S.plan)
       : planView(a)
     : view === 'checking'
     ? `<div class="card pad">${loader('正在核对制品、目标状态及恢复条件…')}</div>`
     : a.candidate && staged(a) && (!S.feature || !a.publish)
     ? stagedPicker(a, '', 'disabled')
     : a.publish && S.feature
     ? staged(a)
       ? stagedPicker(a, a.mode === 'python' ? pickView(a) : '', allowed(a) ? '' : 'disabled')
       : pickView(a)
     : a.mode === 'docker'
     ? note('已绑定单个容器。可查看容器日志和运行状态。启停取决于全局和应用权限。')
     : ''
 }
 <div id="error" class="error" role="alert"></div></main></div>`;
}
function allowed(a) {
  return !missingDocker(a) && S.feature && a.publish && !a.needs && !busy() && !joinBlocked(a);
}
function pickView(a) {
  let disabled = allowed(a) ? '' : 'disabled',
    p = chosen(a),
    list = packages(a).filter((x) => x.published === (S.subtab === 'published'));
  return `<section class="card pick"><div class="bar"><h2>${
    a.mode === 'python' ? '选择 Python 源码包' : '选择发布制品'
  }</h2><span class="sub">支持 ${esc(
    a.mode === 'python' ? 'ZIP / TAR.GZ' : a.matched === 'wild' ? a.pattern : a.filename
  )}</span></div>

 <div class="drop" id="drop">${ic(
   'upload',
   25
 )}<div><b>添加制品</b><small>拖放文件或点击选择。最大 ${esc(
    S.settings.max_mb
  )} MB，上传完成后可预检。</small></div><div class="tools">${B(
    'localFile',
    S.uploading ? '上传中…' : '选择文件',
    '',
    '',
    S.uploading ? 'disabled' : disabled
  )}${S.githubImport && ['site', 'python'].includes(a.mode)
    ? B('github', importing.has(a.id) ? 'GitHub 导入中…' : '从 GitHub 选择', 'soft', 'branch',
      S.uploading || importing.has(a.id) ? 'disabled' : disabled)
    : ''}</div></div>
 <div class="pkgTabs">${['pending', 'published']
   .map((k, i) =>
     B(
       'pkgTab:' + k,
       (i ? '已发布制品' : '待发布制品') +
         ' ' +
         packages(a).filter((x) => x.published === !!i).length,
       'textTab ' + (S.subtab === k ? 'sel' : '')
     )
   )
   .join('')}</div>
 <div class="pkgList">${
   list
     .map(
       (x) =>
         `<label class="pkgRow ${
           p === x ? 'chosen' : ''
         }"><input type="radio" name="pkg" data-key="pkg" value="${esc(x.id)}" ${
           p === x ? 'checked' : ''
         }>${ic('cube', 20)}<span><b>${esc(x.name)}</b>${githubLine(x.github)}<small>${esc(x.stamp)} · ${size(
           x.size
         )} · SHA-256 ${esc(x.sha)}</small></span>${badge(
           x.published ? '可重新发布' : '待发布',
           x.published ? '' : 'green'
         )}</label>`
     )
     .join('') ||
   `<div class="empty">${
     S.subtab === 'pending'
       ? '还没有待发布制品，请上传符合规则的文件。'
       : '成功发布后，制品将归档到这里。'
   }</div>`
 }</div>
 ${p?.published ? note('将按当前配置重新发布旧制品，不会还原历史环境文件。', 'warn') : ''}

 ${
   p && a.mode === 'site' && a.rootMode === 'auto' && p.entries?.length
     ? field('选择站点入口目录', select('entry', p.entries, S.entry))
     : ''
 }
 ${p?.github && a.mode === 'site' && S.entry === '.' ?
   note('将发布所选文件夹内的全部文件。请确认其中只有可以公开的网页资源。', 'warn') : ''}
 ${p && a.mode === 'python' ? expectedVersion(a) : ''}
 <div class="pickFoot"><span class="sub">${
   a.mode === 'python'
     ? '独立环境 · ' + esc(a.delivery.dependencies.lock)
     : '存档名 · ' + esc(a.filename)
 }</span><div class="tools">${S.batchRelease && ['site','win','systemd'].includes(a.mode)
    ? B('newBatch','分批更新','','host', p && !S.uploading ? disabled : 'disabled') : ''}${prim(
    'preview',
    a.mode === 'python' ? '发布预检' : '预检并预览',
    p && !S.uploading ? disabled : 'disabled'
  )}</div></div></section>
 <p class="footnote">${ic(
   'shield',
   16
 )}预检不会发布文件或启停服务。确认执行前请核对主机、路径和恢复方式。</p>`;
}
function choose(a, id) {
  S.pkg = id || '';
  const p = chosen(a);
  if (a.mode === 'python') S.expectedVersion = p?.github ? '' : p?.version || '';
  S.entry = a.rootMode === 'fixed' ? a.entry : p?.entries?.[0] || '';
}
async function packageList(a) {
  if (!a.publish || !S.feature || a.mode === 'compose' || a.candidate) {
    S.pkgs[a.id] = [];
    return;
  }
  const r = await api(query('/api/packages', { app: a.id }));
  S.pkgs[a.id] = r.packages;
}
function selectPackage(a, p, background = false) {
  S.pkgs[a.id] = [p, ...packages(a).filter((x) => x.id !== p.id)];
  if (background) return;
  S.releaseError = '';
  S.subtab = p.published ? 'published' : 'pending';
  choose(a, p.id);
}
export async function addPkg(file) {
  if (!file || S.page !== 'release' || S.view !== 'pick' || S.uploading) return;
  const a = current(),
    seq = S.pageVersion;
  if (a.mode === 'compose' || a.candidate || !allowed(a))
    throw new Error('当前不允许上传，请检查应用授权及任务状态。');
  if (file.size > S.settings.max_mb * 1048576) throw new Error('制品大小超过限制。');
  const data = new FormData();
  data.append('app', a.id);
  data.append('file', file);
  S.uploading = true;
  render();
  try {
    const p = await api('/api/packages', data);
    if (seq !== S.pageVersion) return;
    selectPackage(a, p);
    toast('制品已上传');
  } finally {
    S.uploading = false;
    if (S.page === 'release') render();
  }
}
async function probe() {
  const a = current(),
    seq = S.pageVersion;
  const r = await api(query('/api/probe', { app: a.id }));
  if (seq !== S.pageVersion) return;
  S.remote[a.id] = r;
  $('#liveStatus').innerHTML = stats(a);
  $('#lastProbe').textContent = '刚刚完成检查 · ' + stamp(r.sampled_at || Date.now());
}
export async function loadRelease() {
  const seq = S.pageVersion,
    a = current();
  if (!a) return;
  S.expectedVersion = '';
  S.image = '';
  try {
    if (S.activeTask && !activeJoin()) {
      const r = await api(taskPath(S.activeTask));
      if (seq !== S.pageVersion) return;
      const follow = S.followRun;
      S.followRun = false;
      if (r.app === a.id || follow) return track(r);
      if (r.status !== 'running') {
        S.activeTask = '';
        await refresh();
      }
    }
    const [, m] = await Promise.all([packageList(a), api('/api/monitor').catch(() => null)]);
    if (seq !== S.pageVersion) return;
    S.remote[a.id] = m?.services?.find((x) => !x.independent && x.id === a.id);
    choose(a, packages(a).find((x) => !x.published)?.id);
  } catch (e) {
    if (seq === S.pageVersion) S.releaseError = e.message;
  }
  if (seq === S.pageVersion) {
    S.view = 'pick';
    render();
  }
}
function changes(c) {
  if (!c) return '';
  return `<h3>站点变更</h3>${rows(
    [
      ['added', '新增'],
      ['replaced', '替换'],
      ['removed', '移除'],
      ['preserved', '保留'],
    ].map(([k, label]) => [label, (c[k] ?? 0) + ' 项 ' + (c.samples?.[k] || []).join('、')])
  )}`;
}
function planView(a) {
  const q = S.plan,
    p = chosen(a),
    shell = a.mode === 'shell',
    site = a.mode === 'site',
    missing = q.missing || [];
  const summary = [
    ['部署目标', a.name + ' / ' + a.env + ' / ' + sourceHost(a.host).name + ' / ' + a.account],
    ...(q.backup
      ? [['在线路径', q.target], ['备份时间', stamp(q.backupInfo?.stamp)], ['备份版本', q.backupInfo?.version || '当时未登记版本'],
         ['恢复内容', q.backupInfo ? q.backupInfo.files + ' 个文件 · ' + size(q.backupInfo.bytes) : '完整备份'],
         ['来源任务', q.backup]]
      : [
          ['制品', p.name + ' · ' + size(p.size)],
          ...githubRows(q.github),
          ['SHA-256', p.sha],
          ['存档名', a.filename],
        ]),
    ...(!q.backup ? [['在线路径', q.target]] : []),
    ...(site && q.backup
      ? [['恢复范围', '整个网页目录，包含当时的保留文件和目录']]
      : site
      ? [
          ['站点入口', q.entry || '自动识别'],
          [
            '保留项',
            a.keep.map((k) => k.path + '（' + (k.must ? '必需' : '可选') + '）').join('、') || '无',
          ],
        ]
      : shell
      ? [
          ['交接位置', a.handoff],
          ['更新脚本', a.script],
        ]
      : [['服务', a.unit]]),
    [
      '执行动作',
      site
        ? q.backup ? q.first ? '核对备份 → 在原位置重建并检查' : '核对备份 → 备份当前目录 → 恢复并检查' : '组装候选目录 → 切换站点 → 检查入口'
        : shell
        ? '传至交接目录 → 执行更新脚本 → 验证'
        : '校验及备份 → 停服 → 替换 JAR → 启动 → 验证',
    ],
    [
      '应用检查',
      probeText(a) + (a.probe === 'none' ? ' · 应用健康未验证' : ' · 等待 ' + a.timeout + ' 秒'),
    ],
    ['失败处理', q.backup && q.first ? '隔离新目录，保留原备份' : recovery({ ...a, first: q.first })],
  ];
  return `<section class="card confirmCard"><div class="bar"><h2>${
    q.backup ? '恢复确认单' : '发布确认单'
  }</h2>${badge(q.backup ? '已核对备份' : q.version || '预检结果', 'blue')}</div>
 <div class="pad compact">${
   a.env === '生产' ? note('生产环境 · 请核对主机与应用 ID，确认维护时间。', 'warn') : ''
 }
 ${q.backup ? diffBlock({warnings:q.warnings}) + rows(summary.slice(0,5)) + changes(q.changes) +
    '<details class="diff"><summary>查看检查结果与恢复步骤</summary>' +
    rows(summary.slice(5)) + diffBlock({checks:q.checks}) + '</details>' :
    diffBlock(q) + rows(summary) + changes(q.changes)}
 ${
   missing.length
     ? note('首次建站需要下列环境文件。文件总大小不得超过 2 MiB，重新预检后才能发布。', 'warn') +
       missing.map((path, i) => field(esc(path), `<input type="file" id="supply${i}">`)).join('')
     : note(
         (site
           ? '切换目录时可能短暂不可用。'
           : shell
           ? '脚本可能停止业务服务。'
           : '替换文件时将短暂停服。') +
           ' 确认时将复核目标。计划有效至 ' +
           esc(stamp(q.expires)),
         a.env === '生产' ? 'warn' : ''
       ) +
       (shell ? toggle('plan.ack', q.ack, '我已了解脚本负责恢复，结果不明时需人工核实。') : '') +
       (a.env === '生产'
         ? field('输入应用 ID 以确认 · ' + esc(a.id), input('plan.prod', q.prod, '请输入 ' + a.id))
         : '')
 }
 </div><div class="formFoot">${q.backup ? B('fileCenter:' + a.id, '取消恢复', 'plain', 'back') : B('backPick', '返回选择制品', 'plain', 'back')}${
    missing.length
      ? B('supply', '补传并重新预检', 'primary', 'upload')
      : B('execute', q.backup ? '确认恢复' : '确认发布', 'primary', 'release')
  }</div></section>`;
}
async function supply() {
  const files = S.plan.missing.map((k, i) => [k, $('#supply' + i).files[0]]);
  if (files.some(([, f]) => !f) || files.reduce((t, [, f]) => t + f.size, 0) > 2 * 1048576)
    throw new Error('请补齐所有文件，并确保总大小不超过 2 MiB。');
  const contents = Object.create(null);
  for (const [k, file] of files) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let raw = '';
    for (let i = 0; i < bytes.length; i += 16384)
      raw += String.fromCharCode(...bytes.subarray(i, i + 16384));
    contents[k] = btoa(raw);
  }
  return preview('', contents);
}
async function preview(backup = '', files = {}, action = 'prepare', fromTask) {
  const a = current(),
    seq = S.pageVersion,
    entry = S.entry || '';
  if (!allowed(a)) throw new Error('当前不允许发布，请检查授权及任务状态。');
  if (staged(a) && action === 'prepare') {
    if (a.mode === 'compose' && !S.image.trim()) throw new Error('请填写镜像标签或摘要。');
    if (a.version && !S.expectedVersion.trim()) throw new Error('请填写期望业务版本。');
  }
  S.view = 'checking';
  S.plan = null;
  S.releaseError = '';
  render(true);
  try {
    const result = await api('/api/preview', {
      app: a.id,
      ...(staged(a)
        ? {
            action,
            ...(action === 'prepare'
              ? {
                  version: S.expectedVersion.trim(),
                  ...(a.mode === 'python' ? { package: S.pkg } : { image: S.image.trim() }),
                }
              : action === 'switch'
              ? { candidate: a.candidate.id }
              : { fromTask }),
          }
        : backup
        ? { backup, rev:S.rev }
        : { package: S.pkg, entry, files }),
    });
    if (seq !== S.pageVersion) return;
    S.plan = { ...result, ...(staged(a) ? { action } : {}), backup, entry, prod: '', ack: false };
    S.view = 'plan';
  } catch (e) {
    if (seq !== S.pageVersion) return;
    S.view = 'pick';
    S.releaseError = '预检未通过 · ' + e.message;
  }
  render();
}
async function execute() {
  const a = current(),
    q = S.plan;
  if (!q || q.missing?.length) return;
  if (q.expires * 1000 < Date.now()) throw new Error('计划已过期，请返回制品列表重新预检。');
  if (a.env === '生产' && q.action !== 'prepare' && q.prod !== a.id)
    throw new Error('请输入正确的生产应用 ID。');
  if (a.mode === 'shell' && !q.ack) throw new Error('请确认脚本恢复责任。');
  const r = await api('/api/execute', { plan: q.id, confirm: q.prod, ack: q.ack });
  await track(r);
}

function taskTarget(a) {
  if (a.mode === 'compose') return 'compose:' + a.runtime.project + '/' + a.runtime.service;
  if (a.mode === 'docker') return 'docker:' + a.runtime.container;
  return target(a);
}
function taskSources(r) {
  const app = S.apps.find((a) => a.id === r.app && a.mode === r.mode &&
    (!r.hostId || a.host === r.hostId) && (!r.unit || r.unit === a.unit) &&
    (!r.target || r.target === taskTarget(a)));
  if (!app) return [];
  const files = (app.logs || []).map((id) => S.sources.find((s) => s.id === id)).filter(Boolean);
  return hasOutput(app)
    ? [{ id: '', name: managed(app) && app.mode !== 'python' ? '容器日志' : 'journald' }, ...files]
    : files;
}

function stepOutput(r, s, i, linked) {
  const start = s.start || s.at, end = s.end || s.at;
  const timing = s.start
    ? stamp(start) + ' → ' + stamp(end) + ' · 耗时 ' + elapsed(s.elapsedMs)
    : stamp(end);
  return `<div class="stepEvidence"><span>${esc(s.text || s.message)}
    <small><time>${esc(timing)}</time>${s.impact ? ' · ' + esc(s.impact) : ''}</small></span>
    ${linked && start && end ? B('stepLogs:' + r.id + ':' + i, '时段日志', 'link', 'logs') : ''}</div>`;
}

// File search uses wall time in the log, while journal and container records carry UTC offsets.
function wallTime(timestamp, padding) {
  const wall = Date.parse(timestamp.slice(0, 19) + 'Z');
  return new Date(wall + padding).toISOString().slice(0, 19);
}
async function stepLogs(id, index) {
  const page = S.pageVersion;
  const r = await api(taskPath(id));
  if (page !== S.pageVersion) return;
  const s = r.steps[index], sources = taskSources(r);
  if (!s || !sources.length) throw new Error('应用或日志来源已变更，无法关联此步骤。');
  const start = s.start || s.at, end = s.end || s.at;
  const first = Date.parse(start) - 30000, last = Date.parse(end) + 30000;
  if (!Number.isFinite(first) || !Number.isFinite(last)) throw new Error('缺少有效的步骤时间。');
  const from = wallTime(start, -30000), to = wallTime(end, 31000);
  modal(
    '步骤日志 · ' + r.name,
    rows([
      ['步骤', s.text || s.message],
      ['步骤时段', stamp(start) + ' → ' + stamp(end)],
      ['线上影响', s.impact || '旧记录未标注'],
    ]) + note('查询前后各扩展 30 秒。来源按当前配置列出，日志已轮转、容器重建或时间戳缺失时可能无法找到完整记录。') +
    field('日志来源', select('stepSource', sources.map((src) => [src.id, src.name]), sources[0].id)) +
    '<div id="stepSnapshot" aria-live="polite"></div>',
    B('detail:' + id, '返回详情', 'plain', 'back') + B('accept', '查询时段日志', 'primary', 'search'),
    async () => {
      const source = formValue('stepSource');
      if (source) {
        close();
        return go('logs', { source, task: r.id, from, to });
      }
      const el = $('#stepSnapshot');
      const since = Math.ceil((Date.now() - first) / 1000);
      if (since > 604800) {
        el.innerHTML = note('当前输出只支持最近 7 天。此步骤已超出范围，请检查归档日志。', 'warn');
        return;
      }
      el.innerHTML = loader('正在查询当前实例的输出…');
      try {
        const result = await api(query('/api/output', { app: r.app, tail: 2000, since: Math.max(1, since) }));
        if (!el.isConnected || formValue('stepSource')) return;
        const lines = result.text.split('\n').filter((line) => {
          const token = line.split(/\s+/, 1)[0];
          const at = /^\d{4}-\d{2}-\d{2}T/.test(token) ? Date.parse(token) : NaN;
          return at >= first && at <= last;
        });
        el.innerHTML = lines.length
          ? '<small>按时间戳筛选当前实例最近 2,000 行，命中 ' + lines.length +
            ' 行。</small><pre class="terminal">' + esc(lines.join('\n')) + '</pre>'
          : note('当前实例最近 2,000 行没有匹配输出。记录可能已轮转或超出保留范围。', 'warn');
      } catch (e) {
        if (el.isConnected && !formValue('stepSource')) el.innerHTML = note(esc(e.message), 'warn');
      }
    }, true
  );
}

function taskBody(r) {
  const linked = taskSources(r).length > 0;
  const end = r.status === 'running' ? Date.now() : Date.parse(r.end || r.steps.at(-1)?.at);
  const seconds = Math.max(0, Math.floor((end - Date.parse(r.stamp)) / 1000));
  return `<div id="taskBody"><div class="terminal"><div class="termH">${ic(
    'terminal',
    16
  )}任务输出<span>${
    Number.isFinite(seconds) ? seconds + ' 秒' : ''
  }</span></div><div class="termBody">${
    r.steps
      .map((s, i) => stepOutput(r, s, i, linked))
      .join('') || '<p>暂无任务输出</p>'
  }</div></div>${linked ? '' : '<small>当前没有可关联的日志，或应用目标已变更。</small>'}</div>`;
}
function taskResult(r) {
  const settled = staged(r) && ['switch', 'rollback'].includes(r.action) && r.status !== 'running';
  const finalVersion =
    r.recovery === 'restored' ? r.priorVersion : r.status === 'success' ? r.version : null;
  return (
    (settled && finalVersion
      ? `<div class="versionPair"><div><small>切换前</small><b>${esc(
          r.priorVersion || '未知'
        )}</b></div>${ic('next', 22)}
      <div><small>${r.recovery === 'restored' ? '已自动恢复' : '已验证交付版本'}</small><b>${esc(
          finalVersion
        )}</b></div></div>`
      : '') +
    (r.detail ? note(esc(r.detail), r.status === 'success' ? 'good' : 'warn') : '') +
    rows([
      ['操作', actions[r.action]],
      ['开始时间', stamp(r.stamp)],
      ['结束时间', r.end ? stamp(r.end) : r.status === 'running' ? '正在执行' : '未记录'],
      ['操作会话', r.actor?.session ? '管理员 · ' + r.actor.session + ' · ' + r.actor.client : '—'],
      ['主机', r.host],
      ['目标路径', r.target],
      ['制品', r.pkg || '—'],
      ...githubRows(r.github),
      ...(staged(r) && !settled ? [['原版本', r.priorVersion || '未知']] : []),
      [r.action === 'prepare' ? '待发布版本' : r.action === 'snapshot' ? '备份时的版本' : staged(r) ? '目标版本' : '发布版本', r.version || '—'],
      ['实测版本', r.observedVersion || '未知'],
      ['验证结果', r.health || '—'],
      ...(r.sha ? [['SHA-256', r.sha]] : []),
      ['恢复结果', outcomes[r.recovery] || '—'],
      ...(r.sourceTask && r.action === 'restore' ? [['来源任务', r.sourceTask]] : []),
      ['备份位置', r.backup || '—'],
      ...(r.backupRemoved ? [['清理时间', stamp(r.backupRemoved)]] : r.backupSha ?
        [['备份内容', r.backupFiles ? r.backupFiles + ' 个文件 · ' + size(r.backupBytes) : '完整备份'],['备份校验值',r.backupSha]] : []),
      ['人工核实', r.resolved ? stamp(r.resolvedAt) + ' · ' + r.resolved : '—'],
    ]) +
    dependencyReport(r.dependencyReport) +
    taskBody(r)
  );
}
function taskView(a, r) {
  const running = r.status === 'running';
  return `<section class="card task"><div class="bar"><h2>${actions[r.action]} · ${status(
    r
  )}</h2>${badge(r.id, r.status === 'success' ? 'green' : '')}</div>
 <div class="pad compact">${
   running ? loader('任务正在执行，离开此页面不会取消任务。') : ''
 }${r.batchId ? B('batchDetail:' + r.batchId, '分批更新 · 第 ' + r.batchWave + ' 批 · 查看全部目标', 'link','host') : ''}${taskResult(r)}</div>
 <div class="formFoot">${B('history', '查看历史', 'plain', 'history')}<div class="tools">${
    running
      ? B('task:' + r.id, '刷新进度', '', 'reset')
      : a.needs
      ? B('resolve', '核实现场', 'primary', 'shield')
      : S.backupCenter && ['restore','snapshot'].includes(r.action)
      ? B('fileCenter:' + a.id, '返回备份与恢复', 'primary', 'save')
      : managed(a)
      ? resultActions(a, r)
      : B('backPick', '返回制品列表') + B('openLogs', '查看应用日志', 'primary', 'logs')
  }</div></div></section>`;
}
// An old response must not move the console back to a previous task.
let tracker = 0;
async function track(r) {
  const mine = ++tracker;
  if (r.status === 'running') S.activeTask = r.id;
  if (S.page !== 'release') {
    toast('请在发布控制台查看任务 ' + r.id);
    return;
  }
  S.active = r.app;
  S.run = r;
  S.view = 'task';
  S.plan = null;
  S.releaseError = '';
  const seq = S.pageVersion;
  if (r.status !== 'running') {
    S.activeTask = '';
    delete S.remote[r.app];
    await refresh();
    if (seq === S.pageVersion) render();
    return;
  }
  render();
  const output = $('.termBody');
  if (output) output.scrollTop = output.scrollHeight;
  setTimeout(async () => {
    if (mine !== tracker || seq !== S.pageVersion) return;
    try {
      const update = await api(taskPath(r.id));
      if (mine === tracker && seq === S.pageVersion) await track(update);
    } catch (e) {
      if (mine === tracker && seq === S.pageVersion)
        error('进度获取失败，请刷新进度。' + e.message);
    }
  }, 1200);
}
async function history() {
  const { tasks } = await api('/api/tasks');
  S.tasks = tasks;
  modal(
    '发布历史',
    tasks
      .map(
        (r) =>
          `<div class="historyRow"><div><b>${esc(r.name)} · ${actions[r.action]} · ${esc(
            r.pkg
          )}</b>${r.batchId ? B('batchDetail:' + r.batchId,'第 ' + r.batchWave + ' 批','link','host') : ''}${githubLine(r.github)}<small>${esc(stamp(r.stamp))} · ${esc(r.host)} · ${esc(r.id)}</small></div>${B(
            'detail:' + r.id,
            status(r) + ic('right', 14),
            'link'
          )}</div>`
      )
      .join('') || '<div class="empty">还没有发布或独立启停记录。</div>',
    B('close', '关闭'),
    null,
    true
  );
}
async function detail(id) {
  const r = await api(taskPath(id)),
    a = S.apps.find((x) => x.id === r.app);
  modal(
    '任务详情 · ' + r.id,
    rows([
      ['应用', r.name + ' · ' + r.env],
      ['任务结果', status(r)],
    ]) + taskResult(r),
    (S.page === 'overview' ? '' : B('history', '返回历史', 'plain', 'back')) +
      (r.status === 'running'
        ? B('task:' + id, '查看进度', 'primary')
        : r.canRestore && a && allowed(a)
        ? B('backup:' + id, '预览恢复历史备份', 'primary', 'history')
        : '') +
      B('close', '关闭'),
    null,
    true
  );
}
async function resolve() {
  const a = current();
  const { tasks } = await api('/api/tasks');
  const r = tasks.find(
    (x) => x.app === a.id && !x.resolved && (x.recovery === 'manual' || x.status === 'interrupted')
  );
  if (!r) throw new Error('没有找到需要核实的记录，请刷新页面。');
  confirmBox(
    '核实现场',
    rows([
      ['应用', a.name],
      ['任务', r.id],
      ['主机', r.host],
      ['目标', r.target],
      ['执行结果', r.detail],
    ]) +
      note(
        '请先确认脚本已退出，核对在线文件、服务和应用状态。记录核实结果会解除写入限制，不会重跑任务。',
        'warn'
      ) +
      field(
        '核实说明 *',
        '<textarea data-key="resolution" rows="4" placeholder="请记录实际状态及处理过程"></textarea>'
      ),
    '确认已核实',
    async () => {
      const note = formValue('resolution');
      if (!note) throw new Error('请填写核实说明。');
      await api('/api/resolve', { task: r.id, note });
      close();
      await refresh();
      go('release', a.id);
    }
  );
}
function control(action) {
  const a = current();
  confirmBox(
    actions[action] + '服务',
    rows([
      ['应用', a.name + ' · ' + a.env],
      ['主机', sourceHost(a.host).name],
      ['目标', a.mode === 'shell' ? a[action + 'Script'] : actor(a)],
    ]) +
      note('此操作将独立' + actions[action] + '服务，可能影响在线业务，不会发布制品。', 'warn') +
      (a.env === '生产'
        ? field('输入应用 ID 以确认 · ' + esc(a.id), input('confirm', '', '请输入 ' + a.id))
        : ''),
    '确认' + actions[action],
    async () => {
      const confirm = formValue('confirm');
      if (a.env === '生产' && confirm !== a.id) throw new Error('请输入正确的生产应用 ID。');
      const r = await api('/api/control', { app: a.id, action, confirm });
      close();
      await track(r);
    },
    action !== 'start'
  );
}
async function cleanVersions(a) {
  const seq = S.pageVersion;
  if (!allowed(a)) throw new Error('已有任务执行中，或此应用未授权发布。');
  const review = await api('/api/versions', { app: a.id });
  if (seq !== S.pageVersion || current()?.id !== a.id) return;
  const info = rows([
    ['应用', a.name + ' · ' + a.env],
    ['目标主机', sourceHost(a.host).name],
    ['版本目录', a.delivery.root + '/releases'],
    ['有效保留数', a.delivery.keep + ' 版，另保护仍被引用的版本'],
    ['本次保护', review.protected.join('、') || '—'],
    ['可清理空间', size(review.items.reduce((total, x) => total + x.bytes, 0))],
  ]);
  if (!review.items.length)
    return modal(
      '清理旧版本',
      info + note('没有可清理的受管版本。', 'good'),
      B('close', '完成', 'primary')
    );
  confirmBox(
    '确认清理 ' + review.items.length + ' 个旧版本',
    info +
      rows(
        review.items.map((x) => ['待移除', x.release + ' · ' + x.version + ' · ' + size(x.bytes)])
      ) +
      note(
        '只删除上面列出的未引用版本目录及其中的独立虚拟环境。共享文件和其他项目保持不变，删除后不可恢复。',
        'warn'
      ) +
      (a.env === '生产'
        ? field('输入生产应用 ID 确认 · ' + esc(a.id), input('confirm', '', a.id))
        : ''),
    '确认清理',
    async () => {
      const confirm = formValue('confirm');
      if (a.env === '生产' && confirm !== a.id) throw new Error('请输入正确的生产应用 ID。');
      const result = await api('/api/versions', { app: a.id, plan: review.plan, confirm });
      close();
      toast('已清理 ' + result.count + ' 个旧版本');
    },
    true
  );
}

export function releaseValue(k, v) {
  if (k === 'stepSource') {
    $('#stepSnapshot').innerHTML = '';
    return;
  }
  if (k === 'appPick') return go('release', v);
  if (k === 'pkg') {
    S.releaseError = '';
    choose(current(), v);
    return render();
  }
  if (k === 'release.version' || k === 'release.image') {
    S[k === 'release.version' ? 'expectedVersion' : 'image'] = v;
    if ($('#error')) $('#error').textContent = '';
    return;
  }
  if (k === 'entry') {
    S.entry = v;
    if (chosen(current())?.github) render();
    return;
  }
  if (k.startsWith('plan.')) {
    S.plan[k.slice(5)] = v;
    $('#error').textContent = '';
    return;
  }
  return false;
}
export async function releaseAction(k, id, param) {
  const a = current();
  switch (k) {
    case 'cleanVersions':
      return cleanVersions(a);
    case 'github':
      if (!a || !['site', 'python'].includes(a.mode) || a.candidate || !allowed(a) || S.uploading)
        throw new Error('请先核对应用权限和任务状态。');
      return openGithub(a, packages(a).find((p) => p.github)?.github,
        (pkg, background) => selectPackage(a, pkg, background));
    case 'localFile':
      $('#file').value = '';
      $('#file').accept =
        a.mode === 'python' ? '.zip,.tar.gz' : a.mode === 'site' ? '.' + a.ext : '.jar';
      return $('#file').click();
    case 'serviceOutput':
      return go('logs', 'output:' + a.id);
    case 'openLogs':
      if (!a.logs.length) return toast('可在「我的应用」的更多操作里关联日志。');
      return go('logs', a.defaultSource || a.logs[0]);
    case 'pkgTab':
      S.releaseError = '';
      S.subtab = id;
      choose(a, packages(a).find((x) => x.published === (id === 'published'))?.id);
      return render();
    case 'backPick':
      return go('release', a.id);
    case 'preview':
      return preview();
    case 'continueCandidate':
      return preview('', {}, 'switch');
    case 'rollback':
      return preview('', {}, 'rollback', id);
    case 'discardCandidate':
      return confirmBox(
        '放弃待发布版本',
        rows([
          ['应用', a.name],
          ['待发布版本', a.candidate.version],
        ]) + note('放弃后不能继续切换这个版本，当前运行版本不变。', 'warn'),
        '确认放弃',
        async () => {
          await api('/api/discard', { app: a.id, candidate: a.candidate.id });
          close();
          await refresh();
          go('release', a.id);
          toast('待发布版本已放弃');
        },
        true
      );
    case 'supply':
      return supply();
    case 'execute':
      return execute();
    case 'probe':
      return probe();
    case 'resolve':
      return resolve();
    case 'history':
      return history();
    case 'detail':
      return detail(id);
    case 'stepLogs':
      return stepLogs(id, Number(param));
    case 'task': {
      close();
      const task = await api(taskPath(id));
      if (S.page !== 'release') {
        S.activeTask = task.id;
        S.followRun = true;
        return go('release', task.app);
      }
      return track(task);
    }
    case 'backup': {
      const page = S.pageVersion, origin = S.backupView;
      const r = await api(taskPath(id));
      if (page !== S.pageVersion || origin !== S.backupView) return;
      if (!r.canRestore) throw new Error('历史备份已不可用，请重新核对。');
      close();
      return go('release', {backup:id, app:r.app});
    }
    case 'previewBackup':
      return preview(id);
    case 'control':
      return control(id);
    default:
      return false;
  }
}
