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

export function renderMarkdown(text, { external = true, links = true } = {}) {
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
  html = html.replace(/^[-*] (.+)$/gm, '&bull;&nbsp;$1');
  html = html.replace(/\n{2,}/g, '</p><p>');
  html = html.replace(/\n/g, '<br>');
  return `<p>${html}</p>`;
}
