import {
  $, S, api, badge, B, clone, close, confirmBox, esc, field, head, ic, input,
  loader, note, render, select, stamp, toast, toggle,
} from './common.js';

const endpoint = '/api/alerts';
const current = v => v && S.page === 'alerts' && S.alertView === v && S.role === 'admin';
const quiet = d => d.muted;
const channels = { email: '邮件', webhook: 'Webhook' };
const event = { firing: '发生异常', resolved: '恢复正常', test: '测试通知' };
const delivery = { queued: '等待发送', sending: '发送中', skipped: '未发送', sent: '已发送', failed: '发送失败' };
const button = (action, label, cls = '', icon = '', extra = '') => B('alert:' + action, label, cls, icon, extra);
const when = t => esc(stamp(t));

// Update just the badge. Background checks must not replace forms or dialogs.
let badgeTimer, badgeSeq = 0;
export function updateAlertBadge(unread) {
  S.alertUnread = unread;
  const button = $('nav button[data-act="nav:monitor"]');
  if (!button) return;
  const badge = button.querySelector('.alert-unread') || document.createElement('span');
  if (!badge.parentElement) {
    badge.className = 'alert-unread';
    badge.setAttribute('aria-hidden','true');
    button.append(badge);
  }
  badge.textContent = unread ? (unread > 99 ? '99+' : String(unread)) : '';
  if (unread) button.setAttribute('aria-label','运维监控，' + unread + ' 条告警待确认');
  else button.removeAttribute('aria-label');
}

export function startAlertBadge() {
  clearTimeout(badgeTimer);
  const seq = ++badgeSeq;
  const check = async () => {
    if (S.role !== 'admin' || seq !== badgeSeq) return;
    try {
      if (!document.hidden && (S.page !== 'alerts' || S.alertView?.tab === 'settings')) {
        const result = await api(endpoint + '/summary');
        if (seq === badgeSeq && S.role === 'admin') updateAlertBadge(result.unread);
      }
    } catch {
      // Keep the previous count during a connection interruption.
    } finally {
      if (seq === badgeSeq && S.role === 'admin')
        badgeTimer = setTimeout(check, S.demo?.alerts ? 2000 : 30000);
    }
  };
  badgeTimer = setTimeout(check, S.demo?.alerts ? 2000 : 30000);
}

function acceptData(v, data) {
  v.data = data;
  updateAlertBadge(data.active.filter(row => !row.ackAt).length);
}

export function alertSummary(a) {
  const text = a.problem || (!a.enabled ? '告警未开启' : a.count ?
    `${a.count} 条告警尚未恢复 · ${a.unread} 条待确认` : '暂无未恢复的告警');
  return `<div class="alert-summary ${a.count || a.problem ? 'attention' : ''}">
    <div>${ic('bell')}<b>${esc(text)}</b>${a.names?.length ? '<span>' + esc(a.names.join('、')) + (a.count > a.names.length ? ' 等' : '') + '</span>' : ''}${quiet(a) ? badge('已暂停外发','amber') : ''}</div>
    ${B('nav:alerts','告警与通知','link','next')}</div>`;
}

function schedule(v) {
  clearTimeout(v.timer);
  if (!current(v) || v.tab === 'settings') return;
  v.timer = setTimeout(() => refreshAlerts(v), S.demo?.alerts ? 1200 : 10000);
}

async function refreshAlerts(v, force = false) {
  if (!current(v)) return;
  if (!force && (v.busy || document.hidden || $('#modal').open)) return schedule(v);
  const seq = ++v.seq;
  try {
    const data = await api(endpoint);
    if (!current(v) || v.seq !== seq) return;
    const changed = v.error || JSON.stringify(data) !== JSON.stringify(v.data);
    acceptData(v, data);
    v.error = '';
    if (changed || force) render();
  } catch (e) {
    if (!current(v) || v.seq !== seq) return;
    v.error = e.message;
    render();
  } finally {
    if (v.seq === seq) schedule(v);
  }
}

export async function openAlerts() {
  const v = S.alertView = { tab: 'active', seq: 0 };
  render(true);
  await refreshAlerts(v, true);
  if (current(v) && innerWidth < 781) $('.sideBtn.sel')?.scrollIntoView({ inline: 'nearest', block: 'nearest' });
}

function discard(v, next) {
  if (!v.dirty) return next();
  confirmBox('放弃未保存的告警设置？', '离开后，本次修改不会生效。', '放弃修改', () => {
    close();
    v.dirty = false;
    next();
  }, true);
}

export function leaveAlerts(next) {
  const v = S.alertView;
  if (current(v) && v.dirty) {
    discard(v, next);
    return false;
  }
  clearTimeout(v?.timer);
  S.alertView = null;
  return true;
}

