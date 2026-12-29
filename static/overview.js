import {
  S, B, esc, ic, badge, sourceHost, rows, api, query, go, render, note, env,
  head, mname, hasOutput, serviceLabel, stamp, target, loader, deploymentApps,
} from './common.js';
import { recordOf, joinBlocked } from './adoption.js';
import { missingDocker, publishAccess } from './permissions.js';
import { canRollback } from './rollout.js';

const names = {about:'概览', history:'发布记录', logs:'日志', watches:'监控', settings:'设置'};
const actions = {prepare:'准备新版本', switch:'发布新版', publish:'发布', rollback:'退回上一版',
  snapshot:'备份当前文件', restore:'恢复备份', start:'启动', stop:'停止', restart:'重启'};
const statuses = {success:'成功', failed:'失败', interrupted:'已中断', running:'进行中'};
const history = (tasks) => tasks.map(t =>
  `<div class="historyRow"><div><b>${esc(actions[t.action] || t.action)} · ${esc(t.version || t.pkg || '未记录版本')}</b>
    <small>${esc(stamp(t.stamp))} · ${esc(t.env)} · ${esc(t.host)}</small></div>
    <div class="tools">${badge(statuses[t.status] || '待核实', t.status === 'success' ? 'green' : 'amber')}
    ${B('detail:' + t.id,'详情','link','right')}</div></div>`).join('') || '<p class="empty">还没有发布记录。</p>';

