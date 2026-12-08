import { t } from '/i18n.js';

// Antwort-Bewertung 1-5 (Idee 918e687b, nur bei ANSWER_VARIANTS_ENABLED): ersetzt
// im Konversationsmodus die Daumen, wenn das answer-Event eine log_id trug
// (siehe question.js). Liest/schreibt turn.log_id und turn.rating - dieselben
// Namen wie ConversationTurnIn im Backend. Nach erfolgreichem Absenden bleibt
// die Skala gesperrt; schlägt der Request fehl, sind die Knöpfe wieder frei
// (wie answer-feedback.js).

const CHECK_ICON =
  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" ' +
  'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<polyline points="20 6 9 17 4 12"></polyline></svg>';

const VALUES = [1, 2, 3, 4, 5];
let nextId = 0;

function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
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
  const scale = el('div', 'answer-rating-scale');
  const buttonRow = el('div', 'answer-rating-buttons');
  const ends = el('div', 'answer-rating-ends');
  ends.appendChild(el('span', 'answer-rating-end', t('index.rating.low')));
  ends.appendChild(el('span', 'answer-rating-end', t('index.rating.high')));
  scale.appendChild(buttonRow);
  scale.appendChild(ends);
  row.appendChild(scale);
  wrap.appendChild(row);

  const buttons = [];

  function setLocked(locked) {
    buttons.forEach((b) => {
      b.disabled = locked;
    });
  }

  function markSent(value) {
    buttons.forEach((b, i) => b.setAttribute('aria-pressed', String(VALUES[i] === value)));
    setLocked(true);
    const thanks = el('span', 'answer-rating-thanks');
    thanks.setAttribute('role', 'status');
    thanks.innerHTML = CHECK_ICON;
    thanks.appendChild(el('span', 'answer-rating-thanks-text', t('index.rating.thanks')));
    row.appendChild(thanks);
  }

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
      let success = false;
      try {
        const res = await fetch('/api/answer-rating', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ log_id: turn.log_id, rating: value }),
        });
        success = res.ok;
      } catch (err) {
        success = false;
      }
      if (success) {
        turn.rating = value;
        markSent(value);
        onSent(value);
      } else {
        setLocked(false);
      }
    });
    buttons.push(btn);
    buttonRow.appendChild(btn);
  });

  // Gespeicherte Bewertung (Reload/Handoff); ungültige Werte zählen als "keine".
  if (Number.isInteger(turn.rating) && turn.rating >= 1 && turn.rating <= 5) markSent(turn.rating);
  return wrap;
}
