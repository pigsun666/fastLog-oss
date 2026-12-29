// Only the server chooses the members of a confirmed wave. Leaving does not start the next.
import {
  S, api, refresh, render, go, B, prim, ic, esc, head, badge, env, note, field, input,
  select, close, confirmBox, loader, formValue, sourceHost, mname, staged, current,
  deploymentApps, target, stamp, toast, diffBlock,
} from './common.js';
import { joinBlocked } from './adoption.js';
import { missingDocker } from './permissions.js';

const base = '/api/batches';
const states = {
  waiting:'等你确认', running:'正在更新', stopped:'已结束', failed:'遇到问题',
  success:'全部完成', interrupted:'执行中断',
};
const stateTag = (s) => badge(states[s], s === 'success' ? 'green' :
  ['failed','interrupted','waiting'].includes(s) ? 'amber' : s === 'running' ? 'blue' : '');
const active = (v) => S.batch === v && S.page === 'batches' && S.role === 'admin';
const find = (id) => deploymentApps().find(a => a.id === id);
const count = (r) => r.targets.filter(t => t.status === 'success').length;
const wave = (index, size) => index ? 2 + Math.floor((index - 1) / size) : 1;
const hostText = (h) => h.name + (h.transport === 'ssh' ? ' · ' + h.ip : '');
const nameOf = (a) => a.name + ' · ' + a.id;
const status = (t) => ({
  success:'已更新', pending:'未开始', running:'更新中', interrupted:'待核实',
  failed:t.recovery === 'restored' ? '失败，已恢复' : t.recovery === 'unchanged' ? '失败，未切换' : '失败，待核实',
})[t.status];

export async function openBatches(id) {
  const v = S.batch = { page:'loading', size:2, origin:current()?.id, message:'' };
  render(true);
  try {
    if (id === 'new') {
      const a = current(), pkg = staged(a) ? a.candidate : S.pkgs[a.id]?.find(p => p.id === S.pkg);
      if (!pkg) throw new Error('请先选好发布包或准备新版。');
      Object.assign(v,{ page:'select', app:a, pkg, ids:[a.id], entry:S.entry || '', rev:S.rev });
    } else if (id) return await loadRecord(v,id);
    else {
      const result = await api(base);
      v.history = result.batches;
      v.page = 'history';
    }
  } catch (e) {
    v.message = e.message;
  }
  if (active(v)) render();
}

function eligibility(a, v) {
  if (a.mode !== v.app.mode || (a.mode === 'site' && a.ext !== v.app.ext)) return '发布方式不同';
  if (a.env !== v.app.env) return '环境不同';
  if (a.needs || joinBlocked(a)) return '需先核实应用';
  if (!a.publish || missingDocker(a)) return '尚未允许发布';
  if (staged(a)) {
    if (!a.candidate || a.candidate.expires * 1000 <= Date.now()) return '需先准备新版';
    if (a.candidate.version !== v.pkg.version || a.candidate.sha !== v.pkg.sha) return '准备的版本或内容不同';
    if (a.mode === 'python' && a.delivery.project_dir !== v.app.delivery.project_dir) return '代码目录不同';
    if (a.mode === 'compose' && (a.runtime.service !== v.app.runtime.service ||
        a.delivery.repository !== v.app.delivery.repository || a.delivery.platform !== v.app.delivery.platform))
      return '服务、镜像仓库或平台不同';
  }
  if (a.mode === 'site' && a.rootMode === 'fixed' && a.entry !== v.entry) return '网站入口不同';
  return '';
}

function choice(a,v,reason='') {
  const index = v.ids.indexOf(a.id), selected = index !== -1;
  const sub = hostText(sourceHost(a.host)) + ' · ' + (a.current || '当前版本未知');
  return `<label class="batchChoice ${selected ? 'picked' : ''} ${reason ? 'blocked' : ''}">
    ${index === 0 ? ic('host',19) : `<input type="checkbox" data-key="batch.pick.${esc(a.id)}"
       aria-label="选择 ${esc(nameOf(a))}" ${selected ? 'checked' : ''}
       ${reason || (!selected && v.ids.length >= 12) ? 'disabled' : ''}>`}
    <span class="batchText"><b>${esc(a.name)} <small>${esc(a.id)}</small></b>
    <span>${esc(sub)}</span><code>${esc(target(a))}</code></span>
    ${reason ? badge(reason,'amber') : selected ? badge(index ? '第 ' + wave(index,v.size) + ' 批' : '先更新','green') : ''}
  </label>`;
}

