// Idee dce2e57f: reine Hilfen der Variantenseite (ohne DOM, ohne Importe),
// damit tests/varianten.test.mjs sie unter Node prüfen kann. Alles, was aus
// Modellantworten oder fremden Seiten kommt, wird hier erst nach Prüfung
// zu Markup; der Rest bleibt Text (textContent).

// Nur http(s) wird zu einem Link; alles andere (javascript:, data:, ...) nicht.
export function safeHref(url) {
  try {
    const u = new URL(url);
    return u.protocol === 'https:' || u.protocol === 'http:' ? u.href : null;
  } catch (err) {
    return null;
  }
}

// Bild-Quellen: https oder ein Bild der eigenen Quellenverwaltung bzw. des
// Bild-Proxys; kein "//" (protokollrelativ), kein "..".
export function safeImageSrc(src) {
  if (typeof src !== 'string') return null;
  if (/^https:\/\/[^\s]+$/.test(src)) return src;
  if (/^\/api\/(sources\/[^\s?#]+|varianten\/bild\?[^\s]+)$/.test(src) && !src.includes('..')) return src;
  return null;
}

const MARKER_RE = /\[bild:(\d{1,2})\.(\d{1,2})\]/;
const ALL_MARKERS_RE = /\s*\[bild:\d{1,2}\.\d{1,2}\]/g;

// Teilt den Antworttext hinter dem Absatz mit dem ersten gültigen Marker
// [bild:n.m] (n = Ausschnitt wie [n], m = Bild der Quelle n). Ungültige oder
// weitere Marker verschwinden. image ist null, wenn nichts Gültiges gefunden wurde.
export function splitAtImageMarker(text, sources) {
  let image = null;
  let before = text;
  let after = '';
  const match = MARKER_RE.exec(text);
  if (match) {
    const source = (sources || [])[parseInt(match[1], 10) - 1];
    const raw = source && Array.isArray(source.images) ? source.images[parseInt(match[2], 10) - 1] : null;
    const src = raw && safeImageSrc(raw.src);
    if (src) {
      image = { src, alt: raw.alt || '', title: source.title || '' };
      const end = text.indexOf('\n\n', match.index);
      before = end === -1 ? text : text.slice(0, end);
      after = end === -1 ? '' : text.slice(end);
    }
  }
  return { before: before.replace(ALL_MARKERS_RE, ''), image, after: after.replace(ALL_MARKERS_RE, '') };
}

// Markdown (HTML wird vorher maskiert, siehe markdown.js) plus Beleg-Nummern [n]
// als eigene Spans.
export function answerHtml(text, renderMarkdown) {
  // Nur Text außerhalb von Tags (sonst träfe es z. B. href="...[1]...").
  return renderMarkdown(text)
    .split(/(<[^>]*>)/)
    .map((part, i) => (i % 2 ? part : part.replace(/\[(\d{1,2})\]/g, '<span class="vr-cite">[$1]</span>')))
    .join('');
}

export function formatCost(eur, incomplete, lang) {
  if (eur == null) return lang === 'en' ? 'unknown' : 'unbekannt'; // Idee c17c5b0f: unbekannt ist nicht 0
  const text = new Intl.NumberFormat(lang === 'en' ? 'en-GB' : 'de-DE', {
    minimumFractionDigits: 4,
    maximumFractionDigits: 4,
  }).format(eur || 0);
  return `${incomplete ? '≥ ' : ''}${text} €`;
}

// Summe über mehrere Spalten: unbekannte Kosten (null/undefined) sind nie 0 - ist ein Teil
// unbekannt, steht "≥" vor der Summe, ist alles unbekannt, steht "unbekannt".
export function formatTotalCost(costs, incomplete, lang) {
  const known = costs.filter((c) => c != null);
  if (costs.length && !known.length) return formatCost(null, false, lang);
  return formatCost(known.reduce((a, b) => a + b, 0), incomplete || known.length < costs.length, lang);
}

// Laufzähler: eine neue Frage macht alle noch laufenden Antworten der alten ungültig.
export function createRunGuard() {
  let current = 0;
  return { next: () => ++current, isCurrent: (id) => id === current };
}

// Wie im Kreativmodus (static/creative.js): Cmd+Enter (Mac), Strg+Enter oder
// Umschalt+Enter sendet; Enter allein bleibt Zeilenumbruch, IME nie.
// fieldOnly (Bearbeiten-Feld, Idee 9f8e4d27): nur Cmd/Strg+Enter, Shift+Enter bleibt Zeilenumbruch, Wiederholung zählt nicht.
export function isSubmitShortcut(e, fieldOnly = false) {
  if (e.key !== 'Enter' || e.isComposing) return false;
  return fieldOnly ? Boolean(e.metaKey || e.ctrlKey) && !e.shiftKey && !e.repeat : Boolean(e.shiftKey || e.metaKey || e.ctrlKey);
}

// Idee 9f755652: Zeilen-Diff (längste gemeinsame Teilfolge) für den Vorschlag der Anweisung.
// Liefert [{type: 'same' | 'del' | 'add', text}]; alt = same + del, neu = same + add. Nur Rohtext.
// Texte sind höchstens 20000 Zeichen: das Tabellenfeld bleibt klein.
export function lineDiff(oldText, newText) {
  const a = oldText === '' ? [] : String(oldText).split('\n');
  const b = newText === '' ? [] : String(newText).split('\n');
  const w = b.length + 1;
  const lcs = new Uint32Array((a.length + 1) * w);
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      lcs[i * w + j] = a[i] === b[j] ? lcs[(i + 1) * w + j + 1] + 1 : Math.max(lcs[(i + 1) * w + j], lcs[i * w + j + 1]);
    }
  }
  const ops = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      ops.push({ type: 'same', text: a[i++] });
      j++;
    } else if (i < a.length && (j === b.length || lcs[(i + 1) * w + j] >= lcs[i * w + j + 1])) {
      ops.push({ type: 'del', text: a[i++] });
    } else {
      ops.push({ type: 'add', text: b[j++] });
    }
  }
  return ops;
}

