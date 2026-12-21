// Fragen-Log: Expertenbewertung (Idee be8e40ba) - Marke, aufklappbare Bewertung, Filter. Führt das echte static/question-log.js im Fake-DOM aus.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const NOW = new Date().toISOString();
const CID_A = 'aaaaaaaa-0000-4000-8000-000000000000';
const entry = (id, text, extra = {}) => ({ id, event_types: ['first_question'], text, has_answer: false, timestamp: NOW, created_at: NOW, ...extra });
const RATINGS = [
  { name: 'Erika Beispiel', email: 'erika@example.com', variants: {
    a: { rank: 2, feedback: 'Zu allgemein <b>fett</b>' }, b: { rank: 1, feedback: null }, c: { rank: null, feedback: null } } },
  { name: 'max@example.com', email: 'max@example.com', variants: {
    a: { rank: 1, feedback: null }, b: { rank: 3, feedback: null }, c: { rank: 2, feedback: 'Gut' } } },
];

const cls = (el) => String(el.className).split(' ');
const text = (el) => [el, ...descendants(el)].map((e) => e.textContent).join('');

async function boot(entries, { lang = 'de', detail = () => ({ ok: true, body: { expert_ratings: RATINGS } }), expertValues = ['all', '2', '1', '0'] } = {}) {
  const listEl = makeEl('ul');
  listEl.style.setProperty = () => {};
  const dom = installDom({ ids: { 'question-log-list': listEl } });
  const catalog = JSON.parse(readFileSync(new URL(`../static/i18n/${lang}.json`, import.meta.url), 'utf8'));
  dom.doc.createElement = (tag) => {
    const el = makeEl(tag);
    el.style.setProperty = () => {};
    el.append = (...cs) => cs.forEach((c) => el.appendChild(typeof c === 'string' ? dom.doc.createTextNode(c) : c));
    return el;
  };
  const typeBtn = makeEl('button');
  typeBtn.dataset.eventType = 'first_question';
  const followBtn = makeEl('button');
  followBtn.dataset.eventType = 'follow_up';
  const expertBtns = expertValues.map((v) => {
    const b = makeEl('button');
    b.dataset.expertFilter = v;
    return b;
  });
  dom.doc.querySelectorAll = (sel) => (sel === '.question-log-filter-btn' ? [typeBtn, followBtn, ...expertBtns] : []);
  globalThis.requestAnimationFrame = () => 0;
  globalThis.IntersectionObserver = class { observe() {} disconnect() {} };
  const calls = [];
  globalThis.fetch = async (url) => {
    calls.push(url);
    if (url.startsWith('/api/question-log?')) return new Response(JSON.stringify(entries), { status: 200 });
    const r = detail(url);
    return new Response(JSON.stringify(r.body ?? {}), { status: r.ok ? 200 : 500 });
  };
  globalThis.__stubs = {
    'i18n.js': {
      t: (k, vars = {}) => Object.entries(vars).reduce((s, [n, v]) => s.replaceAll(`{${n}}`, v), catalog[k] ?? k),
      getLang: () => lang,
      initI18n: async () => {},
    },
    'auth.js': { initAuth: async () => {} },
  };
  await importStatic('question-log.js');
  await new Promise((r) => setTimeout(r, 50));
  const list = dom.byId['question-log-list'];
  const rows = () => Object.fromEntries(list.children.map((li) => {
    const all = descendants(li);
    const q = all.find((e) => e.className === 'question-log-text');
    return [q ? text(q) : '?', { li, all }];
  }));
  return { dom, calls, rows, list, expertBtns, typeBtn, row: dom.byId['question-log-expert-row'], status: dom.byId['question-log-status'] };
}

const expertMark = (r) => r.all.find((e) => cls(e).includes('question-log-rating-mark') && cls(e).some((c) => c.startsWith('question-log-rating-mark--')));
const expertDetails = (r) => r.all.find((e) => e.tagName === 'DETAILS' && cls(e).includes('question-log-expert'));

