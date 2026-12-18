import { test } from 'node:test';
import assert from 'node:assert/strict';
import { clipFeedback, joinDictation, createFeedbackSaver, FEEDBACK_MAX } from '../static/answer-review-feedback.js';

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const deferred = () => { let resolve, reject; const p = new Promise((a, b) => { resolve = a; reject = b; }); return { p, resolve, reject }; };

function setup(initial = {}, sendImpl) {
  const calls = [];
  const events = [];
  const send = (slot, text) => { calls.push({ slot, text }); return sendImpl ? sendImpl(slot, text) : Promise.resolve(); };
  const saver = createFeedbackSaver({ initial, send, debounceMs: 15, onStatus: (slot, s) => events.push([slot, s]) });
  return { saver, calls, events };
}

test('clipFeedback zählt Codepunkte wie Python, nicht UTF-16', () => {
  assert.equal(FEEDBACK_MAX, 2000);
  const emojis = '😀'.repeat(2000);
  assert.equal(clipFeedback(emojis), emojis);
  assert.equal(Array.from(clipFeedback(emojis + '😀')).length, 2000);
  assert.equal(Array.from(clipFeedback('a'.repeat(2001))).length, 2000);
  assert.equal(clipFeedback('kurz'), 'kurz');
});

test('joinDictation hängt an vorhandenen Text an und kürzt bei 2000', () => {
  assert.equal(joinDictation('Hallo  ', 'Welt'), 'Hallo Welt');
  assert.equal(joinDictation('', 'Welt'), 'Welt');
  assert.equal(joinDictation('Hallo', ''), 'Hallo');
  // Zwischenstände ersetzen sich, verdoppeln nichts: immer von derselben Basis
  assert.equal(joinDictation('A', 'b'), 'A b');
  assert.equal(joinDictation('A', 'b c'), 'A b c');
  const long = joinDictation('x'.repeat(1990), 'y'.repeat(50));
  assert.equal(Array.from(long).length, 2000);
  assert.ok(long.startsWith('x'.repeat(1990) + ' '));
});

test('schnelles Tippen ergibt genau einen PUT mit dem letzten Stand', async () => {
  const { saver, calls } = setup();
  saver.set(2, 'a'); saver.set(2, 'ab'); saver.set(2, 'abc');
  await wait(60);
  assert.deepEqual(calls.map((c) => [c.slot, c.text]), [[2, 'abc']]);
  saver.dispose();
});

test('unveränderter Text löst keinen PUT aus', async () => {
  const { saver, calls } = setup({ 1: 'alt' });
  saver.set(1, 'alt');
  saver.set(3, '');
  assert.equal(await saver.flush(), true);
  assert.equal(calls.length, 0);
});

test('Tippen während eines PUT sendet danach den neuesten Stand, nie zwei PUTs je Slot gleichzeitig', async () => {
  const d = deferred();
  let inflight = 0, maxInflight = 0;
  const { saver, calls } = setup({}, (slot, text) => {
    inflight += 1; maxInflight = Math.max(maxInflight, inflight);
    const p = calls.length === 1 ? d.p : Promise.resolve();
    return p.finally(() => { inflight -= 1; });
  });
  saver.set(1, 'eins');
  await wait(40);
  assert.equal(calls.length, 1);
  saver.set(1, 'eins zwei');
  await wait(40);
  assert.equal(calls.length, 1, 'wartet auf den laufenden PUT');
  d.resolve();
  assert.equal(await saver.flush(), true);
  assert.deepEqual(calls.map((c) => c.text), ['eins', 'eins zwei']);
  assert.equal(maxInflight, 1);
});

test('Fehler behält den Text; flush() versucht es erneut und meldet Erfolg erst danach', async () => {
  let fail = true;
  const { saver, calls, events } = setup({}, () => (fail ? Promise.reject(new Error('x')) : Promise.resolve()));
  saver.set(1, 'text');
  await wait(60);
  assert.equal(calls.length, 1);
  assert.deepEqual(events.at(-1), [1, 'failed']);
  assert.equal(await saver.flush(), false);
  assert.equal(calls.length, 2);
  fail = false;
  assert.equal(await saver.flush(), true);
  assert.equal(calls.length, 3);
  assert.deepEqual(events.at(-1), [1, 'saved']);
  assert.equal(await saver.flush(), true);
  assert.equal(calls.length, 3, 'bestätigter Stand wird nicht noch mal gesendet');
});

test('flush() und flushNow() senden sofort ohne Entprellung', async () => {
  const { saver, calls } = setup();
  saver.set(1, 'a');
  assert.equal(await saver.flush(), true);
  assert.deepEqual(calls, [{ slot: 1, text: 'a' }]);
  saver.set(3, 'b');
  saver.flushNow();
  await wait(5);
  assert.deepEqual(calls[1], { slot: 3, text: 'b' });
  await wait(40);
  assert.equal(calls.length, 2, 'Entprell-Timer ist abgeräumt');
});

test('nach flushNow ohne Bestätigung sendet flush() erneut (F4)', async () => {
  let fail = true;
  const { saver, calls } = setup({}, () => (fail ? Promise.reject(new Error('x')) : Promise.resolve()));
  saver.set(2, 'x');
  saver.flushNow();
  await wait(10);
  fail = false;
  assert.equal(await saver.flush(), true);
  assert.equal(calls.length, 2);
});

test('dispose: späte Antwort meldet nichts mehr, Timer weg', async () => {
  const d = deferred();
  const { saver, events } = setup({}, () => d.p);
  saver.set(1, 'a');
  await wait(40);
  saver.dispose();
  const before = events.length;
  d.resolve();
  await wait(10);
  assert.equal(events.length, before);
});

test('pending: zeigt ungesicherte Slots', async () => {
  const { saver } = setup({ 1: 'alt' });
  assert.equal(saver.pending(), false);
  saver.set(1, 'neu');
  assert.equal(saver.pending(), true);
  await saver.flush();
  assert.equal(saver.pending(), false);
});

test('nach gescheitertem PUT ist der Serverstand unbekannt: Text löschen sendet trotzdem ""', async () => {
  let fail = true;
  const { saver, calls } = setup({}, () => (fail ? Promise.reject(new Error('x')) : Promise.resolve()));
  saver.set(1, 'text');
  await wait(60);
  assert.equal(calls.length, 1);
  fail = false;
  saver.set(1, '');
  assert.equal(await saver.flush(), true);
  assert.deepEqual(calls.at(-1), { slot: 1, text: '' });
});
