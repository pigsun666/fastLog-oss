// This view only submits explicit, read-only inspections. It never reuses
// onboarding permissions or loads a URL found in a configuration file.
import { $, S, B, head, esc, field, input, select, badge, note, ic, api, go, render,
  loader, sourceHost } from './common.js';

const hosts = () => S.hosts.filter(h => ['macOS', 'Linux'].includes(h.os));
const types = { proxy:'转发到', static:'直接提供网页', redirect:'跳转到其他地址', unknown:'需要查看原配置' };
export function initCaddy(id) {
  const h = hosts().find(x => x.id === id) || hosts()[0];
  S.caddy = {host:h?.id, account:h?.accounts[0], path:'', owner:'', source:h ? 'server' : 'copy',
    result:null, search:'', busy:false};
}
function form(v) {
  const server = v.source === 'server', h = server && sourceHost(v.host);
  return `<section class="card pad inventoryForm caddyForm">
    <div class="tools">
      ${hosts().length ? B('caddyMode:server','读取服务器上的文件', server ? 'soft' : 'plain','host','aria-pressed="' + server + '"') : ''}
      ${B('caddyMode:copy','选择文件副本', server ? 'plain' : 'soft','folder','aria-pressed="' + !server + '"')}
    </div>
    <fieldset id="caddyFields">
    ${server ? `<div class="fields">
        ${field('Caddy 所在的服务器',select('caddy.host',hosts().map(x => [x.id,x.name]),v.host))}
        ${field('读取账号',select('caddy.account',h.accounts,v.account))}
      </div>
      ${field('配置文件的完整路径',input('caddy.path',v.path,'例如 /etc/caddy/Caddyfile'),
        '只读这一个文件，不查找其他目录。支持 Caddyfile、caddy.json 和以 .caddy、.caddyfile 或 .caddy.json 结尾的文件。')}`
    : `<div class="fields">
       ${field('这台电脑上的配置副本','<input type="file" id="caddyCopy" data-key="caddy.file">',
         '点击识别时，文件内容将发给当前 FastLog 控制台解析。请先移除口令等敏感内容。')}
       ${field('这份配置用在哪台服务器？',select('caddy.owner',[['','只看转发地址'], ...S.hosts.map(x => [x.id,x.name])],v.owner),
         '可选。只对照这台服务器已登记的应用，不会连接它。')}
      </div>`}
      <div class="between"><small>UTF-8 文本，最多 256 KiB。不会保存配置副本。</small>
        ${B('readCaddy','识别对应关系','primary','search')}</div>
    </fieldset>
  </section>`;
}
function route(r) {
  const matched = r.matches.map(m =>
    `<div class="caddyCandidate"><b>${esc(m.name)}</b> ${badge(m.env)}
    <small>${esc(m.id)} · ${esc(m.reason)}</small></div>`).join('');
  const path = r.path || (r.notes.length ? '未列出固定路径' : '未限定路径');
  return `<div class="caddyRow">
    <div><b>${esc(r.site || '未限定域名')}</b><code>${esc(path)}</code><small>${esc(r.source)}</small></div>
    ${ic('next',19)}
    <div><small>${types[r.kind]}</small><code>${esc(r.backend || '—')}</code>
      ${r.notes.map(n => '<small class="caddyNote">' + esc(n) + '</small>').join('')}</div>
    <div>${matched ? (r.matches.length > 1 ? badge('多个可能的应用','amber') : '') + matched :
      '<small>' + (r.kind === 'unknown' ? '需人工核对' : S.caddy.example || S.caddy.source === 'copy' && !S.caddy.owner ?
        '未对照应用' : r.kind === 'redirect' ? '没有直接转发' : '没有匹配的已登记应用') + '</small>'}</div>
  </div>`;
}
function routes(v) {
  const q = v.search.trim().toLowerCase();
  const list = v.result.routes.filter(r => !q || [r.site,r.path,r.backend,...r.matches.flatMap(m => [m.name,m.id])]
    .some(t => t.toLowerCase().includes(q)));
  return list.map(route).join('') || '<p class="empty">' +
    (q ? '没有符合搜索条件的记录。' : '当前文件没有可列出的对应关系，请检查是否引用了其他文件。') + '</p>';
}
function results(v) {
  if (v.busy) return loader('正在读取并整理对应关系…');
  if (!v.result) return '';
  const r = v.result;
  return `<section class="card pad caddyResults">
    <div class="between"><h2>${v.example ? '示例结果' : '识别结果'} · ${r.routes.length} 条</h2>
      ${badge(r.format)}${input('caddy.search',v.search,'搜索域名、后端或应用','aria-label="搜索对应关系"')}</div>
    ${v.example ? note('以下是虚构的示例，未读取你的文件，也没有对照实际应用。') :
      '<p class="sub">' + esc(v.label) + ' · 仅反映文件中的写法，不代表正在使用这份配置。</p>'}
    ${r.warnings.map(w => note(esc(w),'warn')).join('')}
    <div class="caddyRow caddyLabels"><span>域名和访问路径</span><span></span><span>后端服务或目录</span><span>可能对应的应用</span></div>
    <div id="caddyRows">${routes(v)}</div>
    <p class="sub">端口、目录或服务名称相同，只能作为线索。请对照实际启动方式和容器网络确认。这里不会绑定应用。</p>
    </section>`;
}
export function caddyPage() {
  const v = S.caddy;
  return `<div class="breadcrumbs">${B('nav:hosts','服务器与账号','plain','back')}${ic('right',14)}Caddy</div>
    ${head('域名转到哪里？','只读查看 Caddy 配置。不访问网站，不改动服务、域名或 HTTPS。',
      B('caddyExample','看示例','','help'))}
    ${form(v)}<div id="caddyResults" aria-live="polite">${results(v)}</div>`;
}
function clear(v) {
  v.result = null;
  v.search = '';
  v.example = false;
  $('#caddyResults').replaceChildren();
  $('#error').textContent = '';
}
async function inspect(v, example) {
  const rev = S.rev, seq = S.pageVersion;
  const live = () => seq === S.pageVersion && S.page === 'caddy' && S.caddy === v;
  clear(v);
  const data = {rev, source:example ? 'example' : v.source};
  const el = $('#caddyResults'), controls = $('#caddyFields');
  v.busy = controls.disabled = true;
  el.innerHTML = results(v);
  try {
    if (!example && v.source === 'server') {
      if (!v.path.trim()) throw new Error('请填写要读取的配置文件路径。');
      Object.assign(data, {host:v.host, account:v.account, path:v.path.trim()});
      v.label = sourceHost(v.host).name + ' · ' + data.path;
    } else if (!example) {
      const file = $('#caddyCopy').files[0];
      if (!file) throw new Error('请先选择一份配置文件。');
      if (file.size > 256 * 1024) throw new Error('配置超过 256 KiB，请单独提供站点片段。');
      try {
        data.text = new TextDecoder('utf-8', {fatal:true}).decode(await file.arrayBuffer());
      } catch {
        throw new Error('无法读取文件，请确认是 UTF-8 文本。');
      }
      if (!live()) return;
      if (v.owner) data.host = v.owner;
      v.label = file.name + (v.owner ? ' · ' + sourceHost(v.owner).name : '');
    }
    const result = await api('/api/caddy', data);
    if (!live()) return;
    if (rev !== S.rev) throw new Error('设置已变化，请重新识别。');
    v.result = result;
    v.example = example;
  } catch (e) {
    if (live()) $('#error').textContent = e.message;
  } finally {
    v.busy = controls.disabled = false;
    if (live()) {
      el.innerHTML = results(v);
      if (v.result) el.scrollIntoView({block:'nearest'});
    }
  }
}
export function caddyAction(k, id) {
  if (k === 'caddy') return go('caddy', id);
  if (S.page !== 'caddy' || !['readCaddy','caddyExample','caddyMode'].includes(k)) return false;
  const v = S.caddy;
  if (v.busy) return;
  if (k === 'caddyMode') {
    if (id !== v.source) {
      clear(v);
      v.source = id;
      render();
    }
    return;
  }
  return inspect(v, k === 'caddyExample');
}
export function caddyValue(k, val) {
  if (S.page !== 'caddy' || !k.startsWith('caddy.')) return false;
  const v = S.caddy;
  if (v.busy) return;
  const key = k.slice(6);
  if (key === 'search') {
    v.search = val;
    $('#caddyRows').innerHTML = routes(v);
    return;
  }
  clear(v);
  if (key !== 'file') v[key] = val;
  if (key === 'host') {
    v.account = sourceHost(val).accounts[0];
    v.path = '';
    render();
  }
}
