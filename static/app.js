import {
  $,
  ic,
  esc,
  B,
  field,
  note,
  close,
  mainTabs,
  deploymentApps,
  settings,
  S,
  admin,
  localLabel,
  accept,
  api,
  refresh,
  invoke,
  go,
} from './common.js';
import {
  appRows,
  configuration,
  configAction,
  configValue,
  wizard,
  applications,
  discardWizard,
} from './config.js';
import { release, releaseAction, releaseValue, loadRelease, railList, addPkg } from './releases.js';
import {
  workspace,
  workspaceAction,
  workspaceValue,
  loadWorkspace,
  leaveWorkspace,
} from './workspace.js';
import {
  activeJoin, resumeJoin, openJoin, leaveJoin, joinPage, joinAction, joinValue,
} from './adoption.js';
import { quickAction, quickPage, quickValue, deploymentPage } from './quick.js';

import { overviewAction, openOverview, overviewPage } from './overview.js';
import { reviewGrant } from './permissions.js';

import { inventoryAction, inventoryPage, inventoryValue, initInventory } from './discovery.js';

import { caddyAction, caddyPage, caddyValue, initCaddy } from './caddy.js';
import { backupAction, backupPage, backupValue, openBackups } from './backups.js';
import { openBatches, batchPage, batchAction, batchValue } from './batches.js';
import { alertAction, alertPage, alertValue, openAlerts, leaveAlerts, startAlertBadge, updateAlertBadge } from './alerts.js';
import { composeAction } from './compose-view.js';

