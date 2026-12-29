import { $, S, B, esc, rows, note, badge, modal, loader, api, query, serviceLabel } from './common.js';

const captions = {volume:'数据卷', bind:'主机文件', tmpfs:'内存', other:'其他挂载'};
const messages = (values, tone = 'warn') => values.map(x => note(esc(x), tone)).join('');
const state = s => badge(s === 'missing' ? '未找到容器' : serviceLabel(s), s === 'running' ? 'green' : 'amber');
const show = (list) => list.join('、') || '无';
let view;

function serviceRow(s, target, index) {
  const heading = s.name === target ? badge('本次目标','blue') : '';
  const mounts = s.mounts.map(m => [m.origin + ' · ' + captions[m.type],
    (m.source || '未提供来源') + ' → ' + (m.target || '路径未显示') + (m.readOnly ? '（只读）' : '（可写）')]);
  return `<details class="composeMember" ${s.name === target ? 'open' : ''}>
    <summary><span><b>${esc(s.name)}</b> ${heading}</span><span>${state(s.state)} ${s.replicas} 个容器</span>
      <small>${esc(s.image || s.declared || '镜像待核对')} · ${esc(s.kind)}${s.mounts.length ? ' · 有挂载' : ''}</small>
    </summary>
    ${messages(s.warnings)}
    ${rows([['需要这些服务',show(s.dependsOn)],['这些服务依赖它',show(s.usedBy)],
      ['项目文件中的镜像',s.declared || '未提供'],['实际镜像',s.image || '请逐个核对容器'],
      ...(s.imageId ? [['镜像编号',s.imageId]] : []),...mounts])}
    ${s.containers.map((c,j) => `<div class="historyRow"><div><b>${esc(c.id)}</b> ${state(c.state)}
      ${s.replicas > 1 ? '<small>' + esc([c.image,c.imageId].filter(Boolean).join(' · ')) + '</small>' : ''}</div>
      ${B('memberLog:' + index + ':' + j,'查看日志','link','terminal')}</div>`).join('')}
    </details>`;
}
function members(v) {
  const d = v.data, impact = d.impact;
  modal('项目服务 · ' + d.project,
    `<div class="composeView">${rows([['只更新',d.target],['不会一起重建',show(impact.unchanged)]])}
      ${messages(impact.blockers,'danger')}
      ${messages(impact.warnings,'')}
      <h3>全部服务 · ${d.services.length}</h3>
      <p class="sub">类型按名称和镜像推测。请展开核对实际镜像、依赖和数据位置。这里只能查看。</p>
      ${d.services.map((s,i) => serviceRow(s,d.target,i)).join('')}</div>`,
    B('close','关闭') + B('composeRefresh','重新检查','primary','reset'),null,true);
  if (v.index !== undefined) {
    const el = $('#modal').querySelectorAll('.composeMember')[v.index];
    if (el) { el.open = true; el.scrollIntoView({block:'nearest'}); }
  }
}
async function read(v, op) {
  const isLog = op === 'logs';
  const service = v.data?.services[v.index], container = service?.containers[v.member];
  if (isLog && !container) throw new Error('容器已变化，请重新检查。');
  const args = isLog ? {...v.scope, service:service.name, container:container.id,
    tail:200, since:3600} : v.scope;
  const title = isLog ? '容器日志 · ' + service.name + ' / ' + container.id : '项目服务与数据';
  const buttons = isLog ? B('memberReturn','返回服务列表','plain','back') +
    B('memberLog:' + v.index + ':' + v.member,'刷新日志','soft','reset') : B('close','关闭');
  modal(title,loader('正在核对容器归属与配置…'),B('close','取消'),null,true);
  const section = $('#modal .modalB');
  const active = () => view === v && $('#modal').open && section.isConnected && S.pageVersion === v.page;
  try {
    const data = await api(query('/api/compose/' + op,args));
    if (!active()) return;
    if (S.rev !== v.rev) throw new Error('授权或配置已变化，请关闭后重新检查。');
    if (isLog) {
      modal(title,'<p class="sub">最近 1 小时，最多 200 行。分享前请核对敏感内容。</p>' +
        '<pre class="memberLog">' + esc(data.text || '此时间段没有日志') + '</pre>',buttons,null,true);
    } else {
      v.data = data;
      members(v);
    }
  } catch (e) {
    if (active()) modal(title,note(esc(e.message),'warn'),buttons,null,true);
  }
}
export function composeAction(k,id,param) {
  if (k === 'composeView') {
    if (!['app','record'].includes(id)) return false;
    view = {scope:{[id]:param},page:S.pageVersion,rev:S.rev};
    return read(view,'details');
  }
  if (!view || view.page !== S.pageVersion || !$('#modal').open) return false;
  if (k === 'composeRefresh') return read(view,'details');
  if (k === 'memberReturn') return members(view);
  if (k === 'memberLog') {
    view.index = Number(id);
    view.member = Number(param);
    return read(view,'logs');
  }
  return false;
}
