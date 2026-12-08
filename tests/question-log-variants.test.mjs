import { test } from 'node:test';
import assert from 'node:assert/strict';
import { variantRows } from '../static/question-log-blocks.js';

test('ohne Varianten und ohne Meta: keine Zeilen (Altbestand, Schalter aus)', () => {
  assert.deepEqual(variantRows({}), []);
  assert.deepEqual(variantRows({ variants: null, variant_meta: null }), []);
});

test('B und C mit Text und Meta; A (Chat-Antwort) erscheint nicht', () => {
  const rows = variantRows({
    variants: { a: 'A-Text', b: 'B-Text', c: 'C-Text' },
    variant_meta: {
      b: { status: 'ok', model: 'claude-sonnet-5-5', cost_eur: 0.12 },
      c: { status: 'ok', model: 'claude-opus-5-5', cost_eur: 0.3 },
    },
  });
  assert.deepEqual(rows, [
    { key: 'b', text: 'B-Text', status: 'ok', model: 'claude-sonnet-5-5', costEur: 0.12 },
    { key: 'c', text: 'C-Text', status: 'ok', model: 'claude-opus-5-5', costEur: 0.3 },
  ]);
});

test('nur Meta (übersprungen, läuft, kein Themenbezug): Zeile ohne Text', () => {
  const rows = variantRows({ variant_meta: { b: { status: 'skipped_budget' }, c: { status: 'waiting' } } });
  assert.deepEqual(rows.map((r) => [r.key, r.status, r.text, r.model, r.costEur]), [
    ['b', 'skipped_budget', '', '', null],
    ['c', 'waiting', '', '', null],
  ]);
});

test('Text ohne Meta zählt als ok; nur C vorhanden: nur C', () => {
  const rows = variantRows({ variants: { c: 'nur C' } });
  assert.deepEqual(rows, [{ key: 'c', text: 'nur C', status: 'ok', model: '', costEur: null }]);
});
