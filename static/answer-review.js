import { initI18n, t, getLang } from '/i18n.js';
import { initAuth } from '/auth.js';
import { renderAnswer } from '/answer-render.js?v=bilder1';
import { createSpeechController } from '/speech.js';
import { autoGrowTextarea } from '/autosize-input.js';
import { clipFeedback, joinDictation, createFeedbackSaver, FEEDBACK_MAX } from '/answer-review-feedback.js';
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
const backlogEl = $('review-backlog');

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
let fbs = []; // Feedback-Elemente je Variante, einmal je Eintrag gebaut und bei Sprachwechsel in neue Karten umgehängt
let saver = null; // createFeedbackSaver, fest an den aktuellen Eintrag gebunden
let busy = false; // Weitergehen läuft: Karten und Knöpfe gesperrt
let backlog = null; // Idee be8e40ba: Rückstau aus /status (nur System-Admins), null = Kasten versteckt
let locked = false; // 403/409 bei ungesichertem Feedback: Text stehen lassen, Karten sperren

function setStatus(text) {
  statusEl.textContent = text || '';
  statusEl.hidden = !text;
}

function setAria(btn, pressed, disabled) {
  btn.setAttribute('aria-pressed', String(pressed));
  btn.setAttribute('aria-disabled', String(disabled));
}

// --- Idee f92ffd8c: Feedback je Variante (freiwillig, Autosave, Diktat) ---
const CHEVRON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" aria-hidden="true"><path d="m5 9 7 7 7-7"/></svg>';
const MIC_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4"/></svg>';

function mk(tag, cls, extra = {}) {
  const el = document.createElement(tag);
  el.className = cls;
  Object.assign(el, extra);
  return el;
}

// Elemente einmal je Eintrag bauen; sie überleben Sprachwechsel (Text, Aufklappzustand, Aufnahme bleiben).
function buildFeedback(slot) {
  const fb = { slot, open: false, status: '', text: '' };
  fb.bar = mk('div', 'review-feedback-bar');
  fb.toggle = mk('button', 'review-feedback-toggle', { type: 'button' });
  fb.toggle.setAttribute('data-testid', 'feedback-toggle');
  fb.toggle.setAttribute('aria-controls', `review-fb-${slot}`);
  fb.toggleLabel = document.createElement('span');
  fb.toggle.append(fb.toggleLabel);
  fb.toggle.insertAdjacentHTML('beforeend', CHEVRON);
  fb.saveEl = mk('span', 'review-feedback-save', { role: 'status' });
  fb.saveEl.setAttribute('data-testid', 'feedback-status');
  fb.bar.append(fb.toggle, fb.saveEl);

  fb.panel = mk('div', 'review-feedback', { id: `review-fb-${slot}`, hidden: true });
  const top = mk('div', 'review-feedback-top');
  fb.label = mk('label', 'review-feedback-label', { htmlFor: `review-fb-text-${slot}` });
  const counter = document.createElement('small');
  fb.count = document.createElement('span');
  counter.append(fb.count, document.createTextNode(` / ${FEEDBACK_MAX}`));
  top.append(fb.label, counter);
  const row = mk('div', 'review-feedback-row');
  fb.textarea = mk('textarea', 'review-feedback-text', { id: `review-fb-text-${slot}` });
  fb.textarea.setAttribute('data-testid', 'feedback-text');
  fb.mic = mk('button', 'mic-button review-feedback-mic', { type: 'button', hidden: !speechFor(slot).controller.supported });
  fb.mic.setAttribute('data-testid', 'feedback-mic');
  fb.mic.innerHTML = MIC_ICON;
  row.append(fb.textarea, fb.mic);
  fb.hint = mk('p', 'review-feedback-hint'); // Idee be8e40ba: Transparenz, wer das Feedback sieht
  fb.live = mk('div', 'review-feedback-live', { role: 'status' });
  fb.panel.append(top, row, fb.hint, fb.live);

  fb.toggle.addEventListener('click', () => setOpen(fb, !fb.open));
  fb.textarea.addEventListener('input', () => {
    const clipped = clipFeedback(fb.textarea.value); // Codepunkte wie der Server (das HTML-Attribut zählt UTF-16)
    if (clipped !== fb.textarea.value) fb.textarea.value = clipped;
    setText(fb, clipped);
  });
  fb.mic.addEventListener('click', () => toggleMic(fb));
  return fb;
}

