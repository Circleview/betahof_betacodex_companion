import { areaOf, logIdOf, track } from '/source-tracking.js?v=ec21da55';
import { t, getLang } from '/i18n.js';
import { renderMarkdown } from '/markdown.js';
import { currentUserEmail, hasRole } from '/auth.js';
import { MAGIC_ICON, displayTitle, isHiddenForLang, translatedBadge, isForeignText, languageName, sourceLinks, buildSourceLinkEls } from '/source-lang.js';
import { buildSourceTranslation } from '/source-translation.js';
import { createConversationHandoffToken } from '/conversation-handoff.js';

// Idee 9f755652: kein Import von /question.js mehr (er verdrahtet beim Laden die ganze Chat-Seite und
// bräche z. B. auf dem KI-Varianten-Test). Stattdessen übergibt question.js seinen Zustand per
// bindChatState; ohne Chat laufen die Funktionen hier mit leeren Vorgaben.
let conversationHistory = [];
let conversationCitedSources = new Map();
let saveConversationHistory = () => {};
let renderSidebarSources = () => {};
let questionInput = null;
let questionForm = null;
let getConversationId = () => null;

export function bindChatState(state) {
  ({
    conversationHistory, conversationCitedSources, saveConversationHistory, renderSidebarSources,
    questionInput, questionForm, getConversationId,
  } = state);
}

// Idee 313ad93d: Quellen-/Zitat-Darstellung aus question.js ausgelagert
// (Verhalten unverändert). Die Zyklus-Importe aus /question.js werden nur in
// Funktionen gelesen, nie beim Laden dieses Moduls.
const EXTERNAL_LINK_ICON =
  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>' +
  '<polyline points="15 3 21 3 21 9"></polyline>' +
  '<line x1="10" y1="14" x2="21" y2="3"></line>' +
  "</svg>";

// Backlog: LLM/Internet-Fallback bei dünner Quellenlage - dezente
// Kennzeichnung von Zitaten aus der Web-Fallback-Collection (siehe
// app/web_crawler.py), unterscheidbar von den kuratierten Quellen, aber
// bewusst klein/unaufdringlich (Nutzerwunsch).
const WEB_FALLBACK_ICON =
  '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<circle cx="12" cy="12" r="9"></circle>' +
  '<ellipse cx="12" cy="12" rx="4" ry="9"></ellipse>' +
  '<line x1="3" y1="12" x2="21" y2="12"></line>' +
  "</svg>";

const EDIT_ICON =
  '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M12 20h9"></path>' +
  '<path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4Z"></path>' +
  "</svg>";

// Backlog #75: eigenes Icon fürs reine Ansehen (statt EDIT_ICON zweckzu-
// entfremden, was "Bearbeiten" suggerieren würde) und statt EXTERNAL_LINK_ICON
// (steht bereits für den externen Original-Link direkt daneben) - ein Auge
// macht den Unterschied "unsere Quellenübersicht ansehen" vs. "Originalquelle
// öffnen" auf einen Blick klar.
// Anführungszeichen vor dem wörtlichen Quellentext, Gegenstück zum KI-Symbol (Nutzerwunsch 2026-12-19).
const QUOTE_ICON =
  '<svg viewBox="4 6 16 12" width="16" height="12" fill="currentColor" stroke="none">' +
  '<path d="M6 17h3l2-4V7H5v6h3zm8 0h3l2-4V7h-6v6h3z"></path></svg>';
const VIEW_ICON =
  '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8Z"></path>' +
  '<circle cx="12" cy="12" r="3"></circle>' +
  "</svg>";

// Gleiches Muster wie .jobs-bar-close (import.js/style.css) und
// .footer-panel-close (footer.js) - Schließen-Kreuz oben rechts.
const CLOSE_ICON =
  '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" ' +
  'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<line x1="18" y1="6" x2="6" y2="18"></line>' +
  '<line x1="6" y1="6" x2="18" y2="18"></line>' +
  '</svg>';

function hasPflegerRole() {
  return hasRole('quellen_pfleger');
}

// Nutzerwunsch (2026-08-30): "Quelle ansehen/bearbeiten" öffnet /import.html
// in einem neuen Tab (siehe Kommentar bei appendViewSourceLink unten) - dort
// ist die laufende Konversation bisher verloren. Statt window.open()/Klick-
// Interzeption (würde Mittelklick/Strg-Klick/"In neuem Fenster öffnen"
// brechen) wird a.href im Hintergrund um ein Handoff-Token ergänzt, sobald
// es bereit ist ("Href-Aufwertung") - klickt jemand vorher, öffnet sich der
// Link einfach ohne Übernahme (heutiges Verhalten, kein Regressionsrisiko).
// import.js liest das Token und schreibt die Historie in sessionStorage
// (kein eigenes Rendering dort nötig) - ein späterer Klick auf den
// "Konversation"-Link im gemeinsamen Header lädt sie dann im selben Tab.
function attachConversationHandoff(anchor) {
  if (conversationHistory.length === 0) return;
  createConversationHandoffToken(conversationHistory, getConversationId()).then((token) => {
    if (!token) return;
    const url = new URL(anchor.href, window.location.origin);
    url.searchParams.set('handoff', token);
    anchor.href = url.toString();
  });
}

function appendEditSourceLink(container, sourceId) {
  if (!hasPflegerRole()) return;
  const a = document.createElement('a');
  a.href = `/import.html?edit=${encodeURIComponent(sourceId)}`;
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  a.className = 'external-link';
  const label = t('common.editSource');
  a.title = label;
  a.setAttribute('aria-label', label);
  a.innerHTML = EDIT_ICON;
  // Nutzerwunsch (2026-09-25): normaler Klick öffnet das Bearbeiten-Formular
  // direkt hier (Komponente aus source-edit.js), die Konversation bleibt
  // stehen. Mittelklick/Strg-Klick öffnen weiterhin die Quellenübersicht.
  a.addEventListener('click', (e) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    openSourceEditDialog(sourceId);
  });
  container.appendChild(a);
  attachConversationHandoff(a);
}

// Quelle (inkl. Volltext) und Autor:innen erst beim Öffnen laden, das Modul
// per dynamischem import() - normale Besucher:innen laden davon nichts.
// Gemeinsames Gerüst für Bearbeiten- und Lese-Dialog: Schließen-Kreuz,
// Ladehinweis, wird beim Schließen aus dem DOM entfernt.
function openSourceDialog(label) {
  const dialog = document.createElement('dialog');
  dialog.className = 'source-edit-dialog';
  dialog.setAttribute('aria-label', label);

  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'jobs-bar-close';
  const closeLabel = t('import.closeButtonTitle');
  closeBtn.title = closeLabel;
  closeBtn.setAttribute('aria-label', closeLabel);
  closeBtn.innerHTML = CLOSE_ICON;
  closeBtn.addEventListener('click', () => dialog.close());

  const status = document.createElement('p');
  status.className = 'edit-status';
  status.textContent = t('common.loadingSource');

  dialog.append(closeBtn, status);
  dialog.addEventListener('close', () => dialog.remove());
  document.body.appendChild(dialog);
  dialog.showModal();
  return { dialog, status };
}

async function fetchSource(sourceId) {
  const res = await fetch(`/api/sources/${encodeURIComponent(sourceId)}`, { headers: { 'X-Lang': getLang() } });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || res.statusText);
  }
  return res.json();
}

