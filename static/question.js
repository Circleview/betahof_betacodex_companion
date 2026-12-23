import { initI18n, t, getLang, setLang, detectTextLanguage } from '/i18n.js';
import { renderMarkdown } from '/markdown.js';
// Chat-Antwort: fremde Links nur als Text (Prompt-Injection-Schutz).
const EXT = { external: false };
import { initAuth, onAuthChange } from '/auth.js';
import { createTurnstileWidget } from '/turnstile.js';
import { createSpeechController, stripMarkdownForSpeech } from '/speech.js';
import { safeHttpUrl } from '/source-lang.js';
import { readNdjsonStream } from '/ndjson-stream.js';
import { createAutosize } from '/autosize-input.js';
import { buildAnswerFeedback } from '/answer-feedback.js';
import {
  buildAnswerRating, openConversationRating, shouldAskForRating, isRatingInFlight, createReadClock,
} from '/answer-rating.js?v=31a81645';
import {
  CONVERSATION_STORAGE_KEY,
  CONVERSATION_ID_STORAGE_KEY,
  createConversationHandoffToken,
  consumeConversationHandoffToken,
} from '/conversation-handoff.js';
import {
  buildSourcesList,
  makeTermsClickable,
  placeInlineImage,
  makeCitationsClickable,
  extractCitedSources,
  refreshImageStrip,
  buildChatMessage,
  scrollQuestionIntoView,
  rescrollAfterKeyboard,
  buildTypingIndicator,
  bindChatState,
} from '/question-sources.js';
import { installSourceTracking } from '/source-tracking.js?v=ec21da55';

// Spam-/Bot-Schutz für die Frage-Eingabe (Cloudflare Turnstile) - die
// eigentliche Anbindung ist gemeinsames Modul (siehe turnstile.js), das auch
// vom Feedback-Popover (footer.js) genutzt wird. Bis das Widget bereit ist,
// liefert getToken()/reset() no-ops statt Fehler zu werfen.
let turnstileWidget = { getToken: () => '', reset: () => {}, destroy: () => {} };
// Nutzerwunsch (2026-09-01): das automatische Absenden über ?q= (siehe
// consumeAskParam weiter unten) muss auf DIESES Promise warten, bevor es
// requestSubmit() aufruft - sonst feuert es, anders als eine echte
// Nutzer:in (die zum Tippen naturgemäß ein paar Sekunden braucht), quasi
// sofort beim Laden, oft BEVOR das extern/asynchron nachladende
// Turnstile-Skript das Widget fertig initialisiert hat. getToken() lieferte
// in diesem Fall den no-op-Platzhalter (leerer String), der Server lehnt
// den leeren Captcha-Token ab - die Frage erschien zwar (Nutzer:innen-
// Bubble wird noch vor dem Request angehängt), aber es kam nur eine
// Fehlermeldung statt einer echten Antwort.
const turnstileReadyPromise = createTurnstileWidget('turnstile-container').then((widget) => {
  turnstileWidget = widget;
});

async function getTurnstileToken() {
  return turnstileWidget.getToken();
}

function resetTurnstile() {
  turnstileWidget.reset();
}


await initI18n();
await initAuth();
installSourceTracking();

const chatMessages = document.getElementById('chat-messages');
export const questionForm = document.getElementById('question-form');
export const questionInput = document.getElementById('question');
const micButton = document.getElementById('mic-button');
const sidebarSourcesList = document.getElementById('sidebar-sources-list');

// Nutzerwunsch (2026-08-31): #sources-sidebar existiert als eigene
// Grid-Spalte nur ab 900px Breite (siehe style.css) - darunter blieben
// zitierte Quellen bisher nur über die anklickbaren [1][2]-Verweise im
// Antworttext erreichbar. #sources-sidebar wird deshalb unterhalb dieser
// Breite per JS in #mobile-sources-slot (direkt unter #question-form,
// siehe index.html) umgehängt, statt die Liste zu duplizieren - eine
// Kommentar-Markierung an der ursprünglichen Stelle erlaubt das
// rückstandsfreie Zurückhängen, sobald wieder genug Platz ist. Nur in
// index.html vorhanden (embed.html hat weder Sidebar noch Slot). Nicht in
// embed.html nötig - dort gibt es #sources-sidebar gar nicht.
const sourcesSidebar = document.getElementById('sources-sidebar');
const mobileSourcesSlot = document.getElementById('mobile-sources-slot');
if (sourcesSidebar && mobileSourcesSlot) {
  const desktopSourcesSlotMarker = document.createComment('sources-sidebar-desktop-slot');
  sourcesSidebar.before(desktopSourcesSlotMarker);

  const isDesktopSidebarLayout = () => window.matchMedia('(min-width: 900px)').matches;

  const placeSourcesSidebarForViewport = () => {
    if (isDesktopSidebarLayout()) {
      desktopSourcesSlotMarker.after(sourcesSidebar);
      sourcesSidebar.classList.remove('sources-sidebar--mobile-inline');
    } else {
      mobileSourcesSlot.appendChild(sourcesSidebar);
      sourcesSidebar.classList.add('sources-sidebar--mobile-inline');
    }
  };
  placeSourcesSidebarForViewport();
  // Deckt z.B. das Drehen eines Tablets ab, wodurch der 900px-Umbruch
  // über-/unterschritten werden kann, ohne dass die Seite neu lädt.
  window.addEventListener('resize', placeSourcesSidebarForViewport);
}

// Nur in embed.html vorhanden, NICHT in index.html (dort ergibt "im
// vollständigen Companion öffnen" keinen Sinn) - Wächter statt einer
// "läuft das gerade im Embed?"-Erkennung, siehe embedExpandButton-Listener
// weiter unten.
const embedExpandButton = document.getElementById('embed-expand-button');

// Backlog #184: Feld wächst mit dem Text, Knöpfe rutschen darunter (siehe
// static/autosize-input.js, auch vom KI-Varianten-Test genutzt).
const autosizeQuestionInput = createAutosize(questionForm, questionInput, 'question-form--expanded');

questionInput.addEventListener('input', autosizeQuestionInput);

// <textarea> submittet Formulare (anders als <input>) nicht automatisch bei
// Enter - hier nachgebaut, Umschalt+Enter bleibt für einen manuellen
// Zeilenumbruch reserviert. isComposing schützt IME-Eingaben (z.B.
// Japanisch/Chinesisch), bei denen Enter die Zeichenauswahl bestätigt statt
// abzuschicken.
questionInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    questionForm.requestSubmit();
  }
});