const empty = (icon, title, body, action = '') =>
  `<div class="alert-empty"><div>${ic(icon,24)}</div><h2>${title}</h2><p>${body}</p>${action}</div>`;

function example(d) {
  const failing = S.demo.fault;
  return `<section class="alert-demo"><div><div class="alert-line">${badge('本机演练','blue')}<b>订单 API</b>
    <span class="alert-code">HTTP ${failing ? 503 : 200}</span></div>
    <p>${failing ? '正在模拟异常。出现告警后点「我知道了」，再点「恢复正常」。' : '点「模拟故障」，等几秒就能看到告警。'}每 ${d.interval} 秒检查一次，通知只发到模拟收件箱。</p></div>
    ${failing ? button('recover','恢复正常','primary','reset') : button('fault','模拟故障','primary','bolt')}</section>`;
}

function incident(item) {
  const active = item.status === 'active', resolved = item.status === 'resolved';
  return `<article class="alert-incident ${active ? 'open' : ''}">
    <div class="alert-mark">${ic(active ? 'warn' : resolved ? 'check' : 'close',20)}</div>
    <div><div class="alert-line"><h3>${esc(item.name)}</h3>
      ${active ? badge(item.ackAt ? '已知晓' : '待确认', item.ackAt ? '' : 'amber') : badge(resolved ? '已恢复' : '已结束',resolved ? 'green' : '')}</div>
      <p>${esc(item.reason)}</p>
      <small>${when(item.at)} 触发${item.ackAt ? ' · ' + when(item.ackAt) + ' 已知晓' : ''}
      ${active ? '' : ' · ' + when(item.endAt) + (resolved ? ' 恢复' : ' 结束，监控或规则已改变')}</small></div>
    ${active && !item.ackAt ? button('ack:' + item.id, '我知道了', 'soft','check') : ''}</article>`;
}

function activeList(d) {
  const r = d.settings;
  const count = d.targets.filter(t => !r.excluded.includes(t.key)).length;
  const hasResource = d.resources && (r.cpu || r.memory || r.disk);
  const channelsOn = Object.keys(channels).filter(k => r[k]).map(k => channels[k]);
  if (!r.enabled) return empty('bell','需要异常提醒吗？','先选要关注的服务，再决定是否发邮件。只在这里看告警也可以。',
    button('tab:settings','设置告警','primary','settings'));
  if (!d.monitoring) return empty('pulse','定期监控已关闭','开启定期监控后才能收到新告警。', B('nav:checks','查看监控设置','soft','config'));
  const explain = `连续 ${r.failures} 次异常时提醒，连续 ${r.recoveries} 次正常后标为恢复。`;
  return `<div class="alert-overview"><div class="alert-line">${ic('pulse')}<b>关注 ${count} 个服务${hasResource ? '和本机资源' : ''}</b></div>
    <span>${channelsOn.length ? '站内记录 · ' + channelsOn.join(' · ') : '仅站内记录'}</span></div>
    ${d.active.length ? d.active.map(incident).join('') + `<p class="alert-foot">点「我知道了」只标记已看过。${explain}</p>` :
      count || hasResource ? empty('check','当前没有未恢复的告警',explain) :
      empty('pulse','还没有选中监控项目','可以添加网址、服务或端口，也可以在告警设置里选择已有项目。',
      B('nav:checks','查看监控设置','soft','config'))}`;
}

function deliveryRow(row, d) {
  const key = row.key;
  const name = [...d.active, ...d.history].find(item => item.id === row.incident)?.name || key;
  const color = row.status === 'sent' ? 'green' : row.status === 'failed' ? 'prod' : '';
  return `<article class="alert-delivery"><div>
    <div class="alert-line"><b>${esc(channels[row.channel])} · ${event[row.event]}</b>${badge(delivery[row.status],color)}</div>
    <p>${name ? esc(name) + ' · ' : ''}${esc(row.detail)}</p>
    <small>${when(row.at)}${row.attempts > 1 ? ' · 共尝试 ' + row.attempts + ' 次' : ''}</small></div>
    ${row.retryable && d.channels[row.channel].configured ? button('retry:' + row.id,'重试','','reset') : ''}</article>`;
}

// Only replace this channel's status line, never the draft or the selected inputs.
function testResult(row) {
  if (!row) return '';
  const label = row.status === 'sent' && S.demo?.alerts ? '模拟收件箱已接收' : row.detail;
  return badge(delivery[row.status], row.status === 'sent' ? 'green' : row.status === 'failed' ? 'prod' : '') +
    ' ' + esc(label || '正在发送测试通知…');
}

