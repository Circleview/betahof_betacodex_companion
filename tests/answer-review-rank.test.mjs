import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  emptyState, fromPayload, isComplete, pick, slotView, toPayload, toggleBad,
} from '../static/answer-review-rank.js';

const ranksOf = (s) => [1, 2, 3].map((x) => s.ranks[x]);
const st = (ranks, bad = []) => fromPayload({ ranks, bad });

test('Rang wählen; zweiter Klick auf denselben Rang gibt ihn frei', () => {
  let s = pick(emptyState(), 2, 1);
  assert.deepEqual(ranksOf(s), [0, 1, 0]);
  s = pick(s, 2, 1);
  assert.deepEqual(ranksOf(s), [0, 0, 0]);
});

test('Rang bei anderer Antwort vergeben: gesperrt, Zustand unverändert', () => {
  const s = pick(emptyState(), 1, 2);
  assert.deepEqual(ranksOf(pick(s, 3, 2)), [2, 0, 0]);
  assert.equal(slotView(s, 3).ranks.find((r) => r.rank === 2).status, 'taken');
  assert.equal(slotView(s, 1).ranks.find((r) => r.rank === 2).status, 'on');
});

test('freigegebener Rang ist für andere wieder wählbar', () => {
  let s = pick(emptyState(), 1, 3);
  s = pick(s, 1, 3);
  assert.deepEqual(ranksOf(pick(s, 2, 3)), [0, 3, 0]);
});

test('Mülleimer entfernt Rang und verdichtet: 1 und 3 -> 1 und 2', () => {
  const s = toggleBad(st({ 1: 1, 3: 3 }), 2);
  assert.deepEqual(ranksOf(s), [1, 0, 2]);
  assert.deepEqual(toPayload(s), { ranks: { 1: 1, 3: 2 }, bad: [2] });
});

test('Mülleimer der Antwort mit Rang 1: übrige rücken nach', () => {
  const s = toggleBad(st({ 1: 1, 2: 2, 3: 3 }), 1);
  assert.deepEqual(ranksOf(s), [0, 1, 2]);
  assert.equal(s.bad[1], true);
});

test('Mülleimer der letzten verbliebenen Antwort gesperrt', () => {
  const s = toggleBad(toggleBad(emptyState(), 1), 2);
  assert.deepEqual([s.bad[1], s.bad[2], s.bad[3]], [true, true, false]);
  assert.equal(toggleBad(s, 3), s);
  assert.equal(slotView(s, 3).badLocked, true);
  assert.equal(slotView(s, 1).badLocked, false);
});

test('Antwort aus dem Mülleimer holen: ohne Rang, Ränge der anderen bleiben', () => {
  const s = toggleBad(toggleBad(st({ 1: 1, 2: 2 }), 3), 3);
  assert.deepEqual(ranksOf(s), [1, 2, 0]);
  assert.equal(s.bad[3], false);
});

test('Antwort im Mülleimer: Rangwahl gesperrt; Rang über n nicht wählbar', () => {
  const s = toggleBad(emptyState(), 2);
  assert.equal(pick(s, 2, 1), s);
  assert.equal(pick(s, 1, 3), s);
  assert.deepEqual(slotView(s, 1).ranks.map((r) => r.rank), [2, 1]);
  assert.equal(slotView(s, 2).ranks[0].status, 'locked');
  assert.equal(slotView(s, 2).bad, true);
});

test('isComplete erst, wenn alle verbliebenen Antworten einen Rang haben', () => {
  let s = toggleBad(emptyState(), 3);
  assert.equal(isComplete(s), false);
  s = pick(s, 1, 2);
  assert.equal(isComplete(s), false);
  s = pick(s, 2, 1);
  assert.equal(isComplete(s), true);
  assert.equal(isComplete(emptyState()), false);
  assert.equal(isComplete(st({ 1: 1, 2: 2, 3: 3 })), true);
});

test('fromPayload/toPayload: Rundreise, teilweise Ränge', () => {
  const p = { ranks: { 2: 1 }, bad: [3] };
  assert.deepEqual(toPayload(fromPayload(p)), p);
});
