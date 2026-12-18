// Etikett "Eingesprochen"/"Eingetippt" im Fragen-Log: führt das echte static/question-log.js in Node aus
// (Fake-DOM aus tests/helpers/fake-dom.mjs, echte i18n-Kataloge).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const NOW = new Date().toISOString();
const entry = (id, text, extra = {}) => ({ id, event_types: ['first_question'], text, has_answer: false, timestamp: NOW, created_at: NOW, ...extra });
const ENTRIES = [
  entry('aaaaaaaa-0000', 'gesprochen', { input_mode: 'voice' }),
  entry('bbbbbbbb-0000', 'getippt', { input_mode: 'text' }),
  entry('cccccccc-0000', 'altbestand'),
  entry('dddddddd-0000', 'unbekannt', { input_mode: 'audio' }),
  entry('eeeeeeee-0000', 'null', { input_mode: null }),
];

async function badgesByQuestion(lang) {
  const dom = installDom();
  const catalog = JSON.parse(readFileSync(new URL(`../static/i18n/${lang}.json`, import.meta.url), 'utf8'));
  const button = makeEl('button');
  button.dataset.eventType = 'first_question';
  dom.doc.querySelectorAll = (sel) => (sel === '.question-log-filter-btn' ? [button] : []);
  globalThis.requestAnimationFrame = () => 0;
  globalThis.IntersectionObserver = class { observe() {} disconnect() {} };
  globalThis.fetch = async () => new Response(JSON.stringify(ENTRIES), { status: 200 });
  globalThis.__stubs = {
    'i18n.js': { t: (k) => catalog[k] ?? k, getLang: () => lang, initI18n: async () => {} },
    'auth.js': { initAuth: async () => {} },
  };
  await importStatic('question-log.js');
  await new Promise((r) => setTimeout(r, 50));
  const result = {};
  for (const li of dom.byId['question-log-list'].children) {
    const all = descendants(li);
    const text = all.find((e) => e.className === 'question-log-text');
    if (!text) continue;
    result[[text, ...descendants(text)].map((e) => e.textContent).join('')] = all.filter((e) => e.className === 'question-log-type-badge').map((e) => e.textContent);
  }
  return result;
}

test('DE: Etikett je Wert, keines bei fehlendem, null oder unbekanntem Wert', async () => {
  const r = await badgesByQuestion('de');
  assert.ok(r.gesprochen.includes('Eingesprochen'));
  assert.ok(!r.gesprochen.includes('Eingetippt'));
  assert.ok(r.getippt.includes('Eingetippt'));
  for (const q of ['altbestand', 'unbekannt', 'null']) {
    assert.ok(!r[q].includes('Eingesprochen') && !r[q].includes('Eingetippt'), q);
  }
});

test('EN: Spoken/Typed', async () => {
  const r = await badgesByQuestion('en');
  assert.ok(r.gesprochen.includes('Spoken'));
  assert.ok(r.getippt.includes('Typed'));
  assert.ok(!r.altbestand.includes('Spoken') && !r.altbestand.includes('Typed'));
});
