// Bewusst ohne DOM-Umweg (document.createElement) implementiert - dadurch
// bleibt renderMarkdown vollständig DOM-frei und über das Node-Testmuster
// testbar (siehe tests/test_frontend_js.py), statt nur manuell im Browser
// verifizierbar zu sein.
function escapeHtml(value) {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

// Codeblock ```…``` (Zeichnung aus Textzeichen, Code): feste Zeichenbreite, Leerzeichen und Umbrüche bleiben.
// Ein noch offener Block (Stream) reicht bis zum Textende.
const FENCE_RE = /^[ \t]*```[^\n`]*\n([\s\S]*?)(?:(?<=\n)[ \t]*```[ \t]*$|(?![\s\S]))/gm;

// Vom Modell gezeichnetes SVG: nur als <img> (dort laufen keine Skripte, nichts wird nachgeladen), nie als Markup.
// Der Link-Filter des Backends leert die xmlns-Adressen; ohne sie zeigt der Browser kein Bild.
function svgFigure(code) {
  const match = code.match(/^\s*(?:<\?xml[^>]*\?>\s*)?(<svg[\s>][\s\S]*<\/svg>)\s*$/);
  if (!match) return null;
  const svg = match[1]
    .replace(/\s+xmlns(?::xlink)?=(?:""|'')/g, '')
    .replace(/^<svg(?![^>]*\sxmlns=)/, '<svg xmlns="http://www.w3.org/2000/svg"')
    .replace(/^<svg(?![^>]*\sxmlns:xlink=)/, '<svg xmlns:xlink="http://www.w3.org/1999/xlink"');
  const alt = svg.replace(/<!--[\s\S]*?-->|<style[\s\S]*?<\/style>|<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 300);
  return `<figure class="md-svg"><img src="data:image/svg+xml,${encodeURIComponent(svg)}" alt="${escapeHtml(alt)}"></figure>`;
}

function renderCodeBlock(code) {
  return svgFigure(code) || `<pre class="md-code" tabindex="0">${escapeHtml(code.replace(/\s+$/, ''))}</pre>`;
}

// Tabelle: Kopfzeile, Trennzeile |---|---|, danach alle Zeilen mit "|".
const TABLE_RE = /^[^\n|]*\|[^\n]*\n(?=[^\n]*\|)[ \t]*(?:\|[ \t]*)?:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*(?:\|[ \t]*)?(?:\n[^\n|]*\|[^\n]*)*$/gm;
const QUOTE_RE = /^[ \t]*>[^\n]*(?:\n[ \t]*>[^\n]*)*$/gm;

const tableCells = (line) =>
  line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '').split(/(?<!\\)\|/).map((cell) => cell.trim().replace(/\\\|/g, '|'));

function renderTable(block, opts) {
  const lines = block.split('\n');
  const head = tableCells(lines[0]);
  const row = (cells, tag) =>
    `<tr>${head.map((_, i) => `<${tag}>${renderProse(cells[i] || '', opts).slice(3, -4)}</${tag}>`).join('')}</tr>`; // ohne <p>…</p>
  const body = lines.slice(2).map((line) => row(tableCells(line), 'td')).join('');
  return `<div class="md-table" tabindex="0"><table><thead>${row(head, 'th')}</thead><tbody>${body}</tbody></table></div>`;
}

const renderQuote = (block, opts) =>
  `<blockquote class="md-quote">${renderProse(block.replace(/^[ \t]*(?:>[ \t]?)+/gm, '').trim(), opts)}</blockquote>`;

// Zerlegt text an den Treffern von re: Treffer an onMatch, Rest an onRest. Ohne Treffer bleibt der Text unangetastet.
function splitBlocks(text, re, onMatch, onRest) {
  const out = [];
  let last = 0;
  const rest = (part) => part.trim() && out.push(onRest(part.trim()));
  for (const match of text.matchAll(re)) {
    rest(text.slice(last, match.index));
    out.push(onMatch(match));
    last = match.index + match[0].length;
  }
  if (!last) return onRest(text);
  rest(text.slice(last));
  return out.join('');
}

export function renderMarkdown(text, opts = {}) {
  const prose = (part) => renderProse(part, opts);
  const quotes = (part) => splitBlocks(part, QUOTE_RE, (m) => renderQuote(m[0], opts), prose);
  const tables = (part) => splitBlocks(part, TABLE_RE, (m) => renderTable(m[0], opts), quotes);
  return splitBlocks(text, FENCE_RE, (m) => renderCodeBlock(m[1]), tables);
}

function renderProse(text, { external = true, links = true } = {}) {
  let html = escapeHtml(text);
  // Nutzerwunsch (2026-08-28): der Konversationsmodus verweist bei
  // Generierungsanfragen per Markdown-Link auf den Kreativ-Modus (siehe
  // llm.CREATIVE_LINK_PLACEHOLDER/app/main.py) - bislang unterstützte
  // renderMarkdown keine Links. Nur http(s)- und interne (mit "/"
  // beginnende) Ziele erlaubt, gegen zufällige/eingeschleuste andere
  // Protokoll-Handler (z.B. javascript:) in KI-generiertem Freitext.
  // external:false (Chat-Antwort, Prompt-Injection-Schutz): fremde Links nur als Text.
  // "Relativ" = "/" gefolgt von weder "/" noch "\" (sonst fremder Host).
  // external:false: jedes nicht erlaubte Ziel (auch //host, /\host, javascript:) wird zum Linktext.
  html = html.replace(/\[([^[\]]+)\]\(((?:[^\s()]|\([^\s()]*\))+)\)/g, (all, label, url) => {
    if (!links) return label; // Fragen-Log: kein Link aus dem Antworttext, auch kein interner
    if (url[0] === "/" && !/^\/[\/\\]/.test(url)) return `<a href="${url}">${label}</a>`;
    if (/^https?:\/\//.test(url) && external) return `<a href="${url}">${label}</a>`;
    return external ? all : label;
  });
  // Nutzerwunsch (2026-09-11): Überschriften dürfen nicht als klickbarer,
  // rot eingefärbter Schlagwort-Link (siehe question.js: makeTermsClickable,
  // .term-followup) enden. Schreibt das Modell eine Überschrift zusätzlich
  // fett ("## **Titel**"), erzeugte die alte Reihenfolge (erst **fett**,
  // dann Überschrift) ein VERSCHACHTELTES <strong> ohne .md-heading-Klasse
  // um den Titeltext - genau das matchte makeTermsClickable. Überschriften
  // laufen deshalb jetzt VOR der Fett-/Kursiv-Ersetzung, mit **/* im
  // erfassten Titeltext entfernt statt in verschachteltes Markup verwandelt.
  const stripEmphasisMarkers = (line) =>
    line.replace(/\*\*(.+?)\*\*/g, '$1').replace(/(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)/g, '$1');
  html = html.replace(/^### (.+)$/gm, (_, t) => `<strong class="md-heading">${stripEmphasisMarkers(t)}</strong>`);
  html = html.replace(/^## (.+)$/gm, (_, t) => `<strong class="md-heading">${stripEmphasisMarkers(t)}</strong>`);
  html = html.replace(/^# (.+)$/gm, (_, t) => `<strong class="md-heading">${stripEmphasisMarkers(t)}</strong>`);
  // Nutzerwunsch (2026-11-15): Beta-Kodex/BetaCodex nie fett (sonst ein
  // nutzloser Klick-Begriff); das Modell hält die Prompt-Regel nicht ein.
  html = html.replace(/\*\*(beta-?[kc]odex)\*\*/gi, '$1');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)/g, '<em>$1</em>');
  html = html.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  html = html.replace(/^([ \t]*)[-*] (.+)$/gm, (_, indent, item) => `${'&nbsp;'.repeat(Math.min(indent.length, 8) * 2)}&bull;&nbsp;${item}`);
  html = html.replace(/\n{2,}/g, '</p><p>');
  html = html.replace(/\n/g, '<br>');
  return `<p>${html}</p>`;
}

// Fehlerhaftes SVG (kein gültiges XML): statt eines kaputten Bildes den Code zeigen.
// error-Ereignisse steigen nicht auf, darum in der Capture-Phase; inline onerror verbietet die CSP.
if (typeof document !== 'undefined') {
  document.addEventListener?.('error', ({ target }) => {
    const figure = target?.closest?.('.md-svg');
    if (!figure) return;
    const pre = document.createElement('pre');
    pre.className = 'md-code';
    pre.tabIndex = 0;
    pre.textContent = decodeURIComponent(target.src.replace(/^[^,]*,/, ''));
    figure.replaceWith(pre);
  }, true);
}
