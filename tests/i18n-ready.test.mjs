// Idee be0d439f: <html> bekommt i18n-ready, sobald die Texte stehen ODER das Wörterbuch scheitert.
// style.css versteckt bis dahin die springenden Bereiche.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('../static/i18n.js', import.meta.url), 'utf8');
let run = 0;

async function loadPage(fetch) {
  const classes = new Set();
  const store = { getItem: () => null, setItem() {}, removeItem() {} };
  globalThis.localStorage = store;
  globalThis.sessionStorage = store;
  globalThis.window = { location: { search: '', pathname: '/', origin: 'https://chat.test' } };
  globalThis.history = { replaceState() {} };
  globalThis.fetch = fetch;
  globalThis.document = {
    documentElement: { classList: { add: (c) => classes.add(c) } },
    querySelectorAll: () => [],
    getElementById: () => null,
    addEventListener() {},
  };
  const mod = await import(`data:text/javascript,${encodeURIComponent(`${source}\n// ${run++}`)}`);
  return { init: mod.initI18n, classes };
}

test('nach dem Laden des Wörterbuchs ist die Seite bereit', async () => {
  const page = await loadPage(async () => ({ ok: true, json: async () => ({}) }));
  assert.equal(page.classes.has('i18n-ready'), false);
  await page.init();
  assert.equal(page.classes.has('i18n-ready'), true);
});

test('scheitert das Wörterbuch, wird die Seite trotzdem bereit', async () => {
  const page = await loadPage(async () => { throw new TypeError('offline'); });
  await assert.rejects(page.init());
  assert.equal(page.classes.has('i18n-ready'), true);
});