// Nutzerwunsch (2026-09-25): "Quelle ansehen" (Auge) öffnet eine Lese-
// Ansicht direkt in der Konversation statt der Quellenübersicht in einem
// neuen Tab - neue Tabs auf die eigene Domain fängt eine installierte App
// (manifest.json) ab und öffnet sie im App-Fenster. Geschützte Volltexte
// liefert der Server ohne Pfleger-Rolle leer (GET /api/sources/{id}).
async function openSourceViewDialog(sourceId, trackArea) {
  const { dialog, status } = openSourceDialog(t('common.viewSource'));
  // Idee ec21da55: Original-Link im Lese-Dialog zählt zum Bereich, aus dem er geöffnet wurde.
  dialog.dataset.trackArea = trackArea;
  try {
    const s = await fetchSource(sourceId);
    status.remove();
    dialog.appendChild(buildSourceReader(s));
  } catch (err) {
    status.textContent = t('common.errorPrefix') + err.message;
  }
}

// Nutzerwunsch (2026-09-26): KI-Icon, solange Zusammenfassung bzw.
// Schlagworte von der KI stammen und nicht von Hand überarbeitet sind (Idee daea2459: auch bei der Übersetzung).
function aiIcon(tooltipKey, svg = MAGIC_ICON) {
  const icon = document.createElement('span');
  icon.className = 'source-summary-icon';
  icon.innerHTML = svg;
  const tooltip = t(tooltipKey);
  icon.title = tooltip;
  icon.setAttribute('aria-label', tooltip);
  return icon;
}

export function buildSourceReader(s) {
  const article = document.createElement('article');
  article.className = 'source-reader';

  const heading = document.createElement('h2');
  heading.textContent = displayTitle(s);
  const readerBadge = translatedBadge(s);
  if (readerBadge) heading.append(' ', readerBadge);
  article.appendChild(heading);

  const meta = document.createElement('p');
  meta.className = 'source-reader-meta';
  const year = s.date ? s.date.split('-')[0] : null;
  meta.textContent = [(s.authors || []).join(', '), year].filter(Boolean).join(' · ');
  meta.append(...buildSourceLinkEls(s, { iconHtml: EXTERNAL_LINK_ICON, labeled: true }));
  article.appendChild(meta);

  function sectionHeading(labelKey) {
    const h3 = document.createElement('h3');
    h3.textContent = t(labelKey);
    return h3;
  }

  if (s.summary) {
    const p = document.createElement('p');
    p.textContent = s.summary;
    if (s.summary_ai_generated !== false) p.prepend(aiIcon('import.aiSummaryTooltip'), ' ');
    article.appendChild(sectionHeading('common.readerSummary'));
    article.appendChild(p);
  }
  if (s.key_terms && s.key_terms.length) {
    const p = document.createElement('p');
    p.className = 'source-reader-terms';
    p.textContent = s.key_terms.join(' · ');
    if (s.key_terms_ai_generated !== false) p.prepend(aiIcon('common.aiKeyTermsTooltip'), ' ');
    article.appendChild(sectionHeading('common.readerKeyTerms'));
    article.appendChild(p);
  }
  // Nutzerwunsch (2026-09-26): Volltext nur, wenn es gar keine Web-Quelle
  // gibt - sonst führt der Link oben zum Original.
  if (s.url || s.listen_url) return article;
  const text = document.createElement('div');
  text.className = 'source-reader-text';
  if (s.text) {
    // renderMarkdown escaped HTML (markdown.js), der Quelltext ist Nutzer-Inhalt.
    text.innerHTML = renderMarkdown(s.text);
  } else {
    // Gäste bekommen vom Server nie Volltext (Crawler-Schutz) - das ist nicht "kein Volltext hinterlegt".
    const guestOrNone = currentUserEmail() ? 'common.readerNoText' : 'common.readerLoginNote';
    text.textContent = t(s.restricted ? 'common.readerRestrictedNote' : guestOrNone);
  }
  article.appendChild(sectionHeading('common.readerFullText'));
  article.appendChild(text);
  return article;
}

async function openSourceEditDialog(sourceId) {
  const { dialog, status } = openSourceDialog(t('common.editSource'));

  // buildAuthorFields verweist per list="author-suggestions" auf diese Liste.
  const datalist = document.createElement('datalist');
  datalist.id = 'author-suggestions';

  const list = document.createElement('ul');
  list.className = 'source-edit-dialog-list';
  dialog.append(datalist, list);

  try {
    const [module, source, authorsRes] = await Promise.all([
      import('/source-edit.js'),
      fetchSource(sourceId),
      fetch('/api/authors', { headers: { 'X-Lang': getLang() } }),
    ]);
    const authors = authorsRes.ok ? await authorsRes.json() : [];
    module.setKnownAuthors(authors);
    datalist.replaceChildren(
      ...authors.map((author) => {
        const option = document.createElement('option');
        option.value = author.name;
        return option;
      })
    );
    status.remove();

    // Löschen wie in der Quellenübersicht mit Rückgängig-Leiste. Wird der
    // Dialog währenddessen geschlossen, gilt das Löschen als bestätigt.
    let pendingDeletion = null;
    async function deleteNow() {
      clearTimeout(pendingDeletion);
      pendingDeletion = null;
      const res = await fetch(`/api/sources/${encodeURIComponent(sourceId)}`, {
        method: 'DELETE',
        headers: module.jsonHeaders(),
      }).catch(() => null);
      if (res?.ok) updateCitedSource(sourceId, { deleted: true });
      dialog.close();
    }
    function renderPanel(isPendingDeletion) {
      list.replaceChildren(
        module.buildEditPanel(source, {
          pendingDeletion: isPendingDeletion,
          onSaved: (updated) => {
            updateCitedSource(sourceId, {
              title: updated.title,
              authors: updated.authors,
              date: updated.date,
              url: updated.url,
              listen_url: updated.listen_url,
              summary: updated.summary,
              url_reachable: updated.url_reachable,
              restricted: updated.restricted,
              text_lang: updated.text_lang,
              title_en: updated.title_en,
              text_lang_ai_generated: updated.text_lang_ai_generated,
              title_en_ai_generated: updated.title_en_ai_generated,
            });
            dialog.close();
          },
          onCancel: () => dialog.close(),
          onDelete: () => {
            pendingDeletion = setTimeout(deleteNow, module.UNDO_DURATION_MS);
            renderPanel(true);
          },
          onUndoDelete: () => {
            clearTimeout(pendingDeletion);
            pendingDeletion = null;
            renderPanel(false);
          },
        })
      );
    }
    dialog.addEventListener('close', () => {
      if (pendingDeletion) deleteNow();
    });
    renderPanel(false);
  } catch (err) {
    status.textContent = t('common.errorPrefix') + err.message;
  }
}

// Überträgt Änderungen aus dem Bearbeiten-Dialog auf die Konversation:
// Verlauf, Seitenleiste und offene Zitat-Karten zeigen denselben Stand.
// conversationHistory, conversationCitedSources und die Zitat-Buttons teilen
// sich dieselben Quellen-Objekte - Object.assign reicht für alle drei.
export function updateCitedSource(sourceId, changes) {
  conversationHistory.forEach((turn) =>
    (turn.sources || []).forEach((s) => {
      if (s.source_id === sourceId) Object.assign(s, changes);
    })
  );
  const cited = conversationCitedSources.get(sourceId);
  if (cited) Object.assign(cited, changes);
  saveConversationHistory();
  renderSidebarSources();
  document
    .querySelectorAll(`.citation-card-content[data-source-id="${CSS.escape(sourceId)}"]`)
    .forEach((wrapper) => {
      // Ohne Chat-Zustand (Fragen-Log, Antwortbewertung): die Quelle der Karte selbst aktualisieren.
      wrapper.refreshHeading(cited || Object.assign(wrapper.source, changes));
      if (changes.deleted) wrapper.querySelector('.citation-card-text .external-link:last-child')?.remove();
    });
  // Idee bb299e7a: Quellenlisten unter Antworten (die Chat-Seitenleiste baut renderSidebarSources neu auf).
  document
    .querySelectorAll(`.chat-sources-list details[data-source-id="${CSS.escape(sourceId)}"]`)
    .forEach((details) => details.refreshItem?.(changes));
  document.dispatchEvent(new CustomEvent('source:updated', { detail: { sourceId } }));
}

