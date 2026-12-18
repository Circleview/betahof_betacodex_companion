// Browser-Test: input_mode (voice/text) im Body von POST /api/ask.
// Lädt die echte static/index.html + question.js in Chrome, APIs per page.route
// simuliert, SpeechRecognition ersetzt. Ohne playwright-core oder Chrome (z. B. CI)
// werden die Tests übersprungen; lokal: PLAYWRIGHT_CORE_DIR=<Pfad zu node_modules/playwright-core>.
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
    const chromium = mod.chromium || mod.default.chromium;
    browser = await chromium.launch({ channel: 'chrome', headless: true });
  } catch (err) {
    skipReason = `kein Browser: ${err.code || err.message}`;
  }
});
after(async () => { await browser?.close(); });

const FAKE_RECOGNITION = `
  class FakeRecognition {
    start() { window.__rec = this; window.__starts = (window.__starts || 0) + 1; }
    stop() { setTimeout(() => this.onend && this.onend(), 0); }
    abort() { window.__aborts = (window.__aborts || 0) + 1; setTimeout(() => this.onend && this.onend(), 0); }
  }
  window.SpeechRecognition = FakeRecognition;
  window.webkitSpeechRecognition = FakeRecognition;
  window.__say = (text) => window.__rec.onresult({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal: true })] });
`;

async function openPage(failFirst = false) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  const asks = [];
  let failures = failFirst ? 1 : 0;
  await page.addInitScript(FAKE_RECOGNITION);
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (url.hostname !== 'localhost') return route.abort();
    if (path === '/api/ask') {
      asks.push(JSON.parse(route.request().postData()));
      if (failures > 0) { failures -= 1; return route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"Fehler"}' }); }
      const lines = [{ type: 'answer', answer: 'Antwort mit **Begriff** drin.' }, { type: 'done', sources: [] }];
      return route.fulfill({ status: 200, contentType: 'application/x-ndjson', body: lines.map((l) => JSON.stringify(l)).join('\n') + '\n' });
    }
    if (path.startsWith('/api/')) return route.fulfill({ status: path === '/api/speech' ? 500 : 200, contentType: 'application/json', body: '{}' });
    try {
      const file = path === '/' ? 'index.html' : path.slice(1);
      return route.fulfill({ status: 200, contentType: TYPES[extname(file)] || 'text/plain', body: await readFile(join(STATIC, file)) });
    } catch {
      return route.fulfill({ status: 404, body: '' });
    }
  });
  await page.goto('http://localhost/');
  await page.waitForSelector('#question');
  await page.waitForFunction(() => !document.getElementById('mic-button').classList.contains('hidden'));
  return { page, asks, close: () => context.close() };
}

const settle = (page) => page.waitForTimeout(400);
const modes = (asks) => asks.map((a) => a.input_mode);

async function speak(page, text) {
  await page.click('#mic-button');
  await page.evaluate((t) => window.__say(t), text);
}

test('Tastatur sendet text', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { page, asks, close } = await openPage();
  await page.fill('#question', 'Was ist ein Kreis?');
  await page.press('#question', 'Enter');
  await settle(page);
  assert.deepEqual(modes(asks), ['text']);
  await close();
});

test('Mikrofon: Stoppen sendet voice; danach getippte Frage sendet text', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { page, asks, close } = await openPage();
  await speak(page, 'gesprochene Frage');
  await page.click('#mic-button');
  await settle(page);
  assert.deepEqual(modes(asks), ['voice']);
  assert.equal(asks[0].question, 'gesprochene Frage');
  await page.fill('#question', 'getippte Folgefrage');
  await page.press('#question', 'Enter');
  await settle(page);
  assert.deepEqual(modes(asks), ['voice', 'text']);
  await close();
});

test('Senden während der Aufnahme: voice, genau ein Request, Feld und Mikrofon nicht gesperrt', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { page, asks, close } = await openPage();
  await speak(page, 'Frage während Aufnahme');
  await page.press('#question', 'Enter');
  await page.waitForTimeout(1500);
  assert.deepEqual(modes(asks), ['voice']);
  assert.equal(await page.evaluate(() => window.__aborts), 1);
  assert.equal(await page.$eval('#question', (el) => el.readOnly), false);
  assert.equal(await page.$eval('#mic-button', (el) => el.classList.contains('recording')), false);
  // Mikrofon lässt sich erneut starten (kein hängender Zustand)
  await page.click('#mic-button');
  assert.equal(await page.evaluate(() => window.__starts), 2);
  await close();
});

test('Begriff-Klick während der Aufnahme: text, genau ein Request', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { page, asks, close } = await openPage();
  await page.fill('#question', 'Erste Frage');
  await page.press('#question', 'Enter');
  await page.waitForSelector('.term-followup');
  await speak(page, 'halb gesprochen');
  await page.click('.term-followup');
  await page.waitForTimeout(1500);
  assert.deepEqual(modes(asks), ['text', 'text']);
  assert.match(asks[1].question, /Begriff/);
  await close();
});

test('Erneut versuchen behält voice', async (t) => {
  if (skipReason) return t.skip(skipReason);
  const { page, asks, close } = await openPage(true);
  await speak(page, 'Frage mit Fehler');
  await page.click('#mic-button');
  await page.waitForSelector('.retry-button');
  await page.click('.retry-button');
  await settle(page);
  assert.deepEqual(modes(asks), ['voice', 'voice']);
  await close();
});
