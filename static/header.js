import { initI18n, t } from '/i18n.js';
import { initAuth, hasRole, onAuthChange } from '/auth.js';
import { initMoreMenu, moreMenuState, navFitsInOneRow } from '/nav-more.js';

// Gemeinsame Navigation (Backlog 2026-07-30): früher auf jeder Seite als
// vier identische <a>-Blöcke von Hand kopiert - ein vergessenes Update an
// einer einzelnen Stelle (z.B. die anfangs fehlende CSS-Regel fürs
// Fragen-Log-Icon) blieb dadurch leicht unbemerkt. Jetzt eine einzige
// Quelle: jede Seite liefert nur noch ein leeres <header id="site-header">
// mit den beiden bereits bestehenden Platzhaltern (#lang-switcher,
// #auth-widget) - dieses Modul baut Markenname + die vier Sprungicons
// drumherum auf. Die beiden Platzhalter werden per appendChild verschoben
// (nicht neu erzeugt) - das funktioniert unabhängig davon, ob i18n.js/
// auth.js zu diesem Zeitpunkt schon hineingerendert haben oder nicht, da
// appendChild einen bestehenden Knoten samt Inhalt an die neue Stelle
// verschiebt, statt ihn zu klonen.

const CONVERSATION_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"></path>' +
  '</svg>';

const IMPORT_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16.5a1 1 0 0 1-1 1H6.5A2.5 2.5 0 0 1 4 18V5.5Z"></path>' +
  '<path d="M6.5 3A2.5 2.5 0 0 0 4 5.5V18a2.5 2.5 0 0 0 2.5 2.5H19"></path>' +
  '<line x1="8" y1="7" x2="16" y2="7"></line>' +
  '<line x1="8" y1="11" x2="16" y2="11"></line>' +
  '</svg>';

// Backlog #97 (Nachtrag): eine Sprechblase mit kleinem Uhr-Abzeichen -
// "Sprechblase kombiniert mit einem Log-Icon", bewusst anders als das reine
// Sprechblasen-Icon der Konversation und der reine Uhr-Kreis des
// Änderungs-Logs, damit alle drei auf einen Blick unterscheidbar bleiben.
const QUESTION_LOG_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M4 4h10a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H8l-3.5 3v-3H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z"></path>' +
  '<circle cx="17.5" cy="16.5" r="6" fill="var(--color-bg)" stroke="none"></circle>' +
  '<circle cx="17.5" cy="16.5" r="5.2"></circle>' +
  '<polyline points="17.5 13.8 17.5 16.5 19.8 17.8"></polyline>' +
  '</svg>';

// Backlog (2026-08-01, Nutzerwunsch): Stift (Bearbeiten/Änderungen) statt
// nur einer reinen Uhr - dieselbe Bauweise wie QUESTION_LOG_ICON oben
// (Hauptform oben links, kleines Uhr-Abzeichen unten rechts mit
// Hintergrund-Ausstanzung), damit die Bedeutung "Log von Änderungen über
// die Zeit" auf einen Blick klar wird statt nur "Zeit" zu zeigen.
const CHANGELOG_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
  '<g transform="translate(-1.5,-1.5) scale(0.7)">' +
  '<path d="M12 20h9"></path>' +
  '<path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4Z"></path>' +
  '</g>' +
  '<circle cx="17.5" cy="16.5" r="6" fill="var(--color-bg)" stroke="none"></circle>' +
  '<circle cx="17.5" cy="16.5" r="5.2"></circle>' +
  '<polyline points="17.5 13.8 17.5 16.5 19.8 17.8"></polyline>' +
  '</svg>';

