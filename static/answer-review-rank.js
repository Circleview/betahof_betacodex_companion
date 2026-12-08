// Reine Rang-Logik der Antwort-Prüfung (ohne DOM, per node --test prüfbar -
// siehe tests/answer-review-rank.test.mjs). answer-review.js rendert nur,
// was hier berechnet wird.
//
// Zustand: { ranks: {1: 0..3, 2: .., 3: ..}, bad: {1: bool, 2: bool, 3: bool} }
// Schlüssel = Slot (Position der Antwort auf der Seite), Rang 0 = nicht vergeben.
// n = Anzahl Antworten nicht im Mülleimer; gültige Ränge sind 1..n.

export const SLOTS = [1, 2, 3];

export const emptyState = () => ({
  ranks: { 1: 0, 2: 0, 3: 0 },
  bad: { 1: false, 2: false, 3: false },
});

const activeSlots = (s) => SLOTS.filter((x) => !s.bad[x]);

// Antwort aus PUT/GET-Form: ranks {"1": 2, ...} (nur vergebene), bad [3].
export function fromPayload({ ranks = {}, bad = [] } = {}) {
  const s = emptyState();
  for (const slot of SLOTS) s.ranks[slot] = ranks[slot] || 0;
  for (const slot of bad) s.bad[slot] = true;
  return s;
}

export function toPayload(s) {
  const ranks = {};
  for (const slot of SLOTS) if (s.ranks[slot] > 0) ranks[slot] = s.ranks[slot];
  return { ranks, bad: SLOTS.filter((x) => s.bad[x]) };
}

// Rang v für Slot setzen; gleicher Rang nochmal = freigeben. Gesperrte Fälle
// (Mülleimer, Rang > n, bei anderer Antwort vergeben) ändern nichts.
export function pick(s, slot, rank) {
  if (s.bad[slot] || rank < 1 || rank > activeSlots(s).length) return s;
  if (s.ranks[slot] === rank) return { ...s, ranks: { ...s.ranks, [slot]: 0 } };
  if (SLOTS.some((o) => o !== slot && s.ranks[o] === rank)) return s;
  return { ...s, ranks: { ...s.ranks, [slot]: rank } };
}

// Mülleimer umschalten. In den Mülleimer: Rang weg, übrige Ränge rücken auf
// 1..n zusammen (Reihenfolge bleibt). Die letzte Antwort bleibt im Ranking.
export function toggleBad(s, slot) {
  if (s.bad[slot]) {
    return { ranks: { ...s.ranks, [slot]: 0 }, bad: { ...s.bad, [slot]: false } };
  }
  if (activeSlots(s).length === 1) return s;
  const bad = { ...s.bad, [slot]: true };
  const ranks = { ...s.ranks, [slot]: 0 };
  SLOTS.filter((x) => !bad[x] && ranks[x] > 0)
    .sort((a, b) => ranks[a] - ranks[b])
    .forEach((x, i) => { ranks[x] = i + 1; });
  return { ranks, bad };
}

export function isComplete(s) {
  return activeSlots(s).every((x) => s.ranks[x] > 0);
}

// Anzeige je Slot. ranks: Rangknöpfe von 3 nach 1 (nur v <= n), status:
// 'on' (gewählt) | 'taken' (bei anderer vergeben) | 'locked' (Antwort im
// Mülleimer) | 'free'. disabled = Klick wirkungslos.
export function slotView(s, slot) {
  const bad = s.bad[slot];
  const n = activeSlots(s).length;
  const ranks = [3, 2, 1].filter((v) => v <= n).map((rank) => {
    const on = s.ranks[slot] === rank;
    const taken = !on && SLOTS.some((o) => o !== slot && s.ranks[o] === rank);
    const status = bad ? 'locked' : on ? 'on' : taken ? 'taken' : 'free';
    return { rank, status, disabled: status === 'locked' || status === 'taken' };
  });
  return { bad, rank: s.ranks[slot], ranks, badLocked: !bad && n === 1 };
}
