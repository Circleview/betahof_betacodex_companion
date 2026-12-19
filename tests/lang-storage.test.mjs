// Sprache: dauerhaft (localStorage) nur nach eigenem Klick, sonst nur im Tab (sessionStorage).
// Grundlage der Datenschutzerklärung, Abschnitt 4.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('../static/i18n.js', import.meta.url), 'utf8');
let run = 0;

function storage(init = {}, { full = false } = {}) {
  const data = { ...init };
  return {
    data,
    getItem: (k) => data[k] ?? null,
    setItem: (k, v) => { if (full) throw new Error('QuotaExceededError'); data[k] = String(v); },
    removeItem: (k) => { delete data[k]; },
  };
}

// Lädt i18n.js frisch, wie ein Seitenaufruf. Gleiche Speicher-Objekte = gleicher Browser bzw. Tab.
async function loadPage({ local = storage(), tab = storage(), search = '' } = {}) {
  const switcher = { children: [], append() {}, appendChild(b) { this.children.push(b); }, set innerHTML(_v) { this.children = []; } };
  const listeners = {};
  globalThis.localStorage = local;
  globalThis.sessionStorage = tab;
  globalThis.window = { location: { search, pathname: '/', origin: 'https://chat.test' } };
  globalThis.history = { replaceState() {} };
  globalThis.fetch = async () => ({ ok: true, json: async () => ({}) });
  globalThis.CustomEvent = class { constructor(type) { this.type = type; } };
  globalThis.document = {
    documentElement: {},
    querySelectorAll: () => [],
    getElementById: (id) => (id === 'lang-switcher' ? switcher : null),
    createElement: () => ({ addEventListener(_type, fn) { this.click = fn; } }),
    dispatchEvent() {},
    addEventListener(type, fn) { listeners[type] = fn; },
  };
  const mod = await import(`data:text/javascript,${encodeURIComponent(`${source}\n// ${run++}`)}`);
  await mod.initI18n();
  const press = (href, type = 'pointerdown') => {
    const a = { href };
    listeners[type]?.({ target: { closest: () => a } });
    return a.href;
  };
  return { ...mod, local, tab, press, click: (lang) => switcher.children.find((b) => b.textContent === lang.toUpperCase()).click() };
}

test('automatische Umstellung bleibt im Tab', async () => {
  const page = await loadPage();
  await page.setLang('de');
  assert.equal(page.getLang(), 'de');
  assert.deepEqual(page.local.data, {});
  assert.equal((await loadPage({ local: page.local, tab: page.tab })).getLang(), 'de', 'Neuladen im selben Tab');
  assert.equal((await loadPage({ local: page.local })).getLang(), 'en', 'neuer Tab');
});

test('eigener Klick gilt dauerhaft, auch im neuen Tab', async () => {
  const page = await loadPage();
  await page.click('de');
  assert.equal(page.getLang(), 'de');
  assert.equal((await loadPage({ local: page.local })).getLang(), 'de');
});

test('Klick auf die schon automatisch aktive Sprache merkt sie dauerhaft', async () => {
  const page = await loadPage();
  await page.setLang('de');
  await page.click('de');
  assert.equal((await loadPage({ local: page.local })).getLang(), 'de');
});

test('automatische Umstellung überschreibt die eigene Wahl nur in diesem Tab', async () => {
  const page = await loadPage();
  await page.click('de');
  await page.setLang('en');
  assert.equal((await loadPage({ local: page.local, tab: page.tab })).getLang(), 'en');
  assert.equal((await loadPage({ local: page.local })).getLang(), 'de');
});

test('Klick nach automatischer Umstellung gilt auch im selben Tab weiter', async () => {
  const page = await loadPage();
  await page.setLang('de');
  await page.click('en');
  assert.equal((await loadPage({ local: page.local, tab: page.tab })).getLang(), 'en');
});

test('?lang= aus dem eingebetteten Chat gilt nur im Tab', async () => {
  const page = await loadPage({ search: '?lang=de' });
  assert.equal(page.getLang(), 'de');
  assert.deepEqual(page.local.data, {});
  assert.equal((await loadPage({ local: page.local, tab: page.tab })).getLang(), 'de');
});

test('alter Eintrag "lang" (auch automatisch entstanden) wird gelöscht', async () => {
  const page = await loadPage({ local: storage({ lang: 'de', speechRate: '1.5' }) });
  assert.equal(page.getLang(), 'en');
  assert.deepEqual(page.local.data, { speechRate: '1.5' });
});

test('voller Tab-Speicher (langer Chatverlauf) verhindert die Umstellung nicht', async () => {
  const page = await loadPage({ tab: storage({}, { full: true }) });
  await page.setLang('de');
  assert.equal(page.getLang(), 'de');
});

test('interner Link in neuen Tab nimmt die Tab-Sprache mit (Maus und Tastatur)', async () => {
  const page = await loadPage();
  await page.setLang('de');
  for (const type of ['pointerdown', 'click']) {
    const url = new URL(page.press('https://chat.test/import.html?source=a%26b&handoff=x#s2', type));
    assert.equal(url.searchParams.get('lang'), 'de');
    assert.equal(url.searchParams.get('source'), 'a&b');
    assert.equal(url.searchParams.get('handoff'), 'x');
    assert.equal(url.hash, '#s2');
  }
});

test('fremde Links, Dateien und Links ohne Tab-Sprache bleiben unverändert', async () => {
  const page = await loadPage();
  const own = 'https://chat.test/import.html?source=1';
  assert.equal(page.press(own), own, 'keine Tab-Sprache');
  await page.setLang('de');
  for (const href of ['https://example.org/a.html', 'https://chat.test/api/sources/1/file', 'mailto:x@example.org', '']) {
    assert.equal(page.press(href), href);
  }
  await page.click('en');
  assert.equal(page.press(own), own, 'eigene Wahl gilt ohnehin überall');
});

test('gescheiterter Abruf: Sprache bleibt, nächster Klick schaltet um', async () => {
  const page = await loadPage();
  const ok = globalThis.fetch;
  const { error } = console;
  console.error = () => {};
  for (const fail of [async () => { throw new TypeError('offline'); }, async () => ({ ok: false, status: 502 })]) {
    globalThis.fetch = fail;
    await page.click('de');
    assert.equal(page.getLang(), 'en');
  }
  console.error = error;
  globalThis.fetch = ok;
  await page.click('de');
  assert.equal(page.getLang(), 'de');
});

test('schnelles Hin und Her: der letzte Klick gewinnt', async () => {
  const page = await loadPage();
  let finish;
  globalThis.fetch = () => new Promise((resolve) => { finish = () => resolve({ ok: true, json: async () => ({}) }); });
  const slow = page.click('de');
  await page.click('en');
  finish();
  await slow;
  assert.equal(page.getLang(), 'en');
});