// Backlog #75: Gegenstück zu appendEditSourceLink für alle anderen
// Besucher:innen (inkl. anonym, inkl. Embed-Widget) - öffnet dieselbe
// Quellenübersicht, aber nur zum Ansehen statt im Bearbeiten-Modus.
// target="_blank" bricht auch innerhalb eines <iframe>-Embeds zuverlässig in
// einen echten Browser-Tab auf der normalen Website aus.
function appendViewSourceLink(container, sourceId) {
  const a = document.createElement('a');
  a.href = `/import.html?source=${encodeURIComponent(sourceId)}`;
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  a.className = 'external-link';
  const label = t('common.viewSource');
  a.title = label;
  a.setAttribute('aria-label', label);
  a.innerHTML = VIEW_ICON;
  // Normaler Klick: Lese-Dialog statt neuem Tab (siehe openSourceViewDialog).
  a.addEventListener('click', (e) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    const area = areaOf(a);
    // Auge = Leseansicht mit Zusammenfassung: eigene Klickart je Bereich (cite_reader, used_reader).
    if (area) track(`${area}_reader`, logIdOf(document));
    openSourceViewDialog(sourceId, area);
  });
  container.appendChild(a);
  attachConversationHandoff(a);
}

function appendSourceLink(container, source) {
  const sourceId = source.source_id;
  // Aus dem Bearbeiten-Dialog gelöscht (updateCitedSource) - Link liefe ins Leere.
  if (source.deleted || conversationCitedSources.get(sourceId)?.deleted) return;
  // Das Auge (Leseansicht) steht in der Titelzeile, siehe appendTitleText.
  if (hasPflegerRole()) appendEditSourceLink(container, sourceId);
}

// Nutzerwunsch: Quellen-Pfleger:innen/System-Admins sollen eine erkennbar
// unpassende Web-Fallback-Quelle direkt aus der Konversationsansicht
// ausschließen können, ohne erst über die Quellenübersicht/den dortigen
// Seiten-Akkordeon (siehe import.js) navigieren zu müssen - "schnell und
// einfach", da der bestehende exclude-Endpoint ohnehin voll reversibel ist
// (kein Löschen, nur ein Flag, siehe app/web_index.py:set_excluded), reicht
// ein einzelner Klick ohne Sicherheitsabfrage. Bewusst KEIN appendSourceLink()
// wie bei kuratierten Quellen - Web-Fallback-Chunks stehen NICHT im
// Quellenverzeichnis (kein sources.json-Eintrag, /import.html?edit=...
// würde ins Leere laufen).
function appendExcludeWebPageButton(container, s) {
  if (!hasPflegerRole() || !s.allowlist_entry_id) return;
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'external-link exclude-web-page-button';
  const label = t('common.excludeWebPage');
  btn.title = label;
  btn.setAttribute('aria-label', label);
  btn.innerHTML = EDIT_ICON;
  btn.addEventListener('click', async (e) => {
    // Verhindert, dass ein Klick innerhalb eines <summary> (siehe
    // buildSourcesList) zusätzlich das umgebende <details>-Element
    // auf-/zuklappt - analog appendAuthorLinks/appendTitleText.
    e.stopPropagation();
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const res = await fetch(
        `/api/web-allowlist/${s.allowlist_entry_id}/pages/${encodeURIComponent(s.source_id)}/exclude`,
        { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Lang': getLang() } }
      );
      if (!res.ok) {
        btn.disabled = false;
        return;
      }
      const excludedLabel = t('common.webPageExcluded');
      btn.title = excludedLabel;
      btn.setAttribute('aria-label', excludedLabel);
      btn.classList.add('exclude-web-page-button--done');
    } catch (err) {
      btn.disabled = false;
    }
  });
  container.appendChild(btn);
}

// Nutzerwunsch: der Titel selbst soll anklickbar sein (nicht nur das kleine
// Icon am Ende des Chunk-Ausschnitts) - so wie appendAuthorLinks für
// Autor:innen-Namen, hier aber zur Original-URL statt zum internen
// Autor:innen-Profil. Gilt einheitlich für kuratierte UND Web-Fallback-
// Quellen, sofern eine URL vorhanden ist (listen_url hat Vorrang, siehe
// citationUrl-Definitionen weiter unten).
function appendTitleText(container, s, toggle) {
  // Nutzerwunsch (2026-09-23): eine Quelle mit erkanntem defektem Link
  // (url_reachable === false, siehe Quellenverwaltung) soll auch hier
  // nicht mehr verlinkt werden - fällt auf denselben Pfad wie eine Quelle
  // ganz ohne URL zurück (reiner Titeltext, kein Link/Icon).
  if (s.deleted) {
    const span = document.createElement('span');
    span.className = 'source-deleted-title';
    span.textContent = `${displayTitle(s)} (${t('common.sourceDeletedBadge')})`;
    container.appendChild(span);
    return;
  }
  const badge = translatedBadge(s);
  // Nutzerwunsch 2026-12-19: der Titel öffnet nie eine Seite. In der Karte klappt er (mit Zusammenfassung)
  // einen Bereich auf, in der Liste ist er einfacher Text im <summary>.
  if (toggle) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'citation-title-toggle';
    btn.textContent = displayTitle(s);
    btn.setAttribute('aria-expanded', String(!toggle.panel.hidden)); // nach refreshHeading: Zustand des Bereichs
    btn.setAttribute('aria-controls', toggle.id);
    btn.addEventListener('click', () => {
      const open = toggle.panel.hidden;
      toggle.panel.hidden = !open;
      btn.setAttribute('aria-expanded', String(open));
    });
    container.appendChild(btn);
  } else {
    container.appendChild(document.createTextNode(displayTitle(s)));
  }
  // Link-Symbol neben dem Titel: Weg zum Original nur bei nicht fremdsprachigen Quellen;
  // fremdsprachige zeigen zwei beschriftete Links im Textbereich.
  if (!isForeignText(s)) {
    container.append(...buildSourceLinkEls(s, { iconHtml: EXTERNAL_LINK_ICON }));
  }
  // Nutzerwunsch 2026-12-19: ohne Webadresse steht hier das Auge (Leseansicht), für alle Rollen. Mit
  // Webadresse keins - die Leseansicht zeigte nur dieselbe Zusammenfassung wie die Karte.
  if (!s.url && !s.listen_url && !s.is_web_fallback) appendViewSourceLink(container, s.source_id);
  if (badge) container.append(' ', badge);
}

function truncateWords(text, maxWords) {
  const words = text.trim().split(/\s+/);
  if (words.length <= maxWords) {
    return text.trim();
  }
  return words.slice(0, maxWords).join(' ') + '…';
}

function appendAuthorLinks(container, authorNames) {
  authorNames.forEach((name, index) => {
    if (index > 0) container.appendChild(document.createTextNode(', '));
    const a = document.createElement('a');
    a.href = `/import.html?author=${encodeURIComponent(name)}`;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.className = 'citation-author-link';
    const label = t('common.viewAuthorProfile', { name });
    a.title = label;
    a.setAttribute('aria-label', label);
    a.textContent = name;
    // Verhindert, dass ein Klick auf den Link innerhalb eines <summary>
    // (siehe buildSourcesList) zusätzlich das umgebende <details>-Element
    // auf-/zuklappt.
    a.addEventListener('click', (e) => e.stopPropagation());
    container.appendChild(a);
  });
}