// Idee 9f755652: DOM-Knoten bauen (Text immer per textContent); eine Quelle für Seite und Feintuning.
export function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

// Antworttext als Markdown in einem Element (Gegenprobe); renderMarkdown maskiert HTML zuerst.
export function markdownEl(className, text, renderMarkdown) {
  const node = el('div', className);
  node.innerHTML = renderMarkdown(text || '');
  return node;
}

// Vorschlag der Anweisung: was darf übernommen werden, welche Feedbacks bleiben offen.
// Ohne implemented_ids/missing_ids (ältere Antwort) gelten alle gesendeten Feedbacks als umgesetzt.
export function proposalState(proposal) {
  const reasons = proposal.rule_errors || [];
  const adoptIds = proposal.implemented_ids || proposal.feedback_ids || [];
  return { adoptIds, missingIds: proposal.missing_ids || [], reasons };
}

// Kostenhinweis der Gegenprobe: für A gibt es keine Zahl in den Kostendaten, B und C nennen die Obergrenze je Lauf.
export function recheckHintKey(variant) {
  return variant === 'a' ? 'varianten.fbRecheckCostA' : 'varianten.fbRecheckCostBC';
}

// Idee 9f8e4d27: Vorschlag bearbeiten. opus = Originaltext des Modells (gesetzt beim ersten Bearbeiten).
// Übernehmbar? Leer/zu lang sperrt immer; Server-Regelfehler gelten nur für den unveränderten Opus-Text
// (der Server prüft beim Übernehmen erneut und liefert 422 mit Grund).
export function editState(pr, maxLen) {
  const edited = pr.opus !== undefined && pr.prompt !== pr.opus;
  const length = [...pr.prompt].length; // Codepunkte wie len() im Server
  const problems = [];
  if (!pr.prompt.trim()) problems.push('empty');
  else if (length > maxLen) problems.push('tooLong');
  const reasons = edited ? [] : proposalState(pr).reasons;
  return { edited, adoptable: !problems.length && !reasons.length, reasons, problems, length };
}

// Nur noch offene Feedbacks senden (zwischen Vorschlag und Übernehmen können welche gelöscht/erledigt werden).
export const openAdoptIds = (ids, openIds) => ids.filter((id) => openIds.includes(id));

// Idee 643cc250: nur lange Fragen bekommen einen Kurztitel; Grenze wie REVIEW_TITLE_MIN_CHARS (app/routes_pflege.py, andere Prozessseite).
export const TITLE_MIN_CHARS = 140;
export const needsTitle = (question) => question.length > TITLE_MIN_CHARS;