function top() {
  const focus = S.page === 'batches' ? 'release' : ['logs', 'monitor', 'release'].includes(S.page) ? S.page : 'apps';
  return `<header><div class="brand"><i>${ic('logo', 23)}</i>FastLog <span>OSS</span></div>
 <nav>${mainTabs
   .filter(([k]) => admin() || k === 'logs' || k === 'monitor')
   .map(([k, n, i]) => B('nav:' + k, n, 'topTab ' + (k === focus ? 'sel' : ''), i))
   .join('')}</nav>
 <div class="topTools">${
   activeJoin() ? B('adopt:' + activeJoin().id, '接入进行中', 'soft', 'clock') :
   S.activeTask ? B('task:' + S.activeTask, '任务进行中', 'soft', 'clock') : ''
 }<span>${admin() ? '管理员' : '只读访问'}</span><span class="vline"></span>${B(
    'logout',
    '退出',
    'plain'
  )}</div></header>`;
}
function side() {
  return `<aside class="sidebar"><div class="sTitle">配置中心</div><div class="sideItems">${settings
    .filter(([k]) => k !== 'backups' || S.backupCenter)
    .filter(([k]) => k !== 'alerts' || S.alertCenter)
    .map(([k, t, i]) =>
      B(
        'nav:' + k,
        t + (k === 'myApps' ? '<small>' + deploymentApps().length + '</small>' : ''),
        'sideBtn ' + ((S.page === 'deploy' ? 'apps' : S.page === 'overview' ? 'myApps' : ['inventory','caddy'].includes(S.page) ? 'hosts' : S.page) === k ? 'sel' : ''),
        i
      )
    )
    .join('')}</div>
 <div class="sideEnd"><div class="instance">${ic(
   'host',
   19
 )}<div><b>${localLabel()}</b><small>FastLog · v${esc(S.version)}</small></div></div>${B(
    'nav:system',
    `<span class="dot ${S.feature ? '' : 'off'}"></span>业务发布已${S.feature ? '开启' : '关闭'}${ic(
      'right',
      14
    )}`,
    'sideStatus'
  )}</div></aside>`;
}
function show(move = false) {
  if (!S.role) return;
  let p = S.page;
  const banner =
    (S.pending
      ? note(
          '检测到配置文件已更改。当前仍使用已生效的配置。 ' + B('external', '查看更改', 'link'),
          'warn'
        )
      : '') + (S.restart ? note('监听地址或端口已修改，重启 FastLog 后生效。', 'warn') : '');
  let html =
    p === 'quick'
      ? quickPage()
      : p === 'adopt'
      ? joinPage()
      : p === 'wizard'
      ? wizard()
      : p === 'batches'
      ? batchPage()
      : p === 'release'
      ? release()
      : ['logs', 'monitor'].includes(p)
      ? workspace()
      : `<div class="layout">${side()}<main class="content">${banner}${
          p === 'alerts' ? alertPage() : p === 'backups' ? backupPage() : p === 'caddy' ? caddyPage() : p === 'inventory' ? inventoryPage() : p === 'overview' ? overviewPage() : p === 'deploy' ? deploymentPage() : ['apps', 'myApps'].includes(p) ? applications() : configuration()
        }<div class="error" id="error" role="alert"></div></main></div>`;
  $('#app').innerHTML = top() + html;
  if (admin() && S.alertCenter) updateAlertBadge(S.alertUnread);
  document.title =
    (p === 'adopt'
      ? '接入已有项目'
      : p === 'wizard'
      ? S.w.editing
        ? '编辑应用'
        : '新建应用'
      : p === 'batches' ? '分批更新' : p === 'caddy' ? '查看 Caddy 域名'
      : p === 'inventory' ? '查找已有项目'
      : p === 'overview' ? '应用详情'
      : p === 'deploy' ? '部署应用'
      : p === 'quick' ? ({publish:'接入已有项目',logs:'接入日志',status:'添加监控'})[S.quick.goal]
      : mainTabs.concat(settings).find((t) => t[0] === p)?.[1] || '应用') + ' · FastLog OSS';
  if (move) window.scrollTo(0, 0);
}
async function navigate(page, id) {
  if (!admin() && !['logs', 'monitor'].includes(page)) return;
  if (S.w) return discardWizard(() => go(page, id));
  if (S.page === 'adopt' && !leaveJoin(() => go(page, id))) return;
  if (!leaveAlerts(() => go(page, id))) return;
  leaveWorkspace();
  close();
  S.pageVersion++;
  if (page !== 'quick') S.quick = null;
  S.page = page;
  if (page === 'deploy') S.scene = id || '';
  S.search = '';
  S.filter = '全部环境';
  S.statusFilter = 'all';
  S.subtab = 'pending';
  if (page === 'alerts') return openAlerts();
  if (page === 'batches') return openBatches(id);
  S.batch = null;
  if (page === 'adopt') return openJoin(id);
  if (page === 'caddy') initCaddy(id);
  else S.caddy = null;
  if (page === 'backups') return id?.instance ? openBackups(null,'instance') : openBackups(id);
  S.backupView = null;
  if (page === 'inventory') initInventory(id);
  if (page === 'overview') return openOverview(id);
  if (page === 'release') {
    const rollback = id?.rollback, backup = id?.backup, fromTask = id?.fromTask;
    if (rollback || backup) id = rollback || id.app;
    if (id && deploymentApps().some((a) => a.id === id)) S.active = id;
    S.pkg = '';
    S.plan = null;
    S.view = 'loading';
    S.releaseError = '';
    S.run = null;
    show(true);
    const seq = S.pageVersion;
    await loadRelease();
    if ((rollback || backup) && seq === S.pageVersion && S.view === 'pick' && S.active === id && !S.releaseError)
      return backup ? releaseAction('previewBackup', backup) : releaseAction('rollback', fromTask);
    return;
  }
  if (page === 'logs' || page === 'monitor') return loadWorkspace(id);
  if (page === 'system' || page === 'checks') S.settingsDraft = null;
  show(true);
  if (window.innerWidth < 781)
    $('.sideBtn.sel')?.scrollIntoView({ inline: 'nearest', block: 'nearest' });
}
function login(s) {
  $('#app').innerHTML = `<main class="signin"><div class="card"><div class="brand"><i>${ic(
    'logo',
    23
  )}</i>FastLog <span>OSS</span></div><h1>登录控制台</h1><p class="sub">${esc(
    { mac: 'macOS', win: 'Windows', docker: 'Docker', linux: 'Linux' }[s.runtime]
  )} · v${esc(s.version)}</p>
 ${
   s.configured
     ? `<form id="entry">${field(
         '访问口令',
         '<input type="password" autocomplete="current-password" id="token" placeholder="输入管理员或只读口令" required>'
       )}<button class="btn primary">登录${ic('next')}</button></form>`
     : note('请在服务端设置 FASTLOG_OSS_ADMIN_TOKEN 后重启 FastLog。', 'warn') +
       B('reload', '重新连接', 'soft', 'reset')
 }
 <div class="error" id="error" role="alert"></div></div></main>`;
  $('#token')?.focus();
  $('#entry')?.addEventListener('submit', (e) => {
    e.preventDefault();
    const b = $('#entry button');
    b.disabled = true;
    invoke(async () => {
      const s = await api('/api/login', { token: $('#token').value });
      $('#token').value = '';
      await connect(s);
    }).finally(() => (b.disabled = false));
  });
}
async function connect(s) {
  try {
    if (!s) s = await api('/api/session');
    if (!s.role) return login(s);
    S.role = s.role;
    if (await refresh()) {
      if (admin() && S.alertCenter) startAlertBadge();
      if (admin() && S.demo?.maintenance) return go('backups',{instance:true});
      const onboarding = admin() && resumeJoin();
      S.followRun = !!S.activeTask && !activeJoin();
      if (onboarding && !S.followRun) return go('adopt', onboarding);
      if (admin() && !S.activeTask && S.demo?.spec && !S.apps.length && !S.adoptions?.length)
        return go('adopt');
      go(admin() && S.activeTask ? 'release' : admin() && !S.sources.length ? 'apps' : 'logs');
    }
  } catch (e) {
    $('#app').innerHTML = `<main class="signin"><div class="card"><h1>连接未完成</h1>${note(
      esc(e.message),
      'warn'
    )}${B('reload', '重新连接', 'soft', 'reset')}</div></main>`;
  }
}
async function act(k, id, param) {
  if (k === 'reload') return location.reload();
  if (!S.role) return;
  if (k === 'accept') return accept();
  if (k === 'close') return close();
  if (k === 'logout') {
    await api('/api/logout', {});
    location.reload();
    return;
  }
  if (k === 'nav') return go(id);
  if (k === 'log') return go('logs', id === 'output' && param ? 'output:' + param : id);
  if (k === 'open') return go('release', id);
  if (admin()) {
    if (k === 'alert') return alertAction(id, param);
    if ((await composeAction(k, id, param)) !== false) return;
    if (k === 'grant') return reviewGrant(id, param);
    if ((await batchAction(k, id)) !== false) return;
    if ((await backupAction(k, id)) !== false) return;
    if ((await caddyAction(k, id)) !== false) return;
    if ((await inventoryAction(k, id)) !== false) return;
    if ((await overviewAction(k, id)) !== false) return;
    if ((await quickAction(k, id, param)) !== false) return;
    if ((await joinAction(k, id, param)) !== false) return;
    if ((await configAction(k, id, param)) !== false) return;
    if ((await releaseAction(k, id, param)) !== false) return;
  }
  return workspaceAction(k, id, param);
}
function change(el) {
  const k = el.dataset.key;
  if (!k) return;
  const v = el.type === 'checkbox' ? el.checked : el.value;
  if (k === 'search' || k === 'envfilter' || k === 'statusFilter') {
    if (k === 'search') S.search = v;
    else if (k === 'statusFilter') S.statusFilter = v;
    else S.filter = v;
    if ($('#railList')) $('#railList').innerHTML = railList();
    if ($('#appRows')) $('#appRows').innerHTML = appRows();
    return;
  }
  if (admin()) {
    if (k.startsWith('alert.')) return alertValue(k.slice(6),v);
    if (batchValue(k,v) !== false) return;
    if (backupValue(k,v) !== false) return;
    if (caddyValue(k,v) !== false) return;
    if (inventoryValue(k,v) !== false) return;
    if (quickValue(k, v) !== false) return;
    if (joinValue(k, v) !== false) return;
    if (configValue(k, v, el) !== false) return;
    if (releaseValue(k, v, el) !== false) return;
  }
  return workspaceValue(k, v, el);
}
document.addEventListener('click', (event) => {
  const b = event.target.closest('button[data-act]');
  if (!b || b.disabled) return;
  b.disabled = true;
  invoke(() => act(...b.dataset.act.split(':'))).finally(() => (b.disabled = false));
});
document.addEventListener('input', (e) => {
  if (e.target.matches('input:not([type=checkbox],[type=radio],[type=file]),textarea'))
    invoke(() => change(e.target));
});
document.addEventListener('change', (e) => {
  if (e.target.matches('select,input[type=checkbox],input[type=radio],input[type=file][data-key]'))
    invoke(() => change(e.target));
});
$('#file').addEventListener('change', (e) => invoke(() => addPkg(e.target.files[0])));
document.addEventListener('dragover', (event) => {
  if (event.target.closest('#drop')) event.preventDefault();
});
document.addEventListener('drop', (event) => {
  if (event.target.closest('#drop')) {
    event.preventDefault();
    invoke(() => addPkg(event.dataTransfer.files[0]));
  }
});
window.addEventListener('fastlog:go', (e) => invoke(() => navigate(e.detail.page, e.detail.id)));
window.addEventListener('fastlog:render', (e) => show(e.detail));
window.addEventListener('fastlog:login', () => location.reload());
connect();