// Nutzerwunsch: fehlende Autor:innen/Datum sollen in der Konversationsansicht
// NICHT als "unbekannt"/"(ohne Datum)" angezeigt werden - das Fehlen einer
// Angabe nützt Nutzer:innen nichts und schmälert nur unnötig das Vertrauen
// in die Quelle. Fehlt eine Angabe, wird der jeweilige Teil einfach
// weggelassen statt eines Platzhaltertexts (anders als in der
// Quellenverwaltung, static/import.js, wo Quellen-Pfleger:innen genau das
// Fehlen erkennen müssen, um es zu beheben).
function appendCitationHeading(container, s, toggle) {
  appendTitleText(container, s, toggle);
  if (s.authors && s.authors.length) {
    container.appendChild(document.createTextNode(' – '));
    appendAuthorLinks(container, s.authors);
  }
  const year = s.date ? s.date.split('-')[0] : null;
  if (year) {
    container.appendChild(document.createTextNode(` (${year})`));
  }
}

function findHighlightRange(text, highlight) {
  const exactIndex = text.indexOf(highlight);
  if (exactIndex !== -1) return [exactIndex, exactIndex + highlight.length];

  // Das KI-Zitat kann Zeilenumbrüche/Mehrfach-Leerzeichen aus der
  // Originalquelle (z.B. PDF-Layoutumbrüche) leicht anders normalisiert
  // wiedergeben als der exakte Chunk-Text - deshalb zusätzlich mit
  // whitespace-toleranter Suche versuchen, bevor ganz auf Highlighting
  // verzichtet wird.
  const pattern = highlight
    .trim()
    .split(/\s+/)
    .map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'))
    .join('\\s+');
  if (!pattern) return null;
  const match = text.match(new RegExp(pattern, 'i'));
  return match ? [match.index, match.index + match[0].length] : null;
}

// Chunks beginnen ggf. mit der Kapitelüberschrift als Markdown-Zeile
// (# bis ###, siehe app/chunking.py) - im Auszug als Überschrift ohne #.
function splitLeadingHeading(text) {
  const m = /^#{1,3} (\S[^\n]*)\n?/.exec(text);
  return m ? { heading: m[1].trim(), body: text.slice(m[0].length) } : { heading: '', body: text };
}

// Backend-split_sentences hängt die Überschrift an den ersten Satz - das
// Highlight bekommt daher dieselbe Befreiung wie der Text.
function prepareExcerpt(text, highlight) {
  const { heading, body } = splitLeadingHeading(text);
  return { heading, body, highlight: highlight ? splitLeadingHeading(highlight).body : highlight };
}

// Idee 2bbcdbba: Quellenkarte zeigt rund 300 Tokens um das Zitat statt des ganzen Chunks (bis 900).
// Nur Anzeige - Suche, Antwort und Übersetzungs-Abruf nutzen weiter den ganzen Chunk.
// ponytail: Zeichen statt Tokens (gemessen 4,15 Zeichen je Token), ein Tokenizer im Browser lohnt nicht.
export const EXCERPT_MAX_CHARS = 1250;
// Satzende vor Großbuchstabe/Ziffer/Anführung; mindestens zwei Zeichen vor dem Punkt ("z. B." trennt nicht).
const SENTENCE_GAP = /(?<=[\p{L}\d)\]%]{2}[.!?…]["“”»)]*)\s+(?=["„“«(]?[\p{Lu}\d])|\n+/gu;

// [von, bis] des gezeigten Ausschnitts. Das Zitat [start, end] steht mittig und wird nie gekürzt; am
// Textrand bekommt die andere Seite den freien Platz. Schnitt am Satzende, sonst am Wortende.
export function excerptWindow(text, [start, end], max = EXCERPT_MAX_CHARS) {
  if (text.length <= max) return [0, text.length];
  const side = Math.max(0, max - (end - start)) / 2;
  let from = start - side;
  let to = end + side;
  if (from < 0) to -= from;
  if (to > text.length) from -= to - text.length;
  from = Math.max(0, Math.round(from));
  to = Math.min(text.length, Math.round(to));
  const sentences = [...text.matchAll(SENTENCE_GAP)];
  const words = [...text.matchAll(/\s+/g)];
  // Satzgrenze nur in der äußeren Hälfte des Umfelds, sonst ginge zu viel Kontext verloren.
  if (from > 0) {
    const cut = sentences.find((m) => m.index >= from && m.index + m[0].length <= (from + start) / 2)
      || words.find((m) => m.index >= from && m.index + m[0].length <= start);
    from = cut ? cut.index + cut[0].length : start;
  }
  if (to < text.length) {
    const cut = sentences.findLast((m) => m.index <= to && m.index >= (to + end) / 2)
      || words.findLast((m) => m.index <= to && m.index >= end);
    to = cut ? cut.index : end;
  }
  return [from, to];
}

// cut: Text ist schon der fertige Ausschnitt (KI-Übersetzung), {before, after} = dort fehlt Text ("…").
function appendTextWithHighlight(container, text, highlight, cut = null) {
  const range = highlight ? findHighlightRange(text, highlight) : null;
  const [start, end] = range || [0, 0];
  const [from, to] = cut ? [0, text.length] : excerptWindow(text, [start, end]);
  const add = (part) => {
    // Überschriften mitten im Ausschnitt als Kapitelzeile statt als rohes "## 7 ..." (ungerade Teile = Titel).
    part.split(/^#{1,3} (\S[^\n]*)\n?/m).forEach((piece, i) => {
      if (!piece) return;
      if (i % 2 === 0) { container.appendChild(document.createTextNode(piece)); return; }
      const chapter = document.createElement('strong');
      chapter.className = 'citation-card-chapter';
      chapter.textContent = piece;
      container.appendChild(chapter);
    });
  };
  const before = (cut ? cut.before : from > 0) ? '… ' : '';
  const after = (cut ? cut.after : to < text.length) ? ' …' : '';
  if (!range) {
    add(before + text.slice(from, to) + after);
    return;
  }
  add(before + text.slice(from, start));
  const mark = document.createElement('mark');
  mark.className = 'citation-highlight';
  mark.textContent = text.slice(start, end);
  container.appendChild(mark);
  add(text.slice(end, to) + after);
}

let summaryPanelCounter = 0;

function buildSummaryText(src) {
  const sp = document.createElement('p');
  if (src.summary_ai_generated !== false) sp.append(aiIcon('import.aiSummaryTooltip'), ' ');
  sp.append(src.summary);
  return sp;
}

// Nutzerwunsch 2026-12-19: kleine Textlinks am Ende der Zusammenfassung laden zum Lesen der Quelle ein
// (EN-UI bei fremdsprachiger Quelle zwei: Original und Google). Defekter Link: keine.
function buildSummaryLinks(src) {
  const links = sourceLinks(src);
  if (!links.length) return [];
  const row = document.createElement('p');
  row.className = 'citation-summary-links';
  links.forEach(({ href, label }) => {
    const a = document.createElement('a');
    a.href = href;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    a.classList.add('citation-summary-link');
    a.textContent = label;
    row.appendChild(a);
  });
  return [row];
}

