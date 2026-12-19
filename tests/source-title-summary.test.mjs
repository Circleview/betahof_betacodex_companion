// Idee daea2459 (Nachtrag 2): Klick auf den Quellentitel klappt die KI-Zusammenfassung auf, nie eine externe Seite.
import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

globalThis.__lang = 'en';
globalThis.__tracked = [];
globalThis.__stubs = {
  'i18n.js': { getLang: () => globalThis.__lang, t: (k, p) => (p ? `${k}|${JSON.stringify(p)}` : k) },
  'source-tracking.js': { track: (...a) => globalThis.__tracked.push(a), logIdOf: () => 'L1', areaOf: () => null },
  'auth.js': { hasRole: () => globalThis.__pfleger === true, currentUserEmail: () => globalThis.__email ?? null },
  'markdown.js': { renderMarkdown: (s) => s },
  'conversation-handoff.js': { createConversationHandoffToken: async () => null },
};
const { buildSourceInfo, buildSourcesList, buildSourceReader, insertCitationCard, excerptWindow, EXCERPT_MAX_CHARS } = await importStatic('question-sources.js');

const SRC = (extra = {}) => ({
  source_id: 's1', chunk_id: 'ct1', title: 'Titel', text_lang: 'de', url: 'https://beispiel.org/a', authors: [], date: null,
  text: 'Originaltext Satz.', summary: 'Die Zusammenfassung.', summary_ai_generated: true, ...extra,
});
const find = (el, pred) => descendants(el).find(pred);
const all = (el, pred) => descendants(el).filter(pred);
const toggle = (card) => find(card, (e) => e.className === 'citation-title-toggle');
const panel = (card) => find(card, (e) => e.className === 'citation-card-summary');
const texts = (el) => [el, ...descendants(el)].map((e) => e.textContent).filter(Boolean).join('|');
const heading = (card) => find(card, (e) => e.className === 'citation-card-heading');

beforeEach(() => {
  installDom();
  globalThis.__lang = 'en';
  globalThis.__tracked = [];
});

test('Titel ist ein Knopf mit aria-expanded/aria-controls, Bereich beim Öffnen zugeklappt', () => {
  const card = buildSourceInfo(SRC(), null);
  const btn = toggle(card);
  assert.equal(btn.tagName, 'BUTTON');
  assert.equal(btn.type, 'button');
  assert.equal(btn.getAttribute('aria-expanded'), 'false');
  assert.equal(btn.getAttribute('aria-controls'), panel(card).id);
  assert.ok(panel(card).id);
  assert.equal(panel(card).hidden, true);
  assert.equal(btn.textContent, 'Titel');
});

test('Klick klappt die Zusammenfassung auf und zu; Titel ist kein Link', async () => {
  const card = buildSourceInfo(SRC(), null);
  const btn = toggle(card);
  await btn.dispatch('click');
  assert.equal(btn.getAttribute('aria-expanded'), 'true');
  assert.equal(panel(card).hidden, false);
  assert.ok(texts(panel(card)).includes('Die Zusammenfassung.'));
  assert.ok(find(panel(card), (e) => e.className === 'source-summary-icon'), 'KI-Icon');
  await btn.dispatch('click');
  assert.equal(btn.getAttribute('aria-expanded'), 'false');
  assert.equal(panel(card).hidden, true);
  assert.equal(all(heading(card), (e) => e.className === 'citation-title-link').length, 0);
  assert.equal(all(heading(card), (e) => e.tagName === 'A' && e.textContent === 'Titel').length, 0);
});

test('Zusammenfassung steht zwischen Titelzeile und Textausschnitt', () => {
  const card = buildSourceInfo(SRC(), null);
  const names = card.children.map((c) => c.className);
  assert.ok(names.indexOf('citation-card-heading') < names.indexOf('citation-card-summary'));
  assert.ok(names.indexOf('citation-card-summary') < names.indexOf('citation-card-text'));
});

test('ohne Zusammenfassung: kein Knopf, Titel als einfacher Text', () => {
  const card = buildSourceInfo(SRC({ summary: null }), null);
  assert.equal(toggle(card), undefined);
  assert.equal(panel(card), undefined);
  assert.ok(texts(heading(card)).includes('Titel'));
});

test('DE-Oberfläche: gleiches Verhalten, deutsche Quelle ohne zweiten Link neben dem Titel', async () => {
  globalThis.__lang = 'de';
  const card = buildSourceInfo(SRC(), null);
  await toggle(card).dispatch('click');
  assert.equal(panel(card).hidden, false);
});

