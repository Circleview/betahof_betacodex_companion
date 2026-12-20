import { t, getLang } from '/i18n.js';
import { track, logIdOf } from '/source-tracking.js?v=ec21da55';
import { canTranslateChunk, languageName } from '/source-lang.js';

// Idee daea2459: KI-Übersetzung eines fremdsprachigen Quellen-Ausschnitts (nur EN-UI).
// Sie startet beim Öffnen der Karte (Nutzerwunsch 2026-12-20): wer kein Deutsch kann, sieht sofort Englisch;
// das Original erscheint auf Klick oder wenn die Übersetzung scheitert.
// Die Übersetzung lebt nur hier (Map je chunk_id), nie am Quellenobjekt: Speicher und Handoff bleiben frei davon.
const cache = new Map(); // Anfrage -> {translation, highlight} (anderer Text = neue Anfrage)
const pending = new Map(); // gleicher Schlüssel -> Promise (Doppelklick = ein Aufruf)

function fetchTranslation(request) {
  const key = JSON.stringify(request);
  if (cache.has(key)) return Promise.resolve(cache.get(key));
  if (!pending.has(key)) {
    // Der Server vergleicht den Text mit dem gespeicherten Chunk (409 bei Abweichung) und übersetzt nur daraus.
    pending.set(key, (async () => {
      const res = await fetch('/api/chunk-translation', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Lang': getLang() },
        body: key,
      }).catch(() => {
        throw new Error(''); // Netzwerkfehler: Standardtext statt Browsermeldung
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '');
      cache.set(key, body);
      return body;
    })().finally(() => pending.delete(key)));
  }
  return pending.get(key);
}

// excerpt: gezeigte Stelle des Ausschnitts, quote: Zitat darin (beides wörtlich aus s.text).
// showText({translation, highlight}) zeigt die Übersetzung, showText(null) das Original samt Markierung,
// showText({translation: ''}) nichts (lädt noch). aiIcon() liefert das KI-Icon (wie bei Zusammenfassungen).
// Rückgabe: Element oder null (keine Übersetzung möglich).
export function buildSourceTranslation(s, { excerpt, quote, showText, aiIcon }) {
  if (!canTranslateChunk(s) || s.deleted || !(s.text || '').trim()) return null;

  const box = document.createElement('div');
  box.className = 'source-translation';
  const note = document.createElement('p');
  note.className = 'source-translation-note';
  note.hidden = true;
  const noteText = document.createElement('span');
  noteText.textContent = t('common.translateNote', { lang: languageName(s.text_lang) });
  note.append(aiIcon(), noteText);
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'source-translation-btn';
  const status = document.createElement('p');
  status.className = 'source-translation-status';
  status.setAttribute('role', 'status');
  box.append(note, btn, status);

  let shown = false;
  let busy = false;
  function render() {
    btn.disabled = busy;
    btn.textContent = busy
      ? t('common.translateLoading')
      : shown
        ? t('common.translateShowOriginal', { lang: languageName(s.text_lang) })
        : t('common.translateButton');
    btn.title = shown ? t('common.translateShowOriginalTitle') : '';
    note.hidden = !shown;
  }

  async function translate() {
    status.textContent = '';
    busy = true;
    showText({ translation: '' });
    render();
    try {
      const result = await fetchTranslation({
        chunk_id: s.chunk_id,
        text: s.text,
        excerpt: excerpt || undefined,
        quote: (excerpt && quote) || undefined,
      });
      shown = true;
      showText(result);
    } catch (err) {
      showText(null);
      status.textContent = err.message || t('common.translateError');
    } finally {
      busy = false;
      render();
    }
  }

  btn.addEventListener('click', () => {
    if (busy) return undefined;
    if (!shown) return translate();
    shown = false;
    showText(null);
    render();
    return undefined;
  });

  track('cite_translate', logIdOf(document)); // einmal je Karte, auch bei Fehler
  translate();
  return box;
}