export function buildSourceInfo(s, highlight) {
  const wrapper = document.createElement('div');
  wrapper.className = 'citation-card-content';
  wrapper.dataset.sourceId = s.source_id;
  wrapper.source = s;

  const heading = document.createElement('p');
  heading.className = 'citation-card-heading';
  if (s.is_web_fallback) {
    const badge = document.createElement('span');
    badge.className = 'web-fallback-badge';
    badge.innerHTML = WEB_FALLBACK_ICON;
    const label = t('common.webFallbackSourceTitle');
    badge.title = label;
    badge.setAttribute('aria-label', label);
    heading.appendChild(badge);
  }
  // Zusammenfassung (Oberflächensprache, KI-Icon wie in der Liste) direkt unter der Titelzeile, zugeklappt.
  let toggle;
  let summaryPanel = null;
  if (s.summary && !s.deleted) {
    summaryPanel = document.createElement('div');
    summaryPanel.className = 'citation-card-summary';
    summaryPanel.id = `citation-summary-${++summaryPanelCounter}`;
    summaryPanel.hidden = true;
    summaryPanel.append(buildSummaryText(s), ...buildSummaryLinks(s));
    toggle = { id: summaryPanel.id, panel: summaryPanel };
  }
  const webBadge = heading.firstChild;
  wrapper.refreshHeading = (src) => {
    heading.replaceChildren();
    if (webBadge && s.is_web_fallback) heading.appendChild(webBadge);
    // Nach Bearbeiten: neue Zusammenfassung zeigen; ohne Zusammenfassung oder gelöscht: kein Knopf, Bereich zu.
    const usable = summaryPanel && src.summary && !src.deleted;
    if (summaryPanel) {
      summaryPanel.replaceChildren();
      if (usable) summaryPanel.append(buildSummaryText(src), ...buildSummaryLinks(src));
      else summaryPanel.hidden = true;
    }
    appendCitationHeading(heading, src, usable ? toggle : undefined);
  };
  wrapper.refreshHeading(s);
  wrapper.appendChild(heading);
  if (summaryPanel) wrapper.appendChild(summaryPanel);

  const excerpt = document.createElement('p');
  excerpt.className = 'citation-card-text';
  // Rund 300 Tokens des Chunks, der beim Beantworten tatsächlich als Quelle
  // herangezogen wurde (Backlog #59), mit dem Zitat in der Mitte (excerptWindow).
  // Der beleg-relevante Satz (KI-Zitat oder lokales Fallback-Highlighting,
  // siehe app/main.py) wird darin zusätzlich optisch hervorgehoben - je
  // nachdem, WELCHES Vorkommen dieser Quelle im Antworttext aufgeklappt
  // wurde (`highlight`-Parameter), nicht pauschal dasselbe für die ganze
  // Quelle, da derselbe Chunk mehrere unterschiedliche Aussagen belegen kann.
  // Idee daea2459: Textteil in eigenem Träger, damit die KI-Übersetzung ihn ersetzen kann.
  const host = document.createElement('span');
  host.className = 'citation-card-body';
  function fillExcerpt(text, hl, cut) {
    const { heading: chapter, body, highlight: bodyHighlight } = prepareExcerpt(text, hl);
    host.replaceChildren();
    // Auch vor der KI-Übersetzung (Nutzerwunsch 2026-12-20), dort mit eigenem Tooltip: kein wörtlicher Text.
    const quoteIcon = text ? [aiIcon(cut ? 'common.translatedQuoteTooltip' : 'common.sourceQuoteTooltip', QUOTE_ICON), ' '] : [];
    if (!chapter) host.append(...quoteIcon);
    if (chapter) {
      const chapterEl = document.createElement('strong');
      chapterEl.className = 'citation-card-chapter';
      chapterEl.append(...quoteIcon, chapter);
      host.appendChild(chapterEl);
    }
    if (text) appendTextWithHighlight(host, body, bodyHighlight, cut);
  }
  fillExcerpt(s.text, highlight);
  if (isForeignText(s)) host.lang = s.text_lang;
  excerpt.appendChild(host);
  wrapper.appendChild(excerpt);
  // Übersetzt wird genau die Stelle, die auch das Original zeigt.
  const original = prepareExcerpt(s.text || '', highlight);
  const quoteRange = original.highlight ? findHighlightRange(original.body, original.highlight) : null;
  const [from, to] = excerptWindow(original.body, quoteRange || [0, 0]);
  const translation = buildSourceTranslation(s, {
    excerpt: original.body.slice(from, to),
    quote: quoteRange ? original.body.slice(...quoteRange) : '',
    aiIcon: () => aiIcon('common.translateAiTooltip'),
    showText: (result) => {
      if (result) fillExcerpt(result.translation, result.highlight, { before: from > 0, after: to < original.body.length });
      else fillExcerpt(s.text, highlight);
      host.lang = result ? 'en' : s.text_lang;
    },
  });
  // Reihenfolge in der EN-UI: Text, KI-Hinweis, eigene Zeile mit den Quellen-Links. Sonst hängen sie am Text.
  let linkRow = excerpt;
  if (translation) {
    linkRow = document.createElement('p');
    linkRow.className = 'citation-card-text citation-card-links';
    wrapper.append(translation, linkRow);
  }

  // Nutzerwunsch (2026-09-23): eine Quelle mit erkanntem defektem Link soll
  // nirgendwo mehr verlinkt werden, auch nicht hier am Ende des Chunk-
  // Ausschnitts.
  // citation-excerpt-link: bei offener Zusammenfassung ausgeblendet, dort stehen dieselben Links (style.css).
  linkRow.append(...buildSourceLinkEls(s, { iconHtml: EXTERNAL_LINK_ICON, className: 'external-link citation-excerpt-link', labeled: true }));
  // Web-Fallback-Chunks stehen NICHT im Quellenverzeichnis (kein
  // sources.json-Eintrag) - appendSourceLink würde auf einen 404 verlinken.
  // Der direkte Link zur Original-URL oben deckt "Quelle im Internet
  // aufsuchen" bereits ab, appendExcludeWebPageButton bietet stattdessen das
  // dortige Äquivalent zum Bearbeiten-Stift (schnelles Ausschließen einer
  // erkennbar unpassenden Quelle).
  if (s.is_web_fallback) {
    appendExcludeWebPageButton(excerpt, s);
  } else {
    appendSourceLink(linkRow, s);
  }

  return wrapper;
}

export function buildSourcesList(sources) {
  const sourcesList = document.createElement('ol');
  sourcesList.className = 'chat-sources-list';
  const buildItem = (s) => {
    const li = document.createElement('li');
    const details = document.createElement('details');
    details.dataset.sourceId = s.source_id;
    const summaryToggle = document.createElement('summary');
    appendCitationHeading(summaryToggle, s);
    details.appendChild(summaryToggle);
    // Gleicher Baustein wie in der Quellenkarte [n] (buildSummaryText/buildSummaryLinks), hier ohne den
    // zitierten Ausschnitt. Fehlt die Zusammenfassung (noch), auf den Chunk-Ausschnitt zurückfallen.
    const p = s.summary ? buildSummaryText(s) : document.createElement('p');
    if (!s.summary) {
      // Idee daea2459: nicht 100 Wörter Fremdsprache zeigen.
      p.textContent = isForeignText(s)
        ? t('common.sourceInLang', { lang: languageName(s.text_lang) })
        : truncateWords(s.text, 100);
    }
    // Bugfix: appendSourceLink() wurde hier bisher unbedingt aufgerufen -
    // bei Web-Fallback-Quellen (kein sources.json-Eintrag) verlinkte das auf
    // einen 404 (siehe analoge, bereits vorhandene Fallunterscheidung in
    // buildSourceInfo oben).
    if (s.is_web_fallback) {
      appendExcludeWebPageButton(p, s);
    } else {
      appendSourceLink(p, s);
    }
    details.append(p, ...buildSummaryLinks(s));
    // Nach dem Bearbeiten-Dialog (updateCitedSource): Eintrag neu bauen, auf/zu bleibt erhalten.
    details.refreshItem = (changes) => {
      const next = buildItem(Object.assign(s, changes));
      next.querySelector('details').open = details.open;
      li.replaceWith(next);
    };
    li.appendChild(details);
    return li;
  };
  sourcesList.append(...sources.filter((s) => !isHiddenForLang(s)).map(buildItem));
  return sourcesList;
}

