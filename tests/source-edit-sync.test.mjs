// Idee bb299e7a: Nach dem Bearbeiten-Dialog zeigen Quellenkarte und Quellenliste ohne Chat-Zustand (Fragen-Log,
// Expertenbewertung) den neuen Stand; "source:updated" lässt das Fragen-Log später geöffnete Antworten neu laden.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

globalThis.__stubs = {
  'i18n.js': { getLang: () => 'de', t: (k) => k },
  'source-tracking.js': { track() {}, logIdOf: () => null, areaOf: () => null },
  'auth.js': { hasRole: () => true, currentUserEmail: () => 'x@test.local' },
  'markdown.js': { renderMarkdown: (s) => s },
  'conversation-handoff.js': { createConversationHandoffToken: async () => null },
};
const { buildSourceInfo, buildSourcesList, updateCitedSource } = await importStatic('question-sources.js');
const texts = (el) => [el, ...descendants(el)].map((e) => e.textContent).filter(Boolean).join('|');
const editLinks = (el) => descendants(el).filter((e) => e.tagName === 'A' && String(e.href).includes('edit=')).length;

function setup() {
  installDom();
  globalThis.CSS = { escape: (s) => s };
  const s = { source_id: 's1', chunk_id: 'c1', title: 'Alt', authors: ['A'], date: null, text: 'Text.', url: null, summary: 'Z.' };
  const card = buildSourceInfo(s, null);
  const list = buildSourcesList([s]);
  const li = list.children[0];
  const details = li.children[0];
  let next = null;
  li.replaceWith = (n) => { next = n; };
  const events = [];
  document.querySelectorAll = (sel) => (sel.startsWith('.citation-card-content') ? [card] : sel.startsWith('.chat-sources-list') ? [details] : []);
  document.dispatchEvent = (e) => events.push(e);
  // Das Fake-DOM hat kein echtes querySelector: der neue Eintrag bekommt sein <details> als erstes Kind.
  const create = document.createElement;
  document.createElement = (tag) => {
    const el = create(tag);
    if (tag === 'li') el.querySelector = () => el.children[0];
    return el;
  };
  return { s, card, details, events, next: () => next };
}

test('Speichern: Karte und Liste zeigen den neuen Titel, der Eintrag bleibt offen, das Ereignis kommt', () => {
  const x = setup();
  x.details.open = true;
  updateCitedSource('s1', { title: 'Neu' });
  assert.ok(texts(x.card).includes('Neu') && !texts(x.card).includes('Alt'));
  assert.ok(texts(x.next()).includes('Neu') && !texts(x.next()).includes('Alt'));
  assert.equal(x.next().children[0].open, true);
  assert.equal(x.s.title, 'Neu');
  assert.deepEqual(x.events.map((e) => [e.type, e.detail.sourceId]), [['source:updated', 's1']]);
});

test('Löschen: Titel bleibt mit Hinweis, der Bearbeiten-Stift verschwindet aus der Liste', () => {
  const x = setup();
  assert.equal(editLinks(x.details), 1);
  updateCitedSource('s1', { deleted: true });
  assert.ok(texts(x.next()).includes('Alt (common.sourceDeletedBadge)'));
  assert.equal(editLinks(x.next()), 0);
});

test('Fragen-Log leert seinen Cache, wenn eine Quelle geändert wurde', () => {
  const js = readFileSync(new URL('../static/question-log.js', import.meta.url), 'utf8');
  assert.match(js, /addEventListener\('source:updated', \(\) => answerCache\.clear\(\)\)/);
});
