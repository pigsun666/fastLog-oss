import {
  $,
  S,
  admin,
  hasOutput,
  actor,
  esc,
  field,
  input,
  select,
  head,
  B,
  ic,
  api,
  query,
  stamp,
  render,
} from './common.js';

// Unlike a byte-addressed file, this output is a bounded snapshot.
// A new window supersedes the old one, including when a container changes.
export const streams = () => (admin() ? S.apps.filter(hasOutput) : []);
const isContainer = (a) => ['compose', 'docker'].includes(a.mode);
const type = (a) => (isContainer(a) ? '容器输出' : 'journald');
export const sourceChoices = () => [
  ...S.sources.map((s) => [s.id, s.name]),
  ...streams().map((a) => ['output:' + a.id, type(a) + ' · ' + a.name + ' / ' + a.env]),
];
export function streamReader(a, signal) {
  const w = {
    app: a,
    lines: 200,
    since: 3600,
    keyword: '',
    text: '',
    info: '正在读取…',
    paused: false,
    reading: false,
  };
  let timer;
  signal.addEventListener('abort', () => clearTimeout(timer), { once: true });
  function html() {
    return `<main class="workspace reading">
      ${head(
        '日志查看',
        esc(a.name + ' · ' + actor(a)),
        B('open:' + a.id, '发布控制台', '', 'release') + B('refreshOutput', '刷新', '', 'reset')
      )}
      <section class="card pad logTools">
        <div class="logSelectors liveSelectors">
          ${field('日志来源', select('source', sourceChoices(), S.log))}
          ${field(
            '时间窗口',
            select(
              'output.since',
              [
                [300, '最近 5 分钟'],
                [1800, '最近 30 分钟'],
                [3600, '最近 1 小时'],
                [86400, '最近 24 小时'],
              ],
              w.since
            )
          )}
          ${field('尾部行数', select('output.lines', [100, 200, 500, 1000, 2000], w.lines))}
          ${field(
            '当前窗口搜索',
            input('output.keyword', w.keyword, '输入关键词', 'maxlength="200"')
          )}
        </div>
        <div id="error" class="error" role="alert"></div>
      </section>
      <section class="card output"><div class="bar"><h2>${esc(type(a))}</h2>
        ${B('pauseOutput', w.paused ? '继续跟踪' : '暂停跟踪', 'soft', w.paused ? 'play' : 'clock')}
      </div>
      <div class="console"><pre id="logText" tabindex="0" aria-label="日志内容"></pre>
        <div class="sync"><span class="dot ${
          w.paused ? 'off' : ''
        }"></span><span id="syncInfo" aria-live="off">${esc(w.info)}</span></div>
      </div></section>
      <p class="footnote">${ic(
        'info',
        15
      )}仅管理员可见。每 5 秒刷新当前窗口，容器重建后旧日志可能不可用。</p>
    </main>`;
  }
  function show() {
    const key = w.keyword.trim().toLowerCase();
    const filtered = key
      ? w.text.split('\n').filter((line) => line.toLowerCase().includes(key))
      : null;
    const output = $('#logText'),
      info = $('#syncInfo');
    if (!output || !info) return;
    const text = filtered ? filtered.join('\n') : w.text;
    if (output.textContent !== text) {
      const stick = output.scrollTop + output.clientHeight >= output.scrollHeight - 45;
      output.textContent = text;
      if (stick) output.scrollTop = output.scrollHeight;
    }
    info.textContent =
      (w.paused ? '已暂停 · ' : '') + (key ? '命中 ' + filtered.length + ' 行 · ' : '') + w.info;
  }
  async function refresh() {
    if (signal.aborted) return;
    if (w.reading) {
      w.pending = true;
      return;
    }
    clearTimeout(timer);
    w.reading = true;
    try {
      const r = await api(
        query('/api/output', { app: a.id, tail: w.lines, since: w.since }),
        undefined,
        signal
      );
      if (signal.aborted || w.pending) return;
      w.text = r.text || '';
      w.info = (w.text ? '已刷新' : '当前窗口没有输出') + ' · ' + stamp(Date.now());
      const identity = isContainer(a)
        ? w.text.split('\n', 1)[0].match(/ · ([a-f0-9]{12})\]$/)?.[1]
        : null;
      if (identity && w.instance && w.instance !== identity) w.replaced = stamp(Date.now());
      if (identity) w.instance = identity;
      if (w.replaced) w.info += ' · 容器已更换于 ' + w.replaced;
      $('#error').textContent = '';
    } catch (e) {
      if (!signal.aborted) {
        w.info = '读取中断，保留上次输出';
        $('#error').textContent = e.message;
      }
    } finally {
      w.reading = false;
      if (!signal.aborted) {
        show();
        if (w.pending) {
          w.pending = false;
          timer = setTimeout(refresh, 0);
        } else if (!w.paused) timer = setTimeout(refresh, 5000);
      }
    }
  }
  function pause() {
    w.paused = !w.paused;
    clearTimeout(timer);
    render();
    show();
    if (!w.paused) return refresh();
  }
  function change(k, v) {
    if (k === 'keyword') {
      w.keyword = v;
      return show();
    }
    w[k] = Number(v);
    return refresh();
  }
  return { html, refresh, pause, change };
}
