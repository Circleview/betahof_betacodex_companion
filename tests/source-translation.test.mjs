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

function mount(src = SRC()) {
  const shown = [];
  const box = buildSourceTranslation(src, { showText: (text) => shown.push(text), aiIcon: () => installDomEl() });
  return { box, shown, src };
}
const installDomEl = () => globalThis.document.createElement('span');

test('kein Knopf: DE-Oberfläche, englische Quelle, ohne chunk_id, geschützt, gelöscht, ohne Text', () => {
  assert.ok(mount().box);
  globalThis.__lang = 'de';
  assert.equal(mount().box, null);
  globalThis.__lang = 'en';
  assert.equal(mount({ ...SRC(), text_lang: 'en' }).box, null);
  assert.equal(mount({ ...SRC(), text_lang: null }).box, null);
  assert.equal(mount({ ...SRC(), chunk_id: undefined }).box, null);
  assert.equal(mount({ ...SRC(), restricted: true }).box, null);
  assert.equal(mount({ ...SRC(), deleted: true }).box, null);
  assert.equal(mount({ ...SRC(), text: '' }).box, null);
});

test('Klick holt die Übersetzung (POST mit chunk_id und angezeigtem Text) und ersetzt den Text; zweiter Klick zeigt das Original', async () => {
  const { box, shown } = mount();
  const btn = button(box);
  assert.equal(btn.textContent.includes('common.translateButton'), true);
  await btn.dispatch('click');
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/chunk-translation');
  assert.equal(calls[0].method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].body), { chunk_id: 'c1', text: SRC().text });
  assert.deepEqual(shown, ['# Chapter\nThis is the original text. Important sentence here.']);
  assert.ok(texts(box).includes('common.translateNote|{"lang":"German"}'), 'Hinweis nennt die Sprache aus text_lang');
  assert.ok(btn.textContent.includes('common.translateShowOriginal'));
  assert.equal(btn.title, 'common.translateShowOriginalTitle');
  await btn.dispatch('click');
  assert.deepEqual(shown.at(-1), null, 'null = Original mit Markierung');
  assert.ok(btn.textContent.includes('common.translateButton'));
});

test('Hinweis nennt die Sprache der Quelle, nicht fest Deutsch', async () => {
  const { box } = mount({ ...SRC(), text_lang: 'fr' });
  await button(box).dispatch('click');
  assert.ok(texts(box).includes('{"lang":"French"}'));
});

test('erneutes Öffnen lädt nicht neu (Cache je chunk_id), Doppelklick löst nur einen Aufruf aus', async () => {
  const first = mount({ ...SRC(), chunk_id: 'ccache' });
  const b = button(first.box);
  await Promise.all([b.dispatch('click'), b.dispatch('click')]);
  assert.equal(calls.length, 1);
  const again = mount({ ...SRC(), chunk_id: 'ccache' });
  await button(again.box).dispatch('click');
  assert.equal(calls.length, 1);
  assert.equal(again.shown.length, 1);
});

test('Fehler: Original bleibt stehen, Meldung sichtbar, neuer Versuch möglich', async () => {
  respond = () => json({ detail: 'Übersetzung gerade nicht möglich' }, 502);
  const { box, shown } = mount({ ...SRC(), chunk_id: 'cfail' });
  const btn = button(box);
  await btn.dispatch('click');
  assert.deepEqual(shown, []);
  assert.equal(status(box).textContent, 'Übersetzung gerade nicht möglich');
  assert.equal(btn.disabled, false);
  assert.ok(btn.textContent.includes('common.translateButton'));
  respond = () => json({ translation: 'Done' });
  await btn.dispatch('click');
  assert.equal(calls.length, 2);
  assert.deepEqual(shown, ['Done']);
  assert.equal(status(box).textContent, '');
});

test('Fehler ohne lesbare Meldung: Standardtext; Netzwerkfehler ebenso', async () => {
  respond = () => new Response('kaputt', { status: 502 });
  const a = mount({ ...SRC(), chunk_id: 'cx1' });
  await button(a.box).dispatch('click');
  assert.equal(status(a.box).textContent, 'common.translateError');
  respond = () => { throw new TypeError('Failed to fetch'); };
  const b = mount({ ...SRC(), chunk_id: 'cx2' });
  await button(b.box).dispatch('click');
  assert.equal(status(b.box).textContent, 'common.translateError');
  respond = () => json({ detail: [{ msg: 'x' }] }, 422);
  const c = mount({ ...SRC(), chunk_id: 'cx3' });
  await button(c.box).dispatch('click');
  assert.equal(status(c.box).textContent, 'common.translateError');
});

test('veralteter Ausschnitt: Server antwortet 409, dessen Meldung erscheint, nichts wird ersetzt', async () => {
  respond = () => json({ detail: 'This source has changed since your answer. Please ask again.' }, 409);
  const { box, shown } = mount({ ...SRC(), chunk_id: 'cold' });
  await button(box).dispatch('click');
  assert.deepEqual(shown, []);
  assert.equal(status(box).textContent, 'This source has changed since your answer. Please ask again.');
});