test('Link-Symbol neben dem Titel: nur bei nicht fremdsprachiger Quelle (Weg zum Original)', () => {
  const icons = (card) => all(heading(card), (e) => e.tagName === 'A' && e.className === 'external-link');
  assert.equal(icons(buildSourceInfo(SRC({ text_lang: 'en' }), null)).length, 1);
  assert.equal(icons(buildSourceInfo(SRC(), null)).length, 0);
});

test('Fremdsprachige Quelle: beschriftete Links (Original, Google) im Textbereich der Karte', () => {
  const card = buildSourceInfo(SRC(), null);
  const labeled = all(card, (e) => e.tagName === 'A' && e.classList.contains('source-link-labeled'));
  assert.deepEqual(labeled.map((a) => texts(a)), ['common.openOriginalLang|{"lang":"German"}', 'common.translateWithGoogle']);
  assert.ok(labeled[1].href.startsWith('https://translate.google.com/translate?sl=de&tl=en&u='));
});

test('KI-Übersetzung und Zusammenfassung stören sich nicht', async () => {
  globalThis.fetch = async () => new Response(JSON.stringify({ translation: 'Translated text.' }), { status: 200 });
  const card = buildSourceInfo(SRC({ chunk_id: 'cboth' }), null);
  await toggle(card).dispatch('click');
  const tbtn = find(card, (e) => e.className === 'source-translation-btn');
  await tbtn.dispatch('click');
  assert.equal(panel(card).hidden, false);
  assert.ok(texts(find(card, (e) => e.className === 'citation-card-text')).includes('Translated text.'));
  await toggle(card).dispatch('click');
  assert.equal(panel(card).hidden, true);
  assert.ok(texts(find(card, (e) => e.className === 'citation-card-text')).includes('Translated text.'));
});

test('Quellenliste: Titel im <summary> ist einfacher Text ohne Link', () => {
  const list = buildSourcesList([SRC(), SRC({ source_id: 's2', text_lang: 'en' })]);
  const summaries = all(list, (e) => e.tagName === 'SUMMARY');
  assert.equal(summaries.length, 2);
  for (const s of summaries) {
    assert.equal(all(s, (e) => e.tagName === 'A' && e.className === 'citation-title-link').length, 0);
    assert.ok(texts(s).includes('Titel'));
  }
});

test('nach Bearbeiten (refreshHeading): aria-expanded passt zum offenen Bereich, neue Zusammenfassung', async () => {
  const card = buildSourceInfo(SRC(), null);
  await toggle(card).dispatch('click');
  card.refreshHeading({ ...SRC(), title: 'Neuer Titel', summary: 'Neu gefasst.' });
  const btn = toggle(card);
  assert.equal(btn.textContent, 'Neuer Titel');
  assert.equal(btn.getAttribute('aria-expanded'), 'true');
  assert.equal(panel(card).hidden, false);
  assert.ok(texts(panel(card)).includes('Neu gefasst.'));
  assert.ok(!texts(panel(card)).includes('Die Zusammenfassung.'));
  await btn.dispatch('click');
  assert.equal(panel(card).hidden, true);
  assert.equal(toggle(card).getAttribute('aria-expanded'), 'false');
});

test('nach Bearbeiten ohne Zusammenfassung: kein Knopf, Bereich zu', async () => {
  const card = buildSourceInfo(SRC(), null);
  await toggle(card).dispatch('click');
  card.refreshHeading({ ...SRC(), summary: null });
  assert.equal(toggle(card), undefined);
  assert.equal(panel(card).hidden, true);
});

test('Textlinks am Ende der Zusammenfassung: DE einer, EN bei deutscher Quelle zwei, defekter Link keiner', () => {
  const links = (extra) => all(panel(buildSourceInfo(SRC(extra), null)), (e) => e.tagName === 'A');
  assert.deepEqual(links().map((a) => a.textContent), ['common.openOriginalLang|{"lang":"German"}', 'common.translateWithGoogle']);
  assert.equal(links({ text_lang: 'en' }).length, 1);
  assert.equal(links({ url_reachable: false }).length, 0);
  globalThis.__lang = 'de';
  const [a, ...rest] = links();
  assert.equal(rest.length, 0);
  assert.equal(a.textContent, 'common.openSource');
  assert.equal(a.href, 'https://beispiel.org/a');
  assert.equal(a.target, '_blank');
});

test('Verwendete Quellen: Auge nur bei Quellen ohne Webadresse (sonst gleiche Zusammenfassung wie aufgeklappt)', () => {
  const eyes = (extra) => all(buildSourcesList([SRC(extra)]), (e) => e.tagName === 'A' && String(e.href).startsWith('/import.html?source='));
  globalThis.__lang = 'de';
  assert.equal(eyes().length, 0);
  assert.equal(eyes({ url: null, listen_url: 'https://beispiel.org/audio' }).length, 0);
  assert.equal(eyes({ url: null }).length, 1);
});