// Backlog #49: Sprachdialog. Eine per Mikrofon gestellte Frage wird
// automatisch abgeschickt UND die Antwort automatisch vorgelesen (siehe
// pendingViaVoice unten) - eine getippte Frage bleibt stumm, bekommt aber
// pro Antwort ein Lautsprecher-Icon zum manuellen Vorlesen.
let pendingViaVoice = false;
// Zuletzt live ins Feld geschriebener Sprachtext: erkennt beim Absenden
// während der Aufnahme, ob das Feld noch dieser Text ist (dann gesprochen)
// oder anders befüllt wurde (z.B. Begriff-Klick: dann getippt/angeklickt).
let lastLiveTranscript = '';
let isListening = false;
// Zeigt an, welcher Lautsprecher-Button gerade "spricht" (manuell oder
// automatisch) - wird von speechController per onSpeakingChange aktuell
// gehalten, damit genau ein Icon gleichzeitig den "spricht"-Zustand zeigt
// und ein Klick darauf zum Stoppen statt erneutem Start führt.
let activeSpeakButton = null;

const speechController = createSpeechController({
  onTranscript: (transcript) => {
    questionInput.value = transcript;
    autosizeQuestionInput();
    pendingViaVoice = true;
    questionForm.requestSubmit();
  },
  // Backlog #190: Live-Transkript - schreibt den erkannten Text schon
  // WÄHREND des Sprechens ins Eingabefeld, statt erst nach Aufnahmeende
  // (onTranscript oben).
  onInterimTranscript: (liveText) => {
    lastLiveTranscript = liveText;
    questionInput.value = liveText;
    autosizeQuestionInput();
  },
  onListeningChange: (listening) => {
    // Auch bei Abbruch (Senden während der Aufnahme) oder Fehler zurücksetzen,
    // sonst stoppt der nächste Mikrofon-Klick statt zu starten.
    isListening = listening;
    if (listening) lastLiveTranscript = '';
    micButton.classList.toggle('recording', listening);
    // Während der Aufnahme read-only: verhindert, dass eine manuelle
    // Tastatureingabe vom nächsten live eintreffenden Spracherkennungs-
    // Ergebnis (onInterimTranscript oben) einfach überschrieben wird.
    questionInput.readOnly = listening;
    questionInput.classList.toggle('dictating', listening);
  },
  onSpeakingChange: (speaking) => {
    if (!activeSpeakButton) return;
    activeSpeakButton.classList.toggle('speaking', speaking);
    if (!speaking) activeSpeakButton = null;
  },
});

micButton.classList.toggle('hidden', !speechController.supported);
micButton.addEventListener('click', () => {
  if (isListening) {
    speechController.stopListening();
  } else {
    speechController.startListening();
  }
});

const SPEAKER_ICON =
  '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon>' +
  '<path d="M15.5 8.5a5 5 0 0 1 0 7"></path>' +
  '<path d="M18.5 5.5a9 9 0 0 1 0 13"></path>' +
  '</svg>';

// Startet/stoppt das Vorlesen eines Textes und hält activeSpeakButton
// aktuell - gemeinsamer Pfad für manuellen Klick UND automatisches
// Vorlesen (pendingViaVoice), damit in beiden Fällen genau ein Icon den
// "spricht"-Zustand zeigt und per Klick unterbrochen werden kann.
function startSpeaking(button, text) {
  if (activeSpeakButton && activeSpeakButton !== button) {
    activeSpeakButton.classList.remove('speaking');
  }
  activeSpeakButton = button;
  speechController.speak(text);
}

// Formatiert 1 als "1x", 1.25 als "1.25x" - toString() liefert für ganze
// Zahlen schon "1", für Nachkommastellen automatisch ohne trailing zeros.
function formatSpeechRate(rate) {
  return `${rate}x`;
}

function attachSpeedButton() {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'speed-answer-btn';
  btn.textContent = formatSpeechRate(speechController.getPlaybackRate());
  btn.title = t('index.speedButtonTitle');
  btn.setAttribute('aria-label', t('index.speedButtonTitle'));
  btn.addEventListener('click', () => {
    const label = formatSpeechRate(speechController.cyclePlaybackRate());
    // Das Tempo gilt für alle Antworten: jeder Tempo-Knopf im Verlauf zeigt denselben Wert.
    document.querySelectorAll('.speed-answer-btn').forEach((b) => { b.textContent = label; });
  });
  return btn;
}

// Daumen-hoch/-runter je Antwort - Komponente siehe answer-feedback.js.
function attachFeedbackButtons(bubble, question, answer) {
  bubble.appendChild(buildAnswerFeedback({ question, answer, conversationId }));
}

// Nutzerwunsch (2026-09-24): Antwort in die Zwischenablage - formatiert
// (HTML) und als Klartext, wie der Kopieren-Button im Kreativ-Modus.
// Zitat-Marker [n] fallen weg (ohne Quellenliste bedeutungslos), gleiche
// Regel wie beim Live-Streaming unten. Kurzer grüner Haken als Bestätigung.
const COPY_ANSWER_ICONS =
  '<svg class="copy-icon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<rect x="9" y="9" width="13" height="13" rx="2"></rect>' +
  '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>' +
  '<svg class="copy-check" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
  'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<polyline points="4 12.5 9.5 18 20 6.5"></polyline></svg>';
const COPIED_FEEDBACK_MS = 1600;

function buildCopyAnswerButton(answer) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'copy-answer-btn';
  btn.innerHTML = COPY_ANSWER_ICONS;
  btn.title = t('index.copyAnswerTitle');
  btn.setAttribute('aria-label', t('index.copyAnswerTitle'));
  let copiedTimer = null;
  btn.addEventListener('click', async () => {
    const text = answer.replace(/\s*\[\d+\]/g, '').replace(/\s*\[bild:\d{1,2}\.\d{1,2}\]/g, '');
    try {
      await navigator.clipboard.write([
        new ClipboardItem({
          'text/html': new Blob([renderMarkdown(text, EXT)], { type: 'text/html' }),
          'text/plain': new Blob([text], { type: 'text/plain' }),
        }),
      ]);
    } catch (err) {
      try {
        await navigator.clipboard.writeText(text); // Browser ohne ClipboardItem
      } catch (err2) {
        return; // Zwischenablage nicht erlaubt - kein Haken.
      }
    }
    clearTimeout(copiedTimer);
    btn.classList.add('copied');
    copiedTimer = setTimeout(() => btn.classList.remove('copied'), COPIED_FEEDBACK_MS);
  });
  return btn;
}

function attachSpeakButton(bubble, question, answer, turn) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'speak-answer-btn';
  btn.innerHTML = SPEAKER_ICON;
  btn.title = t('index.speakAnswerTitle');
  btn.setAttribute('aria-label', t('index.speakAnswerTitle'));
  btn.addEventListener('click', () => {
    if (activeSpeakButton === btn) {
      speechController.stopSpeaking();
      return;
    }
    startSpeaking(btn, stripMarkdownForSpeech(answer));
  });
  bubble.appendChild(btn);
  bubble.appendChild(attachSpeedButton());
  // Antwort-Bewertung 1-5 (Idee 918e687b): nur wenn das answer-Event eine
  // log_id trug (Schalter an) - sonst Daumen wie bisher. Die Skala ist ein
  // Block und steht deshalb hinter dem Kopieren-Knopf.
  const useRating = Boolean(turn) && typeof turn.log_id === 'string' && turn.log_id !== '';
  if (!useRating) attachFeedbackButtons(bubble, question, answer);
  bubble.appendChild(buildCopyAnswerButton(answer));
  if (useRating) bubble.appendChild(buildAnswerRating({ turn, onSent: saveConversationHistory }));
  return btn;
}

