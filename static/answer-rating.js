import { t } from '/i18n.js';

// Antwort-Bewertung 1-5 (Idee 918e687b, nur bei ANSWER_VARIANTS_ENABLED): ersetzt
// im Konversationsmodus die Daumen, wenn das answer-Event eine log_id trug
// (siehe question.js). Liest/schreibt turn.log_id und turn.rating - dieselben
// Namen wie ConversationTurnIn im Backend. Nach erfolgreichem Absenden ersetzt
// der Dank Frage und Skala (ändern geht nicht, Nutzerwunsch 2026-12-19); schlägt der Request fehl, sind die Knöpfe wieder frei
// (wie answer-feedback.js).
//
// Idee 31a81645: Konversationsnote. openConversationRating() fragt beim
// Verlassen der Seite nach einer Note für die ganze Konversation
// (question.js: maybeAskForRating); showRating() blendet danach jede Einzelskala aus.

const CHECK_ICON =
  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" ' +
  'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<polyline points="20 6 9 17 4 12"></polyline></svg>';
const CLOSE_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>';

const VALUES = [1, 2, 3, 4, 5];
export const RATING_MIN_READ_MS = 10000;
const THANKS_CLOSE_MS = 1800;
let nextId = 0;
let inFlight = 0;

function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

const isNote = (n) => Number.isInteger(n) && n >= 1 && n <= 5;

// Läuft gerade ein Versand? Eine geklickte Einzelnote zählt dann schon als "bewertet".
export const isRatingInFlight = () => inFlight > 0;

// scope 'conversation': Note für die ganze Konversation (Server schreibt sie an den ersten Eintrag).
async function postRating(logId, rating, scope) {
  inFlight += 1;
  try {
    const body = scope ? { log_id: logId, rating, scope } : { log_id: logId, rating };
    const res = await fetch('/api/answer-rating', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      keepalive: true,
    });
    return res.ok;
  } catch (err) {
    return false;
  } finally {
    inFlight -= 1;
  }
}

// Knöpfe 1-5 mit Endbeschriftung. send(value) liefert true bei Erfolg; dann bleibt die
// Skala gesperrt und markiert, sonst sind die Knöpfe wieder frei.
function buildScale(send) {
  const scale = el('div', 'answer-rating-scale');
  const buttonRow = el('div', 'answer-rating-buttons');
  const ends = el('div', 'answer-rating-ends');
  ends.appendChild(el('span', 'answer-rating-end', t('index.rating.low')));
  ends.appendChild(el('span', 'answer-rating-end', t('index.rating.high')));
  scale.appendChild(buttonRow);
  scale.appendChild(ends);
  const buttons = [];

  const setLocked = (locked) => buttons.forEach((b) => { b.disabled = locked; });
  const press = (value) => {
    buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(VALUES[i] === value)));
    setLocked(true);
  };

  VALUES.forEach((value) => {
    const label = t('index.rating.option' + value);
    const btn = el('button', 'answer-rating-btn', String(value));
    btn.type = 'button';
    btn.setAttribute('aria-pressed', 'false');
    btn.setAttribute('aria-label', t('index.rating.optionAria', { n: value, label }));
    btn.title = label;
    btn.addEventListener('click', async () => {
      if (btn.disabled) return;
      setLocked(true);
      if (await send(value)) press(value);
      else setLocked(false);
    });
    buttons.push(btn);
    buttonRow.appendChild(btn);
  });
  return { scale, press };
}

export function buildAnswerRating({ turn, onSent = () => {} }) {
  const wrap = el('div', 'answer-rating');
  const promptId = `answer-rating-prompt-${++nextId}`;
  wrap.setAttribute('role', 'group');
  wrap.setAttribute('aria-labelledby', promptId);

  const prompt = el('div', 'answer-rating-prompt', t('index.rating.prompt'));
  prompt.id = promptId;
  wrap.appendChild(prompt);

  const row = el('div', 'answer-rating-row');
  wrap.appendChild(row);

  // Ersetzt Frage und Zahlen: eine sichtbare Skala lüde zum Ändern ein, das geht nicht.
  function showThanks() {
    const thanks = el('span', 'answer-rating-thanks');
    thanks.setAttribute('role', 'status');
    thanks.innerHTML = CHECK_ICON;
    thanks.appendChild(el('span', 'answer-rating-thanks-text', t('index.rating.thanks')));
    thanks.tabIndex = -1;
    prompt.hidden = true;
    scale.hidden = true;
    row.appendChild(thanks);
    return thanks;
  }

  const { scale, press } = buildScale(async (value) => {
    if (!(await postRating(turn.log_id, value))) return false;
    turn.rating = value;
    // Der geklickte Knopf verschwindet: Fokus nicht an den Seitenanfang verlieren.
    showThanks().focus({ preventScroll: true });
    onSent(value);
    return true;
  });
  row.appendChild(scale);

  // Note der Konversation (auch aus Reload/Handoff): gedankt hat schon das Fenster, hier
  // verschwindet die Frage ganz. Der Knoten bleibt (question.js hält ihn in controlsByBubble).
  wrap.showRating = (note) => {
    press(note);
    wrap.hidden = true;
  };

  // Gespeicherte Bewertung (Reload/Handoff); ungültige Werte zählen als "keine".
  if (isNote(turn.conversation_rating)) wrap.showRating(turn.conversation_rating);
  else if (isNote(turn.rating)) {
    press(turn.rating);
    showThanks();
  }
  return wrap;
}

