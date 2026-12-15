// Idee 9f755652 (P2): Hilfen für Vorschlag und Gegenprobe (Fehler-Check).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { el, proposalState, recheckHintKey } from '../app/varianten/varianten-render.js';

test('Vorschlag: nur umgesetzte Feedbacks werden übernommen, der Rest ist „nicht umgesetzt“', () => {
  const s = proposalState({ implemented_ids: ['a'], missing_ids: ['b', 'c'], rule_errors: [] });
  assert.deepEqual(s, { adoptIds: ['a'], missingIds: ['b', 'c'], reasons: [] });
});

test('Vorschlag mit Regelverstoß ist nicht übernehmbar und nennt die Gründe', () => {
  const s = proposalState({ implemented_ids: [], missing_ids: [], rule_errors: ['Text zu lang'] });
  assert.deepEqual(s.reasons, ['Text zu lang']);
});

test('Vorschlag ohne Felder (Altantwort) bleibt übernehmbar', () => {
  const s = proposalState({ feedback_ids: ['a', 'b'] });
  assert.deepEqual(s.reasons, []);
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

// Idee 9f8e4d27: Vorschlag im Variantentest inline bearbeiten (reine Funktionen).
import { editState, isSubmitShortcut, openAdoptIds } from '../app/varianten/varianten-render.js';

test('geändert?: gleicher Text nein, ein Zeichen anders ja', () => {
  assert.equal(editState({ opus: 'Satz eins.', prompt: 'Satz eins.' }, 100).edited, false);
  assert.equal(editState({ opus: 'Satz eins.', prompt: 'Satz eins!' }, 100).edited, true);
  assert.equal(editState({ prompt: 'Satz eins.' }, 100).edited, false); // noch nie bearbeitet
});

test('übernehmbar: unverändert mit Regelfehlern gesperrt, mit Gründen', () => {
  const s = editState({ opus: 'x', prompt: 'x', rule_errors: ['Pflichtsatz fehlt'] }, 100);
  assert.equal(s.adoptable, false);
  assert.deepEqual(s.reasons, ['Pflichtsatz fehlt']);
});

test('übernehmbar: geändert mit Regelfehlern des Servers ist frei', () => {
  const s = editState({ opus: 'x', prompt: 'xy', rule_errors: ['Pflichtsatz fehlt'] }, 100);
  assert.equal(s.adoptable, true);
  assert.deepEqual(s.reasons, []);
});

test('übernehmbar: leer oder nur Leerzeichen ist gesperrt', () => {
  assert.deepEqual(editState({ opus: 'x', prompt: '' }, 100), { edited: true, adoptable: false, reasons: [], problems: ['empty'], length: 0 });
  assert.equal(editState({ opus: 'x', prompt: ' \n\t ' }, 100).adoptable, false);
});

test('übernehmbar: länger als max gesperrt, genau max frei', () => {
  const over = editState({ opus: 'x', prompt: 'a'.repeat(101) }, 100);
  assert.equal(over.adoptable, false);
  assert.deepEqual(over.problems, ['tooLong']);
  assert.equal(editState({ opus: 'x', prompt: 'a'.repeat(100) }, 100).adoptable, true);
});

test('IDs-Filter: erledigte und gelöschte fallen heraus, Reihenfolge bleibt', () => {
  assert.deepEqual(openAdoptIds(['c', 'a', 'gone', 'b'], ['a', 'b', 'c', 'z']), ['c', 'a', 'b']);
  assert.deepEqual(openAdoptIds(['x'], []), []);
});

test('Shortcut im Feld: Cmd/Ctrl+Enter ja; Shift+Enter, Enter, Wiederholung, IME nein', () => {
  const key = (o) => ({ key: 'Enter', ...o });
  assert.equal(isSubmitShortcut(key({ metaKey: true }), true), true);
  assert.equal(isSubmitShortcut(key({ ctrlKey: true }), true), true);
  assert.equal(isSubmitShortcut(key({ shiftKey: true }), true), false);
  assert.equal(isSubmitShortcut(key({}), true), false);
  assert.equal(isSubmitShortcut(key({ metaKey: true, repeat: true }), true), false);
  assert.equal(isSubmitShortcut(key({ metaKey: true, isComposing: true }), true), false);
  assert.equal(isSubmitShortcut({ key: 'a', metaKey: true }, true), false);
});

test('Länge zählt Codepunkte wie Python: Emoji = 1 Zeichen', () => {
  const hundred = '😀'.repeat(100); // 200 UTF-16-Einheiten
  const s = editState({ opus: 'x', prompt: hundred }, 100);
  assert.equal(s.length, 100);
  assert.equal(s.adoptable, true);
  assert.equal(editState({ opus: 'x', prompt: hundred + '😀' }, 100).adoptable, false);
});
