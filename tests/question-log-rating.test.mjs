// Fragen-Log: Marke "Note der Konversation" und Sichtbarkeit des Bewertungsfilters (Idee 31a81645).
// Führt das echte static/question-log.js im Fake-DOM aus.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { descendants, installDom, makeEl } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

const NOW = new Date().toISOString();
const entry = (id, text, extra = {}) => ({ id, event_types: ['first_question'], text, has_answer: false, timestamp: NOW, created_at: NOW, ...extra });

async function render(entries, lang = 'de') {
  const dom = installDom();
  const catalog = JSON.parse(readFileSync(new URL(`../static/i18n/${lang}.json`, import.meta.url), 'utf8'));
  const button = makeEl("button");
  button.dataset.eventType = "rating";
  const first = makeEl("button");
  first.dataset.eventType = "first_question";
  // Fake-DOM-append kennt keine Strings; wie im echten DOM als Textknoten anhängen.
  dom.doc.createElement = (tag) => {
    const el = makeEl(tag);
    el.append = (...cs) => cs.forEach((c) => el.appendChild(typeof c === "string" ? dom.doc.createTextNode(c) : c));
    return el;
  };
  dom.doc.querySelectorAll = (sel) => (sel === ".question-log-filter-btn" ? [first, button] : []);
  globalThis.requestAnimationFrame = () => 0;
  globalThis.IntersectionObserver = class { observe() {} disconnect() {} };
  globalThis.fetch = async () => new Response(JSON.stringify(entries), { status: 200 });
  globalThis.__stubs = {
    'i18n.js': { t: (k) => catalog[k] ?? k, getLang: () => lang, initI18n: async () => {} },
    'auth.js': { initAuth: async () => {} },
  };
  await importStatic('question-log.js');
  await new Promise((r) => setTimeout(r, 50));
  const marks = {};
  for (const li of dom.byId['question-log-list'].children) {
    const all = descendants(li);
    const text = all.find((e) => e.className === 'question-log-text');
    if (!text) continue;
    const key = [text, ...descendants(text)].map((e) => e.textContent).join('');
    marks[key] = all.filter((e) => e.className === 'question-log-rating-mark');
  }
  return { marks, filterHidden: button.hidden };
}

const markText = (m) => [m, ...descendants(m)].map((e) => e.textContent).join('');

test('Konversationsnote: eigene Marke mit Label und Tooltip, Filter sichtbar', async () => {
  const { marks, filterHidden } = await render([
    entry('aaaaaaaa-0000', 'nurkonv', { event_types: ["first_question", "rating"], conversation_rating: 4 }),
  ]);
  assert.equal(marks.nurkonv.length, 1);
  assert.match(markText(marks.nurkonv[0]), /^Note der Konversation/);
  assert.match(markText(marks.nurkonv[0]), /4\/5/);
  assert.ok(marks.nurkonv[0].title && marks.nurkonv[0].title !== 'questionLog.conversationRatingTitle');
  assert.equal(filterHidden, false);
});

test('Eintrag mit beiden Noten zeigt beide Marken; Antwortnote unverändert', async () => {
  const { marks } = await render([
    entry('bbbbbbbb-0000', 'beide', { event_types: ["first_question", "rating"], rating: 2, conversation_rating: 5, variant: 'B' }),
    entry('cccccccc-0000', 'nurantwort', { event_types: ["first_question", "rating"], rating: 3 }),
  ]);
  assert.equal(marks.beide.length, 2);
  const texts = marks.beide.map(markText);
  assert.ok(texts.some((x) => x.startsWith('Nutzernote') && x.includes('2/5')));
  assert.ok(texts.some((x) => x.startsWith('Note der Konversation') && x.includes('5/5') && !x.includes('· B')));
  assert.equal(marks.nurantwort.length, 1);
  assert.ok(markText(marks.nurantwort[0]).startsWith('Nutzernote'));
});

test('Ohne jede Note: keine Marke, Filter versteckt', async () => {
  const { marks, filterHidden } = await render([entry('dddddddd-0000', 'ohne')]);
  assert.equal(marks.ohne.length, 0);
  assert.equal(filterHidden, true);
});

test('EN: Label der Konversationsnote', async () => {
  const { marks } = await render([entry('eeeeeeee-0000', 'en', { event_types: ["first_question", "rating"], conversation_rating: 1 })], 'en');
  assert.ok(markText(marks.en[0]).startsWith('Conversation rating'));
});
