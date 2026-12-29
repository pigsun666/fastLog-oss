// Import a verified snapshot into the current app. Only the release console
// can move from this pending artifact to a preview and a confirmed operation.
import { $, S, B, api, cancel, close, current, esc, field, formValue, input, modal,
  note, render, rows, select, size, stamp, toast } from './common.js';

const labels = {branch: '分支', tag: '标签', commit: '指定提交'};
export const githubRows = (g) => g ? [
  ['GitHub 仓库', g.repo],
  ...(g.kind === 'commit' ? [] : [[labels[g.kind], g.ref]]),
  ['提交编号', g.sha],
  ['仓库内的文件夹', g.directory === '.' ? '整个仓库' : g.directory],
] : [];
export const githubLine = (g) => g
  ? `<small class="ghLine">GitHub · ${esc(g.repo)} · ${g.kind === 'commit' ? '' : esc(g.ref) + ' · '}<code>${esc(g.sha.slice(0, 12))}</code>${g.directory === '.' ? '' : ' · ' + esc(g.directory)}</small>`
  : '';

export const importing = new Set();
export function openGithub(a, last, onReady) {
  const page = S.pageVersion, rev = S.rev;
  const data = {repo:last?.repo || '', kind:last?.kind || 'branch',
    ref:last?.ref || 'main', directory:last?.directory || ''};
  const site = a.mode === 'site';
  const scope = site
    ? a.rootMode === 'fixed' ? '包内入口已指定为 ' + esc(a.entry) + '，请保留这一层目录。'
      : '只选可以直接访问的网页文件夹，例如 dist。不会执行构建命令。'
    : '包内项目目录为 ' + esc(a.delivery.project_dir) + '，需包含 Python 文件和 ' +
      esc(a.delivery.dependencies.lock) + '。';
  const sameApp = () => page === S.pageVersion && S.page === 'release' && current()?.id === a.id;
  const live = (body) => body.isConnected && $('#modal').open && sameApp();
  async function request(route, extra, message, next) {
    const body = $('#modal .modalB'), status = body.querySelector('.ghStatus');
    const accept = $('#modal [data-act="accept"]'), fields = body.querySelector('fieldset');
    if (!live(body) || fields.disabled) return;
    if (rev !== S.rev) {
      $('#merror').textContent = '配置已变更，请关闭后重新核对。';
      return;
    }
    const fetching = route === 'import';
    if (fetching) {
      importing.add(a.id);
      render();
    }
    fields.disabled = true;
    accept.disabled = true;
    status.textContent = message;
    $('#merror').textContent = '';
    try {
      const result = await api('/api/github/' + route, {app:a.id, rev, ...extra});
      if (live(body)) {
        if (rev !== S.rev) throw new Error('配置已变更，请重新打开发布控制台。');
        next(result);
      } else if (fetching && sameApp() && rev === S.rev) {
        onReady(result, true);
        toast('导入完成，可在待发布列表查看');
      }
    } catch (e) {
      if (!live(body)) {
        if (fetching && sameApp()) toast('导入失败 · ' + e.message);
        return;
      }
      if (route === 'import') edit();
      const message = $('#merror');
      message.textContent = e.message;
      message.scrollIntoView({block:'nearest'});
    } finally {
      fields.disabled = false;
      accept.disabled = false;
      status.textContent = '';
      if (fetching) {
        importing.delete(a.id);
        if (S.page === 'release' && current()?.id === a.id && S.view === 'pick') render();
      }
    }
  }
  function edit() {
    modal('从 GitHub 选择版本',
      `<fieldset class="ghSource">
        ${field('公开仓库地址', input('gh.repo', data.repo, 'https://github.com/作者/仓库', 'maxlength="200"'),
          '填写仓库首页或「作者/仓库」。无需登录，请勿填写口令。')}
        <div class="ghOptions">
          ${field('按什么选', select('gh.kind', Object.entries(labels), data.kind))}
          <div id="ghRef"></div>
        </div>
        ${field('只取哪个文件夹？（可选）', input('gh.directory', data.directory === '.' ? '' : data.directory,
          site ? '例如 dist，留空取整个仓库' : '例如 backend，留空取整个仓库'), scope)}
      </fieldset><p class="ghStatus" role="status"></p>`,
      cancel + B('accept', '核对版本', 'primary', 'next'), () => {
        read();
        if (!data.repo || !data.ref) throw new Error('请填写公开仓库地址和要使用的版本。');
        return request('resolve', data, '正在核对提交编号…', review);
      });
    const read = () => Object.assign(data, {
      repo:formValue('gh.repo'), kind:formValue('gh.kind'),
      ref:formValue('gh.ref'), directory:formValue('gh.directory') || '.',
    });
    function refField(names) {
      const commit = data.kind === 'commit', label = labels[data.kind];
      const options = names?.length ?
        select('gh.ref', names, names.includes(data.ref) ? data.ref : names[0]) :
        input('gh.ref', data.ref, commit ? '完整的 40 位提交编号' : data.kind === 'branch' ? '例如 main' : '例如 v1.2.0',
          'maxlength="' + (commit ? 40 : 255) + '"');
      $('#ghRef').innerHTML = field(commit ? '提交编号' : label + '名称', options) +
        (commit ? '' : `<button type="button" class="btn link" id="ghList">${names?.length ? '手动填写' : '查看' + label + '列表'}</button>`) +
        (names?.length === 100 ? '<small>只列前 100 个，其他名称可手动填写。</small>' : '') +
        (names && !names.length ? '<small>没有找到' + label + '，可以换一种方式。</small>' : '');
      if (!commit) $('#ghList').onclick = () => {
        read();
        if (names?.length) return refField();
        if (!data.repo) {
          $('#merror').textContent = '请先填写仓库地址。';
          return;
        }
        return request('refs', {repo:data.repo, kind:data.kind}, '正在读取' + label + '…',
          (result) => refField(result.names));
      };
    }
    refField();
    $('[data-key="gh.kind"]').onchange = () => {
      data.kind = formValue('gh.kind');
      data.ref = data.kind === 'branch' ? 'main' : '';
      refField();
    };
    $('[data-key="gh.repo"]').oninput = () => {
      if ($('#ghRef select')) {
        data.ref = '';
        refField();
      }
    };
  }
  function review(plan) {
    modal('核对 GitHub 版本',
      `<fieldset class="ghSource">
        ${rows([['应用', a.name + ' · ' + a.env], ...githubRows(plan.github),
          ['生成文件', plan.name], ['大小上限', size(plan.limit)]])}
        ${note('只把这次提交加入待发布列表。之后即使分支更新，选中的文件也不会改变。')}
        <small>确认有效至 ${esc(stamp(plan.expires))}。只选你信任的代码。导入不会发布或启动程序。</small>
      </fieldset><p class="ghStatus" role="status"></p>`,
      '<button type="button" class="btn plain" id="ghEdit">返回修改</button>' +
        B('accept', '加入待发布列表', 'primary', 'plus'), async () => {
          const back = $('#ghEdit');
          back.disabled = true;
          try {
            await request('import', {ticket:plan.ticket}, '正在下载并检查文件，关闭窗口不会取消导入。', (pkg) => {
              close();
              onReady(pkg);
              toast('已加入待发布列表，尚未上线');
            });
          } finally {
            back.disabled = false;
          }
        });
    $('#ghEdit').onclick = edit;
  }
  edit();
}
