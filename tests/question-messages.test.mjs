// Meldungen (Idee be0d439f, Paket 2): Längenhinweis, Sprache der Fehlermeldung, Kreativ-Fehlertexte.
// Führt das echte static/question.js bzw. creative.js in Node aus (Fake-DOM, Stubs).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom, installFakeRecognition, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const tick = (ms = 20) => new Promise((r) => setTimeout(r, ms));
const ndjson = (...events) => new Response(events.map((e) => JSON.stringify(e)).join('\n') + '\n', { status: 200 });
const OK = () => ndjson({ type: 'answer', answer: 'Antwort' }, { type: 'done', sources: [] });

// t() liefert "<Sprache>:<Schlüssel> <Parameter>" - so zeigt jeder Text, in welcher Sprache er gesetzt wurde.
function i18nStub(ui) {
  return {
    t: (k, params) => `${ui.lang}:${k}${params ? ` ${JSON.stringify(params)}` : ''}`,
    getLang: () => ui.lang,
    initI18n: async () => {},
    // wie i18n.js: der letzte Aufruf gewinnt, die Sprache gilt erst mit geladenem Wörterbuch.
    setLang: async (lang) => {
      const request = (ui.request = (ui.request ?? 0) + 1);
      if (lang === ui.lang) return;
      if (ui.hang) await new Promise(() => {});
      await ui.gate;
      if (request === ui.request) ui.lang = lang;
    },
    detectTextLanguage: () => ui.detected,
  };
}

async function boot({ respond = OK, ui = { lang: 'de', detected: null }, search = '' } = {}) {
  const dom = installDom({ search });
  const rec = installFakeRecognition();
  const asks = [];
  const bubbles = [];
  globalThis.fetch = async (url, init) => {
    if (url !== '/api/ask') return new Response('{}', { status: 200 });
    asks.push(JSON.parse(init.body));
    return respond();
  };
  globalThis.__stubs = {
    'i18n.js': i18nStub(ui),
    'auth.js': { initAuth: async () => {}, onAuthChange: () => {} },
    'turnstile.js': { createTurnstileWidget: async () => ({ getToken: () => 'tok', reset() {} }) },
    'markdown.js': { renderMarkdown: (s) => s },
    'question-sources.js': {
      buildChatMessage: (role) => { const bubble = makeEl(); bubbles.push({ role, bubble }); return { message: makeEl(), bubble }; },
      buildTypingIndicator: () => makeEl(),
    },
    'conversation-handoff.js': { CONVERSATION_STORAGE_KEY: 'conv', CONVERSATION_ID_STORAGE_KEY: 'convId', consumeConversationHandoffToken: () => null },
    'autosize-input.js': {},
    'answer-feedback.js': { buildAnswerFeedback: () => makeEl() },
    'answer-rating.js': { buildAnswerRating: () => makeEl() },
  };
  await importStatic('question.js');
  const input = dom.byId.question;
  const form = dom.byId['question-form'];
  return {
    dom, rec, asks, input, form, mic: dom.byId['mic-button'],
    type: async (text) => { input.value = text; await input.dispatch('input'); await form.requestSubmit(); await tick(); },
    hint: () => dom.byId['question-error'],
    hintShown: () => !dom.byId['question-error'].classList.contains('hidden'),
    retryButton: () => descendants(bubbles.findLast((b) => b.role === 'assistant').bubble).findLast((e) => String(e.className).includes('retry-button')),
    errorText: () => descendants(bubbles.findLast((b) => b.role === 'assistant').bubble).findLast((e) => e.tagName === 'P')?.textContent,
    notices: () => bubbles.filter((b) => b.role === 'system').map((b) => b.bubble.textContent),
  };
}

const TOO_LONG = 'de:index.questionTooLong {"count":8001,"max":8000}';

test('8000 Zeichen gehen raus', async () => {
  const s = await boot();
  await s.type('x'.repeat(8000));
  assert.equal(s.asks[0].question.length, 8000);
});

test('8001 Zeichen: nichts senden, Text bleibt, Hinweis; nach dem Kürzen geht die Frage raus', async () => {
  const s = await boot();
  await s.type('x'.repeat(8001));
  assert.equal(s.asks.length, 0);
  assert.equal(s.input.value, 'x'.repeat(8001));
  assert.equal(s.hintShown(), true);
  assert.equal(s.hint().textContent, TOO_LONG);
  s.input.value = 'x'.repeat(100);
  await s.input.dispatch('input');
  assert.equal(s.hintShown(), false, 'Hinweis verschwindet bei Eingabe');
  await s.form.requestSubmit();
  await tick();
  assert.equal(s.asks[0].question, 'x'.repeat(100));
});

