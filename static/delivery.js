// Phase-two applications use separate runtime and delivery settings.
// Drafts may be incomplete. Strip mode-specific values at the API boundary.
import {
  $,
  S,
  B,
  esc,
  ic,
  field,
  modal,
  formValue,
  select,
  input,
  toggle,
  note,
  rows,
  badge,
  config,
  render,
  sourceHost,
  managed,
} from './common.js';

export function allowedHost(mode, h) {
  return !managed({ mode }) || h.os === 'Linux' || h.os === 'macOS';
}
export function managedDefaults(id, mode, host) {
  const name = id || 'app',
    h = sourceHost(host);
  if (mode === 'docker')
    return {
      runtime: { kind: 'docker', container: name },
      probe: 'none',
      health: '/health',
      port: '8080',
    };
  if (mode === 'python') {
    const unit = h.os === 'Linux' && (h.transport === 'ssh' || S.systemd);
    return {
      delivery: {
        kind: 'python_source',
        root: '/srv/' + name,
        project_dir: '.',
        python: '/usr/bin/python3',
        keep: 2,
        dependencies: { strategy: 'pip_locked', lock: 'requirements.lock', source: 'pypi' },
      },
      runtime: {
        kind: unit ? 'systemd' : 'shell',
        unit: name + '.service',
        scripts: '/srv/' + name + '/bin',
      },
      health: '/ready',
      port: '8080',
    };
  }
  if (mode === 'compose')
    return {
      delivery: { kind: 'image', repository: '', platform: 'linux/amd64' },
      runtime: {
        kind: 'compose',
        project: name.toLowerCase(),
        directory: '/srv/' + name,
        files: ['compose.yaml'],
        managed_override: 'compose.fastlog.yaml',
        env_file: '.env',
        profiles: [],
        service: '',
      },
      health: '/ready',
      port: '8080',
    };
  return {};
}
export function updateManagedDefaults(a, id) {
  const prev = managedDefaults(a.id, a.mode, a.host);
  const next = managedDefaults(id, a.mode, a.host);
  for (const part of ['delivery', 'runtime']) {
    for (const k of Object.keys(prev[part] || {})) {
      if (a[part][k] === prev[part][k]) a[part][k] = next[part][k];
    }
  }
}

export function managedRule(a) {
  if (!a.publish) return '已关闭';
  if (a.mode === 'compose') return a.delivery.repository || '按固定摘要更新镜像';
  const dep = a.delivery.dependencies;
  return 'ZIP / TAR.GZ · ' + (dep.strategy === 'stdlib' ? '仅标准库' : dep.lock);
}

export function managedData(a) {
  const {
    id,
    name,
    host,
    account,
    mode,
    env,
    publish,
    control,
    monitor,
    port,
    health,
    probe,
    timeout,
    version,
    logs,
    defaultSource,
    delivery,
    runtime,
  } = a;
  if (mode === 'python') {
    if (runtime.kind === 'systemd') delete runtime.scripts;
    else delete runtime.unit;
  }
  return {
    id,
    name,
    host,
    account,
    env,
    mode,
    publish,
    control,
    monitor,
    port,
    health,
    probe,
    timeout,
    version,
    logs,
    defaultSource,
    delivery,
    runtime,
    sudo: runtime.kind === 'systemd' && !!a.sudo,
  };
}