// Setzt die Quellenkarte direkt unter die angetippte Zeile. Eine Aufzählung ist EIN Absatz mit <br>
// (siehe markdown.js) - am Absatzende öffnete die Karte weit außerhalb des Bildschirms und der
// Klick wirkte wie tot (Nutzerfund 2026-12-19).
export function insertCitationCard(btn, card, container) {
  const paragraph = btn.closest('p');
  let node = btn;
  while (paragraph && node.parentNode !== paragraph) node = node.parentNode;
  while (paragraph && node && node.nodeName !== 'BR') node = node.nextSibling;
  (paragraph && node ? node : paragraph || btn.closest('.md-table') || container).after(card);
  card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

export function makeCitationsClickable(container, sources) {
  // Entfernt Belegmarker ausgeblendeter Quellen (EN-UI, nicht übersetzbar, siehe
  // source-lang.js) samt davorstehendem Leerraum und lässt "[2, 3]"-Gruppen in
  // Einzelmarker zerfallen (nur wenn alle Nummern existieren). Die angezeigten
  // Nummern zählt diese Funktion ohnehin fortlaufend neu, Lücken entstehen
  // also nicht.
  const sourceAt = (n) => sources[parseInt(n, 10) - 1];
  function dropHiddenMarkers(text) {
    const expanded = text.replace(/\[(\d+(?:\s*,\s*\d+)+)\]/g, (m, group) => {
      const nums = group.split(/\s*,\s*/);
      return nums.every(sourceAt) ? nums.map((n) => `[${n}]`).join('') : m;
    });
    const keptMarkers = (run) =>
      run.match(/\[\d+\]/g).filter((marker) => {
        const source = sourceAt(marker.slice(1, -1));
        return !source || !isHiddenForLang(source);
      });
    // Klammerzusatz wie "(siehe [2])" fällt mit dem Marker ganz weg - nur
    // genau diese Klammer um den Marker, andere Klammern bleiben unberührt.
    const withoutParens = expanded.replace(/(\s*)\(([^()[\]]{0,20})((?:\[\d+\])+)\)/g, (m, space, lead, run) => {
      const kept = keptMarkers(run);
      if (kept.length === run.match(/\[\d+\]/g).length) return m;
      return kept.length ? `${space}(${lead}${kept.join('')})` : '';
    });
    return withoutParens.replace(/(\s*)((?:\[\d+\])+)/g, (m, space, run) => {
      const kept = keptMarkers(run);
      if (kept.length === run.match(/\[\d+\]/g).length) return m;
      return kept.length ? space + kept.join('') : '';
    });
  }

  // Schlüssel ist der tatsächliche INHALT (Chunk + Highlight), nicht die
  // Zitat-Nummer und nicht der einzelne Button: Verweisen zwei verschiedene
  // [n]-Vorkommen auf denselben Chunk mit demselben Highlight (z.B. dieselbe
  // Aussage wird zweimal referenziert), teilen sie sich eine Karte statt
  // dieselbe Box mehrfach aufzuklappen - haben sie dagegen unterschiedliche
  // Highlights (unterschiedliche Aussagen im selben Chunk), bleiben es
  // unabhängig auf-/zuklappbare Karten.
  const openCards = new Map();
  // Zählt pro Quellen-Index, das wievielte Mal sie im Antworttext auftaucht -
  // damit jedes Vorkommen sein eigenes, zu genau dieser Aussage passendes
  // Highlight bekommt (`source.highlighted_texts[occurrence]`), statt bei
  // Mehrfachzitaten derselben Quelle immer dasselbe erste Highlight zu
  // zeigen (siehe app/main.py: highlighted_texts ist pro Vorkommen sortiert).
  const occurrenceCounts = new Map();
  // Nutzerwunsch (2026-09-22): die Original-Zitatnummer aus dem Antworttext
  // (chunk-basiert, siehe app/main.py) wiederholt sich, sobald derselbe
  // Chunk mehrfach zitiert wird ("[1]" taucht zweimal auf) - das wirkte
  // verwirrend, auch wenn die Klick-Logik selbst (openCards/contentKey oben)
  // bereits korrekt zwischen unterschiedlichen und identischen Highlights
  // unterscheidet. Die ANGEZEIGTE Nummer zählt deshalb fortlaufend über den
  // gesamten Antworttext, unabhängig von der internen Quellen-/Chunk-Nummer -
  // jedes Zitat-Vorkommen bekommt so sein eigenes, eindeutiges [n]. Die
  // Quellenliste in der Sidebar (buildSourcesList) bleibt davon unberührt,
  // die dedupliziert ohnehin schon nach source_id, nicht nach Zitatnummer.
  let displayNumber = 0;
  const textNodes = [];
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  let node = walker.nextNode();
  while (node) {
    if (/\[\d+(?:\s*,\s*\d+)*\]/.test(node.textContent)) {
      textNodes.push(node);
    }
    node = walker.nextNode();
  }

  textNodes.forEach((textNode) => {
    const cleaned = dropHiddenMarkers(textNode.textContent);
    if (cleaned !== textNode.textContent) textNode.textContent = cleaned;
    const parts = cleaned.split(/(\[\d+\])/g);
    if (parts.length === 1) return;
    const frag = document.createDocumentFragment();
    for (let i = 0; i < parts.length; i += 1) {
      const part = parts[i];
      const match = part.match(/^\[(\d+)\]$/);
      if (match) {
        const index = parseInt(match[1], 10) - 1;
        const source = sources[index];
        if (!source) {
          frag.appendChild(document.createTextNode(part));
          continue;
        }
        // Zum Erstellungszeitpunkt festhalten, nicht erst im Klick-Handler
        // lesen - sonst würde bei einem späteren Klick der inzwischen schon
        // weitergezählte, falsche Vorkommens-Index verwendet.
        const myOccurrence = occurrenceCounts.get(index) || 0;
        occurrenceCounts.set(index, myOccurrence + 1);

        displayNumber += 1;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'citation-ref';
        // Echter Index in sources (btn.textContent zählt dagegen fortlaufend).
        btn.dataset.sourceIndex = String(index);
        btn.textContent = `[${displayNumber}]`;
        // Bug (2026-08-03): source.highlighted_texts wurde bisher SCHON HIER
        // beim Bauen des Buttons gelesen und als "highlight" fest in den
        // Klick-Handler eingefroren. Seit source.highlighted_texts erst
        // verzoegert nachtraeglich befuellt wird (frühes "sources"-Event vor
        // den eigentlichen Hervorhebungen, siehe attachAnswerSources im
        // submit-Handler), war highlight beim Erzeugen des Buttons IMMER
        // leer - die spaeter nachgetragenen Werte kamen nie mehr an.
        // Fix: erst im Klick-Handler selbst lesen, dann steht der aktuelle
        // Stand zur Verfuegung. openKey merkt sich (pro Button), unter
        // welchem Content-Schluessel die eigene Karte in openCards liegt -
        // unabhaengig davon, ob eine sich zwischenzeitlich aendernde
        // Hervorhebung beim naechsten Klick einen anderen Schluessel
        // ergeben wuerde.
        //
        // Bug (2026-08-20, per Screenshot gemeldet): das ehemalige
        // zusätzliche `openKey` je Button geriet aus dem Takt, sobald ZWEI
        // verschiedene Vorkommen denselben contentKey ergaben (z.B. dieselbe
        // Aussage zweimal zitiert - seit dem Folgefrage-Fix vom selben Tag
        // deutlich häufiger, da jetzt öfter mehrfach auf denselben, wirklich
        // treffenden Chunk verwiesen wird). Klick auf Button A öffnete die
        // Karte und setzte NUR A.openKey; Button B (gleicher Schlüssel) las
        // beim eigenen Klick openCards.has() als "schon offen" und übernahm
        // den Schlüssel nur in seine eigene, bis dahin leere openKey-Variable
        // - schloss A die Karte danach, blieb B.openKey auf den inzwischen
        // entfernten Schlüssel eingefroren: ein erneuter Klick auf B fand
        // dort nichts mehr zum Entfernen und öffnete auch nichts Neues mehr.
        // Fix: der Offen/Zu-Zustand lebt jetzt ausschließlich in openCards
        // (Wahrheit an einer Stelle statt zwei Kopien je Button/Map).
        btn.addEventListener('click', () => {
          const highlights = source.highlighted_texts || [];
          const highlight = highlights[myOccurrence] ?? highlights[0] ?? null;
          const contentKey = `${source.chunk_id}::${highlight || ''}`;
          const existingCard = openCards.get(contentKey);
          if (existingCard) {
            existingCard.remove();
            openCards.delete(contentKey);
            // Gleicher Inhalt an anderer Stelle offen: hierher holen statt nur dort schließen.
            if (existingCard.openedBy === btn) return;
          }
          const card = document.createElement('div');
          card.className = 'citation-card';
          card.openedBy = btn;
          const closeBtn = document.createElement('button');
          closeBtn.type = 'button';
          closeBtn.className = 'jobs-bar-close';
          const closeLabel = t('import.closeButtonTitle');
          closeBtn.title = closeLabel;
          closeBtn.setAttribute('aria-label', closeLabel);
          closeBtn.innerHTML = CLOSE_ICON;
          closeBtn.addEventListener('click', () => {
            card.remove();
            openCards.delete(contentKey);
          });
          card.appendChild(closeBtn);
          card.appendChild(buildSourceInfo(source, highlight));
          insertCitationCard(btn, card, container);
          openCards.set(contentKey, card);
        });
        // Satzzeichen, die direkt (ohne Leerzeichen) auf die Quellenangabe
        // folgen (z. B. "[1]."), sollen beim Zeilenumbruch nicht von ihr
        // getrennt werden - beides zusammen in einen nowrap-Wrapper packen,
        // im Zweifel bricht die ganze Einheit gemeinsam um.
        const wrap = document.createElement('span');
        wrap.className = 'citation-ref-wrap';
        wrap.appendChild(btn);
        const nextPart = parts[i + 1];
        if (nextPart) {
          const punctMatch = nextPart.match(/^[.,;:!?)]+/);
          if (punctMatch) {
            wrap.appendChild(document.createTextNode(punctMatch[0]));
            parts[i + 1] = nextPart.slice(punctMatch[0].length);
          }
        }
        frag.appendChild(wrap);
      } else if (part) {
        frag.appendChild(document.createTextNode(part));
      }
    }
    textNode.parentNode.replaceChild(frag, textNode);
  });
}

