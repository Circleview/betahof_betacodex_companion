const SUPPORTED_LANGS = ['de', 'en'];
const DEFAULT_LANG = 'en';

// Nutzerwunsch (2026-09-01): wechselt man aus dem Embed-Snippet über das
// "Vollständig öffnen"-Icon in den vollständigen Companion (siehe
// question.js: embedExpandButton), soll die dort im Embed gewählte Sprache
// mitgenommen werden, statt dass der neue Tab (eigener, ggf. durch
// Storage-Partitionierung sogar komplett getrennter localStorage/eigene
// navigator.language-basierte Erkennung) erneut selbst rät. Ein ?lang=-
// Parameter hat deshalb Vorrang vor dem gespeicherten/erratenen Stand -
// wird dabei übernommen (für diesen Tab + Query-Parameter entfernt, Muster wie
// conversation-handoff.js:consumeConversationHandoffToken - andere,
// gleichzeitig vorhandene Parameter wie ?handoff= bleiben unangetastet).
//
// Datenschutz (2026-12-18, § 25 TDDDG): dauerhaft (localStorage, langChoice)
// nur nach eigenem Klick auf den Umschalter; ?lang= und die automatische
// Umstellung gelten nur im Tab (sessionStorage). Steht so in beiden
// Datenschutzerklärungen, Abschnitt 4.
function storeTabLang(lang) {
  try {
    sessionStorage.setItem('lang', lang);
  } catch (err) {
    // z.B. voll durch einen langen Chatverlauf - gilt dann bis zum Neuladen.
  }
}

function detectLang() {
  // Früher lag hier auch die automatisch gesetzte Sprache, nicht von einer
  // eigenen Wahl zu unterscheiden - deshalb einmal löschen.
  localStorage.removeItem('lang');
  const params = new URLSearchParams(window.location.search);
  const fromUrl = params.get('lang');
  if (fromUrl && SUPPORTED_LANGS.includes(fromUrl)) {
    storeTabLang(fromUrl);
    params.delete('lang');
    const query = params.toString();
    history.replaceState(null, '', window.location.pathname + (query ? `?${query}` : ''));
    return fromUrl;
  }
  const stored = sessionStorage.getItem('lang') || localStorage.getItem('langChoice');
  if (stored && SUPPORTED_LANGS.includes(stored)) {
    return stored;
  }
  // Nutzerwunsch (Livegang-Vorbereitung, 2026-09-10): IMMER mit Englisch
  // starten (der Sprachumschalter bleibt bedienbar, siehe
  // renderLangSwitcher) - nicht mehr anhand von navigator.language raten.
  // Macht den zuvor embed.html-spezifischen Sonderfall hier überflüssig
  // (galt vorher nur dort, jetzt überall gleich).
  return DEFAULT_LANG;
}

let currentLang = detectLang();
let dict = {};

async function loadDict(lang) {
  const res = await fetch(`/i18n/${lang}.json`);
  if (!res.ok) throw new Error(`i18n ${lang}: ${res.status}`);
  return res.json();
}

export function t(key, vars = {}) {
  let str = dict[key] || key;
  for (const [k, v] of Object.entries(vars)) {
    str = str.replaceAll(`{${k}}`, v);
  }
  return str;
}

export function getLang() {
  return currentLang;
}

function applyStaticTranslations() {
  document.documentElement.lang = currentLang;
  document.querySelectorAll('[data-i18n]').forEach((el) => {
    el.textContent = t(el.getAttribute('data-i18n'));
  });
  document.querySelectorAll('[data-i18n-placeholder]').forEach((el) => {
    el.setAttribute('placeholder', t(el.getAttribute('data-i18n-placeholder')));
  });
  document.querySelectorAll('[data-i18n-aria-label]').forEach((el) => {
    el.setAttribute('aria-label', t(el.getAttribute('data-i18n-aria-label')));
  });
  document.querySelectorAll('[data-i18n-title]').forEach((el) => {
    const value = t(el.getAttribute('data-i18n-title'));
    el.setAttribute('title', value);
    el.setAttribute('aria-label', value);
  });
}