function selection(v) {
  const a = v.app, others = deploymentApps().filter(b => b.id !== a.id);
  const available = others.filter(b => !eligibility(b,v));
  const blocked = others.filter(b => eligibility(b,v));
  const chosen = v.ids.map((id,i)=>({name:find(id).name, wave:wave(i,v.size)}));
  return `<div class="batchGrid"><section class="card">
    <div class="bar"><h2>先更新这个目标</h2>${env(a)}</div>
    ${choice(a,v)}
    <div class="bar"><div><h2>再更新哪些目标？</h2><p>按勾选顺序逐个更新，最多选 12 个，含首个目标。</p></div></div>
    ${available.map(b=>choice(b,v)).join('') || `<div class="batchHelp"><p>还没有其他可选目标。请在配置中心把同一项目在另一台服务器上的部署单独登记为应用，选择相同的环境和发布方式。</p>
      ${B('nav:hosts','管理服务器','link','host')}${B('nav:deploy','部署应用','link','plus')}</div>`}
    ${blocked.length ? `<details class="batchMore"><summary>为什么有 ${blocked.length} 个目标不能选？</summary>${blocked.map(b=>choice(b,v,eligibility(b,v))).join('')}</details>` : ''}
  </section>
  <aside class="card batchSide"><h2>更新安排</h2>
    ${artifact(v.pkg.version,staged(a) ? '各目标已准备的版本' : v.pkg.name,v.pkg.sha)}
    ${field('从第二批起，每批最多',select('batch.size',[1,2,3,4,5].map(n=>[n,n+' 个目标']),v.size))}
    ${schedule(chosen)}
    <p>每批完成后都会停下来等你确认。某个目标失败，后面的都不会更新。</p>
    ${prim('batchPreview','预览分批更新',v.ids.length < 2 ? 'disabled' : '')}
    <small>预览只检查，不会更新。</small>
  </aside></div>`;
}

function artifact(version,name,sha) {
  return `<div class="batchArtifact"><span>要发布的版本</span><strong>${esc(version)}</strong>
    <span>${esc(name)}</span><details><summary>查看文件校验值</summary><code>${esc(sha)}</code></details></div>`;
}
function schedule(items) {
  return `<ol class="batchSteps">${[...new Set(items.map(t=>t.wave))].map(n=>
    `<li><b>第 ${n} 批</b><span>${items.filter(t=>t.wave===n).map(t=>esc(t.name)).join('、')}</span></li>`).join('')}</ol>`;
}
function reviewDetails(t) {
  if (!t.checks) return '';
  const c = t.changes, changes = c && !Array.isArray(c) ?
    `<p>新增 ${c.added} 项 · 替换 ${c.replaced} 项 · 移除 ${c.removed} 项 · 保留 ${c.preserved} 项</p>` :
    c?.length ? `<p>${c.length} 项变化</p>` : '';
  return `${changes}<details class="batchChecks"><summary>检查结果${t.warnings?.length ? ' · ' + t.warnings.length + ' 条提醒' : ''}</summary>${diffBlock(t)}</details>`;
}