// Ersetzt die generische Browser-Standardmeldung ("Bitte füllen Sie dieses
// Feld aus"/"Please fill out this field") für das required-Feld durch eine
// zum Kontext passende Aufforderung. setCustomValidity muss vor dem nächsten
// Validierungsversuch wieder geleert werden, sonst bliebe das Feld dauerhaft
// ungültig, selbst nachdem etwas eingegeben wurde.
questionInput.addEventListener('invalid', () => {
  questionInput.setCustomValidity(t('index.emptyQuestionValidation'));
});
questionInput.addEventListener('input', () => {
  questionInput.setCustomValidity('');
  questionError.classList.add('hidden');
});

// Baut sich über die gesamte Konversation auf (chunk_id -> Quelle) - einmal
// zitierte Quellen bleiben in der Sidebar stehen, auch wenn eine spätere
// Antwort sie nicht erneut zitiert.
export const conversationCitedSources = new Map();

// Baut die Sidebar-Liste neu auf, behält dabei aber den Auf-/Zu-Zustand
// bereits aufgeklappter <details> bei (sonst klappt z.B. ein Sprachwechsel
// oder eine neue Antwort eine gerade gelesene Zusammenfassung wieder zu).
export function renderSidebarSources() {
  const openSourceIds = new Set(
    [...sidebarSourcesList.querySelectorAll('details[open]')].map((d) => d.dataset.sourceId)
  );
  sidebarSourcesList.replaceChildren(
    ...buildSourcesList([...conversationCitedSources.values()]).children
  );
  sidebarSourcesList.querySelectorAll('details').forEach((d) => {
    if (openSourceIds.has(d.dataset.sourceId)) d.open = true;
  });
}

// Zeigt/versteckt die Bearbeiten-Icons in der Sidebar sofort passend zum
// Login-Status, ohne dass eine neue Antwort nötig ist.
onAuthChange(() => {
  renderSidebarSources();
});

// Backlog-Fix: eine begonnene Konversation soll erhalten bleiben, wenn
// z.B. über einen Autor:innen-/Zitat-Link kurz in die Quellenverwaltung
// gesprungen und danach per Browser-Zurück (oder erneutem Aufruf von "/")
// hierher zurückgekehrt wird. sessionStorage statt localStorage, weil die
// Konversation nur für die Dauer dieses Tabs gelten soll - ein neuer Tab
// oder ein Neustart des Browsers beginnt bewusst wieder leer.
// CONVERSATION_STORAGE_KEY kommt aus conversation-handoff.js (siehe Import
// oben) - import.js braucht denselben Schlüssel für das Konversations-
// Handoff (2026-08-30), daher an einer einzigen Stelle definiert.

// Backlog (2026-08-03): ohne Verlauf beantwortete der Chatbot jede
// Folgefrage isoliert, ohne den bisherigen Gesprächsverlauf zu kennen - das
// wirkte wie ständige Wiederholung. Nur Frage+Antwort (keine Quellen) gehen
// mit, das reicht dem Modell für die Konversation und hält den Request
// klein; app/main.py kappt serverseitig defensiv nochmal auf dieselbe
// Anzahl (muss zu app/main.py passen).
// Idee 2070893d: 50 Turns und 200.000 UTF-8-Bytes (muss zu app/main.py passen,
// Test in tests/test_api.py) - das Frontend kürzt selbst, damit der Body
// unter dem Request-Limit bleibt (sonst 413 bei Extremfällen).
const ASK_HISTORY_MAX_TURNS = 50;
const ASK_HISTORY_MAX_BYTES = 200000;
// Gekürzt wird in Blöcken von 10 Turns (zustandsloser Startindex), damit der
// Verlaufsanfang über viele Folgefragen gleich bleibt (Prompt-Cache, llm.py).
const ASK_HISTORY_CUT_BLOCK = 10;
// Feldgrenze je Frage/Antwort im Verlauf (muss zu app/models.py passen) -
// sonst scheitert jede Folgefrage mit 422, wenn eine frühere Frage länger ist.
const ASK_HISTORY_MAX_FIELD_CHARS = 8000;
// Frage-Grenze (app/models.py QuestionIn.question). Bewusst kein maxlength am
// Feld: Es würde eingefügten Text still abschneiden.
const ASK_QUESTION_MAX_CHARS = 8000;
const questionError = document.getElementById('question-error');

// Gleiche Regel wie _trim_history in app/main.py: leere Turns raus, Felder
// kürzen, Anfang blockweise kappen (Turn-Grenze, dann Byte-Budget; höchstens
// bis zum letzten Turn, danach einzeln).
function buildAskHistory(turns) {
  const encoder = new TextEncoder();
  const kept = turns
    .map(({ question, answer }) => ({
      question: question.slice(0, ASK_HISTORY_MAX_FIELD_CHARS),
      answer: answer.slice(0, ASK_HISTORY_MAX_FIELD_CHARS),
    }))
    .filter((t) => t.question.trim() && t.answer.trim());
  const n = kept.length;
  const sizes = kept.map((t) => encoder.encode(t.question).length + encoder.encode(t.answer).length);
  const bytesFrom = (from) => sizes.slice(from).reduce((a, b) => a + b, 0);
  let start = n > ASK_HISTORY_MAX_TURNS ? Math.ceil((n - ASK_HISTORY_MAX_TURNS) / ASK_HISTORY_CUT_BLOCK) * ASK_HISTORY_CUT_BLOCK : 0;
  start = Math.min(start, Math.max(n - 1, 0));
  while (start < n - 1 && bytesFrom(start) > ASK_HISTORY_MAX_BYTES) {
    start = Math.min(start + ASK_HISTORY_CUT_BLOCK, n - 1);
  }
  while (start < n && bytesFrom(start) > ASK_HISTORY_MAX_BYTES) start += 1;
  return kept.slice(start);
}