export async function openOverview(target) {
  const page = S.pageVersion;
  const { id, tab = 'about' } = typeof target === 'string' ? { id: target } : target;
  const view = S.overview = {id, tab, tasks:[], services:[], loading:true};
  render(true);
  const [tasks, monitor] = await Promise.allSettled([api('/api/tasks'), api('/api/monitor')]);
  if (page !== S.pageVersion || S.overview !== view) return;
  view.loading = false;
  if (tasks.status === 'fulfilled') view.tasks = tasks.value.tasks.filter(t => t.app === id);
  else view.taskError = tasks.reason.message;
  if (monitor.status === 'fulfilled') view.services = monitor.value.services || [];
  else view.monitorError = monitor.reason.message;
  render();
}
function panel(a, v) {
  const link = recordOf(a.id);
  const related = (S.monitors || []).filter(m => m.appId === a.id);
  const logs = S.sources.filter(s => a.logs.includes(s.id));
  const current = v.probe || v.services.find(x => x.id === a.id && !x.independent);
  const taskList = v.loading ? loader('正在读取记录…') : v.taskError ? note(esc(v.taskError),'warn') :
    history(v.tab === 'about' ? v.tasks.slice(0, 4) : v.tasks);
  if (v.tab === 'history') return '<h2>发布与启停记录</h2>' + taskList;
  if (v.tab === 'logs') return `<div class="between"><h2>日志来源</h2>${B('appLogs:' + a.id,'关联日志','soft','plus')}</div>
    ${hasOutput(a) ? B('log:output:' + a.id, '查看运行输出', 'link', 'terminal') : ''}
    ${logs.map(s => `<div class="historyRow"><div><b>${esc(s.name)}</b><small>${esc(s.path)}</small></div>${B('log:' + s.id,'查看日志','link','right')}</div>`).join('') ||
      note('尚未关联文件日志。可以随时添加，不影响发布。')}`;
  if (v.tab === 'watches') return `<div class="between"><h2>已关联的监控</h2>${B('qMonitor:' + a.id,'添加监控','soft','plus')}</div>
    ${v.monitorError ? note(esc(v.monitorError),'warn') : ''}
    ${related.map(m => {
      const snapshot = v.services.find(s => s.independent && s.id === m.id);
      return `<div class="historyRow"><div><b>${esc(m.name)}</b><small>${esc(!m.enabled ? '已暂停' : !S.monitor ? '系统监控已关闭' : snapshot?.health || '等待采样')}</small></div>
        ${B('qEditMonitor:' + m.id,'编辑','link')}</div>`;
    }).join('') || note('没有单独关联的监控。部署验证仍按应用设置执行。')}
    ${a.monitor ? note('此应用保留了原有的定期检查。') : ''}
    ${B('nav:monitor','查看运维监控','link','right')}`;
  if (v.tab === 'settings') return rows([['应用编号',a.id], ['服务器',sourceHost(a.host).name], ['操作账号',a.account],
      ['部署位置',target(a)],['管理方式',mname(a)],['允许发布',missingDocker(a) ? '缺少 Docker 权限' : a.publish ? S.feature ? '是' : '系统已关闭发布' : '否'],
      ['允许单独启停',a.control && S.manual && !missingDocker(a) ? '是' : '否']]) +
    '<div class="tools">' + B('edit:' + a.id, a.adoption ? '配置应用权限' : '编辑应用', 'soft','edit') +
    (link ? B('adopt:' + a.id,'接入记录','link','history') : '') + '</div>';
  return `<div class="between"><h2>当前情况</h2>${a.mode !== 'site' && a.mode !== 'none' ?
      B('overviewProbe','检查一次','link','reset') : ''}</div>
    ${v.monitorError && !v.probe ? note(esc(v.monitorError),'warn') : ''}
    <div class="statLine">
    ${[['登记的版本', a.current || '暂无记录'], ['实际运行版本',current?.version || '未核实'],
      ['服务状态',a.needs ? '待核实' : a.mode === 'site' ? '静态文件' : current ? serviceLabel(current.state) : '未检查'],
      ['上一个版本',a.previous?.version || '暂无记录']].map(([k,x]) =>
      `<div><small>${k}</small><b>${esc(x)}</b></div>`).join('')}</div>
    <p class="sub">${current ? esc([current.healthText || current.health, current.sampled_at && stamp(current.sampled_at)].filter(Boolean).join(' · ')) :
      '登记的版本来自接管或发布记录。实际运行版本由程序返回。'}</p>
    ${a.needs || joinBlocked(a) ? note('有待核实的操作，请先查看记录。','warn') :
      a.mode !== 'none' ? publishAccess(a) : ''}
    ${a.candidate ? note('新版 ' + esc(a.candidate.version) + ' 已准备好，还未发布。') : ''}
    <div class="between overviewHistory"><h2>最近操作</h2>${B('overviewTab:history','全部记录','link','right')}</div>${taskList}`;
}
export function overviewPage() {
  const v = S.overview, a = deploymentApps().find(x => x.id === v.id);
  if (!a) return note('找不到这个应用。' + B('nav:myApps','返回我的应用','link'), 'warn');
  const record = recordOf(a.id);
  const action = joinBlocked(a) || a.mode === 'none'
    ? B('adopt:' + a.id, '继续接入', 'primary', 'right')
    : B('open:' + a.id, a.candidate && !missingDocker(a) ? '继续发布' : a.mode === 'docker' ? '查看状态' :
        a.publish && S.feature && !a.needs && !missingDocker(a) ? '发布新版' : '发布控制台', 'primary', 'release');
  return `<div class="breadcrumbs">${B('nav:myApps','我的应用','plain','back')}${ic('right',14)}应用详情</div>
    ${head(esc(a.name) + ' ' + env(a), esc(sourceHost(a.host).name + ' · ' + mname(a)),
      action + (a.mode === 'compose' ? B('composeView:app:' + a.id,'项目服务与数据','','cube') : '') + (canRollback(a) && !joinBlocked(a) && !S.activeTask ? B('overviewBack:' + a.id, '退回上一版', '', 'history') : '') +
      B('extra:' + a.id, '更多操作','','more'))}
    <section class="card overview">
      <div class="ovTabs">${Object.entries(names).map(([key,name]) => B('overviewTab:' + key,name,'plain','',
        'aria-pressed="' + (v.tab === key) + '"')).join('')}</div>
      <div class="pad">${panel(a,v)}</div>
    </section>
    ${record && v.tab === 'about' ? B('adopt:' + a.id, '查看接入记录', 'link','history') : ''}`;
}
export async function overviewAction(k, id) {
  if (k === 'overview') return go('overview', id);
  if (S.page !== 'overview') return false;
  const v = S.overview;
  if (k === 'overviewTab' && names[id]) {
    v.tab = id;
    return render();
  }
  if (k === 'overviewBack' && id === v.id) return go('release', {rollback:id});
  if (k === 'overviewProbe') {
    const answer = await api(query('/api/probe',{app:v.id}));
    if (v.tab !== 'about') return;
    if (S.page !== 'overview' || S.overview !== v) return;
    v.probe = answer;
    render();
    return;
  }
  return false;
}
