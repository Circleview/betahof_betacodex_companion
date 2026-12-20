// Idee daea2459: KI-Übersetzung des Quellen-Ausschnitts (static/source-translation.js) mit Fake-DOM.
// i18n und Tracking sind Stubs mit festen Funktionen (die Module werden nur einmal geladen).
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

globalThis.__lang = 'en';
globalThis.__tracked = [];
globalThis.__stubs = {
  'i18n.js': { getLang: () => globalThis.__lang, t: (k, p) => (p ? `${k}|${JSON.stringify(p)}` : k) },
  'source-tracking.js': { track: (...a) => globalThis.__tracked.push(a), logIdOf: () => 'L1', areaOf: () => null },
  'auth.js': { hasRole: () => false, currentUserEmail: () => null },
  'markdown.js': { renderMarkdown: (s) => s },
  'conversation-handoff.js': { createConversationHandoffToken: async () => null },
};

const { buildSourceTranslation } = await importStatic('source-translation.js');
const { buildSourceInfo } = await importStatic('question-sources.js');

const SRC = () => ({
  source_id: 's1', chunk_id: 'c1', title: 'Titel', text_lang: 'de', url: 'https://beispiel.org/a.pdf',
  text: '# Kapitel\nDas ist der Originaltext. Wichtiger Satz hier.', authors: [], date: null,
});
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });
const tick = (ms = 10) => new Promise((r) => setTimeout(r, ms));
const texts = (el) => [el, ...descendants(el)].map((e) => e.textContent).filter(Boolean).join('|');
const find = (el, pred) => descendants(el).find(pred);
const button = (box) => find(box, (e) => e.tagName === 'BUTTON');
const status = (box) => find(box, (e) => (e.className || '').includes('source-translation-status'));

let calls;
let respond;
beforeEach(() => {
  installDom();
  globalThis.__lang = 'en';
  globalThis.__tracked = [];
  calls = [];
  respond = () => json({ translation: '# Chapter\nThis is the original text. Important sentence here.' });
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url, method: init.method, body: init.body, headers: init.headers });
    return respond();
  };
});

// Übersetzung startet beim Bauen der Karte; mount wartet, bis sie (oder der Fehler) da ist.
async function mount(src = SRC(), opts = {}) {
  const shown = [];
  const box = buildSourceTranslation(src, { showText: (r) => shown.push(r && r.translation), aiIcon: () => installDomEl(), ...opts });
  const loading = box && button(box).textContent;
  await tick();
  return { box, shown, src, loading };
}
const installDomEl = () => globalThis.document.createElement('span');

test('keine Übersetzung: DE-Oberfläche, englische Quelle, ohne chunk_id, geschützt, gelöscht, ohne Text', async () => {
  globalThis.__lang = 'de';
  assert.equal((await mount()).box, null);
  globalThis.__lang = 'en';
  for (const extra of [{ text_lang: 'en' }, { text_lang: null }, { chunk_id: undefined }, { restricted: true }, { deleted: true }, { text: '' }]) {
    assert.equal((await mount({ ...SRC(), ...extra })).box, null);
  }
  assert.equal(calls.length, 0);
  assert.deepEqual(globalThis.__tracked, []);
});

test('Öffnen übersetzt sofort ohne Klick; Knopf wechselt zwischen Übersetzung und Original', async () => {
  const { box, shown, loading } = await mount(SRC(), { excerpt: 'Wichtiger Satz hier.', quote: 'Satz' });
  const btn = button(box);
  const EN = '# Chapter\nThis is the original text. Important sentence here.';
  assert.equal(loading, 'common.translateLoading');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/chunk-translation');
  assert.equal(calls[0].method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].body), { chunk_id: 'c1', text: SRC().text, excerpt: 'Wichtiger Satz hier.', quote: 'Satz' });
  assert.deepEqual(shown, ['', EN], 'beim Laden kein fremdsprachiger Text');
  assert.ok(texts(box).includes('common.translateNote|{"lang":"German"}'), 'Hinweis nennt die Sprache aus text_lang');
  assert.equal(btn.textContent, 'common.translateShowOriginal|{"lang":"German"}');
  assert.equal(btn.title, 'common.translateShowOriginalTitle');
  const note = find(box, (e) => e.className === 'source-translation-note');
  assert.equal(note.hidden, false);
  await btn.dispatch('click');
  assert.equal(shown.at(-1), null, 'null = Original mit Markierung');
  assert.equal(note.hidden, true);
  assert.equal(btn.textContent, 'common.translateButton');
  await btn.dispatch('click');
  assert.equal(shown.at(-1), EN);
  assert.equal(calls.length, 1, 'zurück zur Übersetzung ohne neuen Aufruf');
});