// Gemeinsame Umschalt-Logik für den Sprachumschalter (Klick) UND die
// automatische Umschaltung anhand der Eingabesprache (siehe
// detectTextLanguage weiter unten, genutzt von question.js/creative.js) -
// beide sollen exakt denselben Zustand aktualisieren (Storage, Wörterbuch,
// sichtbare Übersetzungen, Umschalter-Hervorhebung, i18n:changed-Event).
// remember nur beim eigenen Klick (siehe storeTabLang) - auch dann, wenn die
// Sprache durch die automatische Umstellung schon aktiv ist.
// Die Sprache gilt erst, wenn ihr Wörterbuch da ist: vorher gesetzt, blieb der
// Umschalter nach einem gescheiterten Abruf tot (nächster Klick = "schon aktiv").
let langRequest = 0;
export async function setLang(lang, { remember = false } = {}) {
  if (!SUPPORTED_LANGS.includes(lang)) return;
  if (remember) {
    localStorage.setItem('langChoice', lang);
    sessionStorage.removeItem('lang');
  }
  const request = ++langRequest;
  if (lang === currentLang) return;
  let nextDict;
  try {
    nextDict = await loadDict(lang);
  } catch (err) {
    console.error('Sprachwechsel fehlgeschlagen', err);
    return;
  }
  if (request !== langRequest) return; // inzwischen anders geklickt
  if (!remember) storeTabLang(lang);
  currentLang = lang;
  dict = nextDict;
  applyStaticTranslations();
  renderLangSwitcher();
  document.dispatchEvent(new CustomEvent('i18n:changed'));
}

function renderLangSwitcher() {
  const el = document.getElementById('lang-switcher');
  if (!el) return;
  el.innerHTML = '';
  SUPPORTED_LANGS.forEach((lang, i) => {
    if (i > 0) el.append(' · ');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'lang-button' + (lang === currentLang ? ' active' : '');
    btn.textContent = lang.toUpperCase();
    btn.addEventListener('click', () => setLang(lang, { remember: true }));
    el.appendChild(btn);
  });
}

// Nutzerwunsch (Livegang-Vorbereitung, 2026-09-10): schreibt jemand im
// Konversations- oder Kreativ-Modus in der jeweils anderen Sprache, soll die
// ganze Seite automatisch dorthin umschalten (siehe setLang oben), so als
// hätte die Person den Umschalter selbst benutzt. Rein clientseitige
// Stoppwort-Heuristik statt eines LLM-Aufrufs (kostenlos, sofort verfügbar,
// kein zusätzlicher Server-Roundtrip) - zählt eindeutig sprachtypische
// Funktionswörter (bewusst NUR Wörter, die es nur in einer der beiden
// Sprachen gibt, z.B. nicht "in", das in beiden identisch ist) plus
// deutsche Sonderzeichen (ä/ö/ü/ß, in Englisch nie vorkommend, zählen
// doppelt). Gibt bei einem klaren Mehrheits-Signal die erkannte Sprache
// zurück, sonst null (z.B. bei sehr kurzen/mehrdeutigen Eingaben oder
// reinen Fachbegriffen wie "List Owner") - dann bleibt die aktuelle Sprache
// unangetastet, statt riskant zu raten.
// Fix (2026-09-10, live im Browser gefunden): die ursprüngliche Liste deckte
// nur Fragen ab (wie/was/how/what...) - eine Kreativ-Modus-Anweisung wie
// "Write a short blog post about X" enthält KEINES dieser Wörter (Imperativ,
// keine Frage) und wurde dadurch fälschlich als unentschieden (null)
// gewertet, obwohl sie eindeutig Englisch ist. Ergänzt um unzweideutige
// Imperativ-/Anweisungs-Wörter (schreibe/erstelle/write/create...) sowie
// häufige Artikel/Präpositionen, die es nur in einer der beiden Sprachen so
// gibt (z.B. "a"/"about" nur Englisch, "über"/"zum" nur Deutsch - NICHT "an",
// das es in beiden Sprachen mit unterschiedlicher Bedeutung gibt).
const DE_MARKER_WORDS = new Set([
  'der', 'die', 'das', 'und', 'ist', 'nicht', 'wie', 'was', 'wer', 'warum',
  'wieso', 'weshalb', 'kann', 'kannst', 'könnte', 'welche', 'welcher',
  'welches', 'für', 'mit', 'sich', 'auf', 'sind', 'hat', 'haben', 'wird',
  'werden', 'oder', 'aber', 'wenn', 'wo', 'wann', 'du', 'ich', 'wir', 'ihr',
  'eine', 'einen', 'einem', 'eines', 'dass', 'sollte', 'muss', 'müssen',
  'bitte', 'auch', 'noch', 'schon', 'sehr', 'zwischen', 'über', 'zum', 'zur',
  'im', 'am', 'beim', 'vom', 'kurz', 'kurzen', 'kurze', 'artikel',
  'schreibe', 'erstelle', 'erkläre', 'erzähl', 'mach', 'ergänze', 'füge',
]);
const EN_MARKER_WORDS = new Set([
  'the', 'is', 'and', 'not', 'how', 'what', 'who', 'why', 'can', 'which',
  'for', 'with', 'does', 'do', 'are', 'has', 'have', 'will', 'but', 'if',
  'where', 'when', 'this', 'that', 'you', 'we', 'they', 'should', 'must',
  'could', 'would', 'please', 'also', 'still', 'already', 'very', 'between',
  'a', 'about', 'to', 'of', 'write', 'create', 'make', 'short', 'explain',
  'tell', 'add',
]);
const DE_ONLY_CHARS = /[äöüß]/i;

