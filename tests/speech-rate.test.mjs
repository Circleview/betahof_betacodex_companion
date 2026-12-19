// Nutzerwunsch 2026-12-19: Tempowechsel wirkt in der laufenden Vorlesung, nicht erst bei der nächsten.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const tick = (ms = 0) => new Promise((r) => setTimeout(r, ms));
const DELAY = 250;

async function setup({ cloud = true } = {}) {
  const store = {};
  const log = { requests: [], started: [], stopped: 0, speaking: [], local: [], fail: !cloud };
  globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
  class Ctx {
    constructor() { this.state = 'running'; this.currentTime = 0; log.ctx = this; }
    resume() {}
    decodeAudioData(b) { return Promise.resolve(b); }
    createBufferSource() {
      const node = {
        onended: null, connect() {},
        start(_, offset) { log.started.push({ ...node.buffer, offset }); log.node = node; },
        stop() { log.stopped += 1; queueMicrotask(() => node.onended?.()); },
      };
      return node;
    }
  }
  globalThis.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  const synth = {
    getVoices: () => [], addEventListener() {},
    cancel() { const u = log.utterance; log.utterance = null; if (u) queueMicrotask(() => u.onerror()); },
    speak(u) { log.utterance = u; log.local.push([u.text, u.rate]); u.onstart(); },
  };
  globalThis.window = { AudioContext: Ctx, speechSynthesis: synth };
  globalThis.fetch = async (_url, { body }) => {
    const { text, rate } = JSON.parse(body);
    log.requests.push(`${rate}:${text}`);
    if (log.fail) return { ok: false };
    return { ok: true, blob: async () => ({ arrayBuffer: async () => ({ text, rate, duration: 10 / rate }) }) };
  };
  const src = readFileSync(new URL('../static/speech.js', import.meta.url), 'utf8').replace(/^import .*\n/, 'const getLang = () => "de";\n');
  const mod = await import('data:text/javascript;base64,' + Buffer.from(`${src}\n// ${Math.random()}`).toString('base64'));
  return { log, c: mod.createSpeechController({ onSpeakingChange: (s) => log.speaking.push(s) }) };
}

test('laufender Satz wechselt an derselben Stelle ins neue Tempo, folgende Sätze auch', async () => {
  const { log, c } = await setup();
  c.speak('Eins. Zwei. Drei. Vier. Fünf.');
  await tick(5);
  log.ctx.currentTime = 5; // Hälfte von 10 s
  c.cyclePlaybackRate();
  c.cyclePlaybackRate(); // schnell zwei Stufen: nur die letzte wird angefragt
  await tick(DELAY + 50);
  assert.equal(log.started.length, 2);
  assert.equal(log.started[1].text, 'Eins.');
  assert.equal(log.started[1].rate, 1.5);
  assert.ok(Math.abs(log.started[1].offset - (5 / 1.5 - 0.15)) < 0.01);
  assert.deepEqual(log.requests.filter((r) => !r.startsWith('1:')), ['1.5:Eins.', '1.5:Zwei.', '1.5:Drei.']);
  assert.ok(!log.speaking.includes(false));
  log.node.onended();
  await tick(5);
  assert.deepEqual([log.started[2].text, log.started[2].rate, log.started[2].offset], ['Zwei.', 1.5, 0]);
});

test('Stopp kurz nach dem Tempo-Klick: nichts startet neu', async () => {
  const { log, c } = await setup();
  c.speak('Eins. Zwei.');
  await tick(5);
  c.cyclePlaybackRate();
  c.stopSpeaking();
  await tick(DELAY + 50);
  assert.equal(log.started.length, 1);
  assert.equal(log.speaking.at(-1), false);
});

test('neue Anfrage scheitert: Satz läuft im alten Tempo weiter', async () => {
  const { log, c } = await setup();
  c.speak('Eins.');
  await tick(5);
  log.fail = true;
  c.cyclePlaybackRate();
  await tick(DELAY + 50);
  assert.equal(log.started.length, 1);
  assert.equal(log.stopped, 0);
});

test('ohne laufende Vorlesung fragt der Tempo-Klick nichts an', async () => {
  const { log, c } = await setup();
  c.cyclePlaybackRate();
  await tick(DELAY + 50);
  assert.deepEqual(log.requests, []);
});

test('Browser-Stimme: ab dem aktuellen Wort im neuen Tempo weiter', async () => {
  const { log, c } = await setup({ cloud: false });
  c.speak('Alpha Beta Gamma');
  await tick(80);
  assert.deepEqual(log.local, [['Alpha Beta Gamma', 1]]);
  log.utterance.onboundary({ charIndex: 6 });
  c.cyclePlaybackRate();
  await tick(DELAY + 100);
  assert.deepEqual(log.local[1], ['Beta Gamma', 1.25]);
  assert.equal(log.speaking.at(-1), true);
  log.utterance.onend();
  assert.equal(log.speaking.at(-1), false);
});