function targetRow(t,r,preview) {
  const pending = t.status === 'pending', now = t.wave === r.wave && pending;
  const ok = t.status === 'success';
  const label = preview && pending ? now ? '本次更新' : '稍后确认' : status(t);
  const host = t.hostId === 'local' ? t.host : t.host + ' · ' + t.address;
  const old = t.priorVersion || (t.first ? '首次发布' : '原版本未知');
  const actions = !preview && t.task ? B('detail:'+t.task, '任务详情','link') +
    (r.status !== 'running' && t.canRestore ? B('backup:'+t.task,'预览恢复','link','history') :
     r.status !== 'running' && t.canRollback ? B('batchRollback:'+t.app,'预览退回','link','history') : '') : '';
  return `<div class="batchRow ${now && preview ? 'nextRow' : ''}">
    <div class="batchRowHead"><h3>${esc(t.name)} <small>${esc(t.app)}</small></h3>
    ${badge(label,ok ? 'green' : !pending && t.status !== 'running' ? 'amber' : now || t.status === 'running' ? 'blue' : '')}</div>
    <p>${esc(host)} · ${esc(old)} ${ok || preview && pending ? ' → '+esc(r.version) : ''}</p>
    <code>${esc(t.target)}${t.unit ? ' · '+esc(t.unit) : ''}</code>
    ${preview ? reviewDetails(t) : ''}
    ${!preview && t.laterTask ? '<p>此后有其他操作，当前情况请看应用详情。</p>' : ''}
    ${!preview && t.detail ? `<p class="${!pending && !ok && t.status !== 'running' ? 'attention' : ''}">${esc(t.detail)}</p>` : ''}
    ${actions ? `<div class="tools">${actions}</div>` : ''}
  </div>`;
}
function record(v) {
  const r = v.plan || v.record, preview = !!v.plan, running = !preview && r.status === 'running';
  const group = r.targets.filter(t=>t.wave===r.wave);
  const n = count(r);
  const ask = r.wave === 1 ? '只更新第一个目标' : '确认更新第 ' + r.wave + ' 批';
  const pending = r.targets.filter(t=>t.wave >= r.wave && t.status === 'pending');
  const unverified = pending.some(t=>t.probe !== 'http');
  const title = preview ? '请核对第 ' + r.wave + ' 批' :
    running ? '正在更新第 ' + r.wave + ' 批' : states[r.status];
  const advice = preview ? '本次只更新以下 ' + group.length + ' 个目标，按顺序逐个执行。' : r.detail;
  return `<div class="batchGrid"><section class="card">
    <div class="bar"><h2>${preview ? '更新顺序' : '各目标的结果'}</h2>${env(r)}</div>
    <div class="batchMeter"><div>${r.targets.map(t=>`<i class="${t.status} ${t.status==='pending' && preview && t.wave===r.wave?'selected':''}"></i>`).join('')}</div>
      <span>${preview ? '共 ' + r.targets.length + ' 个目标' : '已更新 ' + n + ' / ' + r.targets.length}</span></div>
    ${r.targets.map((t,i)=>`${r.targets[i-1]?.wave !== t.wave ? `<div class="batchBand">第 ${t.wave} 批</div>` : ''}${targetRow(t,r,preview)}`).join('')}
    </section><aside class="card batchSide">
    <h2>${esc(title)}</h2>
    ${artifact(r.version,r.mode === 'python' ? '已准备的 Python 版本' : r.name,r.sha)}
    ${r.entry ? `<p>网站入口 <code>${r.entry === '.' ? '发布包的最外层' : esc(r.entry)}</code></p>` : ''}
    <p role="status">${esc(advice)}</p>
    ${preview ? `<b>${group.map(t=>esc(t.name)).join('、')}</b>
      ${unverified ? note('有目标未检查网页或接口。更新后请打开网站或服务，确认能正常使用。','warn') : ''}
      ${r.mode === 'site' ? `<p>已有网页会先备份，再替换目录。请核对每个站点的保留文件。</p>` :
        `<p>切换时服务可能短暂停止。数据库和共享文件不会一起回退。</p>`}
      ${r.confirm ? field('输入本批应用 ID 确认', input('batch.confirm', '', '请按下方内容输入'),esc(r.confirm)) : ''}
      ${B('batchExecute',ask,'primary','release')}
      ${B('batchBack','取消预览','plain','back')}
      <small>本次确认有效至 ${esc(stamp(r.expires))}</small>` :
      `${r.status === 'waiting' ? prim('batchNext','预览下一批') : ''}
       ${running ? B('batchRefresh','刷新进度','','reset') : ''}
       ${(running || r.status === 'waiting') && !r.stopRequested ?
          B('batchStop',running ? '当前目标完成后停止' : '结束本次更新','plain') : ''}
       ${!running && r.status !== 'waiting' ? B('batchHistory','返回分批记录','','history') : ''}
       <small>${running ? '离开页面不会取消本批。' : '可在发布控制台的「分批记录」中重新查看。'}</small>`}
    </aside></div>`;
}
function history(v) {
  return `<section class="card"><div class="bar"><h2>分批记录</h2>${B('batchHistory','刷新','plain','reset')}</div>
   ${v.history.map(r=>`<div class="batchHistory"><div><h3>${esc(r.targets[0].name)} · ${esc(r.version)} ${env(r)}</h3>
    <p>${esc(stamp(r.stamp))} · 已更新 ${count(r)} / ${r.targets.length} 个目标</p></div>
    ${stateTag(r.status)}${B('batchDetail:'+r.id,r.status === 'waiting' ? '查看并继续':'查看详情','link','right')}</div>`).join('') ||
    `<div class="empty">还没有分批记录。选择一个应用和发布包，或准备好新版，再点「分批更新」。</div>`}
   </section>`;
}
export function batchPage() {
  const v = S.batch;
  const desc = v.page === 'select' ? mname(v.app) + ' · ' + (staged(v.app) ?
    '各目标先单独准备相同版本，再分批切换。' : '使用同一个发布包，按各自的设置更新。') :
    '先更新一个目标，确认效果后再继续。';
  const actions = B('open:'+(v.origin || ''),'返回发布控制台','','back') +
    (v.page !== 'history' ? B('batchHistory','分批记录','','history') : '');
  return `<main class="workspace batches">${head('分批更新',esc(desc),actions)}
    ${v.message ? note(esc(v.message),'danger') : ''}
    ${v.loading ? loader(v.loading) : v.page === 'select' ? selection(v) :
      v.page === 'history' ? history(v) : v.page === 'record' ? record(v) : v.message ? '' : loader('正在读取分批记录…')}
    <div id="error" class="error" role="alert"></div></main>`;
}

