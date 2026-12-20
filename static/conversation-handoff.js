// Nutzerwunsch (2026-08-30): Konversations-Übergabe vom Embed-Widget (siehe
// embed.html: #embed-expand-button) sowie vom bestehenden "Quelle
// ansehen/bearbeiten"-Link (question.js: appendViewSourceLink/
// appendEditSourceLink) in einen neu geöffneten Tab - sessionStorage ist
// pro Tab und zusätzlich pro Top-Level-Browsing-Context partitioniert, ein
// neuer Tab bekäme also so oder so leeren Storage, selbst same-origin
// (siehe app/conversation_handoff.py für die Server-Gegenstelle). Eigenes,
// von question.js UND import.js gemeinsam genutztes Modul, damit der
// sessionStorage-Schlüssel nur an einer Stelle definiert ist.
export const CONVERSATION_STORAGE_KEY = 'conversationHistory';
// Kennung der Konversation fürs Fragen-Log (conversation_id, siehe
// question.js); sessionStorage ist nur die Kopie der Modul-Variable dort.
export const CONVERSATION_ID_STORAGE_KEY = 'conversationId';

// Idee 2070893d: Grenzen wie auf dem Server (app/main.py), das Byte-Limit hier
// bewusst darunter (Server 900.000), damit Default-Felder Marge haben.
const CONVERSATION_HANDOFF_MAX_TURNS = 100;
const CONVERSATION_HANDOFF_MAX_BYTES = 800000;

// Älteste Turns entfernen, bis Turn-Zahl und Body-Größe passen - sonst
// lehnt der Server lange Konversationen mit 400 ab und der neue Tab bleibt leer.
function trimHandoffBody(history, conversationId) {
  let turns = history.slice(-CONVERSATION_HANDOFF_MAX_TURNS);
  const build = () => (conversationId ? { history: turns, conversation_id: conversationId } : { history: turns });
  while (turns.length > 1 && new Blob([JSON.stringify(build())]).size >= CONVERSATION_HANDOFF_MAX_BYTES) {
    turns = turns.slice(1);
  }
  return build();
}

// Audit 2678e2a0: Der Server nimmt Konversationen anonym an, ein fremder
// ?handoff=-Link könnte also erfundene Antworten als eigene zeigen. Übernommen
// wird deshalb nur ein Token, das ein offener Tab dieses Browsers erzeugt hat.
// Nachweis über BroadcastChannel (Links, auch mit noopener/Mittelklick) oder
// window.opener (Embed: dessen Speicher und Kanäle sind vom neuen Tab
// getrennt). Bewusst nichts in localStorage (§ 25 TDDDG).
const HANDOFF_CHANNEL = 'conversation-handoff';
const OWN_TOKEN_TIMEOUT_MS = 1000;
let ownTokens = null;

function rememberToken(token) {
  if (!ownTokens) {
    ownTokens = [];
    globalThis.bcxHandoffTokens = ownTokens;
    if (typeof BroadcastChannel !== 'undefined') {
      const channel = new BroadcastChannel(HANDOFF_CHANNEL);
      channel.onmessage = ({ data }) => {
        if (data?.ask && ownTokens.includes(data.ask)) channel.postMessage({ own: data.ask });
      };
    }
  }
  ownTokens.push(token);
}

async function isOwnToken(token) {
  try {
    if (window.opener?.bcxHandoffTokens?.includes(token)) return true;
  } catch (err) {
    // opener ist eine fremde Seite - dann zählt nur der Kanal.
  }
  if (typeof BroadcastChannel === 'undefined') return false;
  const channel = new BroadcastChannel(HANDOFF_CHANNEL);
  return new Promise((resolve) => {
    const finish = (own) => {
      clearTimeout(timer);
      channel.close();
      resolve(own);
    };
    const timer = setTimeout(() => finish(false), OWN_TOKEN_TIMEOUT_MS);
    channel.onmessage = ({ data }) => {
      if (data?.own === token) finish(true);
    };
    channel.postMessage({ ask: token });
  });
}

// Holt ein kurzlebiges Einmal-Token für die übergebene Konversation - null
// bei leerer Historie oder fehlgeschlagenem Request (Aufrufer entscheidet
// selbst über den Fallback, z.B. trotzdem ohne Token navigieren).
export async function createConversationHandoffToken(history, conversationId = null) {
  if (!history || history.length === 0) return null;
  try {
    const res = await fetch('/api/conversation-handoff', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(trimHandoffBody(history, conversationId)),
    });
    if (!res.ok) return null;
    const data = await res.json();
    if (data.token) rememberToken(data.token);
    return data.token || null;
  } catch (err) {
    return null;
  }
}

// Liest ein ?handoff=-Token aus der aktuellen URL und entfernt NUR dieses
// eine Token wieder aus der Adresszeile (Muster wie auth.js beim ?auth=-
// Parameter) - andere, gleichzeitig vorhandene Parameter (z.B. ?edit=<id>
// beim "Quelle bearbeiten"-Link, siehe question.js:appendEditSourceLink)
// bleiben dabei erhalten. Bug (2026-08-31, per Screenshot gemeldet): eine
// frühere Fassung hat hier pauschal die gesamte Query-Zeile
// (window.location.pathname ohne Suffix) ersetzt - dadurch verschwand z.B.
// ?edit=<id> beim "Quelle bearbeiten"-Klick aus der Konversationsansicht,
// noch bevor import.js es weiter unten lesen konnte (deepLinkEditId blieb
// dadurch immer leer). Liefert null, wenn kein Token vorhanden war oder der
// Abruf fehlschlägt (z.B. abgelaufen/bereits verwendet). Sonst {history,
// conversationId} - conversationId ist null, wenn das Token keine trug.
export async function consumeConversationHandoffToken() {
  const params = new URLSearchParams(window.location.search);
  const token = params.get('handoff');
  if (!token) return null;
  params.delete('handoff');
  const query = params.toString();
  history.replaceState(null, '', window.location.pathname + (query ? `?${query}` : ''));
  if (!(await isOwnToken(token))) return null;
  try {
    const res = await fetch(`/api/conversation-handoff/${encodeURIComponent(token)}`);
    if (!res.ok) return null;
    const data = await res.json();
    if (!Array.isArray(data.history)) return null;
    return { history: data.history, conversationId: data.conversation_id || null };
  } catch (err) {
    return null;
  }
}
