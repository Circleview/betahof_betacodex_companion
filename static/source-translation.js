import { t, getLang } from '/i18n.js';
import { track, logIdOf } from '/source-tracking.js?v=ec21da55';
import { canTranslateChunk, languageName } from '/source-lang.js';

// Idee daea2459: KI-Übersetzung eines fremdsprachigen Quellen-Ausschnitts per Klick (nur EN-UI).
// Die Übersetzung lebt nur hier (Map je chunk_id), nie am Quellenobjekt: Speicher und Handoff bleiben frei davon.
const cache = new Map(); // chunk_id + Text -> Übersetzung (anderer Text = neue Anfrage)
const pending = new Map(); // gleicher Schlüssel -> Promise (Doppelklick = ein Aufruf)

function fetchTranslation(chunkId, text) {
  const key = `${chunkId}\n${text}`;
  if (cache.has(key)) return Promise.resolve(cache.get(key));
  if (!pending.has(key)) {
    // Der Server vergleicht den Text mit dem gespeicherten Chunk (409 bei Abweichung) und übersetzt nur diesen.
    pending.set(key, (async () => {
      const res = await fetch('/api/chunk-translation', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Lang': getLang() },
        body: JSON.stringify({ chunk_id: chunkId, text }),
      }).catch(() => {
        throw new Error(''); // Netzwerkfehler: Standardtext statt Browsermeldung
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '');
      cache.set(key, body.translation);
      return body.translation;
    })().finally(() => pending.delete(key)));
  }
  return pending.get(key);
}

// showText(text) zeigt die Übersetzung, showText(null) das Original samt Markierung.
// aiIcon() liefert das KI-Icon (wie bei Zusammenfassungen). Rückgabe: Element oder null (kein Knopf).
export function buildSourceTranslation(s, { showText, aiIcon }) {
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
  let counted = false;
  function render() {
    btn.disabled = busy;
    btn.textContent = t(busy ? 'common.translateLoading' : shown ? 'common.translateShowOriginal' : 'common.translateButton');
    btn.title = shown ? t('common.translateShowOriginalTitle') : '';
    note.hidden = !shown;
  }
  render();

  btn.addEventListener('click', async () => {
    if (busy) return;
    status.textContent = '';
    if (shown) {
      shown = false;
      showText(null);
      render();
      return;
    }
    if (!counted) {
      counted = true; // einmal je Karte, auch bei Fehler
      track('cite_translate', logIdOf(document));
    }
    busy = true;
    render();
    try {
      const translation = await fetchTranslation(s.chunk_id, s.text);
      shown = true;
      showText(translation);
    } catch (err) {
      status.textContent = err.message || t('common.translateError');
    } finally {
      busy = false;
      render();
    }
  });
  return box;
}
