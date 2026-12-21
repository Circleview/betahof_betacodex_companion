// Reine Gruppierungslogik des Fragen-Logs (ohne DOM, damit per node --test
// prüfbar - siehe tests/question-log-blocks.test.mjs). question-log.js
// rendert nur noch, was hier berechnet wird.
//
// Ein Block ist ein ganzer Chat: Schlüssel conversation_id, Einträge ohne ID
// (Altbestand, Kreativ, MCP, Feedback ohne ID) sind Einzelblöcke. Blockstart
// = frühester Zeitstempel des GANZEN Chats (ungefiltert), damit parallele
// Chats sich nie mischen und Filter die Reihenfolge nicht verschieben.

export const shortId = (cid) => cid.slice(0, 4);

// Stabile Blockfarbe aus der ID: 12 Farbtöne in 30°-Schritten.
export function conversationColor(cid) {
  let hash = 0;
  for (const ch of cid) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
  return `hsl(${(hash % 12) * 30} 65% 45%)`;
}

// entries: Liste aus /api/question-log; activeTypes: Set aktiver event_types;
// activeCid: nur diesen Chat zeigen (oder null); expert (Idee be8e40ba): null = alle, sonst 2/1/0 =
// nur Chats, deren erster Eintrag diese Zahl vollständiger Expertenbewertungen trägt (geprüft am ganzen Chat, vor dem Typfilter).
// Ergebnis: Blöcke absteigend nach Start, je { key, conversationId, color,
// start, items: [{ entry, k, n }] } mit Einträgen aufsteigend; k/n zählt über
// den ganzen Chat, leere Blöcke (nach Typ-Filter) fehlen.
export function buildBlocks(entries, activeTypes, activeCid, expert = null) {
  const groups = new Map();
  entries.forEach((entry, index) => {
    const cid = entry.conversation_id || null;
    const key = cid || `entry:${entry.id}`;
    if (!groups.has(key)) groups.set(key, { key, conversationId: cid, all: [] });
    groups.get(key).all.push({ entry, index, time: Date.parse(entry.timestamp) });
  });
  const blocks = [];
  groups.forEach((g) => {
    if (activeCid && g.conversationId !== activeCid) return;
    if (expert !== null && !g.all.some(({ entry }) => entry.expert_done === expert)) return;
    g.all.sort((a, b) => a.time - b.time || b.index - a.index);
    const n = g.all.length;
    const items = g.all
      .map(({ entry }, i) => ({ entry, k: i + 1, n }))
      .filter(({ entry }) => entry.event_types.some((et) => activeTypes.has(et)));
    if (!items.length) return;
    blocks.push({
      key: g.key,
      conversationId: g.conversationId,
      color: g.conversationId ? conversationColor(g.conversationId) : null,
      start: g.all[0].time,
      items,
    });
  });
  return blocks.sort((a, b) => b.start - a.start);
}

// Paging zählt Blöcke, nie Einträge: kein Block wird zerschnitten.
export const pageBlocks = (blocks, visibleCount) => blocks.slice(0, visibleCount);

// Idee bcf23cb8/6293338a: Zeilen für alle Varianten außer der ausgespielten (entry.variant, fehlend = A). Reine Daten;
// Text, Status und Modell setzt question-log.js per textContent ein.
const servedKey = (entry) => (entry.variant || 'A').toLowerCase();

function variantRow(key, text, meta) {
  return {
    key,
    text: text || '',
    status: (meta && meta.status) || 'ok',
    model: (meta && meta.model) || '',
    costEur: meta && meta.cost_eur != null ? meta.cost_eur : null,
  };
}

export function variantRows(entry) {
  const texts = entry.variants || {};
  const meta = entry.variant_meta || {};
  const served = servedKey(entry);
  return ['a', 'b', 'c']
    .filter((key) => key !== served)
    .filter((key) => texts[key] || meta[key])
    .map((key) => variantRow(key, texts[key], meta[key]));
}

// Angaben zur ausgespielten Antwort (Modell, Kosten, Status); null ohne Meta (Altbestand, Schalter aus).
export function servedRow(entry) {
  const key = servedKey(entry);
  const meta = (entry.variant_meta || {})[key];
  return meta ? variantRow(key, '', meta) : null;
}

// Aufklappbar, wenn es eine Antwort gibt oder nur Varianten-Meta (z. B. Chat-Antwort fehlt).
export const hasDetails = (entry) => Boolean(entry.has_answer || Object.keys(entry.variant_meta || {}).length);

// Solange B oder C läuft oder wartet, wird die Antwort nicht zwischengespeichert.
export const rowsSettled = (rows) => rows.every((r) => r.status !== 'running' && r.status !== 'waiting');
