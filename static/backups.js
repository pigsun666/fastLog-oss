import { maintenancePage, maintenanceAction } from './maintenance.js';
import {
  S, B, api, badge, cancel, close, deploymentApps, diffBlock, env, esc, field,
  formValue, go, head, ic, input, loader, modal, note, refresh, render, rows,
  select, size, sourceHost, stamp, target,
} from './common.js';
import { canRollback } from './rollout.js';

const CONFIG = '/api/config-backups';
const FILES = '/api/file-backups';
const supported = a => a && ['site','win','systemd'].includes(a.mode);
const active = v => S.page === 'backups' && S.backupView === v;
const apps = () => deploymentApps().filter(a => a.mode !== 'none');
const current = v => apps().find(a => a.id === v.app);
const selected = (k, label, on) => B('backupTab:' + k, label, 'plain', '', 'aria-pressed="' + on + '"');
const confirmField = phrase => field('输入「' + esc(phrase) + '」确认', input('backup.confirm', '', phrase));
const notice = v => v.message ? note(esc(v.message), 'good') : '';
const keep = v => `保留 ${v.days} 天，至少留 ${v.keep} 份有效备份。到期后由你确认清理。`;

export async function openBackups(id, tab = id ? 'files' : 'config', message = '') {
  const v = S.backupView = {
    tab, app:id || apps().find(supported)?.id || apps()[0]?.id || '',
    loading:true, items:[], message, rev:S.rev, days:S.settings.backup_days, keep:Math.max(2,S.settings.keep),
  };
  render(true);
  try {
    if (tab === 'instance') {
      v.instance = await api('/api/maintenance');
      v.guide = 'upgrade';
      if (S.demo?.maintenance) v.drill = await api('/api/demo/upgrade');
    } else if (tab === 'config') {
      Object.assign(v, await api(CONFIG));
    } else if (supported(current(v))) {
      const data = await api('/api/tasks');
      v.items = data.tasks.filter(t => t.app === v.app && t.backup && !t.backupRemoved);
    }
  } catch (e) {
    v.error = e.message;
  } finally {
    v.loading = false;
    if (active(v)) render();
  }
}

function configRow(r) {
  const c = r.counts;
  const title = r.valid ? stamp(r.stamp) : '无法核对 · ' + r.id;
  const text = r.valid ? `${c.apps} 个应用 · ${c.hosts} 台远程服务器 · ${c.sources} 个日志来源 · ${c.monitors} 项监控` : '';
  return `<article class="backupRow">
    <div><b>${esc(title)}</b> ${badge(r.reason, !r.valid ? 'amber' : r.same ? 'green' : '')}
    <p>${text}</p><small>${esc(r.why)}${r.valid ? ' · ' + size(r.bytes) : ''}</small></div>
    <div>${!r.valid ? badge('已跳过','amber') : r.same ? badge('与当前相同','green') :
      B('configRestore:' + r.id, '预览恢复', '', 'history')}</div></article>`;
}

