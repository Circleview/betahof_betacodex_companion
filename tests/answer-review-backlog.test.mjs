// Antwortbewertung: Rückstau-Kasten für System-Admins (Idee be8e40ba). Führt das echte static/answer-review.js im Fake-DOM aus.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const tick = (ms = 30) => new Promise((r) => setTimeout(r, ms));
const json = (body, status = 200) => new Response(JSON.stringify(body), { status });
const ENTRY = {
  entry_id: 'e1', text: 'Frage?', title: null, ranks: {}, bad: [], feedback: {},
  turns: [{ question: 'Frage?', answers: [1, 2, 3].map((n) => ({ slot: n, text: `Antwort ${n}`, sources: [] })) }],
};
const BACKLOG = { waiting: 14, none: 9, partial: 5, done: 31, active_reviewers: 3, reviews_per_week: 4, weeks: 6 };
const cls = (el) => String(el.className).split(' ');
const text = (el) => [el, ...descendants(el)].map((e) => e.textContent).join('|');

async function boot({ statuses = [{ enabled: true, backlog: BACKLOG }], next = () => json(ENTRY), lang = 'de' } = {}) {
  const dom = installDom();
  const catalog = JSON.parse(readFileSync(new URL(`../static/i18n/${lang}.json`, import.meta.url), 'utf8'));
  dom.doc.querySelector = () => makeEl();
  dom.doc.createElement = (tag) => {
    const el = makeEl(tag);
    el.append = (...cs) => cs.forEach((c) => el.appendChild(typeof c === 'string' ? dom.doc.createTextNode(c) : c));
    return el;
  };
  const calls = [];
  let statusCalls = 0;
  globalThis.fetch = async (url, init = {}) => {
    calls.push({ url, method: init.method || 'GET' });
    if (url.endsWith('/status')) {
      const s = statuses[Math.min(statusCalls++, statuses.length - 1)];
      return s instanceof Error ? Promise.reject(s) : json(s);
    }
    if (url.endsWith('/next')) return next();
    return json({ ok: true });
  };
  globalThis.__stubs = {
    'i18n.js': {
      t: (k, vars = {}) => Object.entries(vars).reduce((s, [n, v]) => s.replaceAll(`{${n}}`, v), catalog[k] ?? k),
      getLang: () => lang,
      initI18n: async () => {},
    },
    'auth.js': { initAuth: async () => {} },
    'markdown.js': { renderMarkdown: (s) => s },
    'question-sources.js': { makeCitationsClickable() {}, buildSourcesList: () => makeEl(), extractCitedSources: () => [] },
  };
  await importStatic('answer-review.js');
  await tick();
  const box = dom.byId['review-backlog'];
  return { dom, calls, box, cardsEl: dom.byId['review-cards'], nextBtn: dom.byId['review-next'], statusCalls: () => calls.filter((c) => c.url.endsWith('/status')).length };
}
const stat = (box, key) => descendants(box).find((e) => cls(e).includes(`review-backlog-stat--${key}`));

test('Kasten zeigt vier Kacheln mit den Zahlen, Balken und Legende', async () => {
  const s = await boot();
  assert.equal(s.box.hidden, false);
  assert.deepEqual(['all', 'none', 'partial', 'done'].map((k) => text(stat(s.box, k)).replace(/^\|/, '')), [
    '|14|Konversationen warten auf Bewertung', '|9|davon ohne jede Bewertung',
    '|5|davon mit 1 von 2 Bewertungen', '|31|fertig (2 von 2)'].map((x) => x.replace(/^\|/, '')).map((x) => x));
  const bar = descendants(s.box).find((e) => cls(e).includes('review-backlog-bar'));
  assert.equal(bar.getAttribute('aria-label'), '9 ohne Bewertung, 5 mit einer, 31 fertig');
  assert.deepEqual(bar.children.map((c) => c.style.flex), ['9', '5', '31']);
  assert.ok(text(s.box).includes('0 von 2') && text(s.box).includes('1 von 2') && text(s.box).includes('2 von 2'));
});

test('Fuß: Prüfer:innen, Tempo und Hochrechnung mit Tooltip', async () => {
  const s = await boot();
  const foot = text(s.box);
  assert.ok(foot.includes('Aktive Prüfer:innen (letzte 30 Tage):'));
  assert.ok(foot.includes('zusammen Ø 4 Bewertungen pro Woche'));
  assert.ok(foot.includes('Bei diesem Tempo:') && foot.includes('ca. 6 Wochen') && foot.includes('bis der Rückstau weg ist'));
  const forecast = descendants(s.box).find((e) => cls(e).includes('review-backlog-forecast'));
  assert.equal(forecast.title, 'Ohne neue Konversationen gerechnet.');
});

