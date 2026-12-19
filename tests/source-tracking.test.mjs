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

// ---- Document-Listener mit Mini-DOM (Aufbau wie renderSidebarSources / buildSourcesList) ----
import { handleClick, areaOf } from '../static/source-tracking.js';

// Fake-Element: matches = eigene Selektoren, within = Selektor -> Vorfahr.
function fake({ matches = [], within = {}, classes = [], href = '', parentOpen, dataset } = {}) {
  const self = {
    dataset,
    parentElement: { open: parentOpen },
    classList: { contains: (c) => classes.includes(c) },
    getAttribute: (n) => (n === 'href' ? href : null),
    matches: (sel) => matches.includes(sel),
    closest(sel) {
      const parts = sel.split(',').map((x) => x.trim());
      if (parts.some((p) => matches.includes(p))) return self;
      for (const p of parts) if (within[p]) return within[p];
      return null;
    },
  };
  return self;
}
const SIDEBAR = { '#sidebar-sources-list': {} };
const CHAT = { '.chat-sources-list': {} };
const click = (target, extra = {}) => ({ type: 'click', button: 0, target, ...extra });
function run(target, extra) {
  const seen = [];
  handleClick(click(target, extra), { track: (e) => seen.push(e), document: { querySelectorAll: () => [] }, origin: ORIGIN, defer: () => {} });
  return seen;
}

test('Seitenleiste: Original-, Autor:in-Link und summary zählen als used_*', () => {
  assert.deepEqual(run(fake({ matches: ['a'], within: SIDEBAR, href: EXT })), ['used_original']);
  assert.deepEqual(run(fake({ matches: ['a'], within: SIDEBAR, href: AUTHOR, classes: ['citation-author-link'] })), ['used_author']);
  assert.deepEqual(run(fake({ matches: ['summary'], within: SIDEBAR, parentOpen: false })), ['used_summary']);
  assert.deepEqual(run(fake({ matches: ['summary'], within: SIDEBAR, parentOpen: true })), []);
});

test('Chat-Quellenliste: summary zählt nur zugeklappt, Link im summary zählt nicht als summary', () => {
  assert.deepEqual(run(fake({ matches: ['summary'], within: CHAT, parentOpen: false })), ['used_summary']);
  assert.deepEqual(run(fake({ matches: ['a'], within: { ...CHAT, summary: {} }, href: EXT })), ['used_original']);
});

test('Lese-Dialog: Bereich aus data-track-area, Auge selbst zählt nicht', () => {
  const dialog = { dataset: { trackArea: 'used' } };
  assert.deepEqual(run(fake({ matches: ['a'], within: { 'dialog[data-track-area]': dialog }, href: EXT })), ['used_original']);
  assert.equal(areaOf(fake({ within: SIDEBAR })), 'used');
  assert.equal(areaOf(fake({ within: { '.citation-card': {} } })), 'cite');
  assert.deepEqual(run(fake({ matches: ['a'], within: SIDEBAR, href: '/import.html?source=abc' })), []);
});

test('Quellenseite: Liste und Schlagwort-Übersicht zählen als list_original', () => {
  assert.deepEqual(run(fake({ matches: ['a'], within: { '#source-list': {} }, href: EXT })), ['list_original']);
  assert.deepEqual(run(fake({ matches: ['a'], within: { '.term-overview-sources': {} }, href: EXT })), ['list_original']);
});

test('Lese-Dialog: externer Link im Volltext zählt', () => {
  const dialog = { dataset: { trackArea: 'cite' } };
  assert.deepEqual(run(fake({ matches: ['a'], within: { 'dialog[data-track-area]': dialog, '.source-reader-text': {} }, href: EXT })), ['cite_original']);
});

test('.citation-ref: cite_open nur, wenn danach mehr Karten stehen', () => {
  for (const [grows, expected] of [[true, ['cite_open']], [false, []]]) {
    let cards = 0;
    const seen = [];
    const later = [];
    handleClick(click(fake({ matches: ['.citation-ref'] })), {
      track: (e) => seen.push(e),
      document: { querySelectorAll: () => ({ length: cards }) },
      origin: ORIGIN,
      defer: (fn) => later.push(fn),
    });
    assert.deepEqual(seen, []);
    if (grows) cards += 1;
    later.forEach((fn) => fn());
    assert.deepEqual(seen, expected);
  }
});

// ---- Kennung der letzten Antwort je Klick (Server liest daraus die Variante) ----
import { logIdOf } from '../static/source-tracking.js';