function loadConversationHistory() {
  try {
    const raw = sessionStorage.getItem(CONVERSATION_STORAGE_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch (err) {
    return [];
  }
}

export function saveConversationHistory() {
  try {
    sessionStorage.setItem(CONVERSATION_STORAGE_KEY, JSON.stringify(conversationHistory));
  } catch (err) {
    // z.B. sessionStorage voll oder deaktiviert (privates Fenster u.ä.) -
    // die Konversation bleibt dann nur für die laufende Seitenansicht
    // erhalten, ohne dass das die Nutzung sonst beeinträchtigt.
  }
}

export const conversationHistory = loadConversationHistory();

// Kennung dieser Konversation fürs Fragen-Log (conversation_id in /api/ask,
// /api/answer-feedback und Handoff). Die Modul-Variable ist maßgeblich,
// sessionStorage nur die Kopie für Reload/Seitenwechsel. Neue ID nur beim
// Laden, wenn kein Verlauf da ist (neuer Tab, Marken-Klick leert den Verlauf
// in header.js) - eine vorhandene Konversation behält ihre ID.
// Akzeptiert: Ein Fehler vor der ersten erfolgreichen Antwort ergibt zwei
// first_question mit derselben ID; ein duplizierter Tab teilt die ID.
function loadConversationId() {
  try {
    const stored = sessionStorage.getItem(CONVERSATION_ID_STORAGE_KEY);
    if (stored && conversationHistory.length > 0) return stored;
  } catch (err) {
    // sessionStorage nicht lesbar - dann eben eine frische ID.
  }
  return crypto.randomUUID();
}

function saveConversationId() {
  try {
    sessionStorage.setItem(CONVERSATION_ID_STORAGE_KEY, conversationId);
  } catch (err) {
    // wie saveConversationHistory: nur für die laufende Seitenansicht.
  }
}

export let conversationId = loadConversationId();
bindChatState({
  conversationHistory, conversationCitedSources, saveConversationHistory, renderSidebarSources,
  questionInput, questionForm, getConversationId: () => conversationId,
});
saveConversationId();
// Wurde in dieser Seitenansicht schon eine Frage dieser Konversation gesendet?
// (Nach Reload mit Verlauf entscheidet conversationHistory.)
let questionSentInConversation = false;

// Backlog (2026-07-31): in zwei Schritte aufgeteilt, damit eine live
// eintreffende Antwort den Vorlesen-Button schon anzeigen kann, sobald der
// Antworttext feststeht ("answer"-Event) - ohne auf die u.U. spürbar
// langsamere Quellen-/Highlight-Berechnung ("done"-Event) zu warten. Beim
// Wiederherstellen einer gespeicherten Konversation (beides schon bekannt)
// laufen weiterhin beide Schritte direkt hintereinander, siehe
// renderAnswerBubble unten.
const controlsByBubble = new WeakMap();

function renderAnswerText(bubble, question, answer, turn) {
  bubble.innerHTML = renderMarkdown(answer, EXT);
  // Unabhängig von Quellen/Zitaten (die ggf. erst später/asynchron
  // eintreffen, siehe attachAnswerSources) - fett hervorgehobene Begriffe
  // stehen schon jetzt fest, einmalig statt bei jedem Zwischenstand während
  // des Streamens neu zu binden.
  makeTermsClickable(bubble);
  const contentCount = bubble.childNodes.length;
  const speakBtn = attachSpeakButton(bubble, question, answer, turn);
  // Knöpfe (Vorlesen, Tempo, Feedback, Kopieren) merken, damit ein
  // Sprachwechsel nur den Antwortinhalt neu baut (rerenderAnswerBody).
  controlsByBubble.set(bubble, [...bubble.childNodes].slice(contentCount));
  return speakBtn;
}

function attachAnswerSources(bubble, sources) {
  placeInlineImage(bubble, sources);
  makeCitationsClickable(bubble, sources);
  // Nutzerfeedback (2026-09-01): die Sidebar (buildSourcesList) zeigt
  // Quellen-Ebene an (Titel/KI-Zusammenfassung/Link), nicht den einzelnen
  // Chunk-Ausschnitt - ein Dedup nach chunk_id ließ dieselbe Quelle mehrfach
  // auftauchen, sobald zwei verschiedene [n]-Vorkommen auf unterschiedliche
  // Chunks DERSELBEN Quelle verwiesen (z.B. [1] und [3] aus demselben
  // Artikel). Beide Einträge sahen dabei identisch aus (gleicher Titel,
  // gleiche Zusammenfassung), wirkten also wie ein Duplikat. source_id
  // dedupliziert stattdessen korrekt auf Quellen-Ebene - die individuellen
  // Chunk-Ausschnitte bleiben trotzdem weiterhin je [n]-Verweis eigenständig
  // aufklappbar (siehe makeCitationsClickable oben, das unabhängig davon
  // pro Chunk+Highlight arbeitet).
  const cited = extractCitedSources(bubble, sources);
  cited.forEach((s) => {
    conversationCitedSources.set(s.source_id, s);
  });
  refreshImageStrip(bubble, cited, sources);
}

// done-Event: das Backend wählt das Bild einer geschützten Quelle am
// tatsächlich zitierten Chunk - die Bilder des frühen sources-Events
// ersetzen (gleiche Objekte wie in der gespeicherten Konversation). Ebenso
// Hervorhebungen und Text: geschützte Quellen haben vorher noch keinen Text.
function applyDoneSources(bubble, earlySources, doneSources) {
  doneSources.forEach((s, i) => {
    if (!earlySources[i]) return;
    const { images, text, highlighted_texts } = s;
    Object.assign(earlySources[i], { images, text, highlighted_texts });
  });
  refreshImageStrip(bubble, extractCitedSources(bubble, earlySources), earlySources);
}

// Gemeinsame Rendering-Logik für eine Antwort-Bubble beim Wiederherstellen
// der gespeicherten Konversation nach einem Seitenwechsel - dort liegen
// Antwort und Quellen von Anfang an beide vor, kein Grund für die beiden
// Schritte oben zeitlich zu trennen.
function renderAnswerBubble(bubble, question, answer, sources, turn) {
  const speakBtn = renderAnswerText(bubble, question, answer, turn);
  attachAnswerSources(bubble, sources);
  return speakBtn;
}

// Antwort-Bubble je Verlaufseintrag - für das Neu-Rendern bei Sprachwechsel.
const bubbleByTurn = new WeakMap();

// Sprachwechsel zur Laufzeit: ausgeblendete Quellen (EN-UI) erscheinen bei DE
// wieder und umgekehrt, Titel/Links/Marker passen sich an. Geöffnete
// Zitat-Karten gehen dabei zu.
function rerenderConversation() {
  // Nur Quellen der gespeicherten Antworten neu einsammeln; Quellen einer
  // noch laufenden Antwort (noch nicht im Verlauf) bleiben stehen.
  const historyIds = new Set(
    conversationHistory.flatMap((turn) => (turn.sources || []).map((s) => s.source_id))
  );
  [...conversationCitedSources.keys()].forEach((id) => {
    if (historyIds.has(id)) conversationCitedSources.delete(id);
  });
  conversationHistory.forEach((turn) => {
    const bubble = bubbleByTurn.get(turn);
    const controls = controlsByBubble.get(bubble);
    if (!controls || !controls.length) return;
    // Antworttext, Zitate, Karten und Bildleiste neu; die Knöpfe bleiben
    // (Feedback-Sperre, Vorlese-Zustand).
    [...bubble.childNodes].filter((node) => !controls.includes(node)).forEach((node) => node.remove());
    controls[0].insertAdjacentHTML('beforebegin', renderMarkdown(turn.answer, EXT));
    makeTermsClickable(bubble);
    attachAnswerSources(bubble, turn.sources);
  });
  renderSidebarSources();
}

function restoreConversationHistory() {
  if (conversationHistory.length === 0) return;
  document.body.classList.add('chat-started');
  questionInput.placeholder = t('index.questionPlaceholderContinue');
  conversationHistory.forEach((turn) => {
    const { question, answer, sources } = turn;
    const { message: userMessage, bubble: userBubble } = buildChatMessage('user');
    userBubble.textContent = question;
    chatMessages.appendChild(userMessage);

    const { message: assistantMessage, bubble: assistantBubble } = buildChatMessage('assistant');
    chatMessages.appendChild(assistantMessage);
    renderAnswerBubble(assistantBubble, question, answer, sources, turn);
    bubbleByTurn.set(turn, assistantBubble);
  });
  renderSidebarSources();
  // Ohne "smooth"/Verzögerung: beim Wiederherstellen soll die Ansicht
  // sofort am letzten Stand sein, kein sichtbares Hochscrollen von oben.
  chatMessages.lastElementChild?.scrollIntoView({ block: 'end' });
}

// Nutzerwunsch (2026-08-30): Konversations-Handoff (siehe conversation-
// handoff.js) - ein per Embed-"Vollständig öffnen"-Icon oder Quellen-Link
// mitgegebenes ?handoff=-Token ersetzt die (i.d.R. leere) sessionStorage-
// Historie DIESES neuen Tabs, bevor sie gerendert wird. Kein Token
// vorhanden oder abgelaufen/bereits verwendet: conversationHistory bleibt
// unverändert (bisheriger sessionStorage-Stand dieses Tabs).
const handoff = await consumeConversationHandoffToken();
if (handoff && handoff.history.length) {
  conversationHistory.length = 0;
  conversationHistory.push(...handoff.history);
  saveConversationHistory();
  if (handoff.conversationId) {
    conversationId = handoff.conversationId;
    saveConversationId();
  }
}

restoreConversationHistory();

// Nutzerwunsch (2026-09-01): Fragen-Log-Einträge (siehe question-log.js)
// verlinken die protokollierte Frage über einen ?q=-Parameter - öffnet den
// Konversationsmodus in einem neuen Tab und stellt genau diese Frage
// automatisch, ohne sie erneut abtippen zu müssen. So lässt sich ein
// gemeldeter Fall nachvollziehen und eine Quellenverbesserung direkt
// dagegen testen. Entfernt NUR diesen einen Parameter aus der Adresszeile
// (Muster wie conversation-handoff.js:consumeConversationHandoffToken),
// andere gleichzeitig vorhandene Parameter (z.B. ?lang=) bleiben erhalten.
function consumeAskParam() {
  const params = new URLSearchParams(window.location.search);
  const ask = params.get('q');
  if (!ask) return null;
  params.delete('q');
  const query = params.toString();
  history.replaceState(null, '', window.location.pathname + (query ? `?${query}` : ''));
  return ask;
}

// Nutzerwunsch (2026-08-30): "Vollständig öffnen"-Icon im Embed-Widget -
// öffnet den vollständigen Companion in einem neuen Tab, mit der laufenden
// Konversation (falls vorhanden). Popup-Blocker-sicheres Muster: window.open
// MUSS synchron im Klick-Handler aufgerufen werden - ein await davor lässt
// Browser den Aufruf sonst als nicht-nutzergesten-getriggert verwerfen und
// blocken. Deshalb wird der Tab SOFORT leer geöffnet und erst danach, nach
// dem asynchronen Token-Abruf, per .location.href umgeleitet. Bewusst OHNE
// "noopener" - das Ziel ist die eigene, vertrauenswürdige Domain, noopener
// würde window.open() null zurückgeben lassen und die spätere
// .location-Zuweisung verhindern.
if (embedExpandButton) {
  embedExpandButton.addEventListener('click', async () => {
    // Nutzerwunsch (2026-09-01): der neue Tab soll in der im Embed
    // gewählten Sprache starten, statt selbst neu zu raten (siehe i18n.js:
    // detectLang - eigener, ggf. durch Storage-Partitionierung sogar
    // komplett getrennter localStorage in einem neuen Top-Level-Tab).
    const langParam = `lang=${encodeURIComponent(getLang())}`;
    if (conversationHistory.length === 0) {
      window.open(`/?${langParam}`, '_blank');
      return;
    }
    const newTab = window.open('', '_blank');
    embedExpandButton.disabled = true;
    const token = await createConversationHandoffToken(conversationHistory, conversationId);
    const query = token ? `handoff=${encodeURIComponent(token)}&${langParam}` : langParam;
    if (newTab) newTab.location.href = `/?${query}`;
    embedExpandButton.disabled = false;
  });
}

// Robuster gegen transiente Netzwerkfehler (z.B. Safaris "TypeError: Load
// failed" bei kurzem Verbindungsabbruch/Tab-Wechsel im Hintergrund) - fetch()
// wirft in diesem Fall VOR jeder Antwort, unabhängig vom Server. Ein einziger
// automatischer, kurz verzögerter Retry reicht für den typischen Kurzausfall;
// echte HTTP-Fehlerantworten (res.ok === false) lösen KEINEN Retry aus, da
// fetch() dafür normal auflöst statt zu werfen - die landen unverändert im
// bestehenden !res.ok-Zweig unten.
async function fetchWithRetry(url, options, retries = 1, delayMs = 600) {
  try {
    return await fetch(url, options);
  } catch (err) {
    if (retries <= 0) throw err;
    await new Promise((resolve) => setTimeout(resolve, delayMs));
    return fetchWithRetry(url, options, retries - 1, delayMs);
  }
}

// Backlog (2026-07-29): Antwortzeit gefühlt beschleunigen, analog zum
// Streaming im CRT-Tool - /api/ask liefert die Antwort seitdem als NDJSON-
// Stream (eine JSON-Zeile pro Event) statt als einzelne JSON-Antwort.
// Liest den Response-Body inkrementell und ruft onDelta(text) für jedes
// "delta"-Event auf, sobald es ankommt, onSources(sources) für das ganz
// frühe "sources"-Event (Titel/Autor:in/Link, siehe Backlog 2026-08-03 -
// noch ohne Hervorhebungen) sowie onAnswer(answer) für das "answer"-Event
// (fertiger Antworttext, kommt VOR den im "done"-Event nachgereichten
// Hervorhebungen, siehe Backlog 2026-07-31/2026-08-03); löst am Ende mit
// dem "done"-Event auf (bzw. wirft bei einem "error"-Event oder wenn der
// Stream ohne "done" endet - z.B. abgebrochene Verbindung).
// Nutzerwunsch (2026-10-25): verständliche Meldung statt "Failed to fetch".
// fetch wirft bei Netzwerkfehlern einen TypeError (Safari: "Load failed").
function askErrorText(err) {
  if (err instanceof TypeError) return t('index.askErrorNetwork');
  return err.message || t('index.askFailed');
}

// Fehler in der Antwort-Bubble mit Button, der dieselbe Frage erneut stellt.
function renderAskError(bubble, err, onRetry) {
  bubble.textContent = '';
  const text = document.createElement('p');
  text.textContent = askErrorText(err);
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'retry-button link-button';
  button.textContent = t('index.retry');
  button.title = t('index.retryTooltip');
  button.addEventListener('click', onRetry);
  bubble.appendChild(text);
  bubble.appendChild(button);
}

function showLangSwitchNotice(before) {
  const { message, bubble } = buildChatMessage('system');
  bubble.textContent = t('index.autoLangSwitchNotice');
  chatMessages.insertBefore(message, before);
}

async function readAskStream(response, onDelta, onAnswer, onSources) {
  return readNdjsonStream(
    response,
    {
      delta: (event) => onDelta(event.text),
      answer: (event) => onAnswer(event.answer, event.log_id),
      sources: (event) => onSources?.(event.sources),
    },
    t('index.askErrorNetwork') // Stream ohne "done": Verbindung abgebrochen
  );
}

questionForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const question = questionInput.value.trim();
  questionError.classList.add('hidden');
  if (!question) return;

  // Sofort lesen+zurücksetzen (nicht erst nach der Antwort) - eine neue,
  // während dieser Anfrage per Mikrofon gestartete Frage soll das Flag für
  // IHRE EIGENE spätere Auswertung neu setzen können, ohne von diesem noch
  // laufenden Request überschrieben zu werden.
  // Senden während der Aufnahme: gesprochen, solange das Feld noch dem
  // Live-Transkript entspricht (Vergleich vor jeder Änderung am Feld, mit
  // trim wie bei question oben). Danach Aufnahme abbrechen, sonst schickt
  // onend denselben Text ein zweites Mal ab.
  const recording = questionInput.readOnly;
  const viaVoice =
    pendingViaVoice || (recording && lastLiveTranscript !== '' && questionInput.value.trim() === lastLiveTranscript.trim());
  pendingViaVoice = false;
  if (recording) speechController.cancelListening();

  // Zu lang: nichts senden und nichts abschneiden. Zählt wie der Server
  // Codepunkte, nicht UTF-16-Einheiten.
  const length = [...question].length;
  if (length > ASK_QUESTION_MAX_CHARS) {
    questionError.textContent = t('index.questionTooLong', { count: length, max: ASK_QUESTION_MAX_CHARS });
    questionError.classList.remove('hidden');
    questionError.scrollIntoView({ block: 'nearest' });
    return;
  }

  // Schaltet vom zentrierten Startzustand (nur Eingabefeld) auf die volle
  // Ansicht (Sidebar + Nachrichtenverlauf) um, sobald die erste Frage
  // gestellt wird - siehe .chat-started in style.css.
  document.body.classList.add('chat-started');

  const { message: userMessage, bubble: userBubble } = buildChatMessage('user');
  userBubble.textContent = question;
  chatMessages.appendChild(userMessage);
  // Touch-Geräte (Handy, iPad, auch quer): Feld sofort verlassen, damit die
  // Tastatur schließt und iOS das fokussierte Feld nicht erneut ins Bild
  // scrollt (Idee b5bd431b). Der Scroll wird nach dem Schließen einmal
  // wiederholt.
  const isTouch = window.matchMedia('(pointer: coarse)').matches;
  if (isTouch) questionInput.blur();
  scrollQuestionIntoView(userMessage);
  if (isTouch) {
    rescrollAfterKeyboard(window.visualViewport, setTimeout, () => scrollQuestionIntoView(userMessage));
  }

  questionInput.value = '';
  autosizeQuestionInput();
  questionInput.placeholder = t('index.questionPlaceholderContinue');
  // Auf Touch-Geräten öffnet .focus() die virtuelle Tastatur, deren eigenes
  // "gefokussiertes Feld ins Bild scrollen"-Verhalten den obigen Scroll auf
  // die gerade gestellte Frage sofort wieder zunichtemacht (die Frage
  // verschwindet hinter der Tastatur). Am Desktop (Maus) gibt es dieses Problem
  // nicht - dort bleibt das automatische Fokussieren fürs schnelle
  // Nachfragen bestehen.
  if (!isTouch) {
    questionInput.focus();
  }

  const { message: assistantMessage, bubble: assistantBubble } = buildChatMessage('assistant');
  assistantBubble.setAttribute('aria-label', t('index.searching'));
  assistantBubble.appendChild(buildTypingIndicator());
  chatMessages.appendChild(assistantMessage);

  // Vor dem ersten await lesen+setzen: zwei schnell nacheinander abgeschickte
  // Fragen (die zweite, während die erste noch streamt - conversationHistory
  // füllt sich erst nach "done") wären sonst beide "erste Frage".
  const isFirstMessage = conversationHistory.length === 0 && !questionSentInConversation;
  questionSentInConversation = true;

  // Derselbe Turn wandert durch Rendern, Bewertung und Verlauf (log_id/rating).
  const turn = { question, log_id: null, rating: null };
  pendingAsks += 1;
  try {
    const turnstileToken = await getTurnstileToken();
    const res = await fetchWithRetry('/api/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Lang': getLang() },
      body: JSON.stringify({
        question,
        input_mode: viaVoice ? 'voice' : 'text',
        top_k: 5,
        turnstile_token: turnstileToken,
        is_first_message: isFirstMessage,
        conversation_id: conversationId,
        history: buildAskHistory(conversationHistory),
      }),
    });
    // Turnstile-Tokens sind Einweg-Token - nach jedem Versuch (egal ob
    // erfolgreich oder nicht) zurücksetzen, damit die nächste Frage ein
    // frisches Token bekommt.
    resetTurnstile();
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      // 422 liefert detail als Liste von Objekten - dann allgemeine Meldung.
      const error = new Error(typeof err.detail === 'string' ? err.detail : t(res.status === 422 ? 'index.invalidInput' : 'index.askFailed'));
      error.status = res.status;
      throw error;
    }

    // Erstes Text-Fragment: Tippindikator durch die (noch unfertige)
    // Antwort ersetzen. Zitat-Verweise [n] und Hervorhebungen brauchen die
    // Quellen - werden dank des frühen "sources"-Events (Backlog
    // 2026-08-03) aber schon beim "answer"-Event aktiv, nicht erst am Ende.
    let liveText = '';
    let indicatorCleared = false;
    let finalAnswer = '';
    let speakBtn = null;
    // Von onSources befüllt, sobald das (sehr frühe) "sources"-Event
    // ankommt - noch ohne highlighted_texts, siehe unten. Dieselben
    // Objekt-Referenzen werden von attachAnswerSources() u.a. in
    // conversationCitedSources (Sidebar) sowie in den Klick-Handlern der
    // Zitat-Buttons (makeCitationsClickable) gehalten; ein nachträgliches
    // Mutieren der Felder wirkt sich dadurch überall gleichzeitig aus, ohne
    // dass irgendwas neu gerendert werden müsste.
    let earlySources = null;
  let langSwitched = false;
    const doneEvent = await readAskStream(
      res,
      (delta) => {
        liveText += delta;
        if (!indicatorCleared) {
          indicatorCleared = true;
          assistantBubble.removeAttribute('aria-label');
        }
        // Nutzerwunsch (2026-09-23): [n]-Zitatverweise zeigen sich während
        // des Streamings noch als reiner Text mit der ROHEN, vom Modell
        // vergebenen Nummer - sobald die Antwort fertig ist, ersetzt
        // makeCitationsClickable() sie durch fortlaufend NEU nummerierte
        // Buttons (siehe dortiger Kommentar), die von der rohen Nummer
        // abweichen können. Der kurze Zahlenwechsel wirkte verwirrend -
        // während des Streamings werden die Zahlen deshalb gar nicht erst
        // angezeigt (\s* frisst ein eventuelles Leerzeichen davor mit, damit
        // keine Lücke vor dem folgenden Satzzeichen entsteht).
        assistantBubble.innerHTML = renderMarkdown(liveText.replace(/\s*\[\d+\]/g, ''), EXT);
        // Bildmarker: Skeleton-Platzhalter statt Markertext (Idee fe44f080).
        placeInlineImage(assistantBubble, null);
      },
      async (answer, logId) => {
        // log_id (nur bei eingeschalteter Antwort-Bewertung) vor dem ersten await
        // setzen: ein Klick vor "done" speichert die Bewertung am selben Turn.
        if (typeof logId === 'string') {
          turn.log_id = logId;
          // Quellen-Statistik je Variante: source-tracking.js schickt die Kennung der letzten Antwort mit.
          assistantMessage.dataset.answerLogId = logId;
        }
        // Backlog (2026-07-31, ergänzt 2026-08-03): Vorlesen-Button UND
        // Zitat-Verweise so früh wie möglich freischalten, ohne auf die
        // u.U. spürbar langsamere Hervorhebungs-Berechnung zu warten - die
        // kommt erst später über das "done"-Event nach (siehe unten).
        finalAnswer = answer;
        // Fix (Livegang-Vorbereitung, 2026-09-10, gemeldeter Bug): die
        // Sprache wird jetzt aus der TATSÄCHLICHEN ANTWORT erkannt statt aus
        // der Frage - das Modell entscheidet selbst (siehe SYSTEM_PROMPTS in
        // app/llm.py: "Detect the question's language yourself"), unabhängig
        // vom X-Lang-Header. Eine Erkennung anhand der Frage konnte deshalb
        // von der tatsächlichen Antwortsprache abweichen (z.B. bei
        // mehrdeutigen Fragen wie "What ist X about?") - die UI hätte dann
        // "auf Englisch umgeschaltet" gemeldet, während die Antwort auf
        // Deutsch kam. Anhand der (meist deutlich längeren, zuverlässiger
        // erkennbaren) Antwort kann UI und Inhalt nie widersprüchlich sein.
        const detectedLang = detectTextLanguage(answer);
        if (detectedLang && detectedLang !== getLang()) {
          await setLang(detectedLang);
          if (getLang() === detectedLang) {
            langSwitched = true;
            showLangSwitchNotice(assistantMessage);
          }
        }
        // Hat die Konversation schon eine Note, übernimmt die neue Antwort sie (Skala ausgeblendet).
        const note = conversationNote();
        if (note) Object.assign(turn, { rating: note, conversation_rating: note });
        speakBtn = renderAnswerText(assistantBubble, question, answer, turn);
        if (earlySources) {
          attachAnswerSources(assistantBubble, earlySources);
          renderSidebarSources();
          // Automatischer Sprachwechsel: beim i18n:changed-Ereignis waren die Quellen dieser Antwort
          // noch nicht eingesammelt, ihre Kurztexte blieben in der alten Sprache (2026-12-19).
          if (langSwitched) refreshCitedSourceSummaries(earlySources).catch(() => {});
        }
        // Backlog #49: nur bei per Mikrofon gestellten Fragen automatisch
        // vorlesen - getippte Fragen bleiben stumm (mit dem Icon manuell
        // vorlesbar, siehe attachSpeakButton).
        if (viaVoice) {
          startSpeaking(speakBtn, stripMarkdownForSpeech(answer));
        }
      },
      (sources) => {
        earlySources = sources;
      }
    );

    if (earlySources) {
      // Nachtrag statt Neu-Rendern: dieselben Objekte, die attachAnswerSources
      // oben schon verteilt hat (Sidebar, Zitat-Karten), bekommen jetzt ihre
      // Hervorhebungen - ein späterer Klick auf "[n]" zeigt dann den
      // passenden Ausschnitt, auch wenn die Karte schon vorher geöffnet war.
      applyDoneSources(assistantBubble, earlySources, doneEvent.sources);
    } else {
      // Fallback, falls das "sources"-Event wider Erwarten nie ankam.
      attachAnswerSources(assistantBubble, doneEvent.sources);
      renderSidebarSources();
    }
    Object.assign(turn, { answer: finalAnswer, sources: earlySources || doneEvent.sources });
    conversationHistory.push(turn);
    bubbleByTurn.set(turn, assistantBubble);
    saveConversationHistory();
    // Lesezeit der neuen Antwort beginnt jetzt (nur bei Erfolg; ein Fehler lässt sie weiterlaufen).
    readClock.reset();
    // Fix (2026-08-31): attachConversationHandoff (siehe appendEditSourceLink/
    // appendViewSourceLink) prüft beim Bauen der Sidebar-Links
    // conversationHistory.length, um zu entscheiden, ob ein Handoff-Token
    // angehängt wird - die obigen renderSidebarSources()-Aufrufe liefen aber
    // VOR dem push() oben, sahen die gerade abgeschlossene Antwort also noch
    // nicht. Betraf v.a. die allererste Frage einer Konversation
    // (conversationHistory dort noch leer): der "Quelle bearbeiten"-Link
    // bekam kein Token und damit auch keine mitgenommene Konversation im
    // Ziel-Tab. Erneutes Rendern mit jetzt korrekt gefüllter
    // conversationHistory behebt das.
    renderSidebarSources();
    if (langSwitched && !earlySources) refreshCitedSourceSummaries().catch(() => {});
  } catch (err) {
    const retry = () => {
      userMessage.remove();
      assistantMessage.remove();
      questionSentInConversation = conversationHistory.length > 0;
      questionInput.value = question;
      pendingViaVoice = viaVoice;
      setLang(getLang()); // verwirft einen noch ladenden Sprachwechsel
      questionForm.requestSubmit();
    };
    renderAskError(assistantBubble, err, retry);
    // Die Meldung steht sofort da; erst danach folgt sie der Sprache der Frage.
    // Nur bei Texten, die auch im Wörterbuch stehen (sonst mischen sich Sprachen).
    const key = err.status === 429 ? 'index.rateLimited' : err.fromStream ? 'index.askFailed' : null;
    const detectedLang = key && detectTextLanguage(question);
    if (detectedLang && detectedLang !== getLang()) {
      // Ohne await: ein hängendes Wörterbuch hielte sonst pendingAsks fest.
      setLang(detectedLang).then(() => {
        if (getLang() !== detectedLang || !assistantMessage.isConnected) return;
        renderAskError(assistantBubble, new Error(t(key)), retry);
        showLangSwitchNotice(assistantMessage);
      });
    }
  } finally {
    pendingAsks -= 1;
  }
});

