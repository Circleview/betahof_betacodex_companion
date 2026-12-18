import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

// speech.js importiert '/i18n.js' (in Node nicht auflösbar): erste Zeile ersetzen, Rest unverändert laden.
async function loadController(callbacks) {
  const store = {};
  globalThis.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; } };
  class FakeRecognition {
    static last = null;
    constructor() { FakeRecognition.last = this; }
    start() {}
    stop() { queueMicrotask(() => this.onend()); }
    abort() { queueMicrotask(() => this.onend()); } // echte Browser feuern nach abort() ebenfalls onend
  }
  globalThis.window = { SpeechRecognition: FakeRecognition, speechSynthesis: null };
  const src = readFileSync(new URL('../static/speech.js', import.meta.url), 'utf8').replace(/^import .*\n/, 'const getLang = () => "de";\n');
  const mod = await import('data:text/javascript;base64,' + Buffer.from(src).toString('base64'));
  return { controller: mod.createSpeechController(callbacks), rec: () => FakeRecognition.last };
}

const say = (rec, text) => rec.onresult({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal: true })] });
const tick = () => new Promise((r) => setTimeout(r, 0));

test('stopListening liefert den Text an onTranscript (bestehendes Verhalten)', async () => {
  const got = [];
  const { controller, rec } = await loadController({ onTranscript: (t) => got.push(t) });
  controller.startListening();
  say(rec(), 'Hallo Welt');
  controller.stopListening();
  await tick();
  assert.deepEqual(got, ['Hallo Welt']);
});

test('cancelListening: Aufnahme endet, onTranscript wird nie gerufen, Zustand wird zurückgesetzt', async () => {
  const got = [];
  const listening = [];
  const { controller, rec } = await loadController({
    onTranscript: (t) => got.push(t),
    onListeningChange: (l) => listening.push(l),
  });
  controller.startListening();
  say(rec(), 'Hallo Welt');
  controller.cancelListening();
  await tick();
  assert.deepEqual(got, []);
  assert.deepEqual(listening, [true, false]);
  // Nächste Aufnahme startet sauber, ohne Reste der abgebrochenen
  controller.startListening();
  say(rec(), 'Neu');
  controller.stopListening();
  await tick();
  assert.deepEqual(got, ['Neu']);
});