async function loadRecord(v,id,result) {
  const seq = v.seq = (v.seq || 0)+1;
  try {
    const r = result || await api(base+'/'+encodeURIComponent(id));
    if (!active(v) || v.seq !== seq) return;
    if (r.status !== 'running') await refresh();
    if (!active(v) || v.seq !== seq) return;
    Object.assign(v,{page:'record', record:r, plan:null, loading:'',message:''});
    if (r.status === 'running') {
      setTimeout(()=>{if (active(v) && seq===v.seq) loadRecord(v,id);},1100);
    }
    render();
  } catch (e) {
    if (!active(v) || seq!==v.seq) return;
    v.loading = '';
    v.message = e.message + ' 请从分批记录重新查看。';
    render();
  }
}
async function review(v,next) {
  const body = next ? {batch:v.record.id,rev:S.rev} :
    {apps:v.ids,size:v.size,rev:v.rev,...(staged(v.app)
      ? {candidates:Object.fromEntries(v.ids.map(id=>[id,find(id)?.candidate?.id]))}
      : {package:v.pkg.id,entry:v.app.mode === 'site' ? v.entry : ''})};
  v.loading = '正在逐个检查目标和版本，尚未更新…';
  v.message = '';
  render(true);
  try {
    v.plan = await api(base+'/preview',body);
    v.page = 'record';
  } catch (e) { v.message = e.message; }
  v.loading = '';
  if (active(v)) render(true);
}
export function batchValue(k,value) {
  const v = S.batch;
  if (!v || !k.startsWith('batch.')) return false;
  if (k === 'batch.confirm') return;
  if (k === 'batch.size') v.size = Number(value);
  if (k.startsWith('batch.pick.')) {
    const id = k.slice('batch.pick.'.length);
    v.ids = v.ids.filter(x=>x!==id);
    if (value) v.ids.push(id);
  }
  render();
}
export async function batchAction(k,id) {
  if (k === 'newBatch') return go('batches','new');
  if (k === 'batchHistory') return go('batches');
  if (k === 'batchDetail') return go('batches',id);
  const v = S.batch;
  if (!v || !active(v)) return false;
  if (k === 'batchPreview' || k === 'batchNext') return review(v,k==='batchNext');
  if (k === 'batchBack') {
    v.plan = null;
    v.page = v.record ? 'record' : 'select';
    v.message = '';
    return render(true);
  }
  if (k === 'batchExecute') {
    const r = await api(base+'/execute',{plan:v.plan.plan,confirm:formValue('batch.confirm')});
    if (active(v)) {
      v.loading = '正在读取执行进度…';
      render(true);
      return loadRecord(v,r.id,r);
    }
    return toast('已确认本批，请在分批记录中查看结果。');
  }
  if (k === 'batchRefresh') return loadRecord(v,v.record.id);
  if (k === 'batchRollback') {
    const t = v.record.targets.find(t=>t.app===id);
    return go('release',{rollback:id,fromTask:t.task});
  }
  if (k === 'batchStop') {
    const key = v.record.id;
    return confirmBox('结束这次分批更新？',
      note('正在执行的目标会完成本次操作。已更新的目标保留现状，剩下的不会再更新。需要恢复时，可逐个操作。','warn'),
      '确认结束',async()=>{
        const r = await api(base+'/stop',{batch:key});
        close();
        if (active(v)) return loadRecord(v,key,r);
      },true);
  }
  return false;
}