// --- Note der Konversation (Idee 31a81645) ---------------------------------
let pendingAsks = 0;
// Echte Sichtzeit der letzten Antwort (nur sichtbarer Tab zählt).
const readClock = createReadClock();
document.addEventListener('visibilitychange', () => readClock.onVisibility());

// Nur der Browser-Tab merkt sich "gezeigt/abgelehnt" (sessionStorage), nichts bleibt dauerhaft;
// bei gesperrtem Speicher gilt die Modul-Variable (höchstens einmal je Seitenaufruf).
const promptMemory = {};
function readPromptFlag(key) {
  try {
    const v = sessionStorage.getItem(key);
    if (v !== null) return v;
  } catch (err) {
    // gesperrt: Rückfall unten
  }
  return promptMemory[key] ?? null;
}
function writePromptFlag(key, value) {
  promptMemory[key] = value;
  try {
    sessionStorage.setItem(key, value);
  } catch (err) {
    // gesperrt: nur Modul-Variable
  }
}

function conversationNote() {
  return conversationHistory.find((turn) => Number.isInteger(turn.conversation_rating))?.conversation_rating ?? null;
}

function isShown(node) {
  return node.getClientRects().length > 0;
}

function maybeAskForRating() {
  const ask = shouldAskForRating({
    turns: conversationHistory,
    pendingAsks,
    ratingInFlight: isRatingInFlight(),
    inputEmpty: questionInput.value.trim() === '',
    listening: isListening,
    speaking: activeSpeakButton !== null,
    blockingOpen: [...document.querySelectorAll('dialog, .popover, .footer-panel')].some(isShown),
    shown: readPromptFlag('ratingPromptShown') === conversationId,
    dismissed: readPromptFlag('ratingPromptDismissed') === '1',
    readMs: readClock.elapsed(),
  });
  if (!ask) return;
  const logTurn = conversationHistory.findLast((turn) => typeof turn.log_id === 'string' && turn.log_id !== '');
  openConversationRating({
    logId: logTurn.log_id,
    question: conversationHistory[0].question,
    onRated: (note) => {
      // Die Kopie je Turn gibt es nur im Browser: das Handoff schneidet alte Turns ab.
      conversationHistory.forEach((turn) => {
        Object.assign(turn, { rating: note, conversation_rating: note });
        bubbleByTurn.get(turn)?.querySelector('.answer-rating')?.showRating?.(note);
      });
      saveConversationHistory();
    },
    onDismiss: () => writePromptFlag('ratingPromptDismissed', '1'),
  });
  // Erst nach erfolgreichem showModal(): wirft es, bleibt die Konversation unmarkiert.
  writePromptFlag('ratingPromptShown', conversationId);
}