test('Marke 0/1/2 mit eigener Farbklasse und Tooltip; keine Marke ohne Wert', async () => {
  const s = await boot([
    entry('e0', 'null0', { expert_done: 0 }), entry('e1', 'eins', { expert_done: 1 }),
    entry('e2', 'zwei', { expert_done: 2 }), entry('e9', 'ohne'),
  ]);
  const r = s.rows();
  assert.deepEqual(['null0', 'eins', 'zwei'].map((k) => cls(expertMark(r[k])).pop()),
    ['question-log-rating-mark--0', 'question-log-rating-mark--1', 'question-log-rating-mark--2']);
  assert.equal(text(expertMark(r.eins)), 'Expert:innen 1/2');
  assert.equal(expertMark(r.eins).title, 'Vollständige Bewertungen durch Expert:innen: 1 von 2. Gilt für die ganze Konversation.');
  assert.equal(expertMark(r.ohne), undefined);
});

test('Marke steht direkt nach der Konversationsnote', async () => {
  const s = await boot([entry('n1', 'notiert', { expert_done: 2, conversation_rating: 4, event_types: ['first_question', 'rating'] })]);
  const kids = s.rows().notiert.all.filter((e) => cls(e).includes('question-log-rating-mark'));
  assert.deepEqual(kids.map((e) => text(e).slice(0, 8)), ['Note der', 'Expert:i']);
});

test('zweites Details nur bei expert_done > 0, mit eigenem Schlüssel', async () => {
  const s = await boot([entry('e0', 'null0', { expert_done: 0 }), entry('e1', 'eins', { expert_done: 1, has_answer: true })]);
  const r = s.rows();
  assert.equal(expertDetails(r.null0), undefined);
  assert.equal(expertDetails(r.eins).dataset.timestamp, `${NOW}#expert`);
  assert.ok(cls(expertDetails(r.eins)).includes('question-log-answer-details'));
  const summary = expertDetails(r.eins).children[0];
  assert.equal(summary.textContent, 'Expertenbewertung anzeigen');
});

test('Aufklappen lädt das Detail einmal und zeigt Name, Varianten, Rang, Mülleimer und Feedback nur als Text', async () => {
  const s = await boot([entry('e2', 'zwei', { expert_done: 2 })]);
  const d = expertDetails(s.rows().zwei);
  d.open = true;
  await d.dispatch('toggle');
  await new Promise((r) => setTimeout(r, 20));
  await d.dispatch('toggle'); // zweites Aufklappen: aus dem Zwischenspeicher
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(s.calls.filter((u) => u === '/api/question-log/e2').length, 1);
  const names = descendants(d).filter((e) => cls(e).includes('question-log-expert-name'));
  assert.deepEqual(names.map(text), ['Erika Beispiel', 'max@example.com']);
  assert.equal(names[0].title, 'erika@example.com'); // E-Mail als Tooltip am Namen
  const lines = descendants(d).filter((e) => cls(e).includes('question-log-expert-line'));
  assert.equal(lines.length, 6);
  assert.deepEqual(lines.slice(0, 3).map((l) => [l, ...descendants(l)].map((e) => e.textContent).filter(Boolean).join(' ')), [
    'Variante A Rang 2 Zu allgemein <b>fett</b>', 'Variante B Rang 1', 'Variante C Mülleimer']);
  const ranks = descendants(d).filter((e) => cls(e).includes('question-log-expert-rank'));
  assert.deepEqual(ranks.slice(0, 3).map((e) => cls(e).pop()),
    ['question-log-expert-rank--2', 'question-log-expert-rank--1', 'question-log-expert-rank--trash']);
  assert.ok(descendants(d).every((e) => e.innerHTML === ''), 'kein innerHTML');
  assert.ok(!text(d).includes('kein Feedback'));
});

test('Ladefehler zeigt eine Meldung statt einer Bewertung', async () => {
  const s = await boot([entry('e1', 'eins', { expert_done: 1 })], { detail: () => ({ ok: false }) });
  const d = expertDetails(s.rows().eins);
  d.open = true;
  await d.dispatch('toggle');
  await new Promise((r) => setTimeout(r, 20));
  assert.ok(text(d).includes('Expertenbewertung konnte nicht geladen werden.'));
  assert.ok(descendants(d).every((e) => !cls(e).includes('question-log-expert-line')));
});

test('Filterzeile ist sichtbar, wenn ein Eintrag eine Marke hat, sonst versteckt', async () => {
  assert.equal((await boot([entry('e1', 'eins', { expert_done: 1 })])).row.hidden, false);
  assert.equal((await boot([entry('e1', 'ohne')])).row.hidden, true);
});