function F(group, k, t, hint = '', placeholder = '', extra = '') {
  const v = group === 'dependencies' ? S.w.delivery.dependencies[k] : S.w[group][k];
  return field(
    t,
    input(group + '.' + k, Array.isArray(v) ? v.join(', ') : v, placeholder, extra),
    hint
  );
}
export function permissions(a) {
  const h = sourceHost(a.host);
  if (!allowedHost(a.mode, h))
    return note(
      a.mode !== 'python'
        ? '请选择 Linux 或 macOS 主机。FastLog 安装在容器、Windows 上时，请通过 SSH 接入目标主机。'
        : '请选择 Linux 主机，或在 macOS 本机用脚本测试。',
      'warn'
    );
  const reasons = [];
  if (a.mode !== 'python') {
    if (!S.settings.docker) reasons.push('请在「系统与访问」中开启 Docker 管理');
    if (h.transport === 'ssh' && !h.docker)
      reasons.push('请在「服务器与账号」中为这台主机授权 Docker');
  }
  return (
    (reasons.length ? note(esc(reasons.join('。')) + '。可以先保存草稿。', 'warn') : '') +
    (a.mode === 'docker'
      ? note('单独容器支持查看输出和授权启停。按镜像发布请选 Docker Compose。')
      : toggle('w.publish', a.publish, '允许发布', '关闭后仅保存设置。开启后仍需在发布控制台确认发布。'))
  );
}
export function managedRuntime(a) {
  const h = sourceHost(a.host),
    r = a.runtime;
  const control = toggle(
    'w.control',
    a.control,
    '允许独立启停',
    '系统与访问中的全局开关也必须开启。'
  );
  if (a.mode === 'docker')
    return (
      F('runtime', 'container', '已登记的容器名 *', '填写单个容器名称，不会创建或重建容器。') +
      control
    );
  if (a.mode === 'python') {
    const modes =
      h.os === 'Linux' && (h.transport === 'ssh' || S.systemd)
        ? [
            ['systemd', '系统级 systemd 服务'],
            ['shell', '固定 Shell 脚本'],
          ]
        : [['shell', '固定 Shell 脚本']];
    return `<div class="fields">
      ${field('进程管理', select('runtime.kind', modes, r.kind))}
      ${
        r.kind === 'systemd'
          ? F('runtime', 'unit', '已有服务单元 *', '例如 orders-api.service')
          : F(
              'runtime',
              'scripts',
              '已有脚本目录 *',
              '固定使用 start、stop、status，脚本应位于版本目录之外。'
            )
      }
      ${F('delivery', 'root', '部署根目录 *', '已有独立根目录，current 指向当前版本。')}
      ${F('delivery', 'python', '解释器绝对路径 *', '目标主机上的 Python 解释器。')}
    </div>
    ${
      a.publish
        ? `<div class="treePreview"><b>${ic('folder')} ${esc(a.delivery.root)}/</b>
        <div><code>current</code><span>已核验的服务入口</span></div>
        <div><code>releases/</code><span>每版独立源码和虚拟环境</span></div>
        <div><code>shared/</code><span>持久数据与业务配置，切换时保留</span></div></div>`
        : ''
    }
    ${
      r.kind === 'systemd'
        ? toggle('w.sudo', a.sudo, '通过 sudo -n 控制指定单元', '仅用于已授权该单元的非交互账号。')
        : ''
    }
    ${h.os === 'Linux' ? note('当前账号的用户级 systemd 服务请使用固定脚本。' +
      B('userScripts', '审阅兼容脚本模板', 'link', 'terminal')) : ''}
    ${control}${note('先用旧版本完成一次接管。检查配置不会创建目录、安装依赖或改写已有服务。')}`;
  }
  return `<div class="fields">
    ${F('runtime', 'project', '项目名 *', '与现有 Compose 项目名保持一致。')}
    ${F('runtime', 'directory', '项目目录 *', '目标主机上的绝对路径。')}
    ${F('runtime', 'files', 'Compose 文件 *', '按生效顺序用逗号分隔，路径相对项目目录。')}
    ${F('runtime', 'managed_override', '专用覆盖文件 *', '不重复列入前面的文件清单。')}
    ${F('runtime', 'env_file', '环境文件引用', '可留空。只填写目标端文件名，不填写内容。')}
    ${F('runtime', 'profiles', 'Profiles', '逗号分隔。留空使用默认服务集合。')}
    ${F('runtime', 'service', '目标服务 *', '只绑定一个服务，不填写容器名。', '例如 api')}
  </div>
  <div id="discovery">${services(a)}</div>
  ${control}
  ${note(
    '需要已运行的 Compose V2 项目。开放发布前，请将专用覆盖文件固定在日常启动命令的最后，并登记当前服务的镜像摘要。'
  )}`;
}