function newFeedback(data) {
  disposeSaver();
  const initial = data.feedback || {};
  const list = [1, 2, 3].map(buildFeedback);
  list.forEach((fb) => { fb.text = initial[fb.slot] || ''; fb.textarea.value = fb.text; });
  fbs = list;
  saver = createFeedbackSaver({
    initial,
    send: (slot, text) => putFeedback(data.entry_id, slot, text),
    onStatus: (slot, status) => { list[slot - 1].status = status; if (list === fbs) paintFeedback(list[slot - 1]); },
  });
}

function disposeSaver() {
  if (saver) saver.dispose();
  saver = null;
}

function setText(fb, text) {
  fb.text = text;
  if (saver) saver.set(fb.slot, text);
  paintFeedback(fb);
}

function setOpen(fb, open) {
  if (!open) stopRecordingOf(fb);
  fb.open = open;
  fb.panel.hidden = !open;
  paintFeedback(fb);
  if (open) fb.textarea.focus();
}

function paintFeedback(fb) {
  const n = fb.slot;
  fb.toggleLabel.textContent = t(fb.open ? 'answerReview.feedback.close' : fb.text ? 'answerReview.feedback.edit' : 'answerReview.feedback.open');
  fb.toggle.setAttribute('aria-expanded', String(fb.open));
  fb.toggle.disabled = !enabled;
  fb.toggle.title = enabled ? '' : t('answerReview.disabledTitle');
  fb.saveEl.className = `review-feedback-save${fb.status === 'saving' ? ' review-feedback-save--dirty' : fb.status === 'failed' ? ' review-feedback-save--err' : ''}`;
  fb.saveEl.textContent = fb.status === 'saving' ? t('answerReview.feedback.saving')
    : fb.status === 'failed' ? t('answerReview.feedback.failed')
    : fb.status === 'saved' && fb.text ? t('answerReview.feedback.saved') : '';
  fb.label.textContent = t('answerReview.feedback.label', { n });
  fb.textarea.placeholder = t('answerReview.feedback.placeholder');
  fb.hint.textContent = t('answerReview.feedback.adminHint');
  fb.count.textContent = String(Array.from(fb.text).length);
  paintMic(fb);
  if (fb.open) autoGrowTextarea(fb.textarea);
}

function paintMic(fb) {
  const rec = isRecording(fb);
  fb.mic.classList.toggle('recording', rec);
  fb.mic.setAttribute('aria-pressed', String(rec));
  const label = t(rec ? 'answerReview.feedback.micStop' : 'answerReview.feedback.mic');
  fb.mic.setAttribute('aria-label', label);
  fb.mic.title = label;
  fb.live.textContent = rec ? t('answerReview.feedback.recording') : '';
}

async function putFeedback(id, slot, text) {
  const res = await fetch(`/api/answer-review/${encodeURIComponent(id)}/feedback`, {
    method: 'PUT',
    headers: headers({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ slot, text }),
    keepalive: true, // überlebt das Schließen der Seite
    signal: AbortSignal.timeout(10000),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
}

// Diktat: ein Controller je Karte, einmal angelegt. Jede Aufnahme ist eine Sitzung {fb, entryId, base}; Transkripte
// einer beendeten oder fremden Sitzung werden verworfen. Die Sitzung endet erst einen Tick nach onListeningChange(false),
// weil speech.js den letzten Text NACH dem Ende meldet.
const speech = {};
let micStarting = false;

function speechFor(slot) {
  if (speech[slot]) return speech[slot];
  const sp = { session: null, waiters: [] };
  const apply = (live) => {
    const s = sp.session;
    if (!s || !entry || entry.entry_id !== s.entryId || s.fb !== fbs[slot - 1]) return;
    const text = joinDictation(s.base, live);
    s.fb.textarea.value = text;
    setText(s.fb, text);
  };
  sp.controller = createSpeechController({
    onInterimTranscript: apply,
    onTranscript: apply,
    onListeningChange: (on) => {
      if (on) return;
      const s = sp.session;
      setTimeout(() => { if (sp.session === s) endSession(sp); }, 0);
    },
  });
  speech[slot] = sp;
  return sp;
}

function isRecording(fb) {
  const s = speech[fb.slot] && speech[fb.slot].session;
  return Boolean(s && s.fb === fb);
}

function endSession(sp) {
  const s = sp.session;
  if (!s) return;
  sp.session = null;
  s.fb.textarea.readOnly = false;
  paintMic(s.fb);
  sp.waiters.splice(0).forEach((done) => done(true));
}

function waitEnded(sp, ms) {
  if (!sp.session) return Promise.resolve(true);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), ms);
    sp.waiters.push((ok) => { clearTimeout(timer); resolve(ok); });
  });
}

