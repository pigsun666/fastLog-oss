// Each choice goes through the same revision-checked review as settings.
// Nothing is enabled by following a link or accepting a different permission.
import { $, S, B, rows, note, esc, config, diffBlock, modal, cancel, close,
  toggle, refresh, render, go, toast, sourceHost, api, clone } from './common.js';

export function dockerNeeded(h) {
  return !S.settings.docker ? 'docker' : h.transport === 'ssh' && !h.docker ? 'server' : '';
}
export function grantLink(type, id, title = '查看并授权') {
  return B('grant:' + type + ':' + id, title, 'link', 'shield');
}
export function missingDocker(a) {
  return ['compose', 'docker'].includes(a.mode) && dockerNeeded(sourceHost(a.host));
}
export function publishAccess(a) {
  if (!a) return note('未找到当前应用，请刷新配置。', 'warn');
  const need = missingDocker(a);
  if (need) return note('请先核对' + (need === 'server' ? '这台服务器的' : '系统的') +
    ' Docker 管理权限。' + grantLink(need, a.host), 'warn');
  if (a.mode === 'docker') return '';
  if (!a.publish) return note('这个应用还没允许发布。' +
    B('edit:' + a.id, a.adoption ? '配置应用权限' : '修改发布设置', 'link', 'shield'), 'warn');
  if (!S.feature) return note('应用已允许发布，系统当前已关闭业务发布。' +
    grantLink('publish', a.id, '核对全局发布权限') + B('nav:system','系统与访问','link'), 'warn');
  return '';
}
export async function reviewGrant(type, id) {
  const rev = S.rev, page = S.pageVersion;
  const record = S.adoptions.find(r => r.id === id);
  const a = S.apps.find(v => v.id === id);
  const host = sourceHost(['docker','server'].includes(type) ? id : record?.spec.host);
  const scope = S.onboarding;
  let title, tip, item, kind = 'settings', changes = [], access = false;
  switch (type) {
    case 'docker': {
      title = '开启系统的 Docker 管理';
      const enabled = S.hosts.filter(h => h.transport === 'ssh' && h.docker);
      changes = [['适用范围', '本机和已单独授权的 SSH 服务器'],
        ['已授权的远程服务器', enabled.map(h => h.name).join('、') || '无']];
      tip = '这是高权限开关，可能控制主机上的其他容器。仅在可信环境开启。不会自动启动试运行。';
      item = {settings:{docker:true}};
      break;
    }
    case 'server':
      if (host.transport !== 'ssh' || !S.settings.docker) throw new Error('请先核对系统的 Docker 权限。');
      title = '允许管理这台服务器的 Docker';
      changes = [['服务器', host.name + ' · ' + host.ip], ['账号', host.accounts.join(' / ')]];
      tip = '允许通过此连接操作服务器上的 Docker，可能影响该机其他容器。保存时将核对连接和已有配置。';
      kind = 'hosts';
      item = {...clone(host), docker:true};
      break;
    case 'trial':
    case 'adopt': {
      if (!record || record.spec.host !== scope.host || scope.account !== record.spec.account ||
          !scope.sourceRoot || !(record.spec.directory === scope.sourceRoot ||
          record.spec.directory.startsWith(scope.sourceRoot + '/')))
        throw new Error('项目已不在原授权范围内，请重新配置接入权限。');
      const trial = type === 'trial';
      title = trial ? '允许试运行' : '允许接管当前版本';
      tip = trial ? '允许用空数据启动临时副本。副本不接收正式请求，测试完成会自动清理。' :
        '允许准备和接管现有版本。正式接管仍需单独确认，届时程序可能短暂中断。';
      changes = [['服务器和账号', host.name + ' / ' + scope.account], ['项目所在范围', scope.sourceRoot],
        ['版本存放范围', scope.managedRoot || '未设置'], ['当前项目', record.spec.name]];
      access = true;
      item = {...scope, [type]:true};
      break;
    }
    case 'publish': {
      if (!a?.publish || S.feature) throw new Error('请重新核对应用的发布权限。');
      title = '开启系统的业务发布';
      const enabled = S.apps.filter(v => v.publish);
      changes = [['会同时允许发布的应用', enabled.map(v => v.name + '（' + v.env + '）').join('、')]];
      tip = '全局开关对以上所有应用生效。不会自动发布版本，也不会开启独立启停。';
      item = {feature:true};
      break;
    }
    default: return false;
  }
  const check = access ? null : await config('check', kind, item, {rev});
  if (S.pageVersion !== page || S.rev !== rev) return;
  modal(title, rows(changes) + note(tip, 'warn') +
    (check ? diffBlock(check) : '') +
    (check?.upgrade ? note('保存时会升级配置格式。请先备份当前实例目录。','warn') : '') +
    toggle('grantAck', false, '我已核对授权范围', access ?
      '对这个目录内的项目持续生效，可在「系统与访问 → 配置接入权限」关闭。' :
      '授权持续生效，用完后可在系统或对应服务器设置中关闭。'),
    cancel + B('accept', check?.upgrade ? '确认升级并授权' : '确认授权', 'primary', 'shield'),
    async () => {
      if (!$('#modal [data-key=grantAck]')?.checked) throw new Error('请先勾选，确认授权范围。');
      if (S.pageVersion !== page || S.rev !== rev) throw new Error('配置已更改，请重新核对。');
      if (access) await api('/api/onboarding', {...item, rev});
      else await config('apply', kind, item, {rev, upgrade:!!check.upgrade});
      close();
      await refresh();
      if (S.pageVersion === page) {
        if (type === 'publish' && S.page === 'release') go('release', id);
        else render();
        toast('授权已保存，尚未执行操作');
      }
    }, true);
}