// Nutzerwunsch (2026-08-25): fett hervorgehobene Begriffe in einer Antwort
// (siehe app/llm.py-Systemprompt "fett für zentrale Begriffe") sollen
// klickbar sein - ein Klick vertieft den Begriff als neue Folgefrage,
// eingebettet in den bestehenden, verlaufsbewussten Frage-Mechanismus
// (dieselbe questionForm/questionInput, dieselbe Historie), statt eine
// eigene, parallele Anfrage-Logik aufzubauen. `strong.md-heading` (echte
// "#"-Markdown-Überschriften, siehe markdown.js) bleibt bewusst ausgenommen -
// das sind keine "Begriffe", sondern Gliederungselemente.
export function makeTermsClickable(container) {
  container.querySelectorAll('strong:not(.md-heading)').forEach((el) => {
    const term = el.textContent.trim();
    if (!term) return;
    // Nutzerfeedback (2026-09-11): das Modell formatiert Zwischenüberschriften
    // ohne "#"-Syntax gelegentlich nur als fett gesetzte, eigene Zeile - mal
    // als kompletter Absatz ("**Titel**" allein zwischen Leerzeilen), mal als
    // erste Zeile EINES mehrzeiligen Absatzes ("**§1 Titel**<br>Fließtext
    // danach", per einfachem Zeilenumbruch statt neuem Absatz). Ein <strong>,
    // das seine Zeile komplett für sich allein einnimmt (davor/danach nur
    // Zeilenumbruch oder Absatzgrenze, kein Fließtext), wird deshalb wie eine
    // echte Überschrift behandelt (schwarz, nicht klickbar) statt wie ein
    // einzelnes Fachbegriff-Schlagwort mitten im Text.
    const isLineBoundary = (node) =>
      !node || node.nodeName === 'BR' || (node.nodeType === Node.TEXT_NODE && !node.textContent.trim());
    if (isLineBoundary(el.previousSibling) && isLineBoundary(el.nextSibling)) return;
    el.classList.add('term-followup');
    el.title = t('index.termFollowUpTitle', { term });
    el.addEventListener('click', (event) => {
      // Ein Zitat-Verweis "[n]" kann zufällig innerhalb eines fett
      // hervorgehobenen Satzteils liegen (makeCitationsClickable wrapt den
      // dann VERSCHACHTELT in diesem <strong>) - dessen eigener Klick soll
      // nur die Zitat-Karte öffnen, nicht zusätzlich eine Folgefrage
      // auslösen.
      if (event.target.closest('.citation-ref')) return;
      questionInput.value = t('index.termFollowUpQuestion', { term });
      questionForm.requestSubmit();
    });
  });
}

export function buildChatMessage(role) {
  const message = document.createElement('div');
  message.className = `chat-message chat-message--${role}`;
  const bubble = document.createElement('div');
  bubble.className = 'chat-bubble';
  message.appendChild(bubble);
  return { message, bubble };
}

export function buildTypingIndicator() {
  const typing = document.createElement('div');
  typing.className = 'chat-typing';
  for (let i = 0; i < 3; i += 1) {
    const dot = document.createElement('span');
    dot.className = 'chat-typing-dot';
    typing.appendChild(dot);
  }
  return typing;
}

