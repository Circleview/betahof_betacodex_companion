// Idee ec21da55: anonyme Zählung der Quellen-Klicks (nur die Klickart, nie Quelle/Konto).
// Der Server zählt nur Gäste; Angemeldete erhalten 204 ohne Zählung.

// Verwendete Quellen: Chat-Liste und Seitenleiste (ol ohne Klasse). Quellenseite: Liste und Schlagwort-Übersicht.
const AREAS = [
  ['.citation-card', 'cite'],
  ['.chat-sources-list, #sidebar-sources-list', 'used'],
  ['#source-list, .term-overview-sources', 'list'],
];

export function track(event, logId) {
  try {
    const body = JSON.stringify(logId ? { event, log_id: logId } : { event });
    const sent = navigator.sendBeacon?.('/api/track', new Blob([body], { type: 'application/json' }));
    if (!sent) {
      fetch('/api/track', { method: 'POST', body, headers: { 'Content-Type': 'application/json' }, keepalive: true }).catch(() => {});
    }
  } catch {
    // Zählung darf nie stören.
  }
}

// Ereignis für einen Link-Klick oder null. "Original" nur bei fremder Origin
// (das Auge verlinkt auf die eigene Seite); Autor:innen-Links zählen immer.
// auxclick zählt nur mit der mittleren Taste (1), "list" zählt Autor:innen über den Filter-Knopf.
export function linkEvent(area, isAuthor, href, origin, type = 'click', button = 0) {
  if (type === 'auxclick' && button !== 1) return null;
  if (isAuthor) return area === 'list' ? null : `${area}_author`;
  try {
    if (new URL(href, origin).origin === origin) return null;
  } catch {
    return null;
  }
  return isTranslateUrl(href, origin) ? `${area}_translation_link` : `${area}_original`;
}

function isTranslateUrl(href, origin) {
  try {
    return new URL(href, origin).hostname === 'translate.google.com';
  } catch {
    return false;
  }
}

export function areaOf(el) {
  for (const [selector, area] of AREAS) if (el.closest(selector)) return area;
  return el.closest('dialog[data-track-area]')?.dataset.trackArea ?? null;
}

// Kennung der letzten Antwort (nur bei aktiver Bewertung): der Server liest daraus die
// Antwortvariante der Konversation, die für alle ihre Antworten gleich ist (auch Seitenleiste
// und Lese-Dialog). Die Seite selbst kennt die Variante nie. Quellenseite: keine Kennung.
export function logIdOf(doc) {
  const all = doc.querySelectorAll('[data-answer-log-id]');
  return all[all.length - 1]?.dataset.answerLogId;
}

// env ist nur für Tests austauschbar.
export function handleClick(ev, env = { track, document, origin: location.origin, defer: (fn) => setTimeout(fn, 0) }) {
  const el = ev.target.closest?.('a, summary, .citation-ref, .citation-title-toggle');
  if (!el) return;
  if (el.matches('.citation-title-toggle')) {
    // Klick läuft vor dem Handler des Knopfes: "false" heißt, die Zusammenfassung wird jetzt aufgeklappt.
    if (ev.type === 'click' && el.getAttribute('aria-expanded') === 'false') env.track('cite_summary', logIdOf(env.document));
  } else if (el.matches('.citation-ref')) {
    // Gezählt wird nur das Aufklappen: wuchs die Kartenzahl nach dem Klick (Handler läuft nach uns)?
    if (ev.type !== 'click') return;
    const before = env.document.querySelectorAll('.citation-card').length;
    env.defer(() => {
      if (env.document.querySelectorAll('.citation-card').length > before) env.track('cite_open', logIdOf(env.document));
    }, 0);
  } else if (el.matches('summary')) {
    // Kein toggle-Ereignis: der Neuaufbau der Liste setzt open selbst. Nur Klick auf zugeklappte Quelle.
    if (ev.type === 'click' && areaOf(el) === 'used' && !el.parentElement.open) env.track('used_summary', logIdOf(env.document));
  } else {
    const area = areaOf(el);
    const event = area && linkEvent(area, el.classList.contains('citation-author-link'), el.getAttribute('href') || '', env.origin, ev.type, ev.button);
    if (!event) return;
    const logId = area === 'list' ? undefined : logIdOf(env.document);
    // Übersetzt oder nicht: Klick auf die Quelle. Google zählt zusätzlich als „davon“ (Idee daea2459).
    if (event.endsWith('_translation_link')) env.track(`${area}_original`, logId);
    env.track(event, logId);
    // Textlink unter der KI-Zusammenfassung in der Karte: ebenfalls „davon“ (in der Liste ist er der übliche Weg).
    if (area === 'cite' && el.classList.contains('citation-summary-link')) env.track('cite_summary_original', logId);
  }
}

let installed = false;
export function installSourceTracking() {
  if (installed) return;
  installed = true;
  document.addEventListener('click', handleClick, true);
  document.addEventListener('auxclick', handleClick, true);
}