test('Tempo mit Dezimalkomma (DE) und Punkt (EN)', async () => {
  const de = await boot({ statuses: [{ enabled: true, backlog: { ...BACKLOG, reviews_per_week: 0.5 } }] });
  assert.ok(text(de.box).includes('Ø 0,5 Bewertungen'));
  const en = await boot({ statuses: [{ enabled: true, backlog: { ...BACKLOG, reviews_per_week: 0.5 } }], lang: 'en' });
  assert.ok(text(en.box).includes('0.5 reviews per week'));
});

test('Einzahl: 1 Konversation, ca. 1 Woche; Segmente mit 0 fehlen; Summe 0 blendet den Balken aus', async () => {
  const s = await boot({ statuses: [{ enabled: true, backlog: { ...BACKLOG, waiting: 1, none: 1, partial: 0, done: 0, weeks: 1 } }] });
  assert.ok(text(stat(s.box, 'all')).includes('Konversation wartet auf Bewertung'));
  assert.ok(text(s.box).includes('ca. 1 Woche'));
  const bar = descendants(s.box).find((e) => cls(e).includes('review-backlog-bar'));
  assert.deepEqual(bar.children.map((c) => c.style.flex), ['1']);
  const zero = await boot({ statuses: [{ enabled: true, backlog: { waiting: 0, none: 0, partial: 0, done: 0, active_reviewers: 0, reviews_per_week: 0, weeks: 0 } }] });
  assert.equal(descendants(zero.box).find((e) => cls(e).includes('review-backlog-bar')).hidden, true);
  assert.ok(text(zero.box).includes('Kein Rückstau'));
});

test('weeks null: Hinweis statt Wochenzahl', async () => {
  const s = await boot({ statuses: [{ enabled: true, backlog: { ...BACKLOG, weeks: null, active_reviewers: 1 } }] });
  assert.ok(text(s.box).includes('Keine Hochrechnung: Dafür braucht es mindestens 2 aktive Prüfer:innen in den letzten 30 Tagen.'));
  assert.ok(!text(s.box).includes('Bei diesem Tempo'));
});

test('Status ohne backlog (Prüfer:in, Log nicht lesbar): Kasten bleibt versteckt', async () => {
  const s = await boot({ statuses: [{ enabled: true }] });
  assert.equal(s.box.hidden, true);
  assert.equal(descendants(s.box).length, 0);
});

test('Kasten bleibt im leeren Zustand "Alles bewertet"', async () => {
  const s = await boot({ next: () => json({ entry: null }) });
  assert.ok(text(s.cardsEl).includes('Alles bewertet'));
  assert.equal(s.box.hidden, false);
  assert.ok(text(stat(s.box, 'all')).includes('14'));
});

test('Nach "Nächste Konversation" werden die Zahlen neu geladen; ein Fehler lässt die alten stehen', async () => {
  let n = 0;
  const s = await boot({
    statuses: [{ enabled: true, backlog: BACKLOG }, { enabled: true, backlog: { ...BACKLOG, waiting: 13, none: 8 } }, new Error('offline')],
    next: () => json(n++ === 0 ? ENTRY : { entry: null }),
  });
  assert.equal(s.statusCalls(), 1);
  s.dom.byId['review-card']; // noch kein Rang: Weiter ist gesperrt, also direkt über den Zustand "fertig" gehen
  for (const rank of [1, 2, 3]) {
    const btn = descendants(s.cardsEl).filter((e) => e.getAttribute('data-testid') === `rank-${rank}`)[rank - 1];
    await btn.dispatch('click');
  }
  await tick();
  await s.nextBtn.dispatch('click');
  await tick(80);
  assert.equal(s.statusCalls(), 2);
  assert.ok(text(stat(s.box, 'all')).includes('13'));
  assert.ok(text(stat(s.box, 'none')).includes('8'));
});

test('Gültige Status-Antwort ohne backlog beim Neuladen blendet den Kasten aus (T5)', async () => {
  let n = 0;
  const s = await boot({
    statuses: [{ enabled: true, backlog: BACKLOG }, { enabled: true }],
    next: () => json(n++ === 0 ? ENTRY : { entry: null }),
  });
  assert.equal(s.box.hidden, false);
  for (const rank of [1, 2, 3]) {
    const btn = descendants(s.cardsEl).filter((e) => e.getAttribute('data-testid') === `rank-${rank}`)[rank - 1];
    await btn.dispatch('click');
  }
  await tick();
  await s.nextBtn.dispatch('click');
  await tick(80);
  assert.equal(s.box.hidden, true);
});

test('Feedback-Panel nennt den Hinweis für System-Admins (S2)', async () => {
  const s = await boot({ statuses: [{ enabled: true }] });
  const hints = descendants(s.cardsEl).filter((e) => cls(e).includes('review-feedback-hint'));
  assert.equal(hints.length, 3);
  assert.equal(hints[0].textContent, 'System-Admins sehen dein Feedback mit deinem Namen.');
});