// Nutzerwunsch (2026-08-26): erster Entwurf kombinierte Glühbirne + Stift-
// Abzeichen (gleiche Bauweise wie CHANGELOG_ICON), war bei 20px aber zu
// überladen - Hauptform und Abzeichen waren beide kaum noch erkennbar.
// Nutzerfeedback (2026-08-26): "Icon sieht noch nicht gut aus" - neuer
// Vorschlag mit nur einer Hauptform statt zwei ineinander verschachtelten
// Motiven: ein schreibender Stift mit kleinem Funken/Idee-Symbol (verzichtet
// bewusst auf die Glühbirne als eigene Form, da beide Motive bei 20px nicht
// gleichzeitig lesbar blieben).
const CREATIVE_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M12 20h9"></path>' +
  '<path d="M16.376 3.622a1 1 0 0 1 3.002 3.002L7.368 18.635a2 2 0 0 1-.855.506l-2.872.838a.5.5 0 0 1-.62-.62l.838-2.872a2 2 0 0 1 .506-.855z"></path>' +
  '<line x1="4.5" y1="2.3" x2="4.5" y2="6.7"></line>' +
  '<line x1="2.3" y1="4.5" x2="6.7" y2="4.5"></line>' +
  '</svg>';

// Nutzerwunsch (2026-08-23): "Explore"-Modus - minimalistisches Netzwerk-
// Glyph (drei verbundene Knoten), gleicher Stroke-Stil wie CONVERSATION_
// ICON/IMPORT_ICON oben (stroke-width 2, kein Uhr-Abzeichen nötig).
// Nutzerfeedback: die Knoten-Kreise wirkten bei dieser winzigen Größe wie
// ausgefüllte schwarze Punkte statt echter Kreise - fill="var(--color-bg)"
// "stanzt" die Füllung frei (gleiches Muster wie das Uhr-Abzeichen bei
// QUESTION_LOG_ICON/CHANGELOG_ICON oben), passt sich damit auch automatisch
// an Dark Mode an, statt hart auf Weiß zu setzen.
const EXPLORE_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  // Verbindungen als je drei Punkte (Nulllängen-Striche mit runden Enden),
  // symmetrisch um die Linienmitte, mit Abstand zum Knotenrand. Dafür sind
  // die Knoten kleiner und weiter auseinander als bei einem Icon mit
  // durchgezogenen Linien.
  '<path stroke-width="1.6" d="M9.7 5.5h.01M12 5.5h.01M14.3 5.5h.01' +
  'M7.41 9.98h.01M8.5 12h.01M9.59 14.03h.01' +
  'M16.59 9.98h.01M15.5 12h.01M14.41 14.03h.01"></path>' +
  '<circle cx="5" cy="5.5" r="2.2" fill="var(--color-bg)"></circle>' +
  '<circle cx="19" cy="5.5" r="2.2" fill="var(--color-bg)"></circle>' +
  '<circle cx="12" cy="18.5" r="2.2" fill="var(--color-bg)"></circle>' +
  '</svg>';

// Idee dce2e57f: Testbereich für System-Admins - drei Spalten (Varianten).
const VARIANTEN_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
  '<rect x="3" y="4" width="4.5" height="16" rx="1"></rect>' +
  '<rect x="9.75" y="4" width="4.5" height="16" rx="1"></rect>' +
  '<rect x="16.5" y="4" width="4.5" height="16" rx="1"></rect>' +
  '</svg>';

// Idee 6c29251b: Antwortbewertung (nur System-Admins) - Siegerpodest.
const ANSWER_REVIEW_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
  '<rect x="2.5" y="12" width="5.5" height="8" rx="1"></rect>' +
  '<rect x="9.25" y="5" width="5.5" height="15" rx="1"></rect>' +
  '<rect x="16" y="9" width="5.5" height="11" rx="1"></rect>' +
  '</svg>';

// Idee 9d6a8257: Auswertung der Antwort-Varianten (nur System-Admins) - Blasen.
const EVALUATION_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
  '<circle cx="7.5" cy="15.5" r="3.5"></circle>' +
  '<circle cx="15" cy="8.5" r="4.5"></circle>' +
  '<circle cx="18.5" cy="17.5" r="2"></circle>' +
  '</svg>';

// Drei Punkte im Kreis: Knopf des "Mehr"-Menüs auf dem Handy.
const MORE_ICON =
  '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<circle cx="6" cy="12" r="1.2" fill="currentColor"></circle>' +
  '<circle cx="12" cy="12" r="1.2" fill="currentColor"></circle>' +
  '<circle cx="18" cy="12" r="1.2" fill="currentColor"></circle>' +
  '</svg>';