function configList(v) {
  return `<div class="backupLead">
    <div><h2>控制台的设置和登记清单</h2><p class="sub">保存应用、远程服务器、日志来源、监控和系统设置。恢复时会先备份当前配置。</p></div>
    ${B('saveConfigBackup', '备份当前配置', 'primary', 'save')}</div>
    ${note('保存在当前 FastLog 实例内。不含登录口令、私钥、接入档案、检查策略、日志内容和业务文件。')}
    ${notice(v)}
    ${listHeader(v, true)}
    ${v.items.map(configRow).join('') || empty('还没有配置备份', '改设置前，点「备份当前配置」留一份。')}`;
}
function listHeader(v, config) {
  return `<div class="backupListHead"><div><h3>备份记录 · ${v.items.length} 份</h3>
    <small>${keep(v)}</small></div>
    ${v.items.length && (config || canWrite(current(v))) ?
      B('backupClean','预览清理','link','trash') : ''}</div>`;
}
function empty(title, help) {
  return `<div class="backupEmpty">${ic('save',24)}<b>${title}</b><span>${help}</span></div>`;
}
function canWrite(a) {
  return S.feature && a?.publish && !a.needs && !S.activeTask && !S.pending;
}
function fileRow(a, t) {
  const title = {publish:'发布前', restore:'恢复前', snapshot:'手动备份'}[t.action] || '历史记录';
  const info = t.backupFiles ? `${t.backupFiles} 个文件 · ${size(t.backupBytes)}` : '大小未记录';
  const why = !t.backupSha ? '没有已核对的校验值，需人工处理' : '任务未成功、目标已变更或文件不可用';
  return `<article class="backupRow">
    <div><b>${esc(stamp(t.stamp))}</b> ${badge(title)}
    <p>${esc(t.priorVersion || '当时未登记版本')} · ${info}</p>
    ${t.canRestore ? '' : '<small class="attention">' + why + '</small>'}
    <details><summary>备份位置与校验值</summary><code>${esc(t.backup)}</code>
    <code>${esc(t.backupSha || '未记录')}</code></details></div>
    <div>${t.canRestore && canWrite(a) ? B('backup:' + t.id, '预览恢复', '', 'history') : ''}</div>
    </article>`;
}
function fileList(v) {
  const a = current(v);
  if (!a) return empty('还没有可备份的应用', '登记应用后，回到这里查看支持的恢复方式。') +
    B('nav:deploy','部署应用','soft','next');
  const selector = field('选择应用', select('backup.app', apps().map(t => [t.id, t.name + ' · ' + t.env]), v.app));
  const title = `<div class="backupPick">${selector}<div>${env(a)} ${esc(sourceHost(a.host).name)}</div></div>`;
  if (!supported(a)) {
    const text = a.mode === 'python' ? 'Python 使用已准备好的版本目录。退回会切换程序和依赖，保留共享数据。' :
      a.mode === 'compose' ? 'Compose 使用历史镜像。退回只切换选定服务，不回退挂载的数据。' :
      a.mode === 'shell' ? '这个应用由已有脚本负责备份和恢复。请联系脚本维护人核对。' :
        '这个应用没有可由 FastLog 恢复的文件。';
    return title + note(text) + rows([['当前登记版本',a.current || '尚未登记'],['上一个版本',a.previous?.version || '暂无可退回版本']]) +
      '<div class="tools">' + B('open:' + a.id, '去发布控制台', 'soft', 'release') +
      (canRollback(a) && canWrite(a) ? B('backupRollback:' + a.id, '预览退回上一版', '', 'history') : '') + '</div>';
  }
  const locked = !S.feature ? '系统暂未开启业务发布。' : !a.publish ? '应用暂未授权发布。' :
    a.needs ? '请先核实上一次任务。' : S.activeTask ? '请等待当前任务完成。' : '';
  return title + `<div class="backupLead">
    <div><h2>${a.mode === 'site' ? '整个网页目录' : '在线 JAR 文件'}</h2>
    <code>${esc(target(a))}</code><p class="sub">手动备份不会停服。已有文件在发布和恢复前都会另存一份，副本放在原位置旁边。</p></div>
    ${canWrite(a) ? B('fileSnapshot','备份当前文件','primary','save') : ''}</div>
    ${locked ? note(locked + '备份文件、恢复和清理都需要发布权限。' + B('open:' + a.id,'查看应用','link','right'),'warn') : ''}
    ${notice(v)}${listHeader(v, false)}
    ${v.items.map(t => fileRow(a,t)).join('') || empty('还没有文件备份', '已有文件可以手动备份。首次建站前没有旧文件。')}
    <p class="sub">列表来自任务记录，预览时会核对实际文件。不包括数据库和外部存储。</p>`;
}

export function backupPage() {
  const v = S.backupView;
  return head('备份与恢复', '选择要保护的内容。恢复前可以先看哪些地方会变。',
    B('reloadBackups','刷新','','reset')) +
    `<section class="card backupCenter"><div class="ovTabs">
    ${selected('config','控制台配置',v.tab === 'config')}${selected('files','应用文件',v.tab === 'files')}
    ${S.instanceMaintenance ? selected('instance','整个控制台',v.tab === 'instance') : ''}</div>
    <div class="pad">${v.loading ? loader('正在读取备份记录…') :
      v.error ? note(esc(v.error),'warn') : v.tab === 'instance' ? maintenancePage(v) :
        v.tab === 'config' ? configList(v) : fileList(v)}</div></section>`;
}