function showTest(v, row, attempts = 0) {
  if (!current(v) || v.tab !== 'settings') return;
  const key = row.channel;
  v.tests[key] = row;
  const line = $('#alert-test-' + key);
  line.innerHTML = testResult(row);
  if (!['queued','sending'].includes(row.status)) return;
  if (attempts >= 20) {
    line.textContent = '暂时没有收到结果，可稍后在通知记录中核对。';
    return;
  }
  setTimeout(async () => {
    const live = () => current(v) && v.tab === 'settings' && v.tests[key] === row;
    if (!live()) return;
    try {
      const data = await api(endpoint);
      if (live()) showTest(v, data.deliveries.find(d => d.id === row.id) || row, attempts + 1);
    } catch {
      if (live()) showTest(v, row, attempts + 1);
    }
  }, 1200);
}

function rules(v, d) {
  const r = v.draft;
  const times = Array.from({length:10},(_,i) => [i+1,(i+1)+' 次']);
  const metric = (key, label) => field(label + ' 使用率（%）',
    input('alert.' + key,r[key],'0','type="number" min="0" max="100" step="1"'));
  return `<div class="alert-rules">
    <section>${toggle('alert.enabled',r.enabled,'开启告警','只使用定期监控结果，不会重启服务或执行发布。')}
    ${!d.monitoring ? note('定期监控已关闭。请先到「监控设置」开启。','warn') : ''}</section>
    <section><h2>什么时候提醒</h2><p>每 ${d.interval} 秒检查一次。偶尔一次失败，可以先等等看。</p>
    <div class="alert-fields">${field('连续几次异常就提醒',select('alert.failures',times,r.failures))}
    ${field('连续几次正常算恢复',select('alert.recoveries',times,r.recoveries))}</div></section>
    <section><h2>关注哪些服务</h2><p>新启用的监控默认加入。取消勾选只会停止对它的告警。</p>
    ${d.targets.map((t,i) => toggle('alert.target.' + i,!r.excluded.includes(t.key),esc(t.name),
      (t.key.startsWith('app:') ? '应用' : '独立监控') + ' · ' + esc(t.key.split(':')[1]))).join('') || B('nav:checks','去添加监控','link','plus')}</section>
    ${d.resources ? `<section><h2>本机资源</h2><p>填 0 表示不提醒。达到设定值才计入异常，磁盘每 ${d.diskInterval} 秒检查一次。</p>
    <div class="alert-fields">${metric('cpu','CPU')}${metric('memory','内存')}${metric('disk','磁盘')}</div></section>` : ''}
    <section><h2>通知发到哪里</h2>
    <p>告警会保存在这里。需要额外提醒时，再打开邮件或 Webhook。${S.demo?.alerts ? '本机演练只使用模拟收件箱。' : '<a href="/static/guide.html#alerts" target="_blank" rel="noopener">怎么配置？</a>'}</p>
    ${Object.keys(channels).map(k => {
      const c = d.channels[k];
      return `<div class="alert-channel">${c.configured || r[k] ? toggle('alert.'+k,r[k],channels[k],esc(c.hint)) :
        `<div><b>${channels[k]}</b><small>${esc(c.hint)}</small></div>`}
        ${c.configured ? button('test:'+k,'发送测试','','bell') : badge('未配置')}</div>
        <div id="alert-test-${k}" class="alert-test" role="status">${testResult(v.tests[k])}</div>`;
    }).join('')}</section>
    <div class="alert-save">${button('cancel','取消','plain')}${button('save','保存设置','primary','save')}</div>
  </div>`;
}

export function alertPage() {
  const v = S.alertView, d = v.data;
  const actions = (d?.settings.enabled && v.tab !== 'settings' && (d.settings.email || d.settings.webhook || quiet(d)) ?
    button(quiet(d) ? 'mute:0' : 'mute:60',quiet(d) ? '恢复通知' : '暂停通知 1 小时','','clock') : '') + B('nav:monitor','查看监控','','pulse');
  const top = head('告警与通知','服务持续异常时提醒你，恢复后再通知一次。',actions);
  const problem = v.error ? note(esc(v.error) + ' ' + button('refresh','重新加载','link'),'warn') : '';
  if (!d) return top + (problem || loader('正在读取告警…'));
  if (d.problem) return top + note(esc(d.problem),'warn');
  const tabs = {active:'当前告警',history:'告警历史',deliveries:'通知记录',settings:'告警设置'};
  const missing = Object.keys(channels).filter(k => d.settings[k] && !d.channels[k].configured);
  const body = v.tab === 'active' ? activeList(d) :
    v.tab === 'history' ? (d.history.length ? '<p class="alert-foot">保留最近 100 条。关闭监控或修改目标时，告警会结束。</p>' + d.history.map(incident).join('') : empty('history','还没有告警历史','恢复或结束的告警会移到这里。')) :
    v.tab === 'deliveries' ? (d.deliveries.length ? '<p class="alert-foot">' + (S.demo?.alerts ? '本机演练，已发送表示模拟收件箱已接收。' : '保留最近 200 条。已发送表示通知服务已接收，请到收件端确认。') + '</p>' + d.deliveries.map(row => deliveryRow(row,d)).join('') : empty('bell','暂无通知记录','启用邮件或 Webhook 后，可以在这里查看发送结果。')) : rules(v,d);
  return top + `<div class="alerts">${problem}
    ${quiet(d) ? note('自动通知已暂停至 ' + when(d.mutedUntil) + '。站内仍会记录，暂停期间的消息不会补发。','warn') : ''}
    ${missing.length && d.settings.enabled ? note(missing.map(k=>channels[k]).join('、') + ' 配置不完整，请检查服务器设置。','warn') : ''}
    ${S.demo?.alerts && v.tab === 'active' && d.monitoring && d.settings.enabled && d.targets.some(t => t.key === 'monitor:orders' && !d.settings.excluded.includes(t.key)) ? example(d) : ''}
    <section class="card alert-panel"><div class="alert-tabs">${Object.entries(tabs).map(([key,label]) =>
      button('tab:' + key,label + (key === 'active' && d.active.length ? `<span>${d.active.length}</span>` : ''),'plain','','aria-pressed="' + (v.tab === key) + '"')).join('')}</div>
    ${body}</section></div>`;
}