// gated: Rolle, ab der der Link sichtbar ist (siehe updateNavVisibility;
// Fragen-Log nur System-Admins, Änderungslog Quellen-Pfleger:innen, Antwortbewertung Antwort-Qualitätsprüfer:innen) - Konversation und Quellenverzeichnis bleiben für
// alle Besucher:innen sichtbar.
// badge: Backlog (2026-08-02) - Warn-Badge, falls mindestens eine Quelle
// einen defekten Link hat (siehe updateBrokenLinksBadge unten), damit das
// von JEDER Seite aus auffällt, nicht erst nach dem Öffnen der
// Quellenübersicht.
// more: Idee dce2e57f - wandert der Eintrag, sobald die Leiste nicht in
// eine Zeile passt (syncNavCollapse), aus der Leiste in das "Mehr"-Menü (siehe nav-more.js); am Desktop bleibt er in der Leiste.
const NAV_LINKS = [
  { id: 'conversation-link', href: '/', icon: CONVERSATION_ICON, titleKey: 'index.viewConversation', gated: false, wordKey: 'nav.word.conversation' },
  { id: 'creative-link', href: '/creative.html', icon: CREATIVE_ICON, titleKey: 'index.viewCreative', gated: false, wordKey: 'nav.word.creative' },
  { id: 'explore-link', href: '/explore.html', icon: EXPLORE_ICON, titleKey: 'index.viewExplore', gated: false, more: true, wordKey: 'nav.word.explore' },
  { id: 'import-link', href: '/import.html', icon: IMPORT_ICON, titleKey: 'index.viewSources', gated: false, badge: true, wordKey: 'nav.word.sources' },
  { id: 'question-log-link', href: '/question-log.html', icon: QUESTION_LOG_ICON, titleKey: 'index.viewQuestionLog', gated: 'system_admin', more: true, wordKey: 'nav.word.questions' },
  { id: 'changelog-link', href: '/changelog.html', icon: CHANGELOG_ICON, titleKey: 'index.viewChangelog', gated: 'quellen_pfleger', more: true, wordKey: 'nav.word.changes' },
  { id: 'varianten-link', href: '/varianten', icon: VARIANTEN_ICON, titleKey: 'index.viewVarianten', gated: 'system_admin', more: true, wordKey: 'nav.word.variants' },
  { id: 'answer-review-link', href: '/answer-review.html', icon: ANSWER_REVIEW_ICON, titleKey: 'index.viewAnswerReview', gated: 'antwort_pruefer', more: true, wordKey: 'nav.word.review' },
  { id: 'evaluation-link', href: '/evaluation.html', icon: EVALUATION_ICON, titleKey: 'index.viewEvaluation', gated: 'system_admin', more: true, wordKey: 'nav.word.stats' },
];

// Gleiches Warndreieck-Motiv wie das bestehende Vorbild für fehlgeschlagene
// Imports (static/import.html, #jobs-icon-warning).
const NAV_WARNING_BADGE_ICON =
  '<svg viewBox="0 0 24 24" width="9" height="9" fill="none" stroke="currentColor" ' +
  'stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M12 3.5 2 20h20L12 3.5z"></path>' +
  '<line x1="12" y1="9.5" x2="12" y2="14"></line>' +
  '<circle cx="12" cy="17" r="0.6" fill="currentColor" stroke="none"></circle>' +
  '</svg>';

// Kurzes Wort unter dem Kreis (Idee be0d439f): am Handy gibt es keinen Tooltip. aria-label nennt den Bereich schon.
function navWord() {
  const word = document.createElement('span');
  word.className = 'nav-word';
  word.setAttribute('aria-hidden', 'true');
  return word;
}

function buildNavLink({ id, href, icon, gated, badge, more }) {
  const a = document.createElement('a');
  a.id = id;
  a.href = href;
  if (gated) a.classList.add('hidden');
  if (more) a.classList.add('nav-more-item');
  a.innerHTML = icon;
  a.appendChild(navWord());
  if (badge) {
    const badgeEl = document.createElement('span');
    badgeEl.id = `${id}-badge`;
    badgeEl.className = 'nav-warning-badge hidden';
    badgeEl.innerHTML = NAV_WARNING_BADGE_ICON;
    a.appendChild(badgeEl);
  }
  return a;
}