// Fix (2026-09-14, gemeldeter Bug): eine Antwort zitiert Quellen oft wörtlich
// (siehe app/llm.py SYSTEM_PROMPTS, Anführungszeichen-Zitate im Fließtext) -
// diese Zitate stehen im Original der Quelle und duerfen von der Sprache der
// umgebenden Antwort abweichen (z.B. deutsche Antwort mit englischem
// Original-Zitat). Ohne Ausschluss kippte die Erkennung bei kurzer
// deutscher Antwort + langem englischem Zitat faelschlich auf Englisch,
// obwohl Frage UND umgebender Antworttext durchgehend Deutsch waren.
// Straight Quotes reichen - das Modell nutzt fuer Zitate durchgaengig ".
const QUOTED_TEXT_RE = /"[^"]*"/g;

export function detectTextLanguage(text) {
  const textWithoutQuotes = text.replace(QUOTED_TEXT_RE, ' ');
  const words = (textWithoutQuotes.toLowerCase().match(/[a-zäöüß]+/g) || []);
  let deScore = DE_ONLY_CHARS.test(textWithoutQuotes) ? 2 : 0;
  let enScore = 0;
  for (const word of words) {
    if (DE_MARKER_WORDS.has(word)) deScore += 1;
    else if (EN_MARKER_WORDS.has(word)) enScore += 1;
  }
  if (deScore === enScore) return null;
  return deScore > enScore ? 'de' : 'en';
}

// Die Tab-Sprache (storeTabLang) wandert nicht von selbst in einen neuen Tab.
// Interne Seiten-Links mit target="_blank" bekommen sie deshalb beim Drücken
// als ?lang= mit (detectLang entfernt es wieder). Erst dann statt beim Rendern,
// weil die Sprache danach noch wechseln kann.
function passTabLang(e) {
  const a = e.target.closest?.('a[target="_blank"]');
  if (!a?.href) return;
  const url = new URL(a.href, window.location.origin);
  if (url.origin !== window.location.origin || !/(\/|\.html)$/.test(url.pathname)) return;
  if (!sessionStorage.getItem('lang')) return;
  url.searchParams.set('lang', currentLang);
  a.href = url.toString();
}

let initPromise = null;

// Mehrere unabhängige <script type="module">-Tags (z.B. question.js/import.js
// UND footer.js) rufen initI18n() jeweils selbst auf, um sich nicht auf eine
// bestimmte Ausführungsreihenfolge der Module verlassen zu müssen - ohne
// Memoisierung würde das Wörterbuch mehrfach unnötig neu geladen.
export function initI18n() {
  if (!initPromise) {
    // pointerdown: auch Mittelklick und Kontextmenü; click: Tastatur.
    document.addEventListener('pointerdown', passTabLang, true);
    document.addEventListener('click', passTabLang, true);
    initPromise = (async () => {
      try {
        dict = await loadDict(currentLang);
        applyStaticTranslations();
        renderLangSwitcher();
        return dict;
      } finally {
        // style.css versteckt bis hier die Bereiche, die beim Einsetzen der Texte springen.
        document.documentElement.classList?.add('i18n-ready');
      }
    })();
  }
  return initPromise;
}
