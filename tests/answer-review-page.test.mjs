// Idee f92ffd8c: Verhalten des echten static/answer-review.js (Diktat je Karte, Weitergehen, Sperre) mit Fake-DOM.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const tick = (ms = 20) => new Promise((r) => setTimeout(r, ms));
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });
const ENTRY = {
  entry_id: 'e1', text: 'Frage?', title: null, ranks: {}, bad: [], feedback: {},
  turns: [{ question: 'Frage?', answers: [1, 2, 3].map((n) => ({ slot: n, text: `Antwort ${n}`, sources: [] })) }],
};

async function boot({ feedback, skip } = {}) {
  const dom = installDom();
  dom.doc.querySelector = () => makeEl();
  const inst = [];
  class Rec {
    constructor() { inst.push(this); }
    start() { if (Rec.throwNext) { Rec.throwNext = false; throw new Error('InvalidState'); } }
    stop() { if (!Rec.hang) queueMicrotask(() => this.onend?.()); }
  }
  dom.win.SpeechRecognition = Rec;
  const calls = [];
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url, method: init.method || 'GET', body: init.body, keepalive: init.keepalive });
    if (url.endsWith('/status')) return json({ enabled: true });
    if (url.endsWith('/next')) return json(ENTRY);
    if (url.endsWith('/feedback')) return feedback ? feedback(init) : json({ ok: true });
    if (url.endsWith('/skip')) return skip ? skip() : json({ ok: true });
    return json({ ok: true });
  };
  globalThis.__stubs = {
    'i18n.js': { t: (k) => k, getLang: () => 'de', initI18n: async () => {} },
    'auth.js': { initAuth: async () => {} },
    'markdown.js': { renderMarkdown: (s) => s },
    'question-sources.js': { makeCitationsClickable() {}, buildSourcesList: () => makeEl(), extractCitedSources: () => [] },
  };
  await importStatic('answer-review.js');
  await tick();
  const cardsEl = dom.byId['review-cards'];
  if (process.env.DBG) console.log('DBG', cardsEl.children.length, dom.byId['review-status'].textContent);
  const all = descendants(cardsEl);
  const by = (cls) => all.filter((e) => String(e.className).split(' ').includes(cls));
  const ta = by('review-feedback-text');
  const mic = by('review-feedback-mic');
  const toggle = by('review-feedback-toggle');
  return { dom, Rec, inst, calls, cardsEl, ta, mic, toggle, skipBtn: dom.byId['review-skip'], nextBtn: dom.byId['review-next'], status: dom.byId['review-status'] };
}
const say = (rec, text) => rec.onresult({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal: true })] });
const skips = (s) => s.calls.filter((c) => c.url.endsWith('/skip'));

test('Seite baut je Karte Feld, Mikrofon und Knopf', async () => {
  const s = await boot();
  assert.equal(s.ta.length, 3);
  assert.equal(s.mic.length, 3);
  assert.equal(s.mic[0].hidden, false);
});

test('Diktat hängt an vorhandenen Text an; letzter Text kommt an, Feld danach nicht readOnly', async () => {
  const s = await boot();
  s.ta[0].value = 'Vorher';
  await s.mic[0].dispatch('click');
  assert.equal(s.ta[0].readOnly, true);
  say(s.inst[0], 'Hallo');
  await s.mic[0].dispatch('click'); // Stopp: onend meldet false, dann den Text
  await tick();
  assert.equal(s.ta[0].value, 'Vorher Hallo');
  assert.equal(s.ta[0].readOnly, false);
});

test('spätes Transkript von Karte 1 nach dem Wechsel auf Karte 2 ändert nichts', async () => {
  const s = await boot();
  await s.mic[0].dispatch('click');
  say(s.inst[0], 'eins');
  await s.mic[1].dispatch('click'); // stoppt Karte 1, wartet, startet Karte 2
  await tick();
  assert.equal(s.ta[0].value, 'eins');
  assert.equal(s.ta[0].readOnly, false);
  assert.equal(s.ta[1].readOnly, true);
  say(s.inst[0], 'spät');
  say(s.inst[1], 'zwei');
  assert.equal(s.ta[0].value, 'eins');
  assert.equal(s.ta[1].value, 'zwei');
});