// Backlog (2026-08-02): Anzahl Quellen mit defektem Link (aus dem
// wöchentlichen Hintergrund-Check, app/main.py) fürs Badge am
// "Quellen"-Menüpunkt holen - nur für Pfleger:innen/Admins relevant, der
// Endpoint ist entsprechend rollen-geschützt (GET /api/sources/broken-
// links-count liefert für alle anderen ohnehin 403).
async function updateBrokenLinksBadge(visible) {
  const badgeEl = document.getElementById('import-link-badge');
  if (!badgeEl) return;
  if (!visible) {
    badgeEl.classList.add('hidden');
    return;
  }
  try {
    const res = await fetch('/api/sources/broken-links-count');
    if (!res.ok) return;
    const data = await res.json();
    badgeEl.classList.toggle('hidden', !(data.count > 0));
  } catch (err) {
    // Netzwerkfehler: Badge bleibt im letzten bekannten Zustand.
  }
}

// WCAG 2.5.3: der zugängliche Name enthält das sichtbare Wort.
function navLabel(word, title) {
  return title.toLowerCase().includes(word.toLowerCase()) ? title : `${word}: ${title}`;
}

function applyNavTexts() {
  NAV_LINKS.forEach(({ id, titleKey, wordKey }) => {
    const el = document.getElementById(id);
    if (!el) return;
    const label = t(titleKey);
    el.title = label;
    el.setAttribute('aria-label', navLabel(t(wordKey), label));
    el.querySelector('.nav-word').textContent = t(wordKey);
  });
  document.querySelector('.header-actions')?.setAttribute('aria-label', t('nav.main'));
  const moreButton = document.getElementById('nav-more-button');
  if (moreButton) {
    moreButton.title = t('nav.moreTitle');
    moreButton.setAttribute('aria-label', navLabel(t('nav.more'), t('nav.moreTitle')));
    moreButton.querySelector('.nav-word').textContent = t('nav.more');
  }
  document.getElementById('nav-more-menu')?.setAttribute('aria-label', t('nav.moreTitle'));
  syncMoreMenu();
  const brandName = document.querySelector('#brand-link .brand-name');
  if (brandName) brandName.textContent = t('index.brandName');
  syncNavCollapse();
}

// Idee dce2e57f: Einträge des Mehr-Menüs neu aufbauen (Rolle und Sprache
// können sich ändern); ohne sichtbare Einträge verschwindet der Knopf.
function syncMoreMenu() {
  const wrapper = document.getElementById('nav-more');
  const menu = document.getElementById('nav-more-menu');
  if (!wrapper || !menu) return;
  const { entries, showButton } = moreMenuState(NAV_LINKS, hasRole);
  wrapper.hidden = !showButton;
  menu.replaceChildren(
    ...entries.map(({ href, icon, titleKey }) => {
      const a = document.createElement('a');
      a.href = href;
      a.className = 'nav-more-link';
      const label = document.createElement('span');
      label.textContent = t(titleKey);
      a.insertAdjacentHTML('afterbegin', icon);
      a.appendChild(label);
      return a;
    }),
  );
  if (!showButton) menu.hidden = true;
  syncNavCollapse();
}

// Idee a31f86f0: Mehr-Menü statt Symbolleiste, sobald Marke + Symbole nicht in
// eine Zeile passen. Klasse erst entfernen, dann synchron messen (kein Paint
// dazwischen, kein Flackern). Die Marke zählt immer mit vollem Namen.
function syncNavCollapse() {
  const header = document.getElementById('site-header');
  const nav = header?.querySelector('.header-actions');
  const brand = header?.querySelector('h1');
  if (!nav || !brand || !document.getElementById('nav-more')) return;
  header.classList.remove('site-header--nav-collapsed');
  const name = brand.querySelector('.brand-name');
  const cs = getComputedStyle(header);
  const brandWidth = brand.offsetWidth + (name ? name.scrollWidth - name.offsetWidth : 0);
  const fits = navFitsInOneRow({
    available: header.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight),
    brand: brandWidth,
    items: [...nav.children].map((el) => el.offsetWidth),
    gap: parseFloat(getComputedStyle(nav).columnGap) || 0,
    headerGap: parseFloat(cs.columnGap) || 0,
  });
  header.classList.toggle('site-header--nav-collapsed', !fits);
}

