import { getLang, t } from '/i18n.js';

export const MAGIC_ICON =
  '<svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" stroke="none">' +
  '<path d="M12 2l1.8 5.2L19 9l-5.2 1.8L12 16l-1.8-5.2L5 9l5.2-1.8L12 2z"></path>' +
  '<path d="M19 13l.9 2.1L22 16l-2.1.9L19 19l-.9-2.1L16 16l2.1-.9L19 13z"></path>' +
  "</svg>";

// Gemeinsame Quellen-Sprachlogik für question.js (Chat) und creative.js
// (Kreativmodus) - bewusst eigenes Modul: question.js hat Top-Level-Code und
// darf nicht von creative.js importiert werden. Wirkt nur in der EN-UI und
// nur bei Quellen mit erkannter, nicht-englischer Textsprache (text_lang);
// ohne text_lang (noch nicht klassifiziert, Web-Fallback) bleibt alles wie
// bisher.

// Nur http(s)-URLs werden verlinkt (verhindert javascript:-Links aus
// manipulierten Quellendaten, z.B. über den anonymen Handoff).
export function safeHttpUrl(value) {
  if (!value) return null;
  try {
    const u = new URL(value);
    return u.protocol === 'https:' || u.protocol === 'http:' ? u.href : null;
  } catch {
    return null;
  }
}

const LANG_CODE = /^[a-z]{2,3}$/;
// Google Translate übersetzt nur HTML-Seiten, keine Dateien/Streams/Login-Seiten.
const UNTRANSLATABLE_PATH = /\.(pdf|mp3|m4a|wav|ogg|oga|opus|aac|flac|mp4|m4v|mov|webm|avi|mkv)$/i;
const UNTRANSLATABLE_HOSTS = ['youtube.com', 'youtu.be', 'linkedin.com'];

export function isForeignText(s) {
  return getLang() === 'en' && LANG_CODE.test(s.text_lang || '') && s.text_lang !== 'en';
}

// Ziel für die Maschinenübersetzung oder null, wenn die Quelle nicht
// übersetzbar ist (geschützt, Audio-Link, kein http(s), defekter Link, Datei/Video/Login-Seite).
function translateHref(s) {
  if (s.restricted || s.listen_url || s.url_reachable === false) return null;
  const url = safeHttpUrl(s.url);
  if (!url) return null;
  const { hostname, pathname } = new URL(url);
  if (UNTRANSLATABLE_PATH.test(pathname)) return null;
  if (hostname.includes('podigee')) return null;
  if (UNTRANSLATABLE_HOSTS.some((h) => hostname === h || hostname.endsWith(`.${h}`))) return null;
  return `https://translate.google.com/translate?sl=${encodeURIComponent(s.text_lang)}&tl=en&u=${encodeURIComponent(url)}`;
}

export function displayTitle(s) {
  return isForeignText(s) && s.title_en ? s.title_en : s.title;
}

// Text für die Browser-Suche (Strg+F): sichtbarer Titel, der Originaltitel bleibt zusätzlich findbar.
export function findableTitle(s) {
  const shown = displayTitle(s);
  return shown === s.title ? s.title : `${shown} ${s.title}`;
}

// Link-Ziel einer Quelle: Maschinenübersetzung (nur EN-UI, fremdsprachig,
// übersetzbar), sonst wie bisher listen_url vor url (defekter Link: keiner).
export function citationHref(s) {
  if (isForeignText(s)) {
    const translated = translateHref(s);
    if (translated) return translated;
  }
  return safeHttpUrl(s.url_reachable === false ? null : s.listen_url || s.url);
}

// Sprachname in der UI-Sprache (z. B. "German"); unbekannter Code: der Code selbst.
export function languageName(code) {
  try {
    return new Intl.DisplayNames([getLang()], { type: 'language' }).of(code) || code;
  } catch {
    return code;
  }
}

// Links einer Quelle für Karte, Liste, Lese-Ansicht, Quellenseite und Kreativmodus (Nutzerwunsch 2026-12-19):
// fremdsprachig und per Google übersetzbar = zwei Links (Original, Google Translate), sonst einer
// (immer zuerst das Original; DE-UI, englische Quelle, PDF/Audio/Video/LinkedIn), defekter Link = keiner.
export function sourceLinks(s) {
  const original = safeHttpUrl(s.url_reachable === false ? null : s.listen_url || s.url);
  if (!original) return [];
  if (!isForeignText(s)) return [{ href: original, label: t('common.openSource') }];
  const label = t('common.openOriginalLang', { lang: languageName(s.text_lang) });
  const translated = translateHref(s);
  return translated
    ? [{ href: original, label }, { href: translated, label: t('common.translateWithGoogle') }]
    : [{ href: original, label }];
}

// <a>-Elemente zu sourceLinks(s). labeled: bei zwei Links mit sichtbarem Text (Symbol optional),
// sonst nur Symbol mit Tooltip.
export function buildSourceLinkEls(s, { iconHtml = '', className = 'external-link', labeled = false } = {}) {
  const links = sourceLinks(s);
  return links.map(({ href, label }) => {
    const a = document.createElement('a');
    a.href = href;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.className = className;
    a.title = label;
    if (labeled && links.length > 1) {
      a.classList.add('source-link-labeled');
      a.innerHTML = iconHtml;
      a.append(label);
    } else {
      a.setAttribute('aria-label', label);
      a.innerHTML = iconHtml;
    }
    return a;
  });
}

// KI-Übersetzung des Ausschnitts ist grundsätzlich möglich (Server prüft zusätzlich):
// fremdsprachig, Chunk vorhanden, nicht geschützt, kein Web-Treffer.
export function canTranslateChunk(s) {
  return isForeignText(s) && Boolean(s.chunk_id) && !s.restricted && !s.is_web_fallback;
}

// EN-UI + fremdsprachig + weder Google-Link noch KI-Übersetzung möglich: Quelle wird
// nicht angezeigt (nur Anzeige, das Backend nutzt sie weiter für die Antwort).
export function isHiddenForLang(s) {
  return isForeignText(s) && !translateHref(s) && !canTranslateChunk(s);
}

// Kleines Label "translated" neben übersetzten Titeln (nur EN-UI).
export function translatedBadge(s) {
  if (!isForeignText(s)) return null;
  const badge = document.createElement('span');
  badge.className = 'source-translated-badge';
  badge.title = t('common.translatedTitleTooltip');
  // KI-Icon wie bei Zusammenfassungen: nicht bei von Hand gepflegtem Titel.
  if (s.title_en && s.title_en_ai_generated !== false) {
    const icon = document.createElement('span');
    icon.className = 'source-summary-icon';
    icon.innerHTML = MAGIC_ICON;
    badge.appendChild(icon);
  }
  badge.appendChild(document.createTextNode(t('common.translatedBadge')));
  return badge;
}
