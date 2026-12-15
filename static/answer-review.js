import { initI18n, t, getLang } from '/i18n.js';
import { initAuth } from '/auth.js';
import { renderMarkdown } from '/markdown.js';
import { makeCitationsClickable, buildSourcesList, extractCitedSources } from '/question-sources.js';
import { emptyState, fromPayload, toPayload, pick, toggleBad, isComplete, slotView } from '/answer-review-rank.js';

// Idee 6c29251b: blinde Antwortbewertung (Rolle Antwort-Qualitätsprüfer:in, auch System-Admins). Die Rang-Logik
// steht in answer-review-rank.js; hier wird nur gerendert und gespeichert.
// Jede Eingabe löst ein PUT aus. PUTs laufen nacheinander (Promise-Kette),
// damit der letzte Klick gewinnt; nach einem Fehler lädt die Seite den
// Server-Stand über POST /next neu.

await initI18n();
await initAuth();

const $ = (id) => document.getElementById(id);
const statusEl = $('review-status');
const cardsEl = $('review-cards');
const questionEl = document.querySelector('[data-testid=review-question]');
const questionTitleEl = document.querySelector('[data-testid=review-question-title]');
const hintEl = $('review-disabled-hint');
const barEl = $('review-bar');
const progressEl = $('review-progress');
const nextBtn = $('review-next');
const skipBtn = $('review-skip');

statusEl.textContent = t('answerReview.loading');

const headers = (extra = {}) => ({ 'X-Lang': getLang(), ...extra });
const errorText = async (res) => {
  try { return (await res.json()).detail; } catch { return null; }
};

let enabled = true;
let entry = null; // {entry_id, text, title, turns:[{question, answers:[{slot,text,sources}]}]}
let state = emptyState();
let chain = Promise.resolve();
let cards = []; // {slot, el, stateEl, bars:{rank:btn}, trash, rounds:[{label, n}]}

function setStatus(text) {
  statusEl.textContent = text || '';
  statusEl.hidden = !text;
}

function setAria(btn, pressed, disabled) {
  btn.setAttribute('aria-pressed', String(pressed));
  btn.setAttribute('aria-disabled', String(disabled));
}

function buildCard(answer, index) {
  const el = document.createElement('div');
  el.className = 'review-card';
  el.setAttribute('data-testid', 'review-card');
  el.dataset.slot = String(answer.slot);

  const head = document.createElement('div');
  head.className = 'review-card-head';
  const label = document.createElement('span');
  label.className = 'review-card-label';
  head.appendChild(label);
  const group = document.createElement('div');
  group.className = 'review-ranks';
  group.setAttribute('role', 'group');
  const bars = {};
  [3, 2, 1].forEach((rank) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `review-rank review-rank--${rank}`;
    btn.setAttribute('data-testid', `rank-${rank}`);
    btn.textContent = String(rank);
    btn.addEventListener('click', () => change(pick(state, answer.slot, rank)));
    bars[rank] = btn;
    group.appendChild(btn);
  });
  const trash = document.createElement('button');
  trash.type = 'button';
  trash.className = 'review-trash';
  trash.setAttribute('data-testid', 'review-trash');
  trash.innerHTML =
    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"></path>' +
    '<path d="M8 6V4h8v2"></path><path d="M19 6l-1 14H6L5 6"></path><path d="M10 11v6"></path><path d="M14 11v6"></path></svg>';
  trash.addEventListener('click', () => change(toggleBad(state, answer.slot)));
  group.appendChild(trash);
  head.appendChild(group);

  const body = document.createElement('div');
  body.className = 'review-card-body';
  body.tabIndex = 0;
  body.setAttribute("data-testid", "review-text");
  // Ganze Konversation: je Runde Überschrift, ab Runde 2 die volle Folgefrage, dann die Antwort dieser Variante.
  // Eine einzige Runde bleibt wie bisher nur die Antwort.
  const turns = answer.turns || [];
  const rounds = [];
  turns.forEach((turn, i) => {
    const text = document.createElement('div');
    text.className = 'review-turn-text';
    text.innerHTML = renderMarkdown(turn.text || '');
    // Idee 01a4f0bd: Quellen je Runde wie im Chat; ohne Quellen (Altdaten) bleibt [n] Text.
    const sources = turn.sources || [];
    let list = null;
    if (sources.length) {
      makeCitationsClickable(text, sources);
      const cited = extractCitedSources(text, sources);
      if (cited.length) {
        list = document.createElement('div');
        list.className = 'review-turn-sources';
        const h = document.createElement('p');
        h.className = 'review-turn-sources-heading';
        h.textContent = t('index.usedSourcesHeading');
        list.append(h, buildSourcesList(extractCitedSources(text, sources)));
      }
    }
    if (turns.length === 1) { body.appendChild(text); if (list) body.appendChild(list); return; }
    const box = document.createElement('section');
    box.className = 'review-turn';
    box.setAttribute('data-testid', 'review-turn');
    const label = document.createElement('span');
    label.className = 'review-turn-label';
    box.appendChild(label);
    rounds.push({ label, n: i + 1 });
    if (i > 0) {
      const q = document.createElement('p');
      q.className = 'review-turn-question';
      q.textContent = turn.question;
      box.appendChild(q);
    }
    box.appendChild(text);
    if (list) box.appendChild(list);
    body.appendChild(box);
  });
  body.querySelectorAll('a').forEach((a) => {
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
  });

  const foot = document.createElement('div');
  foot.className = 'review-card-foot';
  const stateEl = document.createElement('span');
  stateEl.className = 'review-card-state';
  foot.appendChild(stateEl);

  el.append(head, body, foot);
  return { slot: answer.slot, index, el, label, group, body, stateEl, bars, trash, rounds };
}