test('Auge steht in der Titelzeile (Karte und Liste), auch für Pfleger:innen; gelöschte Quelle ohne', () => {
  globalThis.__lang = 'de';
  const isEye = (e) => e.tagName === 'A' && String(e.href).startsWith('/import.html?source=') && e.title === 'common.viewSource';
  try {
    for (const pfleger of [false, true]) {
      globalThis.__pfleger = pfleger;
      const card = buildSourceInfo(SRC({ url: null }), null);
      assert.equal(all(heading(card), isEye).length, 1);
      assert.equal(all(card, isEye).length, 1);
      const list = buildSourcesList([SRC({ url: null })]);
      assert.equal(all(find(list, (e) => e.tagName === 'SUMMARY'), isEye).length, 1);
      assert.equal(all(buildSourceInfo(SRC(), null), isEye).length, 0);
      assert.equal(all(heading(buildSourceInfo(SRC({ url: null, deleted: true }), null)), isEye).length, 0);
    }
  } finally {
    globalThis.__pfleger = false;
  }
});

test('Überschrift mitten im Ausschnitt erscheint als Kapitelzeile, nicht als rohes ##', () => {
  globalThis.__lang = 'de';
  const host = bodyOf(buildSourceInfo(SRC({ text: '# Eins\nErster Text.\n\n## 7 Bedingte Arbeit\nZweiter Text. Zitat hier.' }), 'Zitat hier.'));
  const chapters = all(host, (e) => e.className === 'citation-card-chapter').map((e) => texts(e).trim());
  assert.equal(chapters.length, 2);
  assert.ok(chapters[0].endsWith('Eins') && chapters[1].endsWith('7 Bedingte Arbeit'), chapters.join('|'));
  assert.ok(!texts(host).includes('##') && texts(host).includes('Zweiter Text.'));
});

test('Quellenkarte: Auge nur ohne Webadresse, Links unter dem Ausschnitt weichen der offenen Zusammenfassung', () => {
  globalThis.__lang = 'de';
  const eyes = (extra) => all(buildSourceInfo(SRC(extra), null), (e) => e.tagName === 'A' && String(e.href).startsWith('/import.html?source='));
  assert.equal(eyes().length, 0);
  assert.equal(eyes({ url: null }).length, 1);
  const card = buildSourceInfo(SRC(), null);
  const excerpt = find(card, (e) => e.className === 'citation-card-text');
  assert.equal(all(excerpt, (e) => e.tagName === 'A' && e.className.includes('citation-excerpt-link')).length, 1);
});

test('Verwendete Quellen und Quellenkarte zeigen denselben Kurztext mit denselben Textlinks', () => {
  for (const lang of ['de', 'en']) {
    globalThis.__lang = lang;
    const block = (root) => ['citation-summary-link'].flatMap((c) => all(root, (e) => e.classList.contains(c)).map((a) => [a.textContent, a.href]));
    const list = buildSourcesList([SRC()]);
    assert.deepEqual(block(list), block(panel(buildSourceInfo(SRC(), null))));
    assert.equal(block(list).length, lang === 'de' ? 1 : 2);
    assert.ok(texts(list).includes('Die Zusammenfassung.'));
  }
});

test('Quellenkarte öffnet direkt unter der angetippten Zeile, nicht am Ende der Aufzählung', () => {
  // <p> Text <strong><span><btn/></span></strong> Rest <br1> nächster Punkt <br2> letzter Punkt </p>
  const placed = [];
  const el = (nodeName) => ({ nodeName, after: () => placed.push(nodeName) });
  const p = el('P');
  const strong = { ...el('STRONG'), parentNode: p };
  const btn = { ...el('BUTTON'), parentNode: { ...el('SPAN'), parentNode: strong }, closest: () => p };
  const br2 = { nodeName: 'BR', nextSibling: null, after: () => placed.push('BR2') };
  const br1 = { nodeName: 'BR', nextSibling: br2, after: () => placed.push('BR1') };
  strong.nextSibling = { nodeName: '#text', nextSibling: br1 };
  let scrolled = 0;
  const card = { scrollIntoView: () => { scrolled += 1; } };

  insertCitationCard(btn, card, el('DIV'));
  br1.nodeName = '#text'; br2.nodeName = '#text'; // Absatz ohne Zeilenumbruch: wie bisher darunter
  insertCitationCard(btn, card, el('DIV'));
  insertCitationCard({ ...btn, closest: () => null }, card, el('DIV'));
  assert.deepEqual(placed, ['BR1', 'P', 'DIV']);
  assert.equal(scrolled, 3);
});