function submit(v, route, action, extra = {}) {
  if (!active(v) || v.rev !== S.rev) throw new Error('设置已变化，请刷新后再操作。');
  return api(route, {rev:v.rev, action, ...extra});
}
async function reload(v, message = '') {
  if (await refresh() && active(v)) {
    S.settingsDraft = null;
    return openBackups(v.app, v.tab, message);
  }
}
function proof(phrase) {
  if (formValue('backup.confirm') !== phrase) throw new Error('请输入「' + phrase + '」确认。');
  return phrase;
}
async function previewConfig(v, id) {
  const row = v.items.find(r => r.id === id);
  const q = await submit(v, CONFIG, 'preview', {id});
  if (!active(v)) return;
  modal('预览恢复控制台配置',
    rows([['备份时间',stamp(row.stamp)],['确认有效至',stamp(q.expires)]]) +
    '<h3>以下设置将发生变化</h3><ul class="backupChanges">' +
    q.changes.map(t => '<li>' + esc(t) + '</li>').join('') + '</ul>' + diffBlock(q) +
    note('只替换控制台设置和登记清单。不会删除或恢复服务器上的业务文件。') +
    confirmField('恢复配置'), cancel + B('accept','确认恢复配置','primary'), async () => {
      await submit(v, CONFIG, 'restore', {plan:q.plan, confirm:proof('恢复配置')});
      close();
      await reload(v,'已恢复配置。恢复前的设置已自动备份，如需撤回，请预览那份备份。');
    }, true);
}

async function previewFile(v) {
  const a = current(v);
  const q = await submit(v,'/api/preview','snapshot',{app:a.id});
  if (!active(v)) return;
  modal('备份当前文件',rows([
    ['应用', a.name + ' · ' + a.env],['服务器',sourceHost(a.host).name],
    ['备份内容', q.target],['确认有效至',stamp(q.expires)],
  ]) + note('副本保存在同一台服务器上。不停服务，不改变当前版本。') +
    (a.env === '生产' ? confirmField(a.id) : ''),cancel + B('accept','确认备份','primary'), async () => {
      const task = await api('/api/execute',{plan:q.id,confirm:a.env === '生产' ? proof(a.id) : ''});
      if (!active(v)) return;
      close();
      S.followRun = true;
      S.activeTask = task.id;
      go('release',a.id);
    });
}
async function previewCleanup(v) {
  const files = v.tab === 'files', a = current(v);
  const phrase = files && a.env === '生产' ? a.id : '清理备份';
  const route = files ? FILES : CONFIG, extra = files ? {app:a.id} : {};
  const q = await submit(v,route,'cleanup_preview',extra);
  if (!active(v)) return;
  const review = r => `<li>${esc(stamp(r.stamp))} · ${size(r.bytes)} · ${esc(r.path || r.reason)}
    <small>${esc(r.why || r.id)}</small></li>`;
  const held = q.retained?.length ? `<details><summary>保留的备份 · ${q.retained.length} 份</summary>
    <ul class="backupChanges">${q.retained.map(review).join('')}</ul></details>` : '';
  modal('预览清理' + (files ? '应用文件备份' : '配置备份'),
    note(esc(files ? a.name + ' · ' + a.env + ' · ' + sourceHost(a.host).name : '当前 FastLog 控制台') + '。' + keep(v)) +
    (q.items.length ? note('将删除下列 ' + q.items.length + ' 份备份，删除后不可恢复。','warn') +
    '<ul class="backupChanges">' + q.items.map(review).join('') + '</ul>' + held + confirmField(phrase) :
    '<p>没有可清理的备份。</p>' + held),
    q.items.length ? cancel + B('accept','确认清理','red') : B('close','关闭'), async () => {
      const r = await submit(v,route,'cleanup',{...extra, plan:q.plan, confirm:proof(phrase)});
      close();
      await reload(v, '已清理 ' + r.count + ' 份备份。');
    },true);
}
export function backupAction(k,id) {
  if (k === 'fileCenter') return go('backups',id);
  const v = S.backupView;
  if (!v || !active(v)) return false;
  switch (k) {
    case 'maintenanceGuide':
    case 'copyMaintenance':
    case 'drill': return maintenanceAction(v,k,id);
    case 'backupTab': return openBackups(v.app,id);
    case 'reloadBackups': return reload(v);
    case 'saveConfigBackup': return submit(v, CONFIG, 'create').then(() =>
      active(v) && openBackups(v.app,v.tab,'已备份当前配置。'));
    case 'configRestore': return previewConfig(v,id);
    case 'fileSnapshot': return previewFile(v);
    case 'backupClean': return previewCleanup(v);
    case 'backupRollback': return go('release',{rollback:id});
    default: return false;
  }
}
export function backupValue(k,val) {
  if (S.page !== 'backups' || !k.startsWith('backup.')) return false;
  if (k === 'backup.app') return openBackups(val,'files');
}