test('Der Hinweis wird ins Bild gescrollt (im Chat klebt das Feld sonst darüber)', async () => {
  const s = await boot();
  let scrolled = null;
  s.hint().scrollIntoView = (options) => { scrolled = options; };
  await s.type('x'.repeat(8001));
  assert.deepEqual(scrolled, { block: 'nearest' });
});

test('Der Hinweis verschwindet beim nächsten Senden, auch ohne Eingabe-Ereignis (Begriff-Klick)', async () => {
  const s = await boot();
  await s.type('x'.repeat(8001));
  s.input.value = 'Was ist ein Kreis?';
  await s.form.requestSubmit();
  await tick();
  assert.equal(s.hintShown(), false);
  assert.equal(s.asks.length, 1);
});

test('Zeichen zählen wie der Server: 8000 Emojis gehen raus', async () => {
  const s = await boot();
  await s.type('😀'.repeat(8000));
  assert.equal(s.asks.length, 1);
});

test('Diktat mit 8001 Zeichen: Aufnahme endet, derselbe Hinweis; danach zählt die Frage als getippt', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.say('x'.repeat(8001));
  await s.form.requestSubmit();
  await tick(100);
  assert.equal(s.asks.length, 0);
  assert.equal(s.rec.aborts, 1);
  assert.equal(s.input.readOnly, false);
  assert.equal(s.hint().textContent, TOO_LONG);
  await s.type('getippt');
  assert.equal(s.asks[0].input_mode, 'text');
});

test('?q= mit 8001 Zeichen zeigt denselben Hinweis', async () => {
  const s = await boot({ search: `?q=${'x'.repeat(8001)}` });
  await tick(100);
  assert.equal(s.asks.length, 0);
  assert.equal(s.hint().textContent, TOO_LONG);
});

test('Leeres Feld sendet nichts', async () => {
  const s = await boot();
  await s.type('   ');
  assert.equal(s.asks.length, 0);
});

const STREAM_ERROR = () => ndjson({ type: 'error', message: 'Server-Text' });
const RATE_LIMIT = () => new Response('{"detail":"Server-429"}', { status: 429 });

for (const [name, respond, key] of [['Stream-Fehler', STREAM_ERROR, 'index.askFailed'], ['429', RATE_LIMIT, 'index.rateLimited']]) {
  test(`Deutsche Frage, Oberfläche EN: ${name} erscheint auf Deutsch mit Sprachhinweis`, async () => {
    const ui = { lang: 'en', detected: 'de' };
    const s = await boot({ respond, ui });
    await s.type('Was ist eine Zelle?');
    assert.equal(s.errorText(), `de:${key}`);
    assert.deepEqual(s.notices(), ['de:index.autoLangSwitchNotice']);
  });

  test(`${name}, Sprache unklar: Oberfläche bleibt`, async () => {
    const ui = { lang: 'en', detected: null };
    const s = await boot({ respond, ui });
    await s.type('BetaCodex?');
    assert.equal(ui.lang, 'en');
    assert.match(s.errorText(), /^Server-/);
    assert.deepEqual(s.notices(), []);
  });
}

for (const [name, respond] of [
  ['Netzfehler', () => { throw new TypeError('Load failed'); }],
  ['400', () => new Response('{"detail":"Server-400"}', { status: 400 })],
]) {
  test(`${name}: Oberfläche bleibt`, async () => {
    const ui = { lang: 'en', detected: 'de' };
    const s = await boot({ respond, ui });
    await s.type('Was ist eine Zelle?');
    await tick(700); // fetchWithRetry wartet 600 ms
    assert.equal(ui.lang, 'en');
    assert.deepEqual(s.notices(), []);
    assert.ok(s.errorText());
  });
}

test('Wörterbuch hängt: die Meldung steht trotzdem sofort da', async () => {
  const s = await boot({ respond: STREAM_ERROR, ui: { lang: 'en', detected: 'de', hang: true } });
  s.input.value = 'Was ist eine Zelle?';
  s.form.requestSubmit(); // ohne await: der Handler wartet hier für immer auf das Wörterbuch
  await tick(100);
  assert.equal(s.errorText(), 'Server-Text');
});

