// Idee ec21da55: Klick -> Ereignis für das anonyme Quellen-Tracking.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { linkEvent } from '../static/source-tracking.js';

const ORIGIN = 'https://chat.example.org';
const EXT = 'https://quelle.example.com/text';
const AUTHOR = '/import.html?author=Beispiel';

test('Originalquelle: je Bereich das passende Ereignis', () => {
  assert.equal(linkEvent('cite', false, EXT, ORIGIN), 'cite_original');
  assert.equal(linkEvent('used', false, EXT, ORIGIN), 'used_original');
  assert.equal(linkEvent('list', false, EXT, ORIGIN), 'list_original');
});

test('Autor:in-Link: cite und used zählen, list zählt über den Filter-Knopf', () => {
  assert.equal(linkEvent('cite', true, AUTHOR, ORIGIN), 'cite_author');
  assert.equal(linkEvent('used', true, AUTHOR, ORIGIN), 'used_author');
  assert.equal(linkEvent('list', true, AUTHOR, ORIGIN), null);
});

test('Link auf die eigene Origin ist keine Originalquelle (z. B. Auge)', () => {
  assert.equal(linkEvent('cite', false, `${ORIGIN}/import.html?source=abc`, ORIGIN), null);
  assert.equal(linkEvent('used', false, '/import.html?source=abc', ORIGIN), null);
});

test('Mittelklick (auxclick Taste 1) zählt, andere auxclick-Tasten nicht', () => {
  assert.equal(linkEvent('cite', false, EXT, ORIGIN, 'auxclick', 1), 'cite_original');
  assert.equal(linkEvent('cite', false, EXT, ORIGIN, 'auxclick', 2), null);
  assert.equal(linkEvent('cite', false, EXT, ORIGIN, 'auxclick', 0), null);
  assert.equal(linkEvent('cite', false, EXT, ORIGIN, 'click', 0), 'cite_original');
});

test('kaputte URL zählt nicht', () => {
  assert.equal(linkEvent('cite', false, 'http://[', ORIGIN), null);
});