test('gleiche chunk_id, anderer Text: neue Anfrage statt Cache-Treffer', async () => {
  const a = mount({ ...SRC(), chunk_id: 'ckey' });
  await button(a.box).dispatch('click');
  const b = mount({ ...SRC(), chunk_id: 'ckey', text: 'Ein geänderter Ausschnitt mit anderem Text.' });
  await button(b.box).dispatch('click');
  assert.equal(calls.length, 2);
  assert.equal(JSON.parse(calls[1].body).text, 'Ein geänderter Ausschnitt mit anderem Text.');
});

test('Zählung: cite_translate einmal je Karte, auch bei Fehler, Zurückschalten zählt nicht', async () => {
  respond = () => json({ detail: 'x' }, 502);
  const { box } = mount({ ...SRC(), chunk_id: 'ccount' });
  const btn = button(box);
  await btn.dispatch('click');
  respond = () => json({ translation: 'T' });
  await btn.dispatch('click');
  await btn.dispatch('click'); // zurück zum Original
  await btn.dispatch('click'); // erneut übersetzen
  assert.deepEqual(globalThis.__tracked, [['cite_translate', 'L1']]);
  const other = mount({ ...SRC(), chunk_id: 'ccount2' });
  await button(other.box).dispatch('click');
  assert.equal(globalThis.__tracked.length, 2);
});

test('Quellenobjekt bleibt unverändert (kein Übersetzungstext in Speicher oder Handoff)', async () => {
  const src = { ...SRC(), chunk_id: 'cstore' };
  const before = JSON.stringify(src);
  const { box } = mount(src);
  await button(box).dispatch('click');
  assert.equal(JSON.stringify(src), before);
});

// ---- Karte (buildSourceInfo): Text wird ersetzt, HTML bleibt Text, Original samt Markierung kehrt zurück ----
test('Karte: Übersetzung ersetzt Kapitel und Text, HTML erscheint als Text, Rückweg zeigt die Markierung', async () => {
  respond = () => json({ translation: '# Chapter <b>x</b>\nBody <img src=x onerror=alert(1)>' });
  const src = { ...SRC(), chunk_id: 'ccard' };
  const card = buildSourceInfo(src, 'Wichtiger Satz hier.');
  const excerpt = find(card, (e) => e.className === 'citation-card-text');
  const marks = () => descendants(excerpt).filter((e) => e.className === 'citation-highlight');
  assert.equal(marks().length, 1);
  const quotes = () => descendants(excerpt).filter((e) => e.title === 'common.sourceQuoteTooltip').length;
  assert.equal(quotes(), 1);
  const host = find(card, (e) => e.className === 'citation-card-body');
  assert.equal(host.lang, 'de');
  const btn = button(find(card, (e) => e.className === 'source-translation'));
  await btn.dispatch('click');
  assert.equal(host.lang, 'en');
  const shownText = texts(excerpt);
  assert.equal(quotes(), 0); // Übersetzung ist kein wörtliches Zitat
  assert.ok(shownText.includes('Chapter <b>x</b>') && shownText.includes('Body <img src=x onerror=alert(1)>'));
  assert.equal(marks().length, 0);
  assert.ok(!texts(excerpt).includes('Originaltext'));
  assert.equal(descendants(excerpt).some((e) => (e.innerHTML || '').includes('onerror')), false);
  await btn.dispatch('click');
  assert.equal(marks().length, 1);
  assert.equal(marks()[0].textContent, 'Wichtiger Satz hier.');
  assert.ok(texts(excerpt).includes('Originaltext'));
});

test('Karte: lange Übersetzung wird an der Stelle des Zitats gekürzt, übersetzt wird der ganze Chunk', async () => {
  const many = (word) => Array.from({ length: 80 }, (_, i) => `${word} ${i} bringt etwas Text mit.`).join(' ');
  respond = () => json({ translation: many('Sentence') });
  const src = { ...SRC(), chunk_id: 'clang', text: many('Satz') };
  const card = buildSourceInfo(src, 'Satz 60 bringt etwas Text mit.');
  const host = find(card, (e) => e.className === 'citation-card-body');
  await button(find(card, (e) => e.className === 'source-translation')).dispatch('click');
  const shown = texts(host);
  assert.ok(shown.includes('Sentence 60 ') && !shown.includes('Sentence 10 ') && shown.length < 1300);
});

test('Karte: DE-Oberfläche und englische Quelle bekommen keinen Knopf', () => {
  globalThis.__lang = 'de';
  assert.equal(find(buildSourceInfo(SRC(), null), (e) => e.className === 'source-translation'), undefined);
  globalThis.__lang = 'en';
  assert.equal(find(buildSourceInfo({ ...SRC(), text_lang: 'en' }, null), (e) => e.className === 'source-translation'), undefined);
});