export function managedDelivery(a) {
  if (a.mode === 'compose')
    return `<div class="fields">
    ${F(
      'delivery',
      'repository',
      '允许的镜像仓库 *',
      '不含标签、摘要或账号凭据。',
      'registry.example.com/shop/api'
    )}
    ${F('delivery', 'platform', '目标平台 *', '例如 linux/amd64 或 linux/arm64。')}
  </div>${rows([
    ['目标服务', a.runtime.project + ' / ' + a.runtime.service],
    ['覆盖文件', a.runtime.managed_override],
    ['回退条件', '可用的旧镜像与稳定声明'],
  ])}
  ${note(
    '先在本机或 CI 构建镜像。切换时只重建已登记的单个无状态服务，不构建镜像、不更新其他服务。'
  )}`;
  const d = a.delivery.dependencies;
  return `${S.githubImport ? note('发布时可上传源码包，或从 GitHub 公开仓库选一个版本。两种方式都要带上依赖清单。') : ''}
  <div class="fields">
    ${F('delivery', 'project_dir', '包内项目目录 *', '以归档根目录为准。填写 . 表示根目录。')}
    ${F(
      'delivery',
      'keep',
      '保留版本数 *',
      '至少保留当前版本和上一版。',
      '',
      'type="number" min="2" max="100"'
    )}
    ${field(
      '依赖策略',
      select(
        'dependencies.strategy',
        [
          ['pip_locked', 'pip · 哈希锁定清单'],
          ['uv_export', 'uv · 已导出的清单'],
          ['stdlib', '仅 Python 标准库'],
        ],
        d.strategy
      )
    )}
    ${F(
      'dependencies',
      'lock',
      '依赖清单 *',
      d.strategy === 'stdlib'
        ? '请随包附带空清单。'
        : '清单相对项目目录，需精确锁定全部依赖与哈希。'
    )}
    ${
      d.strategy === 'stdlib'
        ? ''
        : field(
            '安装来源',
            select(
              'dependencies.source',
              [
                ['pypi', '在线 · 系统登记的包源'],
                ['offline', '离线 · 包内 wheels/'],
                ['wheelhouse', '离线 · 目标已有 wheel 目录'],
              ],
              d.source
            )
          )
    }
    ${d.strategy !== 'stdlib' && d.source === 'wheelhouse' ? F('dependencies', 'wheel_dir', '目标 wheel 目录 *', '目标端只读绝对路径，仅安装清单中指定的包。') : ''}
  </div>
  ${
    d.strategy === 'uv_export'
      ? note(
          '请在开发机或 CI 检查 uv.lock 并导出生产清单，打包时保留 pyproject.toml 和 uv.lock。目标机按清单安装。'
        )
      : ''
  }
  ${note(
    '接收 ZIP 或 TAR.GZ。请排除 .venv、.env、密钥和运行数据。每个版本都在独立目录创建虚拟环境，不改动在线依赖。'
  )}`;
}
export function managedError(a, stage) {
  const d = a.delivery,
    r = a.runtime;
  const abs = (s) => /^\/[^/]/.test(s) && !s.split('/').includes('..') && !/[\0\r\n]/.test(s);
  const rel = (s) =>
    s &&
    !s.includes('\\') &&
    !s.startsWith('/') &&
    !s.split('/').includes('..') &&
    !/[\0\r\n]/.test(s);
  if (stage === 1 && !allowedHost(a.mode, sourceHost(a.host))) return '请先选择支持该方式的主机。';
  if (stage === 2 && a.mode === 'docker') return !r.container.trim() ? '请填写容器名。' : undefined;
  if (stage === 2) {
    if (a.mode === 'python') {
      if (!abs(d.root) || !abs(d.python)) return '部署根目录与解释器都需要绝对路径。';
      if (r.kind === 'systemd' ? !/^[A-Za-z0-9_@.-]+\.service$/.test(r.unit) : !abs(r.scripts))
        return '请检查服务单元名或脚本目录。';
    } else {
      if (!r.project || !r.service || !abs(r.directory))
        return '请填写项目名、项目目录和一个服务名。';
      if (
        !r.files.length ||
        !r.files.every(rel) ||
        !rel(r.managed_override) ||
        r.files.includes(r.managed_override) ||
        (r.env_file && !rel(r.env_file))
      )
        return '项目文件请用相对路径，覆盖文件不可与主文件重复。';
    }
  }
  if (stage === 3 && a.publish) {
    if (a.mode === 'python') {
      if (!rel(d.project_dir) || !rel(d.dependencies.lock))
        return '项目目录和依赖清单需要填写相对路径。';
      if (!Number.isInteger(+d.keep) || +d.keep < 2 || +d.keep > 100)
        return '请保留 2 至 100 个版本。';
    } else if (!d.repository.trim() || !d.platform.trim())
      return '请填写允许的镜像仓库和目标平台。';
  }
  if (stage === 4 && a.publish && a.probe !== 'http')
    return '发布需要 HTTP 就绪检查，单独的 TCP 端口不能证明应用可用。';
}

