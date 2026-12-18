// Spracheingabe im Kreativ-Modus: führt das echte static/creative.js und speech.js in Node aus (Fake-DOM, Stubs).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom, installFakeRecognition, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const tick = (ms = 20) => new Promise((r) => setTimeout(r, ms));
const DOC = '# Titel\n\nEinleitung\n\n## Eins\n\nText eins\n\n## Zwei\n\nText zwei\n';

async function boot() {
  const dom = installDom();
  const rec = installFakeRecognition();
  const requests = [];
  globalThis.fetch = async (url, init) => {
    if (url !== '/api/creative') return new Response('{}', { status: 200 });
    requests.push(JSON.parse(init.body));
    return new Response('{"detail":"Fehler"}', { status: 500 });
  };
  globalThis.__stubs = {
    'i18n.js': { t: (k) => k, getLang: () => 'de', initI18n: async () => {}, setLang: async () => {}, detectTextLanguage: () => null },
    'auth.js': { initAuth: async () => {} },
    'turnstile.js': { createTurnstileWidget: async () => ({ getToken: () => 'tok', reset() {} }) },
    'markdown.js': { renderMarkdown: (s) => s },
    'answer-feedback.js': { buildAnswerFeedback: () => makeEl() },
    'source-lang.js': {},
  };
  await importStatic('creative.js');
  return { dom, rec, requests, mic: dom.byId['creative-mic-button'], input: dom.byId['creative-instruction'], form: dom.byId['creative-form'] };
}

// Vorschau öffnen und die Bedienelemente von Abschnitt index liefern.
async function openSection(s, index) {
  const preview = s.dom.byId['creative-document-preview'];
  if (!preview.children.length) {
    s.dom.byId['creative-document'].value = DOC;
    await s.dom.byId['creative-preview-toggle'].dispatch('click');
  }
  const wrapper = preview.children[index];
  const find = (cls) => descendants(wrapper).find((e) => e.className.includes(cls));
  const textarea = find('creative-section-instruction');
  const micBtn = find('creative-section-mic-button');
  const submitBtn = find('creative-section-submit-btn');
  await find('creative-section-revise-btn').dispatch('click');
  return { textarea, micBtn, submitBtn };
}

test('Hauptfeld: Senden während der Aufnahme bricht ab, genau ein Request', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.say('Schreib mir einen Text');
  await s.form.requestSubmit();
  await tick(100);
  assert.equal(s.requests.length, 1);
  assert.equal(s.requests[0].instruction, 'Schreib mir einen Text');
  assert.equal(s.rec.aborts, 1);
  assert.equal(s.input.readOnly, false);
  assert.equal(s.mic.classList.contains('recording'), false);
});

test('Hauptfeld: Stoppen sendet automatisch genau einmal (bestehendes Verhalten)', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.say('Diktat');
  await s.mic.dispatch('click');
  await tick(100);
  assert.equal(s.requests.length, 1);
  assert.equal(s.rec.aborts, 0);
});

test('Hauptfeld: leeres Feld beim Senden bricht die Aufnahme nicht ab', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  await s.form.requestSubmit();
  await tick();
  assert.equal(s.rec.aborts, 0);
  assert.equal(s.requests.length, 0);
});

test('Hauptfeld: nach Erkennungsfehler startet der nächste Klick wieder', async () => {
  const s = await boot();
  await s.mic.dispatch('click');
  s.rec.fail();
  await s.mic.dispatch('click');
  assert.equal(s.rec.starts, 2);
});

test('Abschnitt: Senden während der Aufnahme bricht ab, genau ein Request', async () => {
  const s = await boot();
  const sec = await openSection(s, 1);
  await sec.micBtn.dispatch('click');
  s.rec.say('Kürzer bitte');
  await sec.submitBtn.dispatch('click');
  await tick(100);
  assert.equal(s.requests.length, 1);
  assert.equal(s.requests[0].instruction, 'Kürzer bitte');
  assert.equal(s.rec.aborts, 1);
  assert.equal(sec.textarea.readOnly, false);
  assert.equal(sec.micBtn.classList.contains('recording'), false);
});

test('Abschnitt: Stoppen per Klick sendet automatisch genau einmal (Ziel bleibt erhalten)', async () => {
  const s = await boot();
  const sec = await openSection(s, 1);
  await sec.micBtn.dispatch('click');
  s.rec.say('Diktat Abschnitt');
  await sec.micBtn.dispatch('click');
  await tick(100);
  assert.equal(s.requests.length, 1);
  assert.equal(s.requests[0].instruction, 'Diktat Abschnitt');
});

test('Abschnitt: nach Erkennungsfehler startet der nächste Klick wieder', async () => {
  const s = await boot();
  const sec = await openSection(s, 1);
  await sec.micBtn.dispatch('click');
  s.rec.fail();
  await sec.micBtn.dispatch('click');
  assert.equal(s.rec.starts, 2);
});

test('Abschnitt: Mikrofon-Klick vor dem Ende der alten Aufnahme startet nicht doppelt, der Text bleibt beim alten Abschnitt', async () => {
  const s = await boot();
  const a = await openSection(s, 1);
  const b = await openSection(s, 2);
  await a.micBtn.dispatch('click');
  s.rec.say('kürzer fassen');
  const startsBefore = s.rec.starts;
  await b.micBtn.dispatch('click');
  assert.equal(s.rec.starts, startsBefore, 'kein start() bei laufender Aufnahme');
  await tick(50);
  assert.equal(a.textarea.value, 'kürzer fassen');
  assert.equal(b.textarea.value, '');
  assert.equal(a.textarea.readOnly, false);
  assert.equal(s.requests.length, 1);
  // Danach genügt ein Klick für die neue Aufnahme.
  await b.micBtn.dispatch('click');
  assert.equal(s.rec.starts, startsBefore + 1);
  assert.equal(b.textarea.readOnly, true);
});
