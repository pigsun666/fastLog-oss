import { S, B, api, esc, ic, render, size, toast } from './common.js';

function drill(d) {
  const [title, hint, action] = [
    ['先看看旧设置', '订单 API 连续 3 次检查失败才会提醒你。先检查这个示例能不能升级。', '检查旧实例'],
    ['检查通过，可以升级', `已检查 ${d.files} 个文件。接下来先留一份备份，再用它生成升级副本。`, '备份并升级'],
    ['升级完成，原设置还在', '试试把升级副本的提醒条件从 3 次改成 8 次。旧实例和备份会保持原样。', '模拟误改'],
    ['提醒变晚了，试试恢复', '现在要连续失败 8 次才会提醒。从刚才的备份再生成一份副本，看看能不能找回原设置。', '从备份恢复'],
    ['恢复完成，已找回原设置', '恢复副本重新变成了 3 次。旧实例和误改过的升级副本都保留着，你可以对照查看。', '再练一次'],
  ][d.stage];
  const steps = ['检查', '备份并升级', '模拟误改', '恢复'];
  const card = (label, count, cls) => `<div class="${count == null ? 'empty' : cls}">
    <span>${label}</span>${count == null ? '<strong>尚未生成</strong>' :
      `<strong>${esc(count)}<small> 次</small></strong>`}</div>`;
  return `<section class="upgrade-drill">
    <div class="up-title"><h2>升级与恢复演练</h2><span>本机示例</span></div>
    <ol class="up-steps">${steps.map((name,i) => `<li class="${i < d.stage ? 'done' : ''}"
      ${i === d.stage ? 'aria-current="step"' : ''}><b>${i < d.stage ? ic('check',16) : i+1}</b>${name}</li>`).join('')}</ol>
    <div class="up-task" aria-live="polite"><div><h3>${title}</h3><p>${hint}</p></div>
    ${B('drill:' + d.next, action, 'primary', d.stage === 4 ? 'reset' : 'next')}</div>
    <div class="up-compare"><h4>订单 API · 连续失败多少次后提醒</h4>
    <div>${card('旧实例',d.old,'') + card('升级副本',d.upgraded,d.upgraded !== d.old ? 'changed' : '') +
        card('恢复副本',d.restored,'recovered')}</div></div>
    <p class="up-safe">${ic('shield')}只操作临时示例。当前控制台和业务服务不会改变。</p>
  </section>`;
}

function readiness(info) {
  const warnings = info.checks.filter(c => !c.ok).length;
  return `<section class="up-ready">
    <div class="up-title"><h2>升级前检查</h2><span class="${warnings ? 'attention' : ''}">${warnings ? warnings+' 项待处理' : '在线初检通过'}</span></div>
    <p>FastLog OSS v${esc(info.version)} · ${esc(info.system)} · Python ${esc(info.python)} · 可用空间 ${esc(size(info.free))}</p>
    <dl>${info.checks.map(c => `<div class="${c.ok ? '' : 'attention'}"><dt>${ic(c.ok ? 'check' : 'warn')}${esc(c.title)}</dt>
    <dd>${esc(c.detail)}</dd></div>`).join('')}</dl>
    <p>这里仅查看状态。完整检查需要先停下 FastLog 控制台，业务服务可以继续运行。</p>
    <details><summary>查看数据目录与记录数量</summary>
    <code>${esc(info.home)}</code><p>配置格式 v${info.schema} · ${info.apps} 个应用 · ${info.sources} 个日志来源 · ${info.monitors} 项监控 · ${info.tasks} 条任务记录</p></details>
  </section>`;
}

function instructions(v) {
  const info = v.instance;
  const win = info.platform === 'win', docker = info.platform === 'docker';
  const quote = value => "'" + value.replaceAll("'", win ? "''" : "'\"'\"'") + "'";
  const prefix = docker ? 'docker compose run --rm --no-deps fastlog' :
    (win ? '.\\.venv\\Scripts\\python.exe' : '.venv/bin/python') + ' -m fastlog';
  const restore = v.guide === 'restore';
  const target = info.paths[v.guide], backup = quote(info.paths.backup), home = quote(info.home);
  const commands = restore ? [
    ['校验备份', `verify ${backup}`],
    ['生成恢复副本', `restore ${backup} --to ${quote(target)}`],
  ] : [
    ['停机后完整检查', `doctor --home ${home}`],
    ['备份并生成升级副本', `upgrade --home ${home} --backup ${backup} --to ${quote(target)}`],
  ];
  const choose = (id, label) => B('maintenanceGuide:'+id, label, 'plain', '', `aria-pressed="${id === v.guide}"`);
  const prep = docker ? '沿用原 Compose 项目名和数据卷，使用新版 Compose 文件和新镜像，确认已挂载副本数据卷。' :
    `在新程序目录装好依赖，打开${win ? ' PowerShell' : '终端'}。`;
  return `<section class="up-guide">
    <div class="up-title"><h2>操作指引</h2><div class="up-pick">${choose('upgrade','升级控制台')}${choose('restore','从备份恢复')}</div></div>
    <p>${prep}先保存以下步骤，再停止旧控制台。逐条执行，遇到报错就停下。</p>
    <p>${restore ? '把备份路径改成已有的控制台完整备份目录。恢复位置必须是新目录。' :
      '备份和新副本的目录都不能已存在。请核对路径，建议留出两份副本的空间。'}</p>
    <ol>${commands.map(([label,cmd],i) => `<li><div><b>${i+1}. ${label}</b>
      ${B('copyMaintenance:'+i, '复制', 'plain','copy')}</div><code id="maintenance-${i}">${esc(prefix+' '+cmd)}</code></li>`).join('')}
    <li><b>3. 用新副本启动控制台</b><p>把 ${docker ? 'FASTLOG_OSS_CONTAINER_HOME' : 'FASTLOG_OSS_HOME'} 指向下方目录，再启动新程序。${win ? '使用 WinSW 时同步修改服务的程序路径和数据目录。' : info.platform === 'linux' ? '使用 systemd 时同步修改服务的程序路径和数据目录。' : ''}</p>
    <code>${esc(target)}</code></li></ol>
    <p>登录后核对设置、日志和任务记录。需要退回时，先停新控制台，再用原程序和原目录启动。一次只运行一个控制台。</p>
    <p class="up-safe">${ic('info')}仅处理同平台的控制台数据。业务文件、数据库和外部密钥请单独保存。</p>
  </section>`;
}

export function maintenancePage(v) {
  return `<div class="upgrade-view">${v.drill ? drill(v.drill) :
    readiness(v.instance) + instructions(v)}</div>`;
}

export async function maintenanceAction(v, key, id) {
  if (v.tab !== 'instance' || v.loading || v.error) return;
  if (key === 'drill' && v.drill?.next === id) {
    const response = await api('/api/demo/upgrade', {action:id,rev:v.drill.rev});
    if (S.page !== 'backups' || S.backupView !== v) return;
    v.drill = response;
    render();
  } else if (key === 'maintenanceGuide' && ['upgrade','restore'].includes(id)) {
    v.guide = id;
    render();
  } else if (key === 'copyMaintenance') {
    const code = document.getElementById('maintenance-'+id);
    if (!code) return;
    try {
      await navigator.clipboard.writeText(code.textContent);
      toast('已复制，请核对目录后再执行。');
    } catch {
      window.getSelection().selectAllChildren(code);
      toast('命令已选中，请手动复制。');
    }
  }
}