test('Wörterbuch hängt: der Absende-Vorgang endet trotzdem (pendingAsks wird frei)', async () => {
  const s = await boot({ respond: STREAM_ERROR, ui: { lang: 'en', detected: 'de', hang: true } });
  s.input.value = 'Was ist eine Zelle?';
  const ended = await Promise.race([s.form.requestSubmit().then(() => 'zu Ende'), tick(300).then(() => 'hängt')]);
  assert.equal(ended, 'zu Ende');
});

test('„Erneut versuchen“ vor dem Sprachwechsel: die Sprache wechselt nicht mehr', async () => {
  let open;
  const ui = { lang: 'en', detected: 'de', gate: new Promise((r) => { open = r; }) };
  let n = 0;
  const s = await boot({ respond: () => (n++ ? OK() : STREAM_ERROR()), ui });
  s.input.value = 'Was ist eine Zelle?';
  s.form.requestSubmit();
  await tick(100);
  ui.detected = null; // die zweite Antwort löst keinen eigenen Wechsel aus
  await s.retryButton().dispatch('click');
  await tick(100);
  open();
  await tick(100);
  assert.equal(ui.lang, 'en');
  assert.deepEqual(s.notices(), []);
});

test('Stream endet ohne done: Verbindungsmeldung, nicht KI-Ausfall', async () => {
  const s = await boot({ respond: () => ndjson({ type: 'delta', text: 'Halb' }) });
  await s.type('Was ist eine Zelle?');
  assert.equal(s.errorText(), 'de:index.askErrorNetwork');
});

test('422: eigene Meldung zur Eingabe', async () => {
  const s = await boot({ respond: () => new Response('{"detail":[{"msg":"x"}]}', { status: 422 }) });
  await s.type('Was ist eine Zelle?');
  assert.equal(s.errorText(), 'de:index.invalidInput');
});

// --- Kreativ --------------------------------------------------------------

async function creativeError(respond, spy = () => {}) {
  const dom = installDom();
  installFakeRecognition();
  globalThis.fetch = async (url) => (url === '/api/creative' ? respond() : new Response('{}', { status: 200 }));
  globalThis.__stubs = {
    'i18n.js': { t: (k) => k, getLang: () => 'de', initI18n: async () => {}, setLang: async () => {}, detectTextLanguage: () => null },
    'auth.js': { initAuth: async () => {} },
    'turnstile.js': { createTurnstileWidget: async () => ({ getToken: () => 'tok', reset() {} }) },
    'markdown.js': { renderMarkdown: (s) => s },
    'answer-feedback.js': { buildAnswerFeedback: () => makeEl() },
    'source-lang.js': {},
  };
  await importStatic('creative.js');
  spy(dom.byId['creative-error']);
  dom.byId['creative-instruction'].value = 'Schreib etwas';
  dom.byId['creative-document'].value = 'Alter Text';
  await dom.byId['creative-form'].requestSubmit();
  await tick(100);
  assert.equal(dom.byId['creative-document'].value, 'Alter Text');
  return dom.byId['creative-error'].textContent;
}

for (const [name, respond, expected] of [
  ['Netzfehler', () => { throw new TypeError('Failed to fetch'); }, 'index.askErrorNetwork'],
  ['422 mit detail-Liste', () => new Response('{"detail":[{"msg":"zu lang"}]}', { status: 422 }), 'index.invalidInput'],
  ['Stream ohne done', () => ndjson({ type: 'delta', text: 'Halb' }), 'index.askErrorNetwork'],
  ['Stream-Fehler', STREAM_ERROR, 'Server-Text'],
  ['429 mit Countdown', () => new Response('{"detail":"Zu viele"}', { status: 429, headers: { 'Retry-After': '1' } }), 'creative.rateLimitedCountdown'],
]) {
  test(`Kreativ ${name}: verständliche Meldung ohne Präfix`, async () => {
    assert.equal(await creativeError(respond), expected);
  });
}

test('Kreativ: die Meldung wird ins Bild gescrollt', async () => {
  let scrolled = null;
  await creativeError(STREAM_ERROR, (el) => { el.scrollIntoView = (o) => { scrolled = o; }; });
  assert.deepEqual(scrolled, { block: 'nearest' });
});