// ---- Idee 2bbcdbba: rund 300 Tokens um das Zitat ----
const LONG = Array.from({ length: 80 }, (_, i) => `Das ist Satz Nummer ${i} mit etwas Text.`).join(' ');
const bodyOf = (card) => find(card, (e) => e.className === 'citation-card-body');

test('Ausschnitt: Zitat steht mittig und ungekürzt, Schnitte an Satzgrenzen', () => {
  const quote = 'Das ist Satz Nummer 40 mit etwas Text.';
  const start = LONG.indexOf(quote);
  const [from, to] = excerptWindow(LONG, [start, start + quote.length]);
  assert.ok(to - from <= EXCERPT_MAX_CHARS && to - from > EXCERPT_MAX_CHARS * 0.8);
  assert.ok(Math.abs((start - from) - (to - start - quote.length)) < 100);
  assert.match(LONG.slice(from, to), /^Das ist Satz .* Text\.$/);
});

test('Ausschnitt: Zitat am Anfang, am Ende, überlang, ohne Leerzeichen und kurzer Text', () => {
  const [f1, t1] = excerptWindow(LONG, [0, 30]);
  assert.ok(f1 === 0 && t1 > EXCERPT_MAX_CHARS * 0.8);
  const [f2, t2] = excerptWindow(LONG, [LONG.length - 30, LONG.length]);
  assert.ok(t2 === LONG.length && t2 - f2 > EXCERPT_MAX_CHARS * 0.8);
  const [f3, t3] = excerptWindow(LONG, [100, 1900]);
  assert.ok(f3 <= 100 && t3 >= 1900);
  const solid = 'x'.repeat(3000);
  assert.deepEqual(excerptWindow(solid, [1000, 1010]), [1000, 1010]);
  assert.deepEqual(excerptWindow('Kurzer Text.', [0, 6]), [0, 12]);
});

test('Ausschnitt: Abkürzungen wie z. B. gelten nicht als Satzende', () => {
  const text = 'Wir nutzen z. B. Teams und viele andere Formen '.repeat(60);
  const [from, to] = excerptWindow(text, [1400, 1410]);
  assert.ok(to - from > EXCERPT_MAX_CHARS * 0.95); // nur Wortgrenzen, kein Sprung zu einem falschen Satzende
});

test('Quellenkarte kürzt nur die Anzeige: Markierung, Kapitel und Auslassungszeichen stehen, s.text bleibt ganz', () => {
  globalThis.__lang = 'de';
  const quote = 'Das ist Satz Nummer 40 mit etwas Text.';
  const src = SRC({ text: `# Kapitel\n${LONG}` });
  const host = bodyOf(buildSourceInfo(src, quote));
  const shown = texts(host);
  assert.equal(find(host, (e) => e.className === 'citation-highlight').textContent, quote);
  assert.ok(shown.includes('Kapitel') && shown.includes('… Das ist') && shown.includes('Text. …'));
  assert.ok(shown.length < EXCERPT_MAX_CHARS + 50);
  assert.ok(src.text.length > 3000);
  const ohne = texts(bodyOf(buildSourceInfo(src, null)));
  assert.ok(ohne.includes('Satz Nummer 0 ') && !ohne.includes('Satz Nummer 40 ') && ohne.length < EXCERPT_MAX_CHARS + 50);
});

test('Wörtlicher Quellentext trägt das Anführungszeichen-Symbol, mit und ohne Kapitel, nie bei leerem Text', () => {
  globalThis.__lang = 'de';
  const icons = (extra) => all(buildSourceInfo(SRC(extra), null), (e) => e.title === 'common.sourceQuoteTooltip').length;
  assert.equal(icons(), 1);
  assert.equal(icons({ text: '# Kapitel\nText.' }), 1);
  assert.equal(icons({ text: '' }), 0);
});

test('Leseansicht ohne Text: Gäste lesen den Anmelde-Hinweis, Angemeldete „kein Volltext“, geschützt bleibt geschützt', () => {
  globalThis.__lang = 'de';
  const note = (extra) => find(buildSourceReader(SRC({ url: null, text: '', ...extra })), (e) => e.className === 'source-reader-text').textContent;
  try {
    assert.equal(note(), 'common.readerLoginNote');
    assert.equal(note({ restricted: true }), 'common.readerRestrictedNote');
    globalThis.__email = 'x';
    assert.equal(note(), 'common.readerNoText');
  } finally {
    globalThis.__email = null;
  }
});
