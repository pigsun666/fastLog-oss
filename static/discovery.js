// A project hint never authorizes a deployment. The user picks a type and
// the existing quick setup still verifies the location and the running app.
import { S, B, esc, head, field, select, input, toggle, badge, sourceHost, ic, note,
  api, go, render, refresh, confirmBox, rows, close, loader, toast } from './common.js';
import { fromInventory } from './quick.js';

const kinds = {python:'Python', compose:'Docker Compose', site:'静态网页', java:'Java', script:'启动脚本'};
const hosts = () => S.hosts.filter(h => ['Linux', 'macOS'].includes(h.os));
function fresh(h) {
  const o = S.onboarding;
  const same = h?.id === o.host && h?.accounts.includes(o.account);
  return {host:h?.id, account:same ? o.account : h?.accounts[0],
    directory:same ? o.sourceRoot : '', services:false, filter:''};
}
export function initInventory(id) {
  if (id?.resume) {
    const v = S.inventory;
    if (v?.results && v.revision === S.rev && inScope(v, S.onboarding)) return;
    id = v?.host;
  }
  const list = hosts();
  S.inventory = fresh(list.find(h => h.id === (id || S.onboarding.host)) || list[0]);
}
function project(p, index) {
  const action = p.kind === 'script' ? badge('仅查看') :
    B('useProject:' + index, '核对并接入','soft','right');
  return `<article class="projectHint">
    <div class="between"><h3>${esc(p.name)} ${badge(kinds[p.kind],'blue')}</h3>${action}</div>
    <p class="projectPath">${ic('folder',15)} ${esc(p.directory)}</p>
    <div class="tools">${p.entry ? badge(p.entry) : ''}${p.hints.map(h => badge(h)).join('')}</div>
    ${p.units.map(u => `<p>${esc(u.unit)} · ${u.scope === 'user' ? '用户服务' : '系统服务'} ${badge(u.active ? '服务已启动' : '未确认运行',u.active ? 'green' : '')}</p>`).join('')}
    <p class="sub">${esc(p.note)}</p></article>`;
}
function results(v) {
  if (v.busy) return loader('正在核对文件夹…');
  if (!v.results) return '';
  const r = v.results;
  const filters = [['', '全部类型'], ...Object.entries(kinds).filter(([k]) => r.projects.some(p => p.kind === k))];
  return `<section class="card pad inventoryResults"><div class="between">
    <h2>找到 ${r.projects.length} 条线索</h2><div class="tools"><small>已查看 ${r.scanned} 个文件夹</small>
    ${r.projects.length ? select('inv.filter',filters,v.filter,'aria-label="筛选项目类型"') : ''}</div></div>
    ${r.warnings.map(w => note(esc(w),'warn')).join('')}
    ${r.projects.map((p,i) => !v.filter || v.filter === p.kind ? project(p,i) : '').join('') ||
      note('没有找到熟悉的入口。请选更具体的文件夹，或手动选择项目类型。')}
    ${B('scene:existing','手动选择项目类型','link','back')}</section>`;
}
export function inventoryPage() {
  const v = S.inventory, h = sourceHost(v.host), lock = v.busy ? 'disabled' : '';
  const title = head('查找已有项目','先找到项目文件，再决定接入哪个。查找不会执行项目代码、启动容器或创建应用。');
  if (!h.id) return title + note('请先登记一台 Linux 服务器。' + B('addHost','添加服务器','link'));
  return `<div class="breadcrumbs">${B('nav:hosts','服务器与账号','plain','back')}${ic('right',14)}查找已有项目</div>
    ${title}<section class="card pad inventoryForm"><fieldset ${lock}>
    <div class="fields">${field('服务器',select('inv.host',hosts().map(x => [x.id,x.name]),v.host))}
    ${field('账号',select('inv.account',h.accounts,v.account))}</div>
    ${field('从哪个文件夹开始查找？',input('inv.directory',v.directory,'例如 /srv/projects'),
      '检查当前文件夹和下一层子文件夹，最多 48 个。只读取项目文件名和常见入口的部分内容。')}
    ${h.os === 'Linux' ? toggle('inv.services',v.services,'也核对 Linux 服务',
      '查询系统和本账号已加载的服务，仅展示工作目录相同的结果。目录相同仍需本人核对。') : ''}
    <div class="tools">${B('searchProjects',v.results ? '重新查找' : '开始查找','primary','search',lock)}
    ${B('onboarding','查看当前授权','link','shield',lock)}</div>
    </fieldset></section><div id="inventoryResults" aria-live="polite">${results(v)}</div>`;
}
function inScope(q,o) {
  return o.host === q.host && o.account === q.account && o.sourceRoot &&
    (q.directory === o.sourceRoot || q.directory.startsWith(o.sourceRoot + '/'));
}
function live(v) { return S.page === 'inventory' && S.inventory === v; }
async function search(v) {
  if (v.busy) return;
  v.directory = v.directory.trim();
  if (!/^\/[^/]+\/[^/]+/.test(v.directory) || v.directory.split('/').some(s => ['.','..'].includes(s)))
    throw new Error('请填写独立的完整文件夹路径，例如 /srv/projects。');
  const rev = S.rev, {host, account, directory, services} = v;
  const request = {host,account,directory,services};
  const lookup = async (revision) => {
    if (!live(v) || v.busy) return;
    v.busy = true;
    v.filter = '';
    v.results = null;
    render();
    try {
      const res = await api('/api/discovery',{...request,rev:revision});
      if (live(v) && S.rev === revision) {
        v.results = res;
        v.revision = revision;
      }
    } finally {
      v.busy = false;
      if (live(v)) render();
    }
  };
  if (inScope(request,S.onboarding)) return lookup(rev);
  const prev = S.onboarding;
  return confirmBox('允许查看这些项目文件？', rows([
    ['服务器和账号',sourceHost(host).name + ' / ' + account],['允许查看',directory + ' 及子目录'],
    ...(prev.sourceRoot ? [['将替换的范围',sourceHost(prev.host).name + ' / ' + prev.sourceRoot]] : []),
  ]) + note(prev.sourceRoot ?
    '将替换之前的接入范围，清空版本存放目录设置，并关闭该范围的试运行和接管权限。不会删除文件或停服。' :
    '保存这一范围，只允许查看。试运行、接管、发布都需要另外授权。','warn'),
    '允许查看并查找', async () => {
      if (!live(v) || rev !== S.rev) throw new Error('配置已改变，请重新核对。');
      const applied = await api('/api/onboarding',{host,account,sourceRoot:directory,
        managedRoot:'',trial:false,adopt:false,rev});
      close();
      await refresh();
      if (applied.rev !== S.rev) throw new Error('配置已变化，请重新查找。');
      await lookup(applied.rev);
    });
}
export function inventoryAction(k,id) {
  if (k === 'inventory') return go('inventory',id);
  if (S.page !== 'inventory') return false;
  const v = S.inventory;
  if (k === 'searchProjects') return search(v);
  if (k === 'useProject') {
    const p = v.results?.projects[Number(id)];
    if (!p || v.revision !== S.rev || !inScope(v,S.onboarding)) return toast('请重新查找后再选择。');
    if (p.kind !== 'script') return fromInventory(p, v);
    return;
  }
  return false;
}
export function inventoryValue(k,val) {
  if (!k.startsWith('inv.') || S.page !== 'inventory') return false;
  const v = S.inventory;
  if (v.busy) return;
  const key = k.slice(4);
  if (key === 'host') {
    initInventory(val);
    return render();
  }
  v[key] = val;
  if (key !== 'filter') v.results = null;
  if (key === 'account') v.directory = '';
  if (key === 'directory') document.querySelector('#inventoryResults').replaceChildren();
  else render();
}