test('Filterzeile bleibt sichtbar, wenn danach die letzte Marke durch Löschen verschwindet', async () => {
  const s = await boot([entry('e1', 'eins', { expert_done: 1 })]);
  const del = s.rows().eins.all.find((e) => cls(e).includes('question-log-delete-button'));
  globalThis.fetch = async () => new Response('{}', { status: 200 });
  await del.dispatch('click'); // 1. Klick: Rückfrage
  await s.rows().eins.all.find((e) => cls(e).includes('question-log-delete-button')).dispatch('click');
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(s.row.hidden, false);
});

const pressed = (s) => s.expertBtns.map((b) => b.getAttribute('aria-pressed'));

test('Filterknöpfe: immer genau einer aktiv, Liste passt, Meldung bei leerem Treffer', async () => {
  const s = await boot([
    entry('e0', 'null0', { expert_done: 0 }), entry('e1', 'eins', { expert_done: 1 }), entry('e2', 'zwei', { expert_done: 2 }),
  ]);
  const shown = () => Object.keys(s.rows()).filter((k) => k !== '?').sort();
  assert.deepEqual(shown(), ['eins', 'null0', 'zwei']);
  await s.expertBtns[1].dispatch('click'); // Fertig bewertet (2)
  assert.deepEqual(shown(), ['zwei']);
  assert.deepEqual(pressed(s), ['false', 'true', 'false', 'false']);
  await s.expertBtns[2].dispatch('click'); // Teilweise (1)
  assert.deepEqual(shown(), ['eins']);
  assert.deepEqual(pressed(s), ['false', 'false', 'true', 'false']);
  await s.expertBtns[3].dispatch('click'); // Noch offen (0)
  assert.deepEqual(shown(), ['null0']);
  await s.expertBtns[0].dispatch('click');
  assert.deepEqual(shown(), ['eins', 'null0', 'zwei']);
  assert.deepEqual(pressed(s), ['true', 'false', 'false', 'false']);
});

test('Filter ohne Treffer: neue Meldung, nicht "Noch keine Fragen protokolliert."', async () => {
  const s = await boot([entry('e0', 'null0', { expert_done: 0 })]);
  await s.expertBtns[1].dispatch('click');
  assert.equal(s.status.textContent, 'Keine Konversation passt zum Filter.');
  assert.equal(s.status.classList.contains('hidden'), false);
});

test('Geöffnete Bewertung bleibt beim Filtern offen', async () => {
  const s = await boot([entry('e1', 'eins', { expert_done: 1 }), entry('e2', 'zwei', { expert_done: 2 })]);
  const d = expertDetails(s.rows().eins);
  d.open = true;
  // render() merkt sich offene Details per querySelectorAll und stellt sie nach dem Neuaufbau wieder her.
  s.list.querySelectorAll = (sel) => (sel.includes('[open]') ? [d] : descendants(s.list).filter((e) => e.tagName === 'DETAILS'));
  await s.expertBtns[0].dispatch('click');
  const again = expertDetails(s.rows().eins);
  assert.equal(again.open, true);
});

test('Chat-Filter bleibt stehen, wenn nur der Expertenfilter ihn leert (T1)', async () => {
  const s = await boot([
    entry('a1', 'chat-a', { expert_done: 2, conversation_id: CID_A }),
    entry('b1', 'chat-b', { expert_done: 0, conversation_id: 'bbbbbbbb-0000-4000-8000-000000000000' }),
  ]);
  const chip = s.rows()['chat-a'].all.find((e) => cls(e).includes('question-log-chat-chip'));
  await chip.dispatch('click');
  await s.expertBtns[3].dispatch('click'); // Noch offen: Chat A ist fertig -> leer
  assert.equal(s.status.textContent, 'Keine Konversation passt zum Filter.');
  const bar = s.dom.byId['question-log-chat-bar'];
  assert.equal(bar.classList.contains('hidden'), false); // Chat-Filter weiter aktiv
  await s.expertBtns[0].dispatch('click');
  assert.deepEqual(Object.keys(s.rows()).filter((k) => k !== '?'), ['chat-a']);
});

test('EN: Beschriftung und Marke übersetzt', async () => {
  const s = await boot([entry('e1', 'eins', { expert_done: 1 })], { lang: 'en' });
  assert.equal(text(expertMark(s.rows().eins)), 'Experts 1/2');
});
