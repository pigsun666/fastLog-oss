import {
  B,
  ic,
  esc,
  field,
  input,
  note,
  badge,
  rows,
  diffBlock,
  staged,
  actor,
  probeText,
  sourceHost,
  recovery,
  stamp,
  S,
} from './common.js';

import { githubRows } from './github.js';
import { missingDocker } from './permissions.js';
import { dependencyReport, policyText } from './evidence.js';

const captions = { prepare: '确认准备新版本', switch: '确认发布新版', rollback: '退回上一版' };
export const canRollback = (a) =>
  !!(staged(a) && !missingDocker(a) && a.previous && !a.candidate && S.feature && a.publish && !a.needs);

export function progress(a, view) {
  if (a.mode === 'docker' || a.mode === 'none') return '';
  const two = staged(a);
  let n = view === 'pick' || view === 'loading' ? 0 : view === 'task' ? 2 : 1;
  const action = (view === 'task' ? S.run?.action : S.plan?.action) || 'prepare';
  if (two) {
    if (view === 'task') n = action === 'prepare' ? 1 : 3;
    else if (view === 'plan') n = action === 'prepare' ? 1 : 2;
    else if (a.candidate) n = 2;
  }
  const labels = action === 'snapshot' ? ['选择应用','确认范围','备份与结果'] :
    action === 'restore' || S.plan?.backup ? ['选择备份','预览与确认','恢复与结果'] : two
    ? ['选择版本', '预检与准备', action === 'rollback' ? '确认退回' : '确认发布', '验证与结果']
    : ['选择制品', '预检与确认', '执行与结果'];
  return `<div class="progressHead ${two ? 'phases' : ''}">${labels
    .map(
      (v, i) =>
        `<div class="${i === n ? 'now' : i < n ? 'done' : ''}"><i>${
          i < n ? ic('check', 14) : i + 1
        }</i>${v}</div>`
    )
    .join('<span></span>')}</div>`;
}
function versions(from, to) {
  return `<div class="versionPair"><div><small>当前版本</small><b>${esc(from || '未识别')}</b></div>
      ${ic('next', 22)}
      <div><small>目标版本</small><b>${esc(to || '未识别')}</b></div></div>`;
}
function delta(a, changes) {
  if (!Array.isArray(changes)) return '';
  const py = a.mode === 'python';
  if (!changes.length) return py ? note('未检测到依赖变化。新版本仍使用独立的虚拟环境。') : '';
  return `<h3>${py ? '依赖差异' : '服务影响范围'} · ${changes.length}</h3>
  <div class="deltaTable" role="table" aria-label="版本差异">
    <div role="row"><b role="columnheader">${
      py ? '依赖' : '变更项'
    }</b><b role="columnheader">当前</b><b role="columnheader">目标</b></div>
    ${changes
      .map(
        ({ name, before, after }) =>
          `<div role="row"><b role="cell">${esc(name)}</b><code role="cell">${esc(
            before || '—'
          )}</code><code role="cell">${esc(after || '—')}</code></div>`
      )
      .join('')}
  </div>`;
}
export function expectedVersion(a) {
  return field(
    '期望业务版本' + (a.version ? ' *' : '（可选）'),
    input('release.version', S.expectedVersion, '例如 1.5.0', 'maxlength="96"'),
    a.version
      ? '就绪后，' + esc(a.version) + ' 应返回该版本。'
      : '未设置版本接口，仅用于记录，实际运行的程序由服务进程或镜像核实。'
  );
}
export function imagePicker(a, disabled) {
  return `<section class="card pick"><div class="bar"><h2>选择服务镜像</h2>${badge(
    a.delivery.platform,
    'blue'
  )}</div>
    <div class="pad compact rollout">
      ${rows([
        ['项目和服务', actor(a)],
        ['镜像仓库', a.delivery.repository],
        ['覆盖文件', a.runtime.managed_override],
      ])}
      <div class="fields">
        ${field(
          '标签或摘要 *',
          input('release.image', S.image, '例如 1.5.0 或 sha256:…', 'maxlength="512"'),
          '发布预检会把标签固定到不可变摘要。'
        )}
        ${expectedVersion(a)}
      </div>
      ${note('只接收预构建镜像。准备时校验平台和回退条件，确认发布后才会重建指定服务。')}
    </div>
    <div class="formFoot"><small>预检不会拉取镜像。</small>${B(
      'preview',
      '发布预检',
      'primary',
      'next',
      disabled
    )}</div></section>`;
}
export function stagedPicker(a, pkg, disabled) {
  const c = a.candidate;
  if (c)
    return `<section class="card confirmCard"><div class="bar"><h2>新版已准备</h2>${badge(
      '等待切换',
      'green'
    )}</div>
    <div class="pad compact rollout">
      ${versions(a.current || S.remote[a.id]?.version, c.version)}
      ${rows([
        ['准备任务', c.id],
        ...githubRows(c.github),
        ['新版文件摘要', c.sha],
        ['保留至', stamp(c.expires)],
      ])}
      ${dependencyReport(c.dependencyReport)}
      ${delta(a, c.changes)}
      ${note('准备完成，在线版本尚未切换。下一步将重新核对目标、业务版本和恢复条件。')}
    </div>
    <div class="formFoot">${B('discardCandidate', '放弃本次准备', 'plain', 'trash', S.activeTask || a.needs ? 'disabled' : '')}<div class="tools">${S.batchRelease ? B('newBatch','分批更新','','host',disabled) : ''}${B(
      'continueCandidate',
      '核对并发布',
      'primary',
      'next',
      disabled
    )}</div></div></section>`;
  const prior = a.previous
    ? `<div class="card rollbackInfo"><div><b>可退回版本 · ${esc(a.previous.version)}</b>
    <small>${a.mode === 'python' ? '原目录与虚拟环境' : '本机旧镜像'} · ${esc(
        a.previous.sha
      )}</small></div>
    ${B('rollback', '退回上一版', '', 'history', disabled)}</div>`
    : '';
  return prior + (a.mode === 'compose' ? imagePicker(a, disabled) : pkg);
}

