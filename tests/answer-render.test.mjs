// Idee bb299e7a: gemeinsamer Baustein renderAnswer (Fragen-Log). Fake-DOM kennt kein echtes innerHTML,
// deshalb: Aufrufe an die (gestubten) Bausteine prüfen; Escaping und javascript: am echten renderMarkdown.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';
import { renderMarkdown } from '../static/markdown.js';

async function boot({ cited = [], html, extra = {} } = {}) {
  installDom();
  const calls = { markdown: [], clickable: [], cited: [] };
  globalThis.__stubs = {
    'i18n.js': { t: (k) => k },
    'markdown.js': { renderMarkdown: (text, opts) => { calls.markdown.push({ text, opts }); return html ?? `<p>${text}</p>`; } },
    'question-sources.js': {
      makeCitationsClickable: (c, s) => calls.clickable.push(s),
      extractCitedSources: (c, s) => { calls.cited.push(s); return cited; },
      buildSourcesList: (list) => Object.assign(makeEl('ol'), { className: 'chat-sources-list', listLength: list.length }),
      ...extra,
    },
  };
  const { renderAnswer } = await importStatic('answer-render.js');
  return { renderAnswer, calls };
}

const SRC = [{ source_id: 's1' }];

test('ohne Quellen: nur Text, [n] bleibt Text, keine Überschrift, Chat-Modus ohne fremde Links', async () => {
  const { renderAnswer, calls } = await boot();
  const el = makeEl();
  renderAnswer(el, 'Antwort [1]');
  assert.equal(el.innerHTML, '<p>Antwort [1]</p>');
  assert.deepEqual(calls.markdown[0].opts, { external: false, links: true });
  assert.equal(calls.clickable.length, 0);
  assert.equal(descendants(el).length, 0);
  renderAnswer(el, 'Antwort [1]', []);
  assert.equal(calls.clickable.length, 0);
});

test('mit Quellen und Zitat: [n] wird Knopf, Liste mit Überschrift „Verwendete Quellen“', async () => {
  const { renderAnswer, calls } = await boot({ cited: SRC });
  const el = makeEl();
  renderAnswer(el, 'Antwort [1]', SRC);
  assert.deepEqual(calls.clickable, [SRC]);
  const kids = descendants(el);
  const heading = kids.find((k) => k.className === 'answer-sources-heading');
  assert.equal(heading.textContent, 'index.usedSourcesHeading');
  assert.ok(kids.some((k) => k.className === 'chat-sources-list' && k.listLength === 1));
});

test('mit Quellen, aber ohne Zitat im Text: keine Überschrift, keine Liste', async () => {
  const { renderAnswer } = await boot({ cited: [] });
  const el = makeEl();
  renderAnswer(el, 'Antwort ohne Nummer', SRC);
  assert.equal(descendants(el).length, 0);
});

test('HTML im Antworttext erscheint als Text; javascript:-Adressen werden nie Link', () => {
  const html = renderMarkdown('<script>alert(1)</script> <img src=x onerror=alert(2)>', { external: false });
  assert.ok(!html.includes('<script'), html);
  assert.ok(!html.includes('<img'), html);
  assert.ok(html.includes('&lt;script&gt;'), html);
  for (const url of ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', 'data:text/html,x']) {
    assert.ok(!renderMarkdown(`[x](${url})`, { external: false }).includes('<a '), url);
  }
});

const LINKS = '<p>A <a href="/admin">intern</a> B <a href="https://x.example">extern</a> [1]</p>';

test('links: false macht alle Links des Antworttexts (auch interne) zu Text, auch mit Sonderzeichen im Linktext', async () => {
  const { renderAnswer, calls } = await boot();
  renderAnswer(makeEl(), 'x', [], { links: false });
  assert.equal(calls.markdown[0].opts.links, false);
  for (const sep of ['', '\r', '\u2028', '\u2029', '**']) {
    for (const url of ['/api/auth/verify?token=x', 'https://x.example', '//x.example']) {
      const html = renderMarkdown(`[a${sep}b](${url})`, { external: false, links: false });
      assert.ok(!html.includes('<a') && !html.includes(url), JSON.stringify(html));
    }
  }
});

test('ohne links-Option bleiben Links erhalten (Expertenbewertung wie Chat)', async () => {
  const { renderAnswer } = await boot({ html: LINKS });
  const el = makeEl();
  renderAnswer(el, 'x', []);
  assert.equal(el.innerHTML, LINKS);
});

test('Bilder wie im Chat: Bild im Text und Bildleiste mit allen Quellen, vor „Verwendete Quellen“', async () => {
  const order = [];
  const { renderAnswer } = await boot({ cited: SRC, extra: {
    placeInlineImage: (c, s) => order.push(['inline', s]),
    refreshImageStrip: (c, cited, s) => order.push(['strip', cited, s, descendants(c).length]),
  } });
  renderAnswer(makeEl(), 'Antwort [1] [bild:1.1]', SRC);
  assert.deepEqual(order, [['inline', SRC], ['strip', SRC, SRC, 0]]);
});

test('ohne Quellen läuft placeInlineImage trotzdem (Marker verschwindet)', async () => {
  const seen = [];
  const { renderAnswer } = await boot({ extra: { placeInlineImage: (c, s) => seen.push(s) } });
  renderAnswer(makeEl(), 'Text [bild:1.1]');
  assert.deepEqual(seen, [[]]);
});