test('start() wirft: Feld bleibt beschreibbar, Mikrofon nicht in Aufnahme', async () => {
  const s = await boot();
  s.Rec.throwNext = true;
  await s.mic[0].dispatch('click');
  await tick();
  assert.equal(s.ta[0].readOnly, false);
  assert.equal(s.mic[0].classList.contains('recording'), false);
});

test('hängende alte Aufnahme (über 1,5 s): Sitzung verworfen, Feld nicht readOnly, neue startet nicht', async () => {
  const s = await boot();
  await s.mic[0].dispatch('click');
  s.Rec.hang = true;
  await s.mic[1].dispatch('click');
  assert.equal(s.ta[0].readOnly, false);
  assert.equal(s.mic[0].classList.contains('recording'), false);
  assert.equal(s.ta[1].readOnly, false);
  assert.equal(s.mic[1].classList.contains('recording'), false);
});

test('Doppelklick auf Zurückstellen sendet genau ein skip', async () => {
  const s = await boot();
  await Promise.all([s.skipBtn.dispatch('click'), s.skipBtn.dispatch('click')]);
  await tick();
  assert.equal(skips(s).length, 1);
});

test('Sperre endet im Fehlerpfad: skip wirft, danach geht ein neues skip', async () => {
  let fail = true;
  const s = await boot({ skip: () => { if (fail) throw new Error('offline'); return json({ ok: true }); } });
  await s.skipBtn.dispatch('click');
  await tick();
  assert.equal(s.cardsEl.inert, false);
  fail = false;
  await s.skipBtn.dispatch('click');
  await tick();
  assert.equal(skips(s).length, 2);
});

test('Weitergehen: Feedback geht vor skip raus, scheitert es, kommt der Hinweis und es geht trotzdem weiter', async () => {
  const s = await boot({ feedback: () => json({ detail: 'x' }, 500) });
  s.ta[1].value = 'Text';
  await s.ta[1].dispatch('input');
  await s.skipBtn.dispatch('click');
  await tick();
  const order = s.calls.map((c) => c.url.split('/').pop());
  assert.ok(order.indexOf('feedback') < order.indexOf('skip'));
  assert.equal(skips(s).length, 1);
  assert.equal(s.status.textContent, 'answerReview.feedback.lost');
  assert.equal(s.cardsEl.inert, false);
});

test('Feedback-PUT sendet immer keepalive', async () => {
  const s = await boot();
  s.ta[0].value = 'a';
  await s.ta[0].dispatch('input');
  await s.skipBtn.dispatch('click');
  await tick();
  const puts = s.calls.filter((c) => c.url.endsWith('/feedback'));
  assert.ok(puts.length >= 1);
  assert.ok(puts.every((c) => c.keepalive === true));
});

test('Rang-Fehler: schlägt das Feedback-Senden fehl und kommt ein anderer Eintrag, erscheint der Hinweis', async () => {
  let n = 0;
  const s = await boot({ feedback: () => json({ detail: 'x' }, 500) });
  const orig = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => {
    if (init.method === 'PUT' && !url.endsWith('/feedback')) return json({ detail: 'Rang' }, 400);
    if (url.endsWith('/next')) { n += 1; return json({ ...ENTRY, entry_id: 'e2' }); }
    return orig(url, init);
  };
  s.ta[0].value = 'Text';
  await s.ta[0].dispatch('input');
  const rank = descendants(s.cardsEl).find((e) => e.className.includes('review-rank--1'));
  await rank.dispatch('click');
  await tick(100);
  assert.ok(n >= 1);
  assert.match(s.status.textContent, /answerReview\.feedback\.lost/);
});