function updateNavVisibility() {
  NAV_LINKS.filter((link) => link.gated).forEach(({ id, gated }) => {
    document.getElementById(id)?.classList.toggle('hidden', !hasRole(gated));
  });
  syncMoreMenu();
  // Das Badge der defekten Links bleibt bei Quellen-Pfleger:innen.
  updateBrokenLinksBadge(hasRole('quellen_pfleger'));
}

function renderHeaderShell() {
  const header = document.getElementById('site-header');
  if (!header) return;

  const langSwitcher = document.getElementById('lang-switcher');
  const authWidget = document.getElementById('auth-widget');

  const h1 = document.createElement('h1');
  const brand = document.createElement('a');
  brand.href = '/';
  brand.id = 'brand-link';
  brand.className = 'brand-link';
  // Fix: Klick auf den Marken-Namen soll immer eine LEERE Konversation
  // öffnen, statt (wie ein normaler Klick auf "/") die zuletzt gespeicherte
  // Konversation wiederherzustellen (siehe CONVERSATION_STORAGE_KEY in
  // question.js - der Schlüsselname muss hier übereinstimmen). War vorher
  // in init-footer.js an das statische #brand-link gebunden - jetzt direkt
  // hier bei der Erzeugung, da das Element erst asynchron entsteht und ein
  // Listener von außen es sonst u.U. verpassen würde.
  brand.addEventListener('click', () => {
    sessionStorage.removeItem('conversationHistory');
  });
  const dot = document.createElement('span');
  dot.className = 'brand-dot';
  dot.setAttribute('aria-hidden', 'true');
  const name = document.createElement('span');
  name.className = 'brand-name';
  brand.append(dot, name);
  h1.appendChild(brand);

  const actions = document.createElement('nav');
  actions.className = 'header-actions';
  actions.setAttribute('aria-label', t('nav.main'));
  NAV_LINKS.forEach((link) => actions.appendChild(buildNavLink(link)));
  // Idee dce2e57f: "Mehr"-Menü, nur auf dem Handy sichtbar (style.css).
  const moreWrapper = document.createElement('div');
  moreWrapper.id = 'nav-more';
  moreWrapper.className = 'nav-more';
  moreWrapper.hidden = true;
  const moreButton = document.createElement('button');
  moreButton.type = 'button';
  moreButton.id = 'nav-more-button';
  moreButton.className = 'nav-more-button';
  moreButton.setAttribute('aria-haspopup', 'true');
  moreButton.setAttribute('aria-controls', 'nav-more-menu');
  moreButton.innerHTML = MORE_ICON;
  moreButton.appendChild(navWord());
  const moreMenu = document.createElement('div');
  moreMenu.id = 'nav-more-menu';
  moreMenu.className = 'popover nav-more-menu';
  moreWrapper.append(moreButton, moreMenu);
  actions.appendChild(moreWrapper);
  initMoreMenu({ doc: document, wrapper: moreWrapper, button: moreButton, menu: moreMenu });
  if (langSwitcher) actions.appendChild(langSwitcher);
  if (authWidget) actions.appendChild(authWidget);

  header.replaceChildren(h1, actions);
}

