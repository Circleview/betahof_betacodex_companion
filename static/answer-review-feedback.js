// Idee f92ffd8c: Feedback-Text je Variante speichern. Reine Logik ohne DOM, damit sie sich mit node testen lässt.

export const FEEDBACK_MAX = 2000;

// Zählt Codepunkte wie Python len(str); ein maxlength-Attribut zählt UTF-16 und ließe Emojis zu früh abschneiden.
export function clipFeedback(text, max = FEEDBACK_MAX) {
  const chars = Array.from(text || '');
  return chars.length > max ? chars.slice(0, max).join('') : text || '';
}

// Diktat hängt an den vorhandenen Text an (creative.js ersetzt ihn). basis = Text beim Start der Aufnahme.
export function joinDictation(basis, live) {
  const head = (basis || '').trimEnd();
  const tail = (live || '').trim();
  return clipFeedback(head && tail ? `${head} ${tail}` : head || tail);
}

// Ein Saver je Eintrag (entry_id fest gebunden). send(slot, text) liefert ein Promise und wirft bei Fehler.
// Je Slot läuft höchstens ein PUT; wer währenddessen tippt, bekommt danach den neuesten Stand gesendet.
export function createFeedbackSaver({ send, initial = {}, debounceMs = 800, onStatus = () => {} }) {
  const SLOTS = [1, 2, 3];
  const UNKNOWN = Symbol('unknown');
  const latest = {};
  const confirmed = {};
  const timers = {};
  const running = {};
  let dead = false;
  SLOTS.forEach((s) => { latest[s] = confirmed[s] = initial[s] || ''; });
  const status = (slot, s) => { if (!dead) onStatus(slot, s); };
  const busy = (slot) => Boolean(running[slot]) && !running[slot].done;
  const dirty = (slot) => latest[slot] !== confirmed[slot];

  function drain(slot) {
    if (busy(slot)) return running[slot].p;
    const rec = { done: false };
    running[slot] = rec;
    rec.p = (async () => {
      try {
        while (dirty(slot)) {
          const sent = latest[slot];
          status(slot, 'saving');
          await send(slot, sent);
          confirmed[slot] = sent;
        }
        status(slot, 'saved');
        return true;
      } catch {
        confirmed[slot] = UNKNOWN; // Serverstand unbekannt: auch ein späteres Leeren muss gesendet werden
        status(slot, 'failed');
        return false;
      } finally {
        rec.done = true; // synchron mit dem Ende der Schleife: kein Fenster, in dem set() einen toten Lauf sieht
      }
    })();
    return rec.p;
  }

  function clearTimers() {
    SLOTS.forEach((s) => { clearTimeout(timers[s]); timers[s] = null; });
  }

  return {
    set(slot, text) {
      latest[slot] = text;
      clearTimeout(timers[slot]);
      if (!dirty(slot) && !busy(slot)) { status(slot, 'saved'); return; }
      status(slot, 'saving');
      timers[slot] = setTimeout(() => drain(slot), debounceMs);
    },
    // Sendet alles Offene sofort und wartet; true = alles bestätigt.
    async flush() {
      clearTimers();
      return (await Promise.all(SLOTS.map((s) => drain(s)))).every(Boolean);
    },
    // Für pagehide: sofort, ohne Warten (der PUT trägt immer keepalive). Läuft für einen Slot schon ein PUT, folgt der
    // neueste Stand erst nach dessen Antwort; ein paralleler PUT könnte den älteren überholen. Restrisiko beim Schließen.
    flushNow() {
      clearTimers();
      SLOTS.forEach((s) => { if (dirty(s)) drain(s); });
    },
    pending() { return SLOTS.some(dirty); },
    dispose() { dead = true; clearTimers(); },
  };
}
