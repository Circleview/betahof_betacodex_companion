// Idee 9f755652 (P2): Hilfen für Vorschlag und Gegenprobe (Fehler-Check).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { el, proposalState, recheckHintKey } from '../app/varianten/varianten-render.js';

test('Vorschlag: nur umgesetzte Feedbacks werden übernommen, der Rest ist „nicht umgesetzt“', () => {
  const s = proposalState({ implemented_ids: ['a'], missing_ids: ['b', 'c'], rule_errors: [] });
  assert.deepEqual(s, { adoptable: true, adoptIds: ['a'], missingIds: ['b', 'c'], reasons: [] });
});

test('Vorschlag mit Regelverstoß ist nicht übernehmbar und nennt die Gründe', () => {
  const s = proposalState({ implemented_ids: [], missing_ids: [], rule_errors: ['Text zu lang'] });
  assert.equal(s.adoptable, false);
  assert.deepEqual(s.reasons, ['Text zu lang']);
});

test('Vorschlag ohne Felder (Altantwort) bleibt übernehmbar', () => {
  const s = proposalState({ feedback_ids: ['a', 'b'] });
  assert.equal(s.adoptable, true);
  assert.deepEqual(s.adoptIds, ['a', 'b']);
});

test('Kostenhinweis der Gegenprobe: A ohne Zahl, B und C mit Obergrenze', () => {
  assert.equal(recheckHintKey('a'), 'varianten.fbRecheckCostA');
  assert.equal(recheckHintKey('b'), 'varianten.fbRecheckCostBC');
  assert.equal(recheckHintKey('c'), 'varianten.fbRecheckCostBC');
});

test('el wird aus dem Render-Modul exportiert (eine Quelle)', () => {
  assert.equal(typeof el, 'function');
});