function stopRecordingOf(fb) {
  if (isRecording(fb)) speech[fb.slot].controller.stopListening();
}

// Beendet alle Aufnahmen. Nach Zeitablauf wird die Sitzung verworfen (späte Transkripte ändern nichts mehr).
async function stopAllRecording() {
  for (const sp of Object.values(speech)) {
    if (!sp.session) continue;
    sp.controller.stopListening();
    if (!(await waitEnded(sp, 1500))) endSession(sp); // hängt: Sitzung verwerfen, späte Transkripte ändern nichts mehr
  }
}

function startRecording(fb) {
  const sp = speechFor(fb.slot);
  sp.session = { fb, entryId: entry.entry_id, base: fb.textarea.value };
  fb.textarea.readOnly = true;
  paintMic(fb);
  try {
    sp.controller.startListening();
  } catch {
    endSession(sp); // Feld nie readOnly hängen lassen
  }
}

async function toggleMic(fb) {
  const sp = speechFor(fb.slot);
  if (sp.session) { sp.controller.stopListening(); return; }
  if (micStarting || busy || !enabled || !entry) return;
  const others = Object.values(speech).filter((o) => o !== sp && o.session);
  if (!others.length) { startRecording(fb); return; }
  micStarting = true;
  try {
    for (const o of others) {
      o.controller.stopListening();
      if (!(await waitEnded(o, 1500))) { endSession(o); return; } // alte Aufnahme hängt: verwerfen, nicht starten
    }
    if (entry && !busy) startRecording(fb);
  } finally {
    micStarting = false;
  }
}

// Weitergehen (Nächste, Zurückstellen): Karten sperren, Aufnahme beenden, Ränge abwarten, Feedback senden, dann action.
// Scheitert das Feedback, geht es trotzdem weiter und lost meldet es danach.
async function guarded(action) {
  if (busy || !enabled || !entry) return;
  busy = true;
  cardsEl.inert = true;
  update();
  try {
    await stopAllRecording();
    await chain;
    const lost = saver && !(await saver.flush()) ? t('answerReview.feedback.lost') : null;
    await action(lost);
  } finally {
    busy = false;
    cardsEl.inert = locked;
    update();
  }
}

// Gesperrt (403/409) bei ungesichertem Feedback: Text stehen lassen, nicht leer neu bauen.
function lockCards(message) {
  locked = true;
  enabled = false;
  cardsEl.inert = true;
  setStatus(message);
  update();
}

window.addEventListener('resize', () => fbs.forEach((fb) => { if (fb.open) autoGrowTextarea(fb.textarea); }));
window.addEventListener('pagehide', () => { if (saver) saver.flushNow(); });
document.addEventListener('visibilitychange', () => {
  if (!saver) return;
  if (document.visibilityState === 'hidden') saver.flushNow();
  else saver.flush(); // F4: Unbestätigtes erneut senden
});