let discovery;
const discoveryKey = (a) => JSON.stringify([a.host, a.account, { ...a.runtime, service: null }]);
function services(a) {
  const list = discovery?.key === discoveryKey(a) ? discovery.items : [];
  return `<div class="between"><h3>现有服务</h3>${B(
    'discover',
    '识别项目服务',
    'link',
    'reset'
  )}</div>
  ${
    list.length
      ? `<div class="serviceList">${list
          .map((x, i) =>
            B(
              'bindService:' + i,
              esc(x) + (x === a.runtime.service ? badge('已选', 'green') : ''),
              'serviceItem'
            )
          )
          .join('')}</div>`
      : '<small>只读检查服务名称，发布前还会核对实际容器和影响范围。</small>'
  }`;
}
export async function discover(a) {
  const key = discoveryKey(a);
  const r = await config('discover', 'apps', managedData(JSON.parse(JSON.stringify(a))));
  if (S.w !== a || S.stage !== 2 || key !== discoveryKey(a)) return;
  discovery = { key, items: r.services };
  if (!r.services.length) throw new Error('未发现服务，请检查项目、环境文件和 profiles。');
  $('#discovery').innerHTML = services(a);
}
export function bindService(a, i) {
  if (discovery?.key === discoveryKey(a) && discovery.items[i]) {
    a.runtime.service = discovery.items[i];
    render();
  }
}
export function managedValue(a, group, key, v) {
  const obj = group === 'dependencies' ? a.delivery.dependencies : a[group];
  if (['files', 'profiles'].includes(key))
    v = v
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
  obj[key] = v;
  if (group === 'runtime' && key === 'kind') {
    const defaults = managedDefaults(a.id, a.mode, a.host).runtime;
    a.sudo = false;
    obj.unit ||= defaults.unit;
    obj.scripts ||= defaults.scripts;
    render();
  }
  if (key === 'source') render();
  if (key === 'strategy') {
    if (v === 'stdlib') obj.source = 'offline';
    render();
  }
  if ($('#discovery')) $('#discovery').innerHTML = services(a);
}

// v1/v2 bind to a script directory only. A reviewed template never installs or runs anything.
export function userScripts(a) {
  const name = a.id + '.service';
  modal(
    '当前账号的用户服务 · 兼容脚本',
    note('请先检测用户总线、单元归属和退出后常驻条件。这里只生成供审阅的文本，不写入目标主机，不开启常驻。') +
    field('用户服务单元', input('userUnit', name, 'orders.service', 'maxlength="128"'),
      '请核对当前操作账号 ' + esc(a.account) + ' 下已存在的服务单元。') +
    '<div id="userFiles"></div>' +
    note('核对后将三个独立的可执行文件放在版本目录外，在向导中选择「固定 Shell 脚本」并填写目录。仅凭同名单元无法判断服务归属。'),
    B('close', '关闭'), null, true
  );
  userScriptPreview();
}
export function userScriptPreview() {
  const name = formValue('userUnit');
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.@-]*\.service$/.test(name)) {
    $('#userFiles').innerHTML = note('请填写完整的 .service 单元名。', 'warn');
    return;
  }
  const common = `#!/bin/sh
set -eu
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
[ -S "$XDG_RUNTIME_DIR/bus" ] || exit 1
unit='${name}'
`;
  const status = `show() { systemctl --user show --value -p "$1" -- "$unit"; }
[ "$(show LoadState)" = loaded ] || exit 1
state=$(show ActiveState)
pid=$(show MainPID)
case "$state:$pid" in
  inactive:0|failed:0) exit 3 ;;
  active:*) ;;
  *) exit 1 ;;
esac
[ "$pid" -gt 1 ] || exit 1
cwd=$(readlink -e "/proc/$pid/cwd")
[ "$(basename "$cwd")" = app ] || exit 1
release=$(basename "$(dirname "$cwd")")
case "$release" in r-*) ;; *) exit 1 ;; esac
printf 'PID %s %s\\n' "$pid" "$release"
`;
  $('#userFiles').innerHTML = ['start', 'stop', 'status'].map((action) => {
    const code = common + (action === 'status' ? status : 'exec systemctl --user ' + action + ' -- "$unit"\n');
    return `<details class="diff" open><summary>${action}</summary><pre>${esc(code)}</pre></details>`;
  }).join('');
}
