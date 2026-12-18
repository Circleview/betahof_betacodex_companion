// Idee 31a81645: Konversationsnote im Chat - reine Logik aus static/answer-rating.js
// (Kürzen der Eingabe, Entscheidung "Popup zeigen?"). Die Datei importiert '/i18n.js'
// (Browser-URL), deshalb wird der Import vor dem Laden ersetzt.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const src = readFileSync(new URL('../static/answer-rating.js', import.meta.url), 'utf8')
  .replace(/^import .*$/m, 'const t = (k) => k;');
const mod = await import('data:text/javascript;base64,' + Buffer.from(src).toString('base64'));
const { shortenInput, shouldAskForRating, RATING_MIN_READ_MS } = mod;

test('Kürzen: 90 Zeichen unverändert, 91 gekürzt', () => {
  const s90 = ('abcd ' .repeat(18)).trim() + 'abcd'.slice(0, 90 - 89);
  assert.equal([...s90].length, 90);
  assert.equal(shortenInput(s90), s90);
  const s91 = s90 + 'x';
  const out = shortenInput(s91);
  assert.ok(out.endsWith(' …') && out.length < s91.length + 2);
});

test('Kürzen: Umbrüche werden Leerzeichen, Ränder entfallen', () => {
  assert.equal(shortenInput('  eins\n\nzwei\tdrei  '), 'eins zwei drei');
});

test('Kürzen: Schnitt am Wortende, sehr langes Wort hart', () => {
  const words = Array.from({ length: 40 }, (_, i) => `wort${i}`).join(' ');
  const out = shortenInput(words);
  assert.ok(out.endsWith(' …'));
  assert.ok(words.startsWith(out.slice(0, -2)), 'Wort wird nicht mitten geschnitten');
  assert.ok(/wort\d+ …$/.test(out));
  const hard = shortenInput('x'.repeat(200));
  assert.equal(hard, 'x'.repeat(90) + ' …');
});

test('Kürzen: Familien-Emoji an Position 90 bleibt ganz', () => {
  const family = '👨‍👩‍👧‍👦';
  const s = 'a'.repeat(89) + family + 'b'.repeat(20);
  const out = shortenInput(s);
  assert.equal(out, 'a'.repeat(89) + family + ' …');
});

test('Kürzen: $& und <b> bleiben wörtlich', () => {
  assert.equal(shortenInput('Preis $& <b>fett</b>'), 'Preis $& <b>fett</b>');
});

const base = () => ({
  turns: [{ question: 'q', log_id: 'a'.repeat(32), rating: null }],
  pendingAsks: 0, ratingInFlight: false, inputEmpty: true, listening: false, speaking: false,
  blockingOpen: false, shown: false, dismissed: false, readMs: RATING_MIN_READ_MS,
});

test('Popup kommt: Grundfall und genau 10 s Lesezeit', () => {
  assert.equal(RATING_MIN_READ_MS, 10000);
  assert.equal(shouldAskForRating(base()), true);
});

test('Popup kommt nicht: jede einzelne Sperre', () => {
  const cases = {
    'Antwort läuft': { pendingAsks: 1 },
    'Text im Feld': { inputEmpty: false },
    Diktat: { listening: true },
    Vorlesen: { speaking: true },
    'Menü offen': { blockingOpen: true },
    'keine log_id': { turns: [{ question: 'q', log_id: null, rating: null }] },
    'kein Turn': { turns: [] },
    'Einzelnote läuft': { ratingInFlight: true },
    'schon gezeigt': { shown: true },
    abgelehnt: { dismissed: true },
    '9,9 s': { readMs: RATING_MIN_READ_MS - 1 },
    'Antwort bewertet': { turns: [{ question: 'q', log_id: 'a'.repeat(32), rating: 3 }] },
    'Konversation bewertet': { turns: [{ question: 'q', log_id: 'a'.repeat(32), rating: null, conversation_rating: 4 }] },
  };
  for (const [name, patch] of Object.entries(cases)) {
    assert.equal(shouldAskForRating({ ...base(), ...patch }), false, name);
  }
});

test('ein bewerteter Turn von mehreren genügt als "bewertet"', () => {
  const s = base();
  s.turns = [
    { question: 'a', log_id: 'a'.repeat(32), rating: null },
    { question: 'b', log_id: 'b'.repeat(32), rating: 2 },
  ];
  assert.equal(shouldAskForRating(s), false);
});

test('ungültige Noten (0, 6, "3", true) zählen nicht als bewertet', () => {
  for (const rating of [0, 6, '3', true, 2.5, null]) {
    const s = base();
    s.turns = [{ question: 'q', log_id: 'a'.repeat(32), rating }];
    assert.equal(shouldAskForRating(s), true, String(rating));
  }
});