function buildCard(answer, index, fb) {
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
    // Idee bb299e7a: Text, [n]-Knöpfe und "Verwendete Quellen" wie im Chat (gemeinsamer Baustein).
    renderAnswer(text, turn.text, turn.sources || []);
    if (turns.length === 1) { body.appendChild(text); return; }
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
    body.appendChild(box);
  });
  const foot = document.createElement('div');
  foot.className = 'review-card-foot';
  const stateEl = document.createElement('span');
  stateEl.className = 'review-card-state';
  foot.appendChild(stateEl);

  el.append(head, fb.bar, fb.panel, body, foot);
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
  nextBtn.disabled = !complete || !enabled || busy;
  nextBtn.title = complete ? t('answerReview.nextTip') : t('answerReview.nextTipBlocked');
  skipBtn.disabled = !entry || !enabled || complete || busy;
  fbs.forEach(paintFeedback);
}

// --- Idee be8e40ba: Rückstau der Expertenbewertung (nur System-Admins), alles per textContent ---
const fmt = (n) => Number(n).toLocaleString(getLang() === 'de' ? 'de-DE' : 'en-US', { maximumFractionDigits: 1 });

function bold(value) {
  const b = document.createElement('b');
  b.textContent = value;
  return b;
}

function backlogStat(key, n, label) {
  const box = mk('div', `review-backlog-stat review-backlog-stat--${key}`);
  const num = mk('div', 'review-backlog-n');
  num.textContent = fmt(n);
  const text = mk('div', 'review-backlog-label');
  text.textContent = label;
  box.append(num, text);
  return box;
}

function renderBacklog() {
  backlogEl.hidden = !backlog;
  if (!backlog) { backlogEl.replaceChildren(); return; }
  const { waiting, none, partial, done, active_reviewers: people, reviews_per_week: rate, weeks } = backlog;
  const head = mk('div', 'review-backlog-head');
  const title = mk('h2', 'review-backlog-title', { id: 'review-backlog-title' });
  title.textContent = t('answerReview.backlog.title');
  const badge = mk('span', 'review-backlog-badge');
  badge.textContent = t('answerReview.backlog.adminOnly');
  head.append(title, badge);

  const stats = mk('div', 'review-backlog-stats');
  stats.append(
    backlogStat('all', waiting, t(waiting === 1 ? 'answerReview.backlog.waitingOne' : 'answerReview.backlog.waiting')),
    backlogStat('none', none, t('answerReview.backlog.none')),
    backlogStat('partial', partial, t('answerReview.backlog.partial')),
    backlogStat('done', done, t('answerReview.backlog.done')),
  );
  const bar = mk('div', 'review-backlog-bar', { hidden: none + partial + done === 0 });
  bar.setAttribute('role', 'img');
  bar.setAttribute('aria-label', t('answerReview.backlog.barAria', { none, partial, done }));
  [['none', none], ['partial', partial], ['done', done]].filter(([, n]) => n > 0).forEach(([key, n]) => {
    const seg = mk('i', `review-backlog-seg review-backlog-seg--${key}`);
    seg.style.flex = String(n);
    bar.appendChild(seg);
  });
  const legend = mk('div', 'review-backlog-legend');
  ['none', 'partial', 'done'].forEach((key, i) => {
    const item = mk('span', `review-backlog-legend-${key}`);
    item.textContent = t(`answerReview.backlog.legend${i}`);
    legend.appendChild(item);
  });
  const body = mk('div', 'review-backlog-body');
  body.append(stats, bar, legend);

  const pace = mk('span', 'review-backlog-pace');
  pace.append(`${t('answerReview.backlog.people')} `, bold(fmt(people)), ` · ${t('answerReview.backlog.rate', { rate: fmt(rate) })}`);
  const forecast = mk('span', 'review-backlog-forecast');
  if (weeks === null) {
    forecast.textContent = t('answerReview.backlog.unknown');
  } else if (weeks === 0) {
    forecast.append(bold(t('answerReview.backlog.noBacklog')));
  } else {
    forecast.title = t('answerReview.backlog.forecastTip');
    forecast.append(`${t('answerReview.backlog.forecast')} `,
      bold(t(weeks === 1 ? 'answerReview.backlog.weeksOne' : 'answerReview.backlog.weeks', { n: fmt(weeks) })),
      ` ${t('answerReview.backlog.forecastEnd')}`);
  }
  const foot = mk('div', 'review-backlog-foot');
  foot.append(pace, forecast);
  backlogEl.replaceChildren(head, body, foot);
}

