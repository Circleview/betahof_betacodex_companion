// Idee 31a81645: Konversationsnote im Chat - reine Logik aus static/answer-rating.js
// (Kürzen der Eingabe, Entscheidung "Popup zeigen?"). Die Datei importiert '/i18n.js'
// (Browser-URL), deshalb wird der Import vor dem Laden ersetzt.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const src = readFileSync(new URL('../static/answer-rating.js', import.meta.url), 'utf8')
  .replace(/^import .*$/m, 'const t = (k) => k;');
const mod = await import('data:text/javascript;base64,' + Buffer.from(src).toString('base64'));
const { shortenInput, shouldAskForRating, RATING_MIN_READ_MS, createReadClock } = mod;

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

test('Kürzen: ohne Intl.Segmenter (Firefox < 125) Rückfall auf Codepunkte, kein Fehler', () => {
  const orig = Intl.Segmenter;
  try {
    Intl.Segmenter = undefined;
    assert.equal(shortenInput('x'.repeat(200)), 'x'.repeat(90) + ' …');
    assert.equal(shortenInput('kurz'), 'kurz');
  } finally {
    Intl.Segmenter = orig;
  }
});

test('Lesezeit-Uhr: zählt nur sichtbare Zeit, Reset beginnt neu', () => {
  let clock = 0;
  let vis = true;
  const c = createReadClock(() => clock, () => vis);
  clock = 4000;
  assert.equal(c.elapsed(), 4000);
  vis = false; c.onVisibility();
  clock = 34000; // 30 s im Hintergrund
  assert.equal(c.elapsed(), 4000);
  vis = true; c.onVisibility();
  assert.equal(c.elapsed(), 4000, 'gerade zurück: nichts dazu');
  clock = 40000;
  assert.equal(c.elapsed(), 10000);
  c.reset();
  assert.equal(c.elapsed(), 0);
  clock = 41000;
  assert.equal(c.elapsed(), 1000);
  vis = false; c.onVisibility(); c.reset();
  clock = 99000;
  assert.equal(c.elapsed(), 0, 'Reset im Hintergrund: Uhr steht');
});

// ---- Fenster mit Fake-DOM ausführen (echtes static/answer-rating.js) ----
const LOG = 'c'.repeat(32);
async function setupDialog() {
  const { doc } = installDom();
  const realCreate = doc.createElement;
  doc.createElement = (tag) => {
    const el = realCreate(tag);
    if (tag === 'dialog') {
      el.open = false;
      el.showModal = () => { el.open = true; };
      el.close = () => { if (!el.open) return; el.open = false; el.dispatch('close'); };
    }
    return el;
  };
  globalThis.__stubs = {
    'i18n.js': {
      t: (key, vars = {}) => {
        let s = key === 'index.ratingDialog.about' ? 'Eingabe: „{question}“' : key;
        for (const [k, v] of Object.entries(vars)) s = s.replaceAll(`{${k}}`, v);
        return s;
      },
    },
  };
  const fetches = [];
  const queue = [];
  globalThis.fetch = (url, opts) => {
    fetches.push({ url, opts, body: JSON.parse(opts.body) });
    return queue.length ? queue.shift()() : Promise.resolve({ ok: true });
  };
  const m = await importStatic('answer-rating.js');
  const calls = { rated: [], dismissed: 0 };
  m.openConversationRating({
    logId: LOG, question: 'Frage $& <b>x</b>', onRated: (n) => calls.rated.push(n), onDismiss: () => { calls.dismissed += 1; },
  });
  const dialog = doc.body.children[0];
  const all = descendants(dialog);
  const byClass = (c) => all.filter((e) => e.className === c || e.className.split(' ').includes(c));
  return { m, dialog, calls, fetches, queue, byClass, btns: byClass('answer-rating-btn') };
}

test('Fenster: Erfolg sendet scope conversation, meldet Note, Dank, keine Ablehnung beim Schließen', async () => {
  const { dialog, calls, fetches, byClass, btns } = await setupDialog();
  assert.equal(dialog.open, true);
  await btns[3].dispatch('click');
  assert.equal(fetches.length, 1);
  assert.deepEqual(fetches[0].body, { log_id: LOG, rating: 4, scope: 'conversation' });
  assert.equal(fetches[0].opts.keepalive, true);
  assert.deepEqual(calls.rated, [4]);
  assert.ok(btns.every((b) => b.disabled));
  assert.equal(btns[3].getAttribute('aria-pressed'), 'true');
  assert.equal(byClass('rating-dialog-body')[0].hidden, true);
  assert.ok(byClass('rating-dialog-status')[0].children.some((c) => c.textContent === 'index.rating.thanks'));
  dialog.close();
  assert.equal(calls.dismissed, 0);
  assert.deepEqual(calls.rated, [4]);
});

test('Fenster: Fehler zeigt Hinweis und gibt Knöpfe frei, zweiter Klick klappt', async () => {
  const { dialog, calls, fetches, queue, byClass, btns } = await setupDialog();
  queue.push(() => Promise.resolve({ ok: false }));
  await btns[0].dispatch('click');
  assert.deepEqual(calls.rated, []);
  assert.ok(btns.every((b) => !b.disabled));
  assert.equal(byClass('rating-dialog-status')[0].textContent, 'index.ratingDialog.error');
  assert.ok(byClass('rating-dialog-status')[0].className.includes('rating-dialog-status--error'));
  await btns[4].dispatch('click');
  assert.equal(fetches.length, 2);
  assert.deepEqual(fetches[1].body, { log_id: LOG, rating: 5, scope: 'conversation' });
  assert.deepEqual(calls.rated, [5]);
  assert.equal(byClass('rating-dialog-status')[0].className.includes('--error'), false);
  dialog.close();
  assert.equal(calls.dismissed, 0);
});

test('Fenster: Netzfehler (fetch wirft) wie Fehler, kein Absturz', async () => {
  const { calls, queue, btns } = await setupDialog();
  queue.push(() => Promise.reject(new Error('offline')));
  await btns[1].dispatch('click');
  assert.deepEqual(calls.rated, []);
  assert.ok(btns.every((b) => !b.disabled));
});

test('Fenster: Schließen während des Sendens ist keine Ablehnung, Note zählt danach trotzdem', async () => {
  const { dialog, calls, queue, btns } = await setupDialog();
  let release;
  queue.push(() => new Promise((resolve) => { release = () => resolve({ ok: true }); }));
  const click = btns[2].dispatch('click');
  dialog.close();
  assert.equal(calls.dismissed, 0);
  release();
  await click;
  assert.deepEqual(calls.rated, [3]);
  assert.equal(calls.dismissed, 0);
});

test('Fenster: Nicht jetzt und × melden die Ablehnung genau einmal', async () => {
  for (const cls of ['rating-dialog-dismiss', 'rating-dialog-close']) {
    const { dialog, calls, fetches, byClass } = await setupDialog();
    await byClass(cls)[0].dispatch('click');
    assert.equal(dialog.open, false);
    assert.equal(calls.dismissed, 1, cls);
    dialog.close(); // zweites Schließen (z. B. Esc) ändert nichts
    assert.equal(calls.dismissed, 1, cls);
    assert.equal(fetches.length, 0);
  }
});

test('Fenster: Nutzertext steht wörtlich ($&, <b>) im Text, nie als Markup', async () => {
  const { byClass } = await setupDialog();
  const about = byClass('rating-dialog-about')[0];
  assert.equal(about.textContent, 'Eingabe: „Frage $& <b>x</b>“');
  assert.equal(about.innerHTML, '');
});