export function scrollQuestionIntoView(element) {
  // Verankert die gerade gestellte Frage oben im sichtbaren Bereich, statt
  // ans Ende der (noch wachsenden) Antwort zu scrollen - vorher sprang der
  // Fokus sichtbar hoch und runter, weil einmal direkt nach dem Absenden
  // (kurzer Tippindikator) und ein zweites Mal nach Eintreffen der oft viel
  // längeren Antwort ans jeweilige Element-Ende gescrollt wurde. So bleibt
  // die eigene Frage als Orientierungspunkt stehen, während die Antwort
  // darunter erscheint - besonders auf dem Handy wichtig, wo sonst der
  // Überblick verloren geht. scrollIntoView statt container.scrollTop, weil
  // ab 900px die Chat-Box mit dem Antworttext mitwächst statt intern zu
  // scrollen (siehe style.css) - der scrollende Bereich ist dann die Seite
  // selbst, nicht mehr #chat-messages; scrollIntoView findet den jeweils
  // richtigen scrollenden Vorfahren automatisch und funktioniert daher für
  // beide Layouts.
  element.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// Wiederholt den Scroll einmal, sobald die Tastatur geschlossen ist
// (visualViewport-resize), spätestens nach 400 ms - ohne visualViewport oder
// Resize-Ereignis hängt nichts. Genau ein Aufruf, egal welcher Auslöser zuerst kommt.
export function rescrollAfterKeyboard(viewport, setTimeoutFn, scrollFn) {
  let done = false;
  const run = () => {
    if (done) return;
    done = true;
    viewport?.removeEventListener('resize', run);
    scrollFn();
  };
  viewport?.addEventListener('resize', run, { once: true });
  setTimeoutFn(run, 400);
}

// Nur Quellen, die im gerenderten Antworttext tatsächlich per "[n]" zitiert
// werden, sollen in der Sidebar auftauchen - data.sources enthält auch
// Top-K-Treffer, die die KI am Ende gar nicht zitiert hat. Liest den echten
// Index aus data-source-index der Zitat-Buttons (der sichtbare Text zählt
// fortlaufend und stimmt nicht mit dem Quellen-Index überein).
export function extractCitedSources(container, sources) {
  const cited = [];
  const seen = new Set();
  container.querySelectorAll('.citation-ref').forEach((btn) => {
    const index = parseInt(btn.dataset.sourceIndex, 10);
    if (seen.has(index) || !sources[index]) return;
    seen.add(index);
    cited.push(sources[index]);
  });
  return cited;
}

// Bild-URLs: https oder der eigene Bildendpunkt (relativer Pfad).
function safeImageSrc(value) {
  if (typeof value !== 'string') return null;
  if (/^\/api\/sources\/[^/?#\\]+\/images\/[0-9a-f]{32}\.webp$/.test(value)) return value;
  try {
    const u = new URL(value);
    return u.protocol === 'https:' ? u.href : null;
  } catch {
    return null;
  }
}

// Eine Bildfigur (Bildleiste und Inline-Bild): Bild + Unterschrift mit Quellentitel,
// verlinkt auf die Quelle (PDF mit #page). Nur DOM-API, nie innerHTML (Alt/Titel
// sind fremder Inhalt). inline: eigenes Skeleton bis das Bild geladen ist.
function buildImageFigure({ src, alt, page }, source, { inline = false, onError, onLoad } = {}) {
  const figure = document.createElement('figure');
  figure.className = inline ? 'inline-source-image is-loading' : 'source-image';
  if (inline) figure.dataset.src = src;
  const img = document.createElement('img');
  img.src = src;
  img.alt = alt;
  img.loading = inline ? 'eager' : 'lazy';
  img.referrerPolicy = 'no-referrer';
  img.addEventListener('error', () => {
    figure.remove();
    if (onError) onError();
  });
  if (inline) {
    img.addEventListener('load', () => {
      figure.classList.remove('is-loading');
      if (onLoad) onLoad(img);
    });
  }
  const caption = document.createElement('figcaption');
  caption.textContent =
    page === null ? displayTitle(source) : `${displayTitle(source)} · ${t('index.sourceImagePage', { n: page })}`;

  let href = sourceLinks(source)[0]?.href; // immer das Original, nie Google Translate
  if (href && page !== null && /\.pdf$/i.test(new URL(href).pathname) && !new URL(href).hash) {
    href += `#page=${page}`;
  }
  let host = figure;
  if (href) {
    host = document.createElement('a');
    host.href = href;
    host.target = '_blank';
    host.rel = 'noopener noreferrer';
    host.title = t('index.sourceImageTooltip');
    figure.appendChild(host);
  }
  host.appendChild(img);
  host.appendChild(caption);
  return figure;
}

// Bildleiste unter der Antwort: Bilder der zitierten Quellen, entdoppelt,
// höchstens 6, ohne das Inline-Bild (excludeSrc). Ohne darstellbare Bilder:
// null (kein Element).
export function buildImageStrip(sources, excludeSrc) {
  const seen = new Set([excludeSrc]);
  const items = [];
  sources.forEach((s) => {
    (Array.isArray(s.images) ? s.images : []).forEach((img) => {
      const src = safeImageSrc(img && img.src);
      if (!src || seen.has(src) || items.length >= 6) return;
      seen.add(src);
      items.push({ src, alt: img.alt || '', page: Number.isInteger(img.page) ? img.page : null, source: s });
    });
  });
  if (!items.length) return null;

  const strip = document.createElement('div');
  strip.className = 'source-image-strip';
  items.forEach((item) => {
    const figure = buildImageFigure(item, item.source, {
      onError: () => {
        if (!strip.querySelectorAll('.source-image').length) strip.remove();
      },
    });
    strip.appendChild(figure);
  });
  return strip;
}

// Ersetzt die Bildleiste der Bubble (nie zwei Leisten; ohne Bilder keine).
// Fix v0.94.1: nach den zitierten Quellen auch die übrigen gefundenen
// (das Inline-Bild darf ebenfalls von dort kommen); ausgeblendete nie.
// Im Fragen-Log und in der Bewertung steht sie vor "Verwendete Quellen" (answer-render.js).
export function refreshImageStrip(bubble, cited, found = []) {
  bubble.querySelectorAll('.source-image-strip').forEach((el) => el.remove());
  const inline = bubble.querySelectorAll('.inline-source-image')[0];
  const others = found.filter((s) => !cited.includes(s) && !isHiddenForLang(s));
  const strip = buildImageStrip([...cited, ...others], inline && inline.dataset.src);
  if (!strip) return;
  const list = bubble.querySelectorAll('.answer-sources')[0];
  if (list) list.before(strip);
  else bubble.appendChild(strip);
}

// Inline-Bild (Idee fe44f080): das Modell setzt höchstens einen Marker
// [bild:n.m] (n = Ausschnitt wie [n], m = 1-basiertes Bild der Quelle n).
const INLINE_MARKER_RE = /\[bild:(\d{1,2})\.(\d{1,2})\]/;

function inlineMarkerNodes(bubble) {
  const nodes = [];
  const walker = document.createTreeWalker(bubble, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (INLINE_MARKER_RE.test(node.textContent)) nodes.push(node);
  }
  return nodes;
}

// Marker samt einem angrenzenden <br> entfernen; ein dadurch leerer Absatz fällt weg.
function removeInlineMarkers(bubble, nodes) {
  nodes.forEach((node) => {
    let block = node;
    while (block.parentNode !== bubble) block = block.parentNode;
    node.textContent = node.textContent.replace(/\[bild:\d{1,2}\.\d{1,2}\]/g, '');
    if (node.textContent.trim() === '') {
      const next = node.nextSibling;
      const prev = node.previousSibling;
      if (next && next.localName === 'br') next.remove();
      else if (prev && prev.localName === 'br') prev.remove();
      node.remove();
    }
    if (block.textContent.trim() === '' && !block.querySelectorAll('.inline-source-image').length) block.remove();
  });
}

// Skeleton-Fläche für ein angekündigtes, noch nicht ladbares Bild (Live-Stream).
function buildImagePlaceholder() {
  const placeholder = document.createElement('div');
  placeholder.className = 'inline-source-image is-loading';
  placeholder.setAttribute('aria-hidden', 'true');
  // Shimmer läuft über Neu-Rendern hinweg im Takt weiter (CSSOM, CSP-konform).
  placeholder.style.animationDelay = `-${Date.now() % 1500}ms`;
  return placeholder;
}

// Setzt Figur (sources) bzw. Platzhalter (sources === null) hinter den Absatz
// mit dem ersten Marker; alle Marker verschwinden. Unbekannte Marker, unsichere
// src oder ausgeblendete Quelle: kein Bild.
const MIN_INLINE_IMAGE_PX = 480;

export function placeInlineImage(bubble, sources) {
  const nodes = inlineMarkerNodes(bubble);
  if (!nodes.length) return;
  bubble.querySelectorAll('.inline-source-image').forEach((el) => el.remove());
  const [, n, m] = nodes[0].textContent.match(INLINE_MARKER_RE);
  let block = nodes[0];
  while (block.parentNode !== bubble) block = block.parentNode;
  let element = null;
  if (!sources) {
    element = buildImagePlaceholder();
  } else {
    const source = sources[parseInt(n, 10) - 1];
    const image = source && Array.isArray(source.images) ? source.images[parseInt(m, 10) - 1] : null;
    const src = image && safeImageSrc(image.src);
    if (src && !isHiddenForLang(source)) {
      element = buildImageFigure(
        { src, alt: image.alt || '', page: Number.isInteger(image.page) ? image.page : null },
        source,
        {
          inline: true,
          // Fix v0.94.1: zu kleine Bilder (z. B. 300-px-Vorschauen) wirken im
          // Text unscharf - sie wandern in die Bildleiste.
          onLoad: (img) => {
            if (img.naturalWidth >= MIN_INLINE_IMAGE_PX) return;
            element.remove();
            refreshImageStrip(bubble, extractCitedSources(bubble, sources), sources);
          },
        }
      );
    }
  }
  if (element) block.insertAdjacentElement('afterend', element);
  removeInlineMarkers(bubble, nodes);
}
