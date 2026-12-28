import {
  $, S, B, esc, field, input, select, note, rows, badge, toast, modal, close,
  cancel, formValue, loader, size, stamp, query, api, sourceHost, managed, staged, render,
} from './common.js';

// Saved independently of the application document. Older instances use the original defaults.
const policy = () => S.policy || { checks: 3, interval: 2 };
const duration = (p) => (p.checks - 1) * p.interval;
export const minimumTimeout = (p = policy()) => Math.max(5, duration(p) + 1);
export function policyText(p = policy()) {
  return '连续 ' + p.checks + ' 次，间隔 ' + p.interval + ' 秒，最短验证时间 ' + duration(p) + ' 秒';
}
export function policyCard() {
  return `<section class="card pad policyCard"><div class="between">
    <h2>发布健康检查</h2>${B('editPolicy', '调整策略', '', 'edit')}
    </div>${rows([
      ['实例策略', policyText()],
      ['应用超时', '按应用配置，至少 ' + minimumTimeout() + ' 秒'],
      ['适用范围', 'Python 与 Compose 的正式切换、失败恢复和主动回退'],
    ])}${note('HTTP 检查失败或业务版本不符时重新计数。策略单独保存在实例中，调整后需重新预检。')}</section>`;
}
function policyPreview() {
  const p = { checks: Number(formValue('policy.checks')), interval: Number(formValue('policy.interval')) };
  const valid = Number.isInteger(p.checks) && p.checks >= 1 && p.checks <= 10 &&
    Number.isInteger(p.interval) && p.interval >= 1 && p.interval <= 30;
  const short = S.apps.filter((a) => staged(a) && a.publish && +a.timeout < minimumTimeout(p));
  const preview = $('#policyPreview');
  preview.innerHTML = valid
    ? rows([
        ['调整后', policyText(p)],
        ['最短超时', minimumTimeout(p) + ' 秒'],
      ]) + (short.length
        ? note('请先调高这些应用的等待超时。' +
            short.map((a) => esc(a.name) + '（' + esc(a.timeout) + ' 秒）').join('、'), 'warn')
        : note('保存后对本实例的 Python 和 Compose 发布生效，不影响监控采样。'))
    : note('请输入整数。连续次数为 1–10 次，间隔为 1–30 秒。', 'warn');
  const ok = valid && !short.length;
  $('#modal [data-act=accept]').disabled = !ok;
  return ok ? p : null;
}
function editPolicy() {
  const p = policy(), rev = S.rev;
  modal(
    '调整发布健康检查',
    `<div class="fields">
      ${field('连续通过次数', input('policy.checks', p.checks, '', 'type="number" min="1" max="10"'), '1–10 次')}
      ${field('两次检查间隔', input('policy.interval', p.interval, '', 'type="number" min="1" max="30"'), '1–30 秒')}
    </div><div id="policyPreview" aria-live="polite"></div>`,
    cancel + B('accept', '保存实例策略', 'primary', 'check'),
    async () => {
      const next = policyPreview();
      if (!next) return;
      $('#modal [data-act=accept]').disabled = true;
      const el = $('#policyPreview');
      const result = await api('/api/policy', { rev, ...next });
      if (S.rev === rev) {
        S.policy = result.policy;
        S.rev = result.rev;
        S.plan = null;
      }
      if (el.isConnected && $('#modal').open) close();
      if (S.page === 'system') render();
      toast('发布健康检查策略已保存');
    }
  );
  policyPreview();
}

