// Kopfzeile der ausgespielten Antwort im Fragen-Log: Modell, Kosten und Status wie bei den
// anderen Varianten. Führt das echte static/question-log.js in Node aus (Fake-DOM, echte Kataloge).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const NOW = new Date().toISOString();
const entry = (id, extra) => ({ id, event_types: ['first_question'], text: id, has_answer: true, timestamp: NOW, created_at: NOW, ...extra });
const META = {
  a: { status: 'ok', model: 'modell-a', cost_eur: 0.01 },
  b: { status: 'ok', model: 'modell-b', cost_eur: 0.02 },
  c: { status: 'max_tokens', model: 'modell-c', cost_eur: 0.1 },
};
const ENTRIES = [
  entry('b-ausgespielt', { variant: 'B', variant_meta: META }),
  entry('c-ausgespielt', { variant: 'C', variant_meta: META }),
  entry('ohne-kennung', { variant_meta: META }),
  entry('kosten-unbekannt', { variant: 'B', variant_meta: { b: { status: 'ok', model: 'modell-b', cost_eur: null } } }),
  entry('altbestand', {}),
];

async function servedHeads(lang) {
  const dom = installDom();
  const catalog = JSON.parse(readFileSync(new URL(`../static/i18n/${lang}.json`, import.meta.url), 'utf8'));
  const button = makeEl('button');
  button.dataset.eventType = 'first_question';
  dom.doc.querySelectorAll = (sel) => (sel === '.question-log-filter-btn' ? [button] : []);
  globalThis.requestAnimationFrame = () => 0;
  globalThis.IntersectionObserver = class { observe() {} disconnect() {} };
  globalThis.fetch = async () => new Response(JSON.stringify(ENTRIES), { status: 200 });
  globalThis.__stubs = {
    'i18n.js': {
      t: (k, vars = {}) => Object.entries(vars).reduce((s, [n, v]) => s.replaceAll(`{${n}}`, v), catalog[k] ?? k),
      getLang: () => lang,
      initI18n: async () => {},
    },
    'auth.js': { initAuth: async () => {} },
  };
  await importStatic('question-log.js');
  await new Promise((r) => setTimeout(r, 50));
  const result = {};
  for (const li of dom.byId['question-log-list'].children) {
    const all = descendants(li);
    const text = all.find((e) => e.className === 'question-log-text');
    if (!text) continue;
    const head = all.find((e) => e.className === 'question-log-variant-head');
    result[[text, ...descendants(text)].map((e) => e.textContent).join('')] = head.textContent.replace(/\u00a0/g, ' ');
  }
  return result;
}

test('DE: ausgespielte Variante zeigt Modell, Kosten und Status', async () => {
  assert.deepEqual(await servedHeads('de'), {
    'b-ausgespielt': 'Ausgespielt: B · modell-b · 0,02 € · ok',
    'c-ausgespielt': 'Ausgespielt: C · modell-c · 0,10 € · Länge erreicht',
    'ohne-kennung': 'Ausgespielt: A · modell-a · 0,01 € · ok',
    'kosten-unbekannt': 'Ausgespielt: B · modell-b · ok',
    altbestand: 'Ausgespielt: A',
  });
});

test('EN: gleiche Angaben, englisches Format', async () => {
  const heads = await servedHeads('en');
  assert.equal(heads['b-ausgespielt'], 'Served: B · modell-b · €0.02 · ok');
});