export function alertValue(key, value) {
  const v = S.alertView;
  if (!current(v) || !v.draft) return;
  const r = v.draft;
  if (key.startsWith('target.')) {
    const id = v.data.targets[Number(key.split('.')[1])].key;
    r.excluded = r.excluded.filter(k => k !== id);
    if (!value) r.excluded.push(id);
  } else r[key] = typeof value === 'boolean' || value === '' ? value : Number(value);
  v.dirty = JSON.stringify(r) !== JSON.stringify(v.data.settings);
}

function tab(v, key) {
  v.seq++;
  v.tab = key;
  v.tests = {};
  v.draft = key === 'settings' ? clone(v.data.settings) : null;
  v.dirty = false;
  render();
  schedule(v);
}

async function submit(v, body, message, destination) {
  if (!current(v) || v.busy) return;
  v.seq++;
  v.busy = true;
  try {
    const data = await api(endpoint,body);
    if (!current(v)) return;
    close();
    if (body.action === 'test' && v.dirty) {
      showTest(v, data.deliveries[0]);
      return;
    }
    acceptData(v, data);
    if (destination) tab(v,destination);
    else render();
    toast(message);
  } finally {
    v.busy = false;
    schedule(v);
  }
}

export async function alertAction(action, id) {
  const v = S.alertView;
  if (!current(v) || v.busy) return;
  if (action === 'refresh') return refreshAlerts(v, true);
  const d = v.data, rev = d.rev;
  if (action === 'tab' || action === 'cancel') {
    const dest = id || 'active';
    if (v.tab !== dest) discard(v, () => tab(v,dest));
    return;
  }
  if (action === 'fault' || action === 'recover') {
    S.demo = await api('/api/demo/alerts',{fault:action === 'fault'});
    if (current(v)) render();
    return;
  }
  if (action === 'ack') return submit(v,{action,id},'已标记为知晓，监控会继续检查');
  if (action === 'save') {
    const settings = v.draft;
    if (['cpu','memory','disk'].some(k => !Number.isInteger(settings[k]) || settings[k] < 0 || settings[k] > 100))
      throw new Error('资源使用率请填 0 到 100 的整数，填 0 表示不提醒。');
    const save = () => submit(v,{action,rev,settings},'告警设置已保存','active');
    const ends = d.active.some(x => {
      const key = x.key.split(':')[0];
      return !settings.enabled || settings.excluded.includes(x.key) ||
        (['cpu','memory','disk'].includes(key) && settings[key] !== d.settings[key]);
    });
    if (ends)
      return confirmBox('结束受影响的告警？','停用后，相关告警会移入历史，不发送恢复通知。','保存设置',save);
    return save();
  }
  if (action === 'mute') {
    const minutes = Number(id);
    return submit(v,{action,rev,minutes},minutes ? '已暂停自动通知，站内继续记录' : '已恢复自动通知');
  }
  if (action === 'test' || action === 'retry') {
    const test = action === 'test';
    const text = test ? '发送测试通知' : '重试发送';
    const detail = S.demo?.alerts ? '消息只送到本机模拟收件箱。' : test ?
      '将通过 ' + channels[id] + ' 向服务器上配置的收件人发送一条测试消息。即使没有开启自动通知，也会立即发送。' :
      '请先确认对方没有收到，避免重复提醒。';
    return confirmBox(text + '？',detail,text,() =>
      submit(v,test ? {action,rev,channel:id} : {action,rev,id},'已加入发送队列，请在通知记录查看结果',v.dirty ? null : 'deliveries'));
  }
}