// Höchstens max Zeichen (Grapheme, ein Familien-Emoji ist eines), Schnitt am Wortende,
// sehr lange Wörter hart; Umbrüche werden Leerzeichen.
export function shortenInput(text, max = 90) {
  const s = String(text).trim().replace(/\s+/g, ' ');
  // Intl.Segmenter fehlt in Firefox vor 125: dann Codepunkte (Emoji-Folgen könnten dort geteilt werden).
  const graphemes =
    typeof Intl.Segmenter === 'function'
      ? [...new Intl.Segmenter(undefined, { granularity: 'grapheme' }).segment(s)].map((g) => g.segment)
      : Array.from(s);
  if (graphemes.length <= max) return s;
  const head = graphemes.slice(0, max).join('');
  const i = head.lastIndexOf(' ');
  return (i > head.length / 2 ? head.slice(0, i) : head).replace(/[\s,;:.–-]+$/, '') + ' …';
}

// Sichtzeit der letzten Antwort: nur Zeit bei sichtbarem Tab zählt. Zeit und Sichtbarkeit sind
// austauschbar (Tests). onVisibility() bei jedem visibilitychange aufrufen.
export function createReadClock(now = () => performance.now(), visible = () => document.visibilityState === 'visible') {
  let ms = 0;
  let since = visible() ? now() : null;
  return {
    reset() {
      ms = 0;
      since = visible() ? now() : null;
    },
    onVisibility() {
      if (visible()) since = now();
      else if (since !== null) {
        ms += now() - since;
        since = null;
      }
    },
    elapsed: () => ms + (since !== null ? now() - since : 0),
  };
}

// Reine Entscheidung "Popup jetzt zeigen?" - der Zustand kommt aus question.js.
export function shouldAskForRating(s) {
  const rated = s.turns.some((turn) => isNote(turn.rating) || isNote(turn.conversation_rating));
  const hasLogId = s.turns.some((turn) => typeof turn.log_id === 'string' && turn.log_id !== '');
  return (
    hasLogId && !rated && !s.ratingInFlight && s.pendingAsks === 0 && s.inputEmpty && !s.listening &&
    !s.speaking && !s.blockingOpen && !s.shown && !s.dismissed && s.readMs >= RATING_MIN_READ_MS
  );
}

// Fenster zur Note der ganzen Konversation (natives <dialog>: Fokusfalle, Esc, Fokusrückgabe).
// onRated(note) nach Erfolg; onDismiss() bei Schließen ohne Note (nicht während des Sendens).
export function openConversationRating({ logId, question, onRated, onDismiss }) {
  const dialog = el('dialog', 'rating-dialog');
  const titleId = `rating-dialog-title-${++nextId}`;
  dialog.setAttribute('aria-labelledby', titleId);
  dialog.tabIndex = -1;
  // Innenabstand im Wrapper: ein Klick auf den Rand des Fensters selbst wäre sonst "daneben".
  const inner = el('div', 'rating-dialog-inner');

  const closeBtn = el('button', 'rating-dialog-close');
  closeBtn.type = 'button';
  const closeLabel = t('import.closeButtonTitle');
  closeBtn.title = closeLabel;
  closeBtn.setAttribute('aria-label', closeLabel);
  closeBtn.innerHTML = CLOSE_ICON;
  closeBtn.addEventListener('click', () => dialog.close());

  const body = el('div', 'rating-dialog-body');
  const title = el('h2', 'rating-dialog-title', t('index.ratingDialog.title'));
  title.id = titleId;
  // Funktion statt String: replaceAll deutet "$&" in Nutzertext sonst um.
  const about = el('p', 'rating-dialog-about', t('index.ratingDialog.about', { question: () => shortenInput(question) }));
  const notNow = el('button', 'rating-dialog-dismiss', t('index.ratingDialog.notNow'));
  notNow.type = 'button';
  notNow.addEventListener('click', () => dialog.close());

  let busy = false;
  let done = false;
  let timer = null;
  const status = el('p', 'rating-dialog-status');
  status.setAttribute('role', 'status');

  const { scale } = buildScale(async (value) => {
    busy = true;
    status.textContent = '';
    const ok = await postRating(logId, value, 'conversation');
    busy = false;
    if (!ok) {
      status.className = 'rating-dialog-status rating-dialog-status--error';
      status.textContent = t('index.ratingDialog.error');
      return false;
    }
    done = true;
    onRated(value);
    body.hidden = true;
    status.className = 'rating-dialog-status';
    status.innerHTML = CHECK_ICON;
    status.appendChild(el('span', 'rating-dialog-status-text', t('index.rating.thanks')));
    if (dialog.open) {
      dialog.focus({ preventScroll: true });
      timer = setTimeout(() => dialog.close(), THANKS_CLOSE_MS);
    }
    return true;
  });

  body.append(title, about, scale, notNow);
  inner.append(closeBtn, body, status);
  dialog.appendChild(inner);
  dialog.addEventListener('click', (e) => {
    if (e.target === dialog) dialog.close();
  });
  // Tab läuft im Kreis: sonst verlässt der Fokus das Fenster in die Browserleiste.
  dialog.addEventListener('keydown', (e) => {
    if (e.key !== 'Tab') return;
    const items = [...dialog.querySelectorAll('button:not(:disabled)')].filter((b) => b.getClientRects().length);
    const first = items[0];
    const last = items[items.length - 1];
    if (!first) return;
    if (e.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  });
  dialog.addEventListener('close', () => {
    clearTimeout(timer);
    dialog.remove();
    if (!done && !busy) onDismiss();
  });
  document.body.appendChild(dialog);
  dialog.showModal();
  dialog.focus({ preventScroll: true });
}