// Desktop: Maus verlässt die Seite nach oben. Handy: Rückkehr in den Tab. Nicht im Embed.
if (!embedExpandButton) {
  const coarse = () => window.matchMedia('(pointer: coarse)').matches;
  document.documentElement.addEventListener('mouseleave', (e) => {
    if (e.clientY <= 0 && !coarse()) maybeAskForRating();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && coarse()) maybeAskForRating();
  });
}

// Fix (2026-09-01, real gemeldet: Frage verschwand nach kurzem Aufblitzen,
// keine Antwort): stand vorher VOR der obigen questionForm.addEventListener
// ('submit', ...)-Registrierung - requestSubmit() löste das "submit"-Event
// zu diesem Zeitpunkt bereits synchron aus, aber ohne den JS-Handler (der
// e.preventDefault() aufruft) griff die native Browser-Formular-Absendung
// (echter GET-Reload derselben Seite, da #question-form kein eigenes
// action/method hat) - genau das erklärt Bild-Flackern + verschwundene
// Frage + nie ankommende Antwort. Muss deshalb NACH dem obigen
// addEventListener('submit', ...) stehen.
const askParam = consumeAskParam();
if (askParam) {
  questionInput.value = askParam;
  // Siehe Kommentar bei turnstileReadyPromise oben - ohne dieses Warten
  // feuert requestSubmit() oft mit noch leerem Captcha-Token. Zeitlich
  // gedeckelt (Muster wie turnstile.js:getToken) - lädt Cloudflares
  // externes Skript aus irgendeinem Grund nie (z.B. Netzwerkproblem,
  // Ad-Blocker), würde sonst nie abgesendet, statt wenigstens mit einer
  // erkennbaren Fehlermeldung zu scheitern.
  await Promise.race([turnstileReadyPromise, new Promise((resolve) => setTimeout(resolve, 5000))]);
  questionForm.requestSubmit();
}

