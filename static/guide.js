// Offline and served guides share the same, strictly local navigation.
(() => {
  const $ = (s) => document.querySelector(s);
  const all = (s) => Array.from(document.querySelectorAll(s));
  const links = all('nav a');
  const chapters = all('main > section:not(#results)');
  const input = $('#lookup input');
  const select = $('aside select');
  const main = $('main');
  let position = 0;
  let current;
  const clean = (s) => s.trim().toLowerCase().replace(/\s+/g, '');

  for (const link of links) select.add(new Option(link.textContent, link.hash));
  function showGroup(buttons, pages, index) {
    buttons.forEach((el, i) => el.setAttribute('aria-pressed', String(index === i)));
    pages.forEach((el, i) => {
      el.hidden = i !== index;
    });
  }
  const steps = all('#steps button');
  function step(i) {
    position = Math.min(steps.length - 1, Math.max(i, 0));
    showGroup(steps, all('.example article'), position);
    $('#count').textContent = '第 ' + (position + 1) + ' 步 / 共 ' + steps.length + ' 步';
    $('#back').disabled = position === 0;
    $('#next').hidden = position === steps.length - 1;
    $('#finish').hidden = !$('#next').hidden;
  }
  steps.forEach((button, i) => button.addEventListener('click', () => step(i)));
  $('#next').addEventListener('click', () => {
    step(position + 1);
    if ($('#next').hidden) $('#finish').focus({ preventScroll: true });
  });
  $('#back').addEventListener('click', () => step(position - 1));
  step(0);
  const outcomes = all('#outcomes button');
  const answer = (i) => showGroup(outcomes, all('#answers article'), i);
  outcomes.forEach((b, i) => b.addEventListener('click', () => answer(i)));
  answer(0);

  function readChapter(focus = true) {
    input.value = '';
    $('#results').hidden = true;
    current = chapters.find((s) => '#' + s.id === location.hash) || chapters[0];
    for (const chapter of chapters) chapter.hidden = chapter !== current;
    for (const a of links) {
      if (a.hash === '#' + current.id) a.setAttribute('aria-current', 'page');
      else a.removeAttribute('aria-current');
    }
    select.value = '#' + current.id;
    document.title = current.querySelector('h1').textContent + ' · FastLog 接入指引';
    if (focus) main.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
  window.addEventListener('hashchange', () => readChapter());
  select.addEventListener('change', () => {
    location.hash = select.value;
  });
  document.addEventListener('click', (e) => {
    const link = e.target.closest('a[href^="#"]');
    if (link && !e.ctrlKey && !e.metaKey && link.hash === location.hash) {
      e.preventDefault();
      readChapter();
    }
  });
  readChapter(false);

  // Reuse the visible explanations. A result jumps to the matching entry,
  // including opening the relevant answer when the chapter has several.
  const entries = [];
  for (const page of chapters) {
    for (const el of page.querySelectorAll(
      'dt,details,article,li,.tip,.lead,.diagram,section > p:not(.lead)'
    )) {
      let title = page.querySelector('h1').textContent;
      let body = el;
      if (el.matches('dt')) {
        title = el.textContent;
        body = el.nextElementSibling;
      } else if (el.matches('details')) {
        title = el.querySelector('summary').textContent;
        body = el.querySelector('p');
      } else if (el.matches('article')) {
        const i = Array.from(el.parentElement.querySelectorAll('article')).indexOf(el);
        title = (page.id === 'start' ? steps : outcomes)[i].textContent;
        body = el.querySelector('p');
      }
      const text = body.textContent.trim();
      entries.push({ page, el, title, text, key: clean(title + text + el.textContent) });
    }
  }
  function search() {
    const q = clean(input.value);
    if (!q) return readChapter(false);
    for (const page of chapters) page.hidden = true;
    $('#results').hidden = false;
    const matches = entries
      .filter((item) => item.key.includes(q))
      .sort((a, b) => Number(clean(b.title).includes(q)) - Number(clean(a.title).includes(q)));
    $('#summary').textContent = matches.length
      ? '找到 ' + matches.length + ' 条说明'
      : '没有找到。试试更短的词，比如「端口」「入口」或「版本」。';
    $('#matches').replaceChildren();
    for (const item of matches) {
      const button = document.createElement('button');
      button.type = 'button';
      const title = document.createElement('b');
      title.textContent = item.title;
      const preview = document.createElement('span');
      preview.textContent = item.text;
      button.append(title, preview);
      button.addEventListener('click', () => {
        const { el, page } = item;
        history.replaceState(null, '', '#' + page.id);
        readChapter(false);
        if (el.matches('details')) el.open = true;
        if (el.matches('article')) {
          const i = Array.from(el.parentElement.querySelectorAll('article')).indexOf(el);
          if (page.id === 'start') step(i);
          else answer(i);
        }
        el.tabIndex = -1;
        el.focus({ preventScroll: true });
        el.scrollIntoView({ block: 'center' });
      });
      $('#matches').append(button);
    }
    window.scrollTo(0, 0);
  }
  input.addEventListener('input', (e) => {
    if (!e.isComposing) search();
  });
  input.addEventListener('compositionend', search);
  $('#lookup').addEventListener('submit', (e) => {
    e.preventDefault();
    search();
  });
  $('#clear').addEventListener('click', () => {
    readChapter(false);
    input.focus();
  });
})();