test('Hinweis nennt die Sprache der Quelle, nicht fest Deutsch', async () => {
  const { box } = await mount({ ...SRC(), text_lang: 'fr' });
  assert.ok(texts(box).includes('{"lang":"French"}'));
});

test('gleiche Stelle wird nur einmal geladen, auch gleichzeitig; andere Stelle oder anderer Text neu', async () => {
  const src = { ...SRC(), chunk_id: 'ccache' };
  await Promise.all([mount(src), mount(src)]);
  await mount(src);
  assert.equal(calls.length, 1);
  await mount(src, { excerpt: 'Wichtiger Satz hier.' });
  assert.equal(calls.length, 2);
  await mount({ ...src, text: 'Ein geänderter Ausschnitt mit anderem Text.' });
  assert.equal(calls.length, 3);
});

test('Fehler: Original erscheint, Meldung sichtbar, neuer Versuch per Knopf', async () => {
  respond = () => json({ detail: 'Übersetzung gerade nicht möglich' }, 502);
  const { box, shown } = await mount({ ...SRC(), chunk_id: 'cfail' });
  const btn = button(box);
  assert.deepEqual(shown, ['', null]);
  assert.equal(status(box).textContent, 'Übersetzung gerade nicht möglich');
  assert.equal(btn.disabled, false);
  assert.equal(btn.textContent, 'common.translateButton');
  respond = () => json({ translation: 'Done' });
  await btn.dispatch('click');
  assert.equal(calls.length, 2);
  assert.equal(shown.at(-1), 'Done');
  assert.equal(status(box).textContent, '');
});

test('Fehler ohne lesbare Meldung: Standardtext; Netzwerkfehler ebenso', async () => {
  respond = () => new Response('kaputt', { status: 502 });
  assert.equal(status((await mount({ ...SRC(), chunk_id: 'cx1' })).box).textContent, 'common.translateError');
  respond = () => { throw new TypeError('Failed to fetch'); };
  assert.equal(status((await mount({ ...SRC(), chunk_id: 'cx2' })).box).textContent, 'common.translateError');
  respond = () => json({ detail: [{ msg: 'x' }] }, 422);
  assert.equal(status((await mount({ ...SRC(), chunk_id: 'cx3' })).box).textContent, 'common.translateError');
});

test('Zählung: cite_translate einmal je geöffneter Karte, auch bei Fehler; Umschalten zählt nicht', async () => {
  respond = () => json({ detail: 'x' }, 502);
  const { box } = await mount({ ...SRC(), chunk_id: 'ccount' });
  respond = () => json({ translation: 'T' });
  for (let i = 0; i < 3; i += 1) await button(box).dispatch('click');
  assert.deepEqual(globalThis.__tracked, [['cite_translate', 'L1']]);
  await mount({ ...SRC(), chunk_id: 'ccount2' });
  assert.equal(globalThis.__tracked.length, 2);
});

test('Quellenobjekt bleibt unverändert (kein Übersetzungstext in Speicher oder Handoff)', async () => {
  const src = { ...SRC(), chunk_id: 'cstore' };
  const before = JSON.stringify(src);
  await mount(src);
  assert.equal(JSON.stringify(src), before);
});