export function review(a, q) {
  const prepare = q.action === 'prepare',
    back = q.action === 'rollback',
    py = a.mode === 'python';
  const impact = prepare
    ? py
      ? '写入独立版本目录，安装并核验新版本依赖'
      : '仅准备目标镜像并核对平台与镜像默认配置'
    : py
    ? '停旧进程 → 切换 current → 启动并验证'
    : '更新专用文件中的镜像摘要 → 只重建 ' + a.runtime.service + ' → 复验其余容器';
  const confirm = prepare ? '准备新版本' : back ? '确认退回' : '确认发布';
  return `<section class="card confirmCard">
    <div class="bar"><h2>${captions[q.action]}</h2>${badge(
    a.env,
    a.env === '生产' ? 'prod' : 'green'
  )}</div>
    <div class="pad compact rollout">
      ${versions(q.priorVersion || a.current || S.remote[a.id]?.version, q.version)}
      ${rows([
        ['应用', a.name + ' · ' + a.id],
        ['部署目标', sourceHost(a.host).name + ' / ' + a.account + ' / ' + actor(a)],
        ['目标路径', q.target],
        ...githubRows(q.github),
        [py ? '源码摘要' : '镜像摘要', q.sha],
        ['执行范围', impact],
        ['实例策略', policyText(q.policy)],
        ['就绪验证', probeText(a) + ' · 应用超时 ' + a.timeout + ' 秒'],
        ...(prepare
          ? []
          : [
              ['失败处理', recovery(a)],
            ]),
      ])}
      ${dependencyReport(q.dependencyReport)}
      ${delta(a, q.changes)}
      ${!py ? B('composeView:app:' + a.id, '核对依赖、数据和其他容器','link','cube') : ''}
      ${diffBlock(q)}
      ${note(
        (prepare
          ? '本次只准备新版本，现有服务继续运行。'
          : '单实例可能短暂停服。代码与镜像退回不会恢复数据库、上传文件和共享数据。') +
          '计划有效至 ' +
          esc(stamp(q.expires)),
        prepare ? '' : 'warn'
      )}
      ${
        a.env === '生产' && !prepare
          ? field('输入应用 ID 以确认 · ' + esc(a.id), input('plan.prod', q.prod, '请输入 ' + a.id))
          : ''
      }
    </div>
    <div class="formFoot">${B(
      'backPick',
      prepare ? '返回选择版本' : '返回控制台',
      'plain',
      'back'
    )}${B(
    'execute',
    confirm,
    back ? 'red' : 'primary',
    prepare ? 'cube' : back ? 'history' : 'release'
  )}</div>
  </section>`;
}
export function resultActions(a, r) {
  if (r.status === 'success' && r.action === 'prepare' && a.candidate) {
    return B('backPick', '稍后处理') + B('continueCandidate', '核对并发布', 'primary', 'next');
  }
  return (
    B('backPick', '返回控制台') +
    (canRollback(a) ? B('rollback', '退回上一版', 'primary', 'history') : '')
  );
}