// Diagnostics are advisory. Never reuse a report across a configuration revision.
const reports = new Map();
let selected, diagnosticRevision;
function diagnosticKey(s) {
  return JSON.stringify([S.rev, s.host, s.account, s.app]);
}
function diagnosis(s) {
  const h = sourceHost(s.host);
  const apps = S.apps.filter((a) => a.host === s.host && a.account === s.account);
  const snapshot = reports.get(diagnosticKey(s));
  const options = [['', '主机默认工具'], ...apps.map((a) => [a.id, a.name + ' · ' + a.id])];
  return `<div class="fields">
    ${field('目标主机', select('diag.host', S.hosts.map((v) => [v.id, v.name + ' · ' + v.os]), h.id))}
    ${field('操作账号', select('diag.account', h.accounts, s.account))}
  </div>${field('检测范围', select('diag.app', options, s.app),
    '选择已登记应用时，使用该应用的工具路径和运行配置。')}
  ${note('仅检查所选账号的能力，不安装工具或启动业务。某项未通过时，仍可单独接入文件日志。')}
  <div id="diagnosticReport" aria-live="polite">${snapshot ? diagnosticReport(snapshot) :
    '<p class="evidenceHint">此范围尚无检测记录。</p>'}</div>`;
}
const ability = {
  ok: ['已验证', 'green'], missing: ['缺少条件', 'amber'],
  denied: ['未授权', 'amber'], unknown: ['尚未验证', ''],
};
function diagnosticReport(r) {
  const expired = Date.parse(r.expiresAt) <= Date.now();
  return `<div class="between evidenceTime"><small>检测于 ${esc(stamp(r.checkedAt))}</small>
    <span id="diagnosticExpiry">${expired ? badge('结果已过期，请复检', 'amber') :
      '建议在 ' + esc(stamp(r.expiresAt)) + ' 前复检'}</span></div>
    <div class="evidenceList">${r.items.map((i) =>
      `<div><div><b>${esc(i.name)}</b><p>${esc(i.detail)}</p>
      ${i.advice ? '<small>' + esc(i.advice) + '</small>' : ''}</div>
      ${badge(...(ability[i.status] || ability.unknown))}</div>`).join('')}</div>`;
}
function showDiagnostics(s) {
  if (diagnosticRevision !== S.rev) {
    reports.clear();
    diagnosticRevision = S.rev;
  }
  selected = s;
  const last = reports.get(diagnosticKey(s));
  modal(
    '检测环境', diagnosis(s),
    B('close', '关闭') + B('diagnose', last ? '重新检测' : '开始检测', 'primary', 'reset'),
    null, true
  );
  if (last) checkExpiry(last);
}
function checkExpiry(report) {
  const mark = $('#diagnosticExpiry');
  const ms = Date.parse(report.expiresAt) - Date.now();
  if (ms > 0 && ms < 2147483000) setTimeout(() => {
    if (mark?.isConnected) mark.innerHTML = badge('结果已过期，请复检', 'amber');
  }, ms + 10);
}
async function diagnose() {
  const s = selected, out = $('#diagnosticReport'), key = diagnosticKey(s);
  out.innerHTML = loader('正在核对工具、运行权限及日志能力…');
  reports.delete(key);
  try {
    const r = await api('/api/diagnostics', { ...s, app: s.app || undefined });
    if (key !== diagnosticKey(s)) {
      if (out.isConnected) out.innerHTML = note('配置已变化，请重新检测。', 'warn');
      return;
    }
    reports.set(key, r);
    if (!out.isConnected || !$('#modal').open) return;
    out.innerHTML = diagnosticReport(r);
    $('#modal [data-act=diagnose]').lastChild.textContent = '重新检测';
    checkExpiry(r);
  } catch (e) {
    if (out.isConnected) out.innerHTML = note(esc(e.message), 'warn');
  }
}

const resourceKinds = {
  package: '制品', work: '临时文件', output: '任务输出', backup: '备份',
  release: '版本目录', wheel: 'wheel 缓存', image: '容器镜像', layer: '镜像层', unknown: '未识别',
};
const storageState = {
  protected: ['受保护', 'green'], eligible: ['可回收', 'blue'],
  listed: ['仅列出', ''], unknown: ['归属未知', 'amber'],
};
const amount = (n) => n == null ? '未知' : size(n);
function storageReport(r) {
  return `<div class="evidenceTime">统计于 ${esc(stamp(r.checkedAt))}</div>
    ${rows([
      ['已知占用', amount(r.bytes)],
      ['控制台可回收', amount(r.reclaimable)],
      ['未知大小', r.unknown + ' 项，不计入已知占用'],
    ])}
    ${note('可回收量按控制台清理规则计算。旧版本请在发布控制台单独预览。镜像和归属不明的资源只列出。')}
    <div class="evidenceList">${r.items.map((i) =>
      `<div><div><b>${esc(i.name)}</b><p>${esc([resourceKinds[i.kind] || i.kind, i.app].filter(Boolean).join(' · '))}</p>
        <small>${esc(i.reason)}</small></div><div class="evidenceAmount">
        ${badge(...(storageState[i.status] || storageState.unknown))}
        <b>${esc(amount(i.bytes))}</b></div></div>`
    ).join('') || '<p class="empty">未找到可列出的资源。</p>'}</div>`;
}
async function storage(app = '') {
  const options = [['', '控制台制品、临时文件、备份与输出'],
    ...S.apps.filter(managed).map((a) => [a.id, '控制台 + ' + a.name + ' · ' + a.id])];
  modal(
    '资源占用',
    field('统计范围', select('storage.app', options, app)) +
      '<div id="storageReport" aria-live="polite">' + loader('正在核对占用与保护原因…') + '</div>',
    B('close', '关闭') + B('refreshStorage', '刷新统计', 'primary', 'reset'),
    null, true
  );
  const out = $('#storageReport');
  try {
    const r = await api(query('/api/storage', { app: app || undefined }));
    if (out.isConnected) out.innerHTML = storageReport(r);
  } catch (e) {
    if (out.isConnected) out.innerHTML = note(esc(e.message), 'warn');
  }
}