// ---- Karte (buildSourceInfo): Text wird ersetzt, HTML bleibt Text, Original samt Markierung kehrt zurück ----
test('Karte: Übersetzung steht sofort da, mit Markierung und Anführungszeichen; HTML bleibt Text; Original per Klick', async () => {
  respond = () => json({ translation: '# Chapter <b>x</b>\nBody <img src=x onerror=alert(1)> Important.', highlight: 'Important.' });
  const src = { ...SRC(), chunk_id: 'ccard' };
  const card = buildSourceInfo(src, 'Wichtiger Satz hier.');
  const excerpt = find(card, (e) => e.className === 'citation-card-text');
  const marks = () => descendants(excerpt).filter((e) => e.className === 'citation-highlight').map((e) => e.textContent);
  const titled = (title) => descendants(excerpt).filter((e) => e.title === title).length;
  const host = find(card, (e) => e.className === 'citation-card-body');
  assert.ok(!texts(excerpt).includes('Originaltext'), 'beim Laden kein Deutsch');
  await tick();
  assert.equal(host.lang, 'en');
  const shownText = texts(excerpt);
  assert.ok(shownText.includes('Chapter <b>x</b>') && shownText.includes('Body <img src=x onerror=alert(1)>'));
  assert.equal(descendants(excerpt).some((e) => (e.innerHTML || '').includes('onerror')), false);
  assert.deepEqual(marks(), ['Important.']);
  assert.deepEqual([titled('common.translatedQuoteTooltip'), titled('common.sourceQuoteTooltip')], [1, 0]);
  await button(find(card, (e) => e.className === 'source-translation')).dispatch('click');
  assert.equal(host.lang, 'de');
  assert.deepEqual(marks(), ['Wichtiger Satz hier.']);
  assert.deepEqual([titled('common.translatedQuoteTooltip'), titled('common.sourceQuoteTooltip')], [0, 1]);
  assert.ok(texts(excerpt).includes('Originaltext'));
});

test('Karte: Reihenfolge Text, KI-Hinweis, eigene Zeile mit den Quellen-Links', () => {
  const card = buildSourceInfo({ ...SRC(), chunk_id: 'corder', url: 'https://beispiel.org/a' }, null);
  const order = card.children.map((e) => e.className).slice(-3);
  assert.deepEqual(order, ['citation-card-text', 'source-translation', 'citation-card-text citation-card-links']);
  const links = (el) => descendants(el).filter((e) => e.tagName === 'A').length;
  assert.deepEqual([links(card.children.at(-3)), links(card.children.at(-1))], [0, 2]);
});

test('Karte: lange Quelle schickt nur die gezeigte Stelle samt Zitat, „…“ wie im Original', async () => {
  const many = (word) => Array.from({ length: 80 }, (_, i) => `${word} ${i} bringt etwas Text mit.`).join(' ');
  respond = () => json({ translation: 'x'.repeat(1600), highlight: null });
  const src = { ...SRC(), chunk_id: 'clang', text: many('Satz') };
  const card = buildSourceInfo(src, 'Satz 60 bringt etwas Text mit.');
  await tick();
  const body = JSON.parse(calls[0].body);
  assert.equal(body.text, src.text);
  assert.equal(body.quote, 'Satz 60 bringt etwas Text mit.');
  assert.ok(src.text.includes(body.excerpt) && body.excerpt.includes(body.quote) && body.excerpt.length <= 1250);
  const host = find(card, (e) => e.className === 'citation-card-body');
  assert.ok(texts(host).includes(`… ${'x'.repeat(1600)}`), 'Übersetzung wird nicht noch einmal gekürzt');
  const last = buildSourceInfo({ ...src, chunk_id: 'cend' }, 'Satz 79 bringt etwas Text mit.');
  await tick();
  assert.ok(!texts(find(last, (e) => e.className === 'citation-card-body')).includes('x …'));
});

test('Karte: DE-Oberfläche und englische Quelle bekommen keinen Knopf', () => {
  globalThis.__lang = 'de';
  assert.equal(find(buildSourceInfo(SRC(), null), (e) => e.className === 'source-translation'), undefined);
  globalThis.__lang = 'en';
  assert.equal(find(buildSourceInfo({ ...SRC(), text_lang: 'en' }, null), (e) => e.className === 'source-translation'), undefined);
});