test('logIdOf: letzte Antwort mit data-answer-log-id, sonst undefined', () => {
  const answers = [{ dataset: { answerLogId: 'x1' } }, { dataset: { answerLogId: 'x2' } }];
  assert.equal(logIdOf({ querySelectorAll: () => answers }), 'x2');
  assert.equal(logIdOf({ querySelectorAll: () => [] }), undefined);
});

test('Klick schickt die Kennung mit, die Quellenseite nie', () => {
  const doc = { querySelectorAll: (sel) => (sel === '[data-answer-log-id]' ? [{ dataset: { answerLogId: 'id9' } }] : []) };
  const go = (target) => {
    const seen = [];
    handleClick(click(target), { track: (...a) => seen.push(a), document: doc, origin: ORIGIN, defer: (fn) => fn() });
    return seen;
  };
  assert.deepEqual(go(fake({ matches: ['a'], within: SIDEBAR, href: EXT })), [['used_original', 'id9']]);
  assert.deepEqual(go(fake({ matches: ['summary'], within: SIDEBAR, parentOpen: false })), [['used_summary', 'id9']]);
  assert.deepEqual(go(fake({ matches: ['a'], within: { '#source-list': {} }, href: EXT })), [['list_original', undefined]]);
});

// ---- Idee daea2459: Google-Translate-Link zählt als Klick auf die Quelle und zusätzlich als „davon“ ----
const GOOGLE = 'https://translate.google.com/translate?sl=de&tl=en&u=https%3A%2F%2Fquelle.example.com%2Ftext';

test('linkEvent erkennt Google-Links an der Adresse, alles andere ist Original', () => {
  assert.equal(linkEvent('cite', false, GOOGLE, ORIGIN), 'cite_translation_link');
  assert.equal(linkEvent('used', false, GOOGLE, ORIGIN), 'used_translation_link');
  assert.equal(linkEvent('list', false, GOOGLE, ORIGIN), 'list_translation_link');
  assert.equal(linkEvent('cite', false, EXT, ORIGIN), 'cite_original');
  assert.equal(linkEvent('cite', false, 'https://translate.google.com.evil.example/x', ORIGIN), 'cite_original');
  assert.equal(linkEvent('cite', false, GOOGLE, ORIGIN, 'auxclick', 1), 'cite_translation_link');
});

test('Google-Klick zählt *_original und *_translation_link, Original-Klick nur *_original', () => {
  assert.deepEqual(run(fake({ matches: ['a'], within: SIDEBAR, href: GOOGLE })), ['used_original', 'used_translation_link']);
  assert.deepEqual(run(fake({ matches: ['a'], within: { '#source-list': {} }, href: GOOGLE })), ['list_original', 'list_translation_link']);
  assert.deepEqual(run(fake({ matches: ['a'], within: { '.citation-card': {} }, href: EXT })), ['cite_original']);
});

// ---- Nachtrag 2: Titelknopf der Quellenkarte zählt cite_summary nur beim Aufklappen ----
test('Titelknopf: cite_summary nur beim Aufklappen (aria-expanded war false), Zuklappen zählt nicht', () => {
  const go = (expanded) => {
    const seen = [];
    const target = fake({ matches: ['.citation-title-toggle'], within: { '.citation-card': {} } });
    target.getAttribute = (n) => (n === 'aria-expanded' ? expanded : null);
    handleClick(click(target), { track: (...a) => seen.push(a), document: { querySelectorAll: () => [{ dataset: { answerLogId: 'id9' } }] }, origin: ORIGIN, defer: () => {} });
    return seen;
  };
  assert.deepEqual(go('false'), [['cite_summary', 'id9']]);
  assert.deepEqual(go('true'), []);
});

test('Textlink unter der Zusammenfassung zählt als Original und zusätzlich als cite_summary_original', () => {
  const link = (href) => run(fake({ matches: ['a'], within: { '.citation-card': {} }, classes: ['citation-summary-link'], href }));
  assert.deepEqual(link(EXT), ['cite_original', 'cite_summary_original']);
  assert.deepEqual(link(GOOGLE), ['cite_original', 'cite_translation_link', 'cite_summary_original']);
});

test('Textlink in den verwendeten Quellen zählt nur als used_original', () => {
  assert.deepEqual(run(fake({ matches: ['a'], within: SIDEBAR, classes: ['citation-summary-link'], href: EXT })), ['used_original']);
});