export function evidenceAction(k, id) {
  switch (k) {
    case 'editPolicy': return editPolicy();
    case 'diagnostics':
      return showDiagnostics({ host: id, account: sourceHost(id).accounts[0], app: '' });
    case 'diagnose': return diagnose();
    case 'storage': return storage(id);
    case 'refreshStorage': return storage(formValue('storage.app'));
    default: return false;
  }
}
export function evidenceValue(k, v) {
  if (k.startsWith('policy.')) return policyPreview();
  if (k === 'storage.app') return storage(v);
  if (!k.startsWith('diag.')) return false;
  const s = { ...selected, [k.slice(5)]: v };
  if (k === 'diag.host') s.account = sourceHost(v).accounts[0];
  if (k !== 'diag.app') s.app = '';
  showDiagnostics(s);
}

const sourceNames = {
  offline: '包内 wheels', wheelhouse: '目标 wheel 目录', pypi: '在线包源', stdlib: '仅标准库',
};
const compatibility = {
  compatible: ['适配', 'green'], incompatible: ['不适配', 'amber'],
  missing: ['缺件', 'amber'], unknown: ['待确认', ''],
};
export const elapsed = (ms) => !Number.isFinite(ms) ? '未知' :
  ms < 1000 ? ms + ' 毫秒' : (ms / 1000).toFixed(2) + ' 秒';
function packageItem(p, prepared) {
  const fact = (v, on, off) => v == null ? '未知' : v ? on : off;
  const facts = [
    sourceNames[p.source] || p.source || '来源未知',
    fact(p.cacheHit, '缓存命中', '未命中缓存'),
    '体积 ' + amount(p.bytes),
  ];
  if (prepared || p.verified != null)
    facts.push(fact(p.verified, '哈希已验证', '哈希未通过'));
  if (prepared)
    facts.push(fact(p.installed, '已安装', '未安装'), '校验耗时 ' + elapsed(p.elapsedMs));
  return `<div><div><b>${esc(p.name)} <code>${esc(p.version)}</code></b>
    <p>${esc(facts.join(' · '))}</p></div>
    ${badge(...(compatibility[p.compatibility] || compatibility.unknown))}</div>`;
}
export function dependencyReport(r) {
  if (!r) return '';
  const prepared = r.phase === 'prepare', problem = r.problem;
  return `<section class="dependencyReport"><h3>${prepared ? '依赖准备报告' : '依赖预检'} · ${r.packages.length} 个包</h3>
    ${rows([
      ['锁文件 SHA-256', r.lockSha || '未知'],
      ['解释器 / 平台', [r.python, r.platform].filter(Boolean).join(' / ') || '未知'],
      ['依赖来源', sourceNames[r.source] || r.source || '未知'],
      [prepared ? '包源下载' : '预计下载', amount(r.downloadBytes)],
      ['目标空间', '可用 ' + amount(r.freeBytes) + ' · 至少需要 ' + amount(r.requiredBytes)],
      ...(prepared && r.installElapsedMs != null ? [['整批安装耗时', elapsed(r.installElapsedMs)]] : []),
    ])}
    ${problem ? note(esc([problem.package, problem.message, problem.hint].filter(Boolean).join(' · ')), 'warn') : ''}
    ${r.packages.length ? '<div class="evidenceList">' +
      r.packages.map((p) => packageItem(p, prepared)).join('') + '</div>' : ''}
    </section>`;
}
