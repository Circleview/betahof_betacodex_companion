// Browser-Test: Etikett "Eingesprochen"/"Eingetippt" im Fragen-Log (input_mode je Eintrag).
// Ohne playwright-core oder Chrome (z. B. CI) übersprungen; lokal: PLAYWRIGHT_CORE_DIR=<Pfad zu playwright-core>.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { extname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const STATIC = fileURLToPath(new URL('../static', import.meta.url));
const TYPES = { '.js': 'text/javascript', '.html': 'text/html', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml' };

let browser;
let skipReason = null;
before(async () => {
  try {
    const mod = process.env.PLAYWRIGHT_CORE_DIR ? await import(join(process.env.PLAYWRIGHT_CORE_DIR, 'index.js')) : await import('playwright-core');
    browser = await (mod.chromium || mod.default.chromium).launch({ channel: 'chrome', headless: true });
  } catch (err) {
    skipReason = `kein Browser: ${err.code || err.message}`;
  }
});
after(async () => { await browser?.close(); });

const NOW = new Date().toISOString();
const entry = (id, text, extra = {}) => ({ id, event_types: ['first_question'], text, has_answer: false, timestamp: NOW, created_at: NOW, ...extra });
const ENTRIES = [
  entry('aaaaaaaa-0000', 'Frage gesprochen', { input_mode: 'voice' }),
  entry('bbbbbbbb-0000', 'Frage getippt', { input_mode: 'text' }),
  entry('cccccccc-0000', 'Frage Altbestand'),
  entry('dddddddd-0000', 'Frage unbekannt', { input_mode: 'audio' }),
  entry('eeeeeeee-0000', 'Frage null', { input_mode: null }),
];

async function badgesByText(lang, width) {
  const context = await browser.newContext({ viewport: { width, height: 900 } });
  const page = await context.newPage();
  await page.addInitScript((l) => localStorage.setItem('lang', l), lang);
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'localhost') return route.abort();
    const path = url.pathname;
    if (path === '/api/auth/whoami') return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ email: 'a@example.com', roles: ['system_admin'], name: 'Test' }) });
    if (path === '/api/question-log') return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(ENTRIES) });
    if (path.startsWith('/api/')) return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    try {
      const file = path === '/' ? 'index.html' : path.slice(1);
      return route.fulfill({ status: 200, contentType: TYPES[extname(file)] || 'text/plain', body: await readFile(join(STATIC, file)) });
    } catch {
      return route.fulfill({ status: 404, body: '' });
    }
  });
  await page.goto('http://localhost/question-log.html');
  await page.waitForSelector('.question-log-entry');
  const result = await page.$$eval('.question-log-entry-body', (bodies) =>
    Object.fromEntries(bodies.map((b) => [b.querySelector('.question-log-text').textContent.trim(), [...b.querySelectorAll('.question-log-type-badge')].map((x) => x.textContent.trim())]))
  );
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  await context.close();
  return { result, overflow };
}

test('DE: Etikett je Wert, keines bei fehlendem, null oder unbekanntem Wert', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { result } = await badgesByText('de', 1280);
  assert.ok(result['Frage gesprochen'].includes('Eingesprochen'));
  assert.ok(result['Frage getippt'].includes('Eingetippt'));
  for (const text of ['Frage Altbestand', 'Frage unbekannt', 'Frage null']) {
    assert.ok(!result[text].includes('Eingesprochen') && !result[text].includes('Eingetippt'), text);
  }
  assert.ok(!result['Frage gesprochen'].includes('Eingetippt'));
});

test('EN mobil 390 px: Spoken/Typed, kein Überlauf', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { result, overflow } = await badgesByText('en', 390);
  assert.ok(result['Frage gesprochen'].includes('Spoken'));
  assert.ok(result['Frage getippt'].includes('Typed'));
  assert.ok(overflow <= 0, `Überlauf ${overflow}px`);
});