// Nutzerwunsch (2026-08-23): der Marken-NAME (nicht der Punkt) soll sich
// elegant ausblenden, sobald der (sticky, siehe style.css #site-header)
// Header beim Herunterscrollen wirklich "geklebt" ist - d.h. sein oberer
// Rand hat den Sticky-Versatz (CSS top) erreicht. Jede Aufwärtsbewegung -
// unabhängig davon, wie tief man auf der Seite gescrollt hat - blendet ihn
// sofort wieder ein, bewusst NICHT erst wieder am Seitenanfang (Nutzerwunsch:
// "wie diese modernen, eleganten Transitionen z.B. auf dem iPhone", analog
// zur Safari-Werkzeugleiste auf iOS). rAF-Throttling, damit der scroll-Handler
// nicht öfter als einmal pro Frame läuft.
function initStickyHeaderCollapse() {
  const header = document.getElementById('site-header');
  if (!header) return;
  const STUCK_TOLERANCE_PX = 4;
  // Nutzerwunsch (2026-08-31): auf dem Handy meldet der Browser beim
  // Scrollen mit aufliegendem Finger oft einzelne Pixel-Ticks in beide
  // Richtungen (Rubber-Banding/Feinzittern) - jeder einzelne Aufwärts-Tick
  // blendete den Header bisher SOFORT wieder ein, ein direkt folgender
  // Abwärts-Tick sofort wieder aus, sichtbar als Flackern in kurzer Folge.
  // Das Wiedereinblenden bekommt deshalb eine kurze Verzögerung (Debounce):
  // jeder Aufwärts-Tick setzt den Timer neu, jeder Abwärts-Tick verwirft
  // ihn sofort wieder - erst wenn für die gesamte Verzögerung ununterbrochen
  // nach oben gescrollt wurde, blendet der Header tatsächlich ein. Das
  // Ausblenden bleibt bewusst SOFORT (kein entsprechendes Flacker-Problem
  // dort, soll reaktionsschnell bleiben).
  const EXPAND_DELAY_MS = 150;
  let lastScrollY = window.scrollY;
  let ticking = false;
  let expandTimer = null;

  function update() {
    const currentScrollY = window.scrollY;
    const scrollingDown = currentScrollY > lastScrollY;
    // Fix (2026-09-23, per gemeldetem Flackern in der Konversationsansicht
    // bei 641-899px Breite - seit v0.68.1 wächst #chat-column dort mit dem
    // Antworttext und die SEITE SELBST scrollt statt eines intern
    // scrollenden #chat-messages, wodurch window.scrollY sich dort
    // überhaupt erst nennenswert ändert und dieser Pfad zum ersten Mal
    // wirklich durchlaufen wird): "scrollingUp" prüfte bisher nur
    // !scrollingDown, was auch einen Tick OHNE jede Bewegung (currentScrollY
    // === lastScrollY, z.B. ein Scroll-Event mit Delta 0 am Ende einer
    // Trackpad-Momentum-Geste) fälschlich als "nach oben gescrollt"
    // einstufte und den Wiedereinblende-Timer startete - lief ein
    // unmittelbar folgender ECHTER Abwärts-Tick dem knapp zuvor, wurde der
    // Timer zwar wieder verworfen, aber der kurze Zwischenzustand konnte je
    // nach Timing als sichtbares Aufflackern wahrgenommen werden.
    const scrollingUp = currentScrollY < lastScrollY;
    const stickyTop = parseFloat(getComputedStyle(header).top) || 0;
    const isStuck = header.getBoundingClientRect().top <= stickyTop + STUCK_TOLERANCE_PX;
    if (scrollingDown && isStuck) {
      clearTimeout(expandTimer);
      expandTimer = null;
      header.classList.add('site-header--compact');
    } else if (scrollingUp) {
      clearTimeout(expandTimer);
      expandTimer = setTimeout(() => {
        header.classList.remove('site-header--compact');
        expandTimer = null;
      }, EXPAND_DELAY_MS);
    }
    lastScrollY = currentScrollY;
    ticking = false;
  }

  window.addEventListener(
    'scroll',
    () => {
      if (!ticking) {
        ticking = true;
        requestAnimationFrame(update);
      }
    },
    { passive: true },
  );
}

export async function initHeader() {
  await initI18n();
  await initAuth();
  renderHeaderShell();
  applyNavTexts();
  updateNavVisibility();
  initStickyHeaderCollapse();
  const header = document.getElementById('site-header');
  if (header) new ResizeObserver(syncNavCollapse).observe(header);
  document.fonts?.ready.then(syncNavCollapse);
  document.addEventListener('i18n:changed', applyNavTexts);
  onAuthChange(updateNavVisibility);
}