// Setzt alle Zustände und Texte (auch bei Sprachwechsel), ohne die Karten neu zu bauen.
function update() {
  document.title = t('answerReview.pageTitle');
  nextBtn.textContent = t('answerReview.next');
  skipBtn.textContent = t('answerReview.skip');
  skipBtn.title = t('answerReview.skipTip');
  skipBtn.setAttribute('aria-label', t('answerReview.skip'));
  const medal = (r) => t(`answerReview.medal.${r}`);
  cards.forEach((c) => {
    const n = c.index + 1;
    const v = slotView(state, c.slot);
    c.label.textContent = t('answerReview.answerLabel', { n });
    c.rounds.forEach((r) => {
      r.label.textContent = t(r.n === 1 ? 'answerReview.turnFirst' : 'answerReview.turnFollow', { n: r.n });
    });
    c.label.title = t('answerReview.answerLabelTitle');
    c.group.setAttribute('aria-label', t('answerReview.rankGroupAria', { n }));
    c.body.setAttribute('aria-label', t('answerReview.textAria', { n }));
    c.body.title = t('answerReview.textTitle');
    c.stateEl.title = t('answerReview.stateTitle');
    c.el.classList.toggle('review-card--bad', v.bad);
    c.el.classList.toggle('review-card--ranked', !v.bad && v.rank > 0);
    c.body.classList.toggle('review-card-body--bad', v.bad);
    c.stateEl.textContent = v.bad
      ? t('answerReview.state.bad')
      : v.rank ? t('answerReview.state.ranked', { medal: medal(v.rank) }) : t('answerReview.state.open');
    v.ranks.forEach(({ rank, status, disabled }) => {
      const b = c.bars[rank];
      b.hidden = false;
      b.classList.toggle('review-rank--taken', status === 'taken');
      setAria(b, status === 'on', disabled || !enabled);
      b.setAttribute('aria-label', t(status === 'taken' ? 'answerReview.rankAriaTaken' : 'answerReview.rankAria', { rank, n }));
      b.title = !enabled ? t('answerReview.disabledTitle')
        : status === 'locked' ? t('answerReview.tip.locked')
        : status === 'taken' ? t('answerReview.tip.taken', { medal: medal(rank) })
        : status === 'on' ? t('answerReview.tip.on', { medal: medal(rank) })
        : t(`answerReview.tip.free.${rank}`);
    });
    // Ränge über n gibt es nicht (n = Antworten ohne Mülleimer).
    [1, 2, 3].filter((r) => !v.ranks.some((x) => x.rank === r)).forEach((r) => { c.bars[r].hidden = true; });
    setAria(c.trash, v.bad, v.badLocked || !enabled);
    c.trash.title = !enabled ? t('answerReview.disabledTitle')
      : v.badLocked ? t('answerReview.trash.tipLocked')
      : v.bad ? t('answerReview.trash.tipOn') : t('answerReview.trash.tip');
    c.trash.setAttribute('aria-label', t(v.bad ? 'answerReview.trash.ariaOn' : 'answerReview.trash.aria', { n }));
  });
  const active = cards.filter((c) => !state.bad[c.slot]);
  const done = active.filter((c) => state.ranks[c.slot] > 0).length;
  const complete = entry && isComplete(state);
  progressEl.textContent = !entry ? ''
    : complete ? t('answerReview.progress.done')
    : t('answerReview.progress.partial', { done, n: active.length });
  nextBtn.disabled = !complete || !enabled;
  nextBtn.title = complete ? t('answerReview.nextTip') : t('answerReview.nextTipBlocked');
  skipBtn.disabled = !entry || !enabled || complete;
}

function showDisabled() {
  enabled = false;
  entry = null;
  state = emptyState();
  questionEl.textContent = '';
  questionTitleEl.hidden = true;
  cards = [1, 2, 3].map((slot, i) => buildCard({ slot, turns: [] }, i));
  cardsEl.replaceChildren(...cards.map((c) => c.el));
  cardsEl.classList.add('review-cards--off');
  hintEl.hidden = false;
  barEl.hidden = false;
  setStatus('');
  update();
}

