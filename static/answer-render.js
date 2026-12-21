import { t } from '/i18n.js';
import { renderMarkdown } from '/markdown.js';
// Ohne ?v importieren: sonst entsteht neben dem Chat eine zweite Instanz von question-sources.js.
import {
  makeCitationsClickable, buildSourcesList, extractCitedSources, placeInlineImage, refreshImageStrip,
} from '/question-sources.js';

// Idee bb299e7a: eine Antwort wie im Chat darstellen - formatierter Text, [n] als Knopf mit Quellenkarte,
// Bild im Text und Bildleiste, darunter "Verwendete Quellen". Ohne sources (Altbestand, Kreativ, MCP) bleibt es formatierter Text.
// container ist ein <div> (renderMarkdown liefert <p>). Fremde Links werden zu Text (external: false, wie im Chat).
// links: false (Fragen-Log): ALLE Links des Antworttexts, auch interne /..., werden Text, bevor Zitate und Quellenliste
// entstehen. Die Links der Quellenkarten bleiben.
export function renderAnswer(container, text, sources = [], { links = true } = {}) {
  container.innerHTML = renderMarkdown(text || '', { external: false, links });
  container.querySelectorAll('a').forEach((a) => {
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
  });
  placeInlineImage(container, sources); // auch ohne Quellen: entfernt den Marker [bild:n.m] aus dem Text
  if (!sources.length) return;
  makeCitationsClickable(container, sources);
  const cited = extractCitedSources(container, sources);
  refreshImageStrip(container, cited, sources);
  if (!cited.length) return;
  const list = document.createElement('div');
  list.className = 'answer-sources';
  const heading = document.createElement('p');
  heading.className = 'answer-sources-heading';
  heading.textContent = t('index.usedSourcesHeading');
  list.append(heading, buildSourcesList(cited));
  container.appendChild(list);
}
