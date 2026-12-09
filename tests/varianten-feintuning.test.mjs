// Idee 9f755652 (P2): Zeilen-Diff für den Vorschlag der Anweisungen.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { lineDiff } from '../app/varianten/varianten-render.js';

const kinds = (ops, type) => ops.filter((o) => o.type === type).map((o) => o.text);

test('leer gegen Text: alle Zeilen neu', () => {
  assert.deepEqual(lineDiff('', 'a\nb'), [{ type: 'add', text: 'a' }, { type: 'add', text: 'b' }]);
});

test('Text gegen leer: alle Zeilen entfernt', () => {
  assert.deepEqual(lineDiff('a\nb', ''), [{ type: 'del', text: 'a' }, { type: 'del', text: 'b' }]);
});

test('beide leer und identisch: kein Unterschied', () => {
  assert.deepEqual(lineDiff('', ''), []);
  assert.deepEqual(lineDiff('a\nb', 'a\nb'), [{ type: 'same', text: 'a' }, { type: 'same', text: 'b' }]);
});

test('geänderte Zeile in der Mitte: eine entfernt, eine neu, Rest gleich, Reihenfolge stabil', () => {
  const ops = lineDiff('a\nalt\nc', 'a\nneu\nc');
  assert.deepEqual(ops.map((o) => `${o.type}:${o.text}`), ['same:a', 'del:alt', 'add:neu', 'same:c']);
});

test('umgestellte Zeilen: eine Zeile wandert (1 entfernt, 1 neu, 2 gleich)', () => {
  const ops = lineDiff('a\nb\nc', 'a\nc\nb');
  assert.equal(kinds(ops, 'del').length, 1);
  assert.equal(kinds(ops, 'add').length, 1);
  assert.equal(kinds(ops, 'same').length, 2);
});

test('alt = same+del, neu = same+add (jede Eingabe lässt sich zurückbauen)', () => {
  const a = 'x\ny\n\nz\ny';
  const b = 'y\nq\n\nz\nz\ny';
  const ops = lineDiff(a, b);
  assert.equal(ops.filter((o) => o.type !== 'add').map((o) => o.text).join('\n'), a);
  assert.equal(ops.filter((o) => o.type !== 'del').map((o) => o.text).join('\n'), b);
});

test('Markup in Zeilen bleibt Text (nur Rohtext, kein HTML)', () => {
  const ops = lineDiff('', '<img src=x onerror=alert(1)>');
  assert.deepEqual(ops, [{ type: 'add', text: '<img src=x onerror=alert(1)>' }]);
});