function showEmpty() {
  entry = null;
  cards = [];
  questionEl.textContent = '';
  questionTitleEl.hidden = true;
  cardsEl.classList.remove('review-cards--off');
  const box = document.createElement('div');
  box.className = 'review-empty';
  const h = document.createElement('h2');
  h.textContent = t('answerReview.emptyTitle');
  const p = document.createElement('p');
  p.textContent = t('answerReview.empty');
  box.append(h, p);
  cardsEl.replaceChildren(box);
  barEl.hidden = true;
  setStatus('');
}

function renderCards() {
  cards = [0, 1, 2].map((i) => buildCard({
    slot: i + 1,
    turns: entry.turns.map((turn) => ({ question: turn.question, text: turn.answers[i].text, sources: turn.answers[i].sources })),
  }, i));
  cardsEl.replaceChildren(...cards.map((c) => c.el));
}

function showEntry(data) {
  entry = data;
  state = fromPayload({ ranks: data.ranks, bad: data.bad });
  // Lange Frage: Kurzüberschrift (Server) fett, volle Frage darunter schlichter.
  // Nutzerwunsch: „Die Frage:“ vor die Überschrift (Kurzüberschrift oder kurze Frage selbst).
  questionTitleEl.textContent = data.title ? t('answerReview.questionLead', { q: data.title }) : '';
  questionTitleEl.hidden = !data.title;
  questionEl.classList.toggle('review-question--long', Boolean(data.title));
  questionEl.textContent = data.title ? data.text : t('answerReview.questionLead', { q: data.text });
  // Slot i ist in jeder Runde dieselbe Variante (Server mischt einmal je Konversation).
  renderCards();
  cardsEl.classList.remove('review-cards--off');
  hintEl.hidden = true;
  barEl.hidden = false;
  setStatus('');
  update();
}

// POST /next: eigene unvollständige Bewertung oder nächste Frage. message = Hinweis vorab.
async function loadNext(message) {
  try {
    const res = await fetch('/api/answer-review/next', { method: 'POST', headers: headers() });
    if (res.status === 403) { cardsEl.replaceChildren(); barEl.hidden = true; setStatus(t('answerReview.noAccess')); return; }
    if (res.status === 409) { showDisabled(); return; }
    if (!res.ok) { setStatus((await errorText(res)) || t('answerReview.loadFailed')); return; }
    const data = await res.json();
    if (!data.entry_id) showEmpty(); else showEntry(data);
    if (message) setStatus(message);
  } catch {
    setStatus(t('answerReview.loadFailed'));
  }
}

async function put(id, payload) {
  const res = await fetch(`/api/answer-review/${encodeURIComponent(id)}`, {
    method: 'PUT',
    headers: headers({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  if (res.ok) return;
  const detail = await errorText(res);
  throw new Error(detail || t('answerReview.saveFailed'));
}

let saveFailed = false;

function change(next) {
  if (!enabled || !entry || next === state) return;
  state = next;
  saveFailed = false;
  update();
  const id = entry.entry_id;
  const payload = toPayload(next);
  chain = chain
    .then(() => put(id, payload))
    .catch(async (err) => {
      saveFailed = true;
      if (entry && entry.entry_id === id) await loadNext(err.message || t('answerReview.saveFailed'));
    });
}

nextBtn.addEventListener('click', async () => {
  if (!enabled || !entry || !isComplete(state)) return;
  await chain;
  // Fehler-Check 6c29251b: catch hat schon neu geladen und die Meldung gezeigt.
  if (saveFailed) return;
  await loadNext();
});

skipBtn.addEventListener('click', async () => {
  if (!enabled || !entry) return;
  const id = entry.entry_id;
  await chain;
  try {
    const res = await fetch(`/api/answer-review/${encodeURIComponent(id)}/skip`, { method: 'POST', headers: headers() });
    if (!res.ok) {
      await loadNext(await errorText(res));
      return;
    }
  } catch {
    setStatus(t('answerReview.loadFailed'));
    return;
  }
  await loadNext();
});

// Sprachwechsel: ausgeblendete Quellen und Marker hängen an der Sprache, also Karten aus entry neu bauen (state bleibt).
function onLangChange() {
  if (entry) renderCards();
  update();
}
document.addEventListener('i18n:changed', onLangChange);

try {
  const res = await fetch('/api/answer-review/status', { headers: headers() });
  if (res.status === 403) {
    barEl.hidden = true;
    setStatus(t('answerReview.noAccess'));
  } else if (!res.ok) {
    setStatus(t('answerReview.loadFailed'));
  } else if (!(await res.json()).enabled) {
    showDisabled();
  } else {
    await loadNext();
  }
} catch {
  setStatus(t('answerReview.loadFailed'));
}