// pending: Quellen einer Antwort, die noch nicht im Verlauf steht.
async function refreshCitedSourceSummaries(pending = []) {
  if (conversationCitedSources.size === 0) return;
  const lang = getLang();
  const res = await fetch('/api/sources?include_text=false', { headers: { 'X-Lang': lang } });
  if (!res.ok) return;
  const currentSources = await res.json();
  if (getLang() !== lang) return; // inzwischen erneut umgeschaltet, der spätere Abruf gilt
  const summaryBySourceId = new Map(currentSources.map((s) => [s.id, s.summary]));
  const update = (s) => {
    if (summaryBySourceId.has(s.source_id)) {
      s.summary = summaryBySourceId.get(s.source_id) || null;
    }
  };
  conversationCitedSources.forEach(update);
  pending.forEach(update);
  // Jeder Ausschnitt ist ein eigenes Objekt: auch die Quellenkarten [n] brauchen den neuen Text.
  conversationHistory.forEach((turn) => (turn.sources || []).forEach(update));
  saveConversationHistory();
  renderSidebarSources();
}

document.addEventListener('i18n:changed', () => {
  // Der Platzhalter wird normalerweise per data-i18n-placeholder gesetzt,
  // das kennt aber nicht den "fortsetzen"-Zustand nach der ersten Frage -
  // bei einem Sprachwechsel mitten im Gespräch sonst falsch zurückgesetzt.
  if (chatMessages.children.length > 0) {
    questionInput.placeholder = t('index.questionPlaceholderContinue');
  }
  // Die KI-Zusammenfassungen in der "Verwendete Quellen"-Sidebar sind
  // sprachabhängig (summary_de/summary_en) - bei Sprachwechsel neu laden,
  // statt die zuvor in der alten Sprache eingesammelten Texte stehen zu
  // lassen.
  refreshCitedSourceSummaries();
  rerenderConversation();
});