// Zahlen neu laden (nach "Nächste Konversation"). Gültige Antwort ohne backlog blendet den Kasten aus,
// ein Fehler lässt die alten Zahlen stehen.
async function refreshBacklog() {
  try {
    const res = await fetch('/api/answer-review/status', { headers: headers() });
    if (!res.ok) return;
    backlog = (await res.json()).backlog || null;
    renderBacklog();
  } catch {
    // alte Zahlen bleiben
  }
}

function showDisabled() {
  enabled = false;
  entry = null;
  state = emptyState();
  questionEl.textContent = '';
  questionTitleEl.hidden = true;
  disposeSaver();
  fbs = [1, 2, 3].map(buildFeedback);
  cards = [1, 2, 3].map((slot, i) => buildCard({ slot, turns: [] }, i, fbs[i]));
  cardsEl.replaceChildren(...cards.map((c) => c.el));
  cardsEl.classList.add('review-cards--off');
  hintEl.hidden = false;
  barEl.hidden = false;
  setStatus('');
  update();
}

function showEmpty() {
  entry = null;
  disposeSaver();
  fbs = [];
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
  }, i, fbs[i]));
  cardsEl.replaceChildren(...cards.map((c) => c.el));
}

function showEntry(data) {
  // Gleicher Eintrag nach einem Rang-Fehler: ungespeicherter lokaler Text gewinnt, Felder und Saver bleiben.
  const same = entry && entry.entry_id === data.entry_id && saver;
  entry = data;
  if (!same) newFeedback(data);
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
    if ((res.status === 403 || res.status === 409) && saver && saver.pending()) {
      lockCards(t(res.status === 403 ? 'answerReview.noAccess' : 'answerReview.disabledTitle'));
      return;
    }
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
      const sent = saver ? await saver.flush() : true; // offenen Feedback-Text zuerst senden; bei gleichem Eintrag bleibt er ohnehin stehen
      if (entry && entry.entry_id === id) {
        const message = err.message || t('answerReview.saveFailed');
        await loadNext(message);
        if (!sent && entry && entry.entry_id !== id) setStatus(`${message} ${t('answerReview.feedback.lost')}`);
      }
    });
}

nextBtn.addEventListener('click', () => {
  if (!enabled || !entry || !isComplete(state)) return;
  guarded(async (lost) => {
    // Fehler-Check 6c29251b: catch hat bei einem Rang-Fehler schon neu geladen und die Meldung gezeigt.
    if (saveFailed) return;
    await loadNext(lost);
    if (backlog) await refreshBacklog();
  });
});

skipBtn.addEventListener('click', () => {
  if (!enabled || !entry) return;
  const id = entry.entry_id;
  guarded(async (lost) => {
    try {
      const res = await fetch(`/api/answer-review/${encodeURIComponent(id)}/skip`, { method: 'POST', headers: headers() });
      if (!res.ok) {
        await loadNext((await errorText(res)) || lost);
        return;
      }
    } catch {
      setStatus(t('answerReview.loadFailed'));
      return;
    }
    await loadNext(lost);
  });
});

// Sprachwechsel: ausgeblendete Quellen und Marker hängen an der Sprache, also Karten aus entry neu bauen (state bleibt).
function onLangChange() {
  if (entry) renderCards();
  update();
  renderBacklog();
}
document.addEventListener('i18n:changed', onLangChange);

try {
  const res = await fetch('/api/answer-review/status', { headers: headers() });
  if (res.status === 403) {
    barEl.hidden = true;
    setStatus(t('answerReview.noAccess'));
  } else if (!res.ok) {
    setStatus(t('answerReview.loadFailed'));
  } else {
    const status = await res.json();
    if (!status.enabled) {
      showDisabled();
    } else {
      backlog = status.backlog || null;
      renderBacklog();
      await loadNext();
    }
  }
} catch {
  setStatus(t('answerReview.loadFailed'));
}
