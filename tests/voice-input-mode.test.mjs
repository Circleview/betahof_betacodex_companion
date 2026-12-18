// input_mode (voice/text) im Body von POST /api/ask: führt das echte static/question.js und speech.js in Node aus.
// Browser-APIs sind Fakes (tests/helpers/fake-dom.mjs), schwere Nachbarmodule Stubs (tests/helpers/stub-loader.mjs).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { installDom, installFakeRecognition, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const tick = (ms = 20) => new Promise((r) => setTimeout(r, ms));

async function boot({ failFirstAsk = false } = {}) {
  const dom = installDom();
  const rec = installFakeRecognition();
  const asks = [];
  let failures = failFirstAsk ? 1 : 0;
  globalThis.fetch = async (url, init) => {
    if (url !== '/api/ask') return new Response('{}', { status: 200 });
    asks.push(JSON.parse(init.body));
    if (failures > 0) { failures -= 1; return new Response('{"detail":"Fehler"}', { status: 500 }); }
    const lines = [{ type: 'answer', answer: 'Antwort' }, { type: 'done', sources: [] }];
    return new Response(lines.map((l) => JSON.stringify(l)).join('\n') + '\n', { status: 200 });
  };
  globalThis.__stubs = {
    'i18n.js': { t: (k) => k, getLang: () => 'de', initI18n: async () => {}, setLang: async () => {}, detectTextLanguage: () => null },
    'auth.js': { initAuth: async () => {}, onAuthChange: () => {} },
    'turnstile.js': { createTurnstileWidget: async () => ({ getToken: () => 'tok', reset() {} }) },
    'markdown.js': { renderMarkdown: (s) => s },
    'question-sources.js': { buildChatMessage: () => ({ message: makeEl(), bubble: makeEl() }), buildTypingIndicator: () => makeEl() },
    'conversation-handoff.js': { CONVERSATION_STORAGE_KEY: 'conv', CONVERSATION_ID_STORAGE_KEY: 'convId', consumeConversationHandoffToken: () => null },
    'autosize-input.js': {},
    'answer-feedback.js': { buildAnswerFeedback: () => makeEl() },
    'answer-rating.js': { buildAnswerRating: () => makeEl() },
  };
  await importStatic('question.js');
  const form = dom.byId['question-form'];
  const input = dom.byId.question;
  const mic = dom.byId['mic-button'];
  return {
    asks, rec, input, mic, form,
    type: async (text) => { input.value = text; await form.requestSubmit(); await tick(); },
    modes: () => asks.map((a) => a.input_mode),
  };
}

test('Tastatur sendet text', async () => {
  const s = await boot();
  await s.type('Was ist ein Kreis?');
  assert.deepEqual(s.modes(), ['text']);
});

test('Mikrofon: Stoppen sendet voice; danach getippte Frage sendet text', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.say('gesprochene Frage');
  await s.mic.dispatch('click');
  await tick();
  assert.deepEqual(s.modes(), ['voice']);
  assert.equal(s.asks[0].question, 'gesprochene Frage');
  await s.type('getippte Folgefrage');
  assert.deepEqual(s.modes(), ['voice', 'text']);
});

test('Senden während der Aufnahme: voice, genau ein Request auch nach onend, Feld und Mikrofon frei', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.say('Frage während Aufnahme');
  await s.form.requestSubmit();
  await tick(100);
  assert.deepEqual(s.modes(), ['voice']);
  assert.equal(s.rec.aborts, 1);
  assert.equal(s.input.readOnly, false);
  assert.equal(s.mic.classList.contains('recording'), false);
  await s.mic.dispatch('click');
  assert.equal(s.rec.starts, 2, 'nächster Klick startet wieder');
});

test('Feld während der Aufnahme überschrieben (Begriff-Klick): text, genau ein Request', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.say('halb gesprochen');
  s.input.value = 'Erzähl mir mehr über Begriff.';
  await s.form.requestSubmit();
  await tick(100);
  assert.deepEqual(s.modes(), ['text']);
  assert.equal(s.input.readOnly, false);
});

test('Erneut versuchen behält voice', async () => {
  const s = await boot({ failFirstAsk: true });
  const bubbles = [];
  const orig = globalThis.document.createElement;
  globalThis.document.createElement = (tag) => { const e = orig(tag); bubbles.push(e); return e; };
  await s.mic.dispatch('click');
  s.rec.say('Frage mit Fehler');
  await s.mic.dispatch('click');
  await tick(100);
  const retry = bubbles.find((e) => e.className === 'retry-button link-button');
  assert.ok(retry, 'Retry-Knopf erscheint nach dem Fehler');
  await retry.dispatch('click');
  await tick(100);
  assert.deepEqual(s.modes(), ['voice', 'voice']);
});

test('Fehler der Spracherkennung: nächster Klick startet wieder', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.fail();
  await s.mic.dispatch('click');
  assert.equal(s.rec.starts, 2);
});
