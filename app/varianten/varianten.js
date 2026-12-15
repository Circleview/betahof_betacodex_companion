// Idee dce2e57f: Testbereich - dieselbe Frage an A, B und C. Je Variante ein
// eigener Aufruf; jede Spalte erscheint, sobald ihre Antwort da ist.
import { initI18n, t, getLang } from '/i18n.js';
import { initAuth } from '/auth.js';
import { renderMarkdown } from '/markdown.js';
import { createAutosize } from '/autosize-input.js';
import { makeCitationsClickable } from '/question-sources.js';
import { panelFor } from '/varianten/varianten-feintuning.js?v=9f8e4d27';
import { answerHtml, createRunGuard, el, formatCost, formatTotalCost, isSubmitShortcut, safeHref, safeImageSrc, splitAtImageMarker } from '/varianten/varianten-render.js?v=9f8e4d27';

await initI18n();
await initAuth();

const VARIANTS = ['a', 'b', 'c'];
const STATUS_LABELS = () => ({
  pending: t('varianten.status.pending'),
  running: t('varianten.status.running'),
  ok: t('varianten.status.ok'),
  timeout: t('varianten.status.timeout'),
  error: t('varianten.status.error'),
  refusal: t('varianten.status.refusal'),
  pause_turn: t('varianten.status.pause_turn'),
  max_tokens: t('varianten.status.max_tokens'),
  no_text: t('varianten.status.no_text'),
});
const NAMES = () => ({
  a: [t('varianten.nameA'), t('varianten.taglineA')],
  b: [t('varianten.nameB'), t('varianten.taglineB')],
  c: [t('varianten.nameC'), t('varianten.taglineC')],
});
const PROPS = () => ({
  a: [
    [t('varianten.prop.model'), t('varianten.propA.model')],
    [t('varianten.prop.frame'), t('varianten.propA.frame')],
    [t('varianten.prop.knowledge'), t('varianten.propA.knowledge')],
    [t('varianten.prop.web'), t('varianten.propA.web')],
    [t('varianten.prop.proofs'), t('varianten.propA.proofs')],
    [t('varianten.prop.history'), t('varianten.propA.history')],
  ],
  b: [
    [t('varianten.prop.model'), t('varianten.propB.model')],
    [t('varianten.prop.frame'), t('varianten.propB.frame')],
    [t('varianten.prop.knowledge'), t('varianten.propB.knowledge')],
    [t('varianten.prop.web'), t('varianten.propB.web')],
    [t('varianten.prop.proofs'), t('varianten.propB.proofs')],
    [t('varianten.prop.history'), t('varianten.propB.history')],
  ],
  c: [
    [t('varianten.prop.model'), t('varianten.propC.model')],
    [t('varianten.prop.frame'), t('varianten.propC.frame')],
    [t('varianten.prop.knowledge'), t('varianten.propC.knowledge')],
    [t('varianten.prop.web'), t('varianten.propC.web')],
    [t('varianten.prop.proofs'), t('varianten.propC.proofs')],
    [t('varianten.prop.history'), t('varianten.propC.history')],
  ],
});

const form = document.getElementById('vr-form');
const questionEl = document.getElementById('vr-question');
const sendEl = document.getElementById('vr-send');
const statusEl = document.getElementById('vr-status');
const resultEl = document.getElementById('vr-result');
const titleEl = document.getElementById('vr-title');
const totalEl = document.getElementById('vr-total');
const questionTextEl = document.getElementById('vr-question-text');
const columnsEl = document.getElementById('vr-columns');
const propsToggle = document.getElementById('vr-props-toggle');

// Zustand: je Variante {status, data}.
const runs = createRunGuard();
const columnCache = {};
const state = { runId: 0, question: '', title: '', showProps: false, cols: {} };

function statusText(status) {
  return STATUS_LABELS()[status] || status;
}

function figure(src, alt, caption) {
  const fig = el('figure', 'vr-figure');
  const img = el('img');
  img.src = src;
  img.alt = alt;
  img.loading = 'lazy';
  img.referrerPolicy = 'no-referrer';
  fig.append(img, el('figcaption', null, caption));
  return fig;
}

function sourceItem(source) {
  const li = el('li');
  const href = safeHref(source.url || '');
  if (href) {
    const a = el('a', null, source.title || source.domain || href);
    a.href = href;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    li.append(a);
  } else {
    li.textContent = source.title || '';
  }
  if (source.domain) li.append(` (${source.domain})`);
  return li;
}

function answerNode(variant, data, running) {
  const box = el('div', 'vr-answer');
  if (!data) {
    if (running) box.append(el('p', 'vr-running', t('varianten.running')));
    return box;
  }
  if (data.error && !data.answer) {
    box.append(el('p', null, t('varianten.errorGeneric', { detail: data.error })));
  }
  const { before, image, after } = splitAtImageMarker(data.answer || '', data.sources);
  // A und B: [n] klappt wie im Chat die Quelle auf (Idee 9f755652); C hat nur Web-Links und bleibt bei vr-cite.
  const clickable = variant !== 'c';
  const body = el('div', 'vr-answer-body');
  const addText = (text) => {
    if (!text.trim()) return;
    const div = el('div');
    div.innerHTML = clickable ? renderMarkdown(text) : answerHtml(text, renderMarkdown);
    body.append(div);
  };
  addText(before);
  if (image) body.append(figure(image.src, image.alt || image.title, t('varianten.imageSource', { domain: image.title })));
  addText(after);
  box.append(body);
  // B: Web-Quellen hängen als web_refs hinter den kuratierten (Server zählt [n] genauso)
  if (clickable) makeCitationsClickable(body, [...(data.sources || []), ...(data.web_refs || [])]);
  (data.web_images || []).forEach((img) => {
    const src = safeImageSrc(img.src);
    if (src) box.append(figure(src, '', t('varianten.imageSource', { domain: img.domain })));
  });
  if (data.offer) {
    const button = el('button', 'vr-force', t('varianten.forceChat'));
    button.type = 'button';
    button.title = t('varianten.forceChatTitle');
    button.setAttribute('aria-label', t('varianten.forceChatTitle'));
    button.addEventListener('click', () => run('c', { offen: true }));
    box.append(button);
  }
  const sources = el('div', 'vr-sources');
  const list = [
    ...(data.sources || []).map((s, i) => ({ title: variant === 'c' ? `[${i + 1}] ${s.title}` : s.title, url: s.url })),
    ...(data.web_sources || []),
  ];
  sources.append(el('div', 'vr-sources-title', t('varianten.sources')));
  if (list.length) {
    const ul = el('ul');
    list.forEach((s) => ul.append(sourceItem(s)));
    sources.append(ul);
  } else {
    sources.append(el('span', null, t('varianten.sourcesNone')));
  }
  box.append(sources);
  return box;
}

function metaLine(col) {
  const meta = el('div', 'vr-col-meta');
  const data = col.data;
  if (data) {
    meta.append(el('span', null, data.model));
    meta.append(el('span', null, t('varianten.metaSeconds', { s: data.seconds })));
    if (data.usage) {
      meta.append(el('span', null, t('varianten.metaTokens', { in: data.usage.input_tokens, out: data.usage.output_tokens })));
      meta.append(el('span', null, formatCost(data.cost_eur, data.incomplete, getLang())));
    }
  }
  const bad = col.status === 'error'; // Zeitlimit, Abbruch usw. sind keine Fehler, nur gedämpft
  meta.append(el('span', `vr-status-pill${bad ? ' vr-status-pill--bad' : ''}`, statusText(col.status)));
  return meta;
}

function columnNode(variant) {
  const col = state.cols[variant];
  const [name, tagline] = NAMES()[variant];
  const article = el('article', `vr-col vr-col--${variant}`);
  const head = el('div', 'vr-col-head');
  const letter = el('span', 'vr-letter', variant.toUpperCase());
  letter.setAttribute('aria-hidden', 'true');
  const titles = el('div');
  titles.append(el('h4', 'vr-col-name', t('varianten.variantLabel', { letter: variant.toUpperCase(), name })), el('span', 'vr-tagline', tagline));
  head.append(letter, titles);
  article.append(head, metaLine(col), answerNode(variant, col.data, col.status === 'running'));
  const skillLinks = {
    a: [['beraterstimme', 'varianten.skillVoiceLink']],
    b: [['beta-kodex-offen', 'varianten.skillMainLink'], ['tonalitaet', 'varianten.skillToneLink']],
  }[variant];
  if (skillLinks) {
    const links = el('div', 'vr-skill-links');
    skillLinks.forEach(([name, key]) => {
      const link = el('a', null, t(key));
      link.href = `/varianten/skill/${name}`;
      link.target = '_blank';
      link.rel = 'noopener';
      links.append(link);
    });
    article.append(links);
  }
  // Idee 9f755652: Feedback-Feld je Karte; Frage und Antwort gibt es erst, wenn die Antwort da ist.
  const answered = col.data && col.data.answer && !col.data.error;
  // C bleibt unverfälscht: kein Feedback, keine Anweisungs-Versionen
  if (variant !== 'c') article.append(panelFor(variant, answered ? { question: state.question, answer: col.data.answer, promptVersion: col.data.prompt_version ?? null } : null));
  const props = el('div', 'vr-props');
  props.hidden = !state.showProps;
  props.append(el('span', 'vr-sources-title', t('varianten.propsTitle')));
  PROPS()[variant].forEach(([key, value]) => {
    const row = el('div', 'vr-prop');
    row.append(el('span', 'vr-prop-key', key), el('span', null, value));
    props.append(row);
  });
  article.append(props);
  return article;
}

function render() {
  propsToggle.textContent = t(state.showProps ? 'varianten.propsHide' : 'varianten.propsShow');
  propsToggle.setAttribute('aria-pressed', String(state.showProps));
  if (!state.question) return;
  // Das Neu-Einhängen der Spalten nimmt dem Bearbeiten-Feld Fokus, Auswahl und Scrollstand: vorher sichern, nachher zurück.
  const ta = columnsEl.querySelector('.vr-diff-edit');
  const kept = ta && { focus: document.activeElement === ta, start: ta.selectionStart, end: ta.selectionEnd, top: ta.scrollTop };
  resultEl.hidden = false;
  titleEl.textContent = state.title || state.question.slice(0, 60);
  questionTextEl.textContent = `${t('varianten.questionPrefix')} ${state.question}`;
  const costs = VARIANTS.map((v) => state.cols[v].data).filter(Boolean).map((d) => d.cost_eur ?? null);
  const anyIncomplete = VARIANTS.some((v) => state.cols[v].data?.incomplete);
  totalEl.textContent = t('varianten.total', { cost: formatTotalCost(costs, anyIncomplete, getLang()) });
  // Nur geänderte Spalten neu bauen: eine offene Quellenkarte in A bleibt, wenn B, C oder der Titel eintrifft.
  columnsEl.replaceChildren(...VARIANTS.map((v) => {
    const key = [state.cols[v], state.showProps, getLang()];
    const cached = columnCache[v];
    if (cached && cached.key.every((k, i) => k === key[i])) return cached.node;
    const node = columnNode(v);
    columnCache[v] = { key, node };
    return node;
  }));
  if (kept && ta.isConnected) {
    if (kept.focus) { ta.focus({ preventScroll: true }); ta.setSelectionRange(kept.start, kept.end); }
    ta.scrollTop = kept.top;
  }
}

async function call(variant, body) {
  const res = await fetch(`/api/varianten/${variant}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Lang': getLang() },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const detail = await res.json().then((d) => d.detail).catch(() => '');
    throw new Error(typeof detail === 'string' && detail ? detail : `HTTP ${res.status}`);
  }
  return res.json();
}

async function run(variant, extra = {}) {
  const runId = state.runId; // Antworten einer älteren Frage werden verworfen
  state.cols[variant] = { status: 'running', data: null };
  render();
  let result;
  try {
    const data = await call(variant, { question: state.question, ...extra });
    result = { status: data.status, data };
  } catch (err) {
    result = { status: 'error', data: { model: '', seconds: 0, answer: '', error: err.message, sources: [], web_sources: [] } };
  }
  if (!runs.isCurrent(runId)) return;
  state.cols[variant] = result;
  render();
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const question = questionEl.value.trim();
  if (!question) return;
  state.question = question;
  state.runId = runs.next();
  state.title = '';
  state.cols = Object.fromEntries(VARIANTS.map((v) => [v, { status: 'pending', data: null }]));
  sendEl.disabled = true;
  statusEl.textContent = t('varianten.sending');
  render();
  const runId = state.runId;
  const title = call('titel', { question }).then((d) => { if (runs.isCurrent(runId)) { state.title = d.title; render(); } }).catch(() => {});
  await Promise.all([title, ...VARIANTS.map((v) => run(v))]);
  statusEl.textContent = '';
  sendEl.disabled = false;
});

// Wie im Chat: Feld wächst mit dem Text, Senden rutscht darunter.
const autosize = createAutosize(document.querySelector('.vr-ask-row'), questionEl, 'vr-ask-row--expanded');
questionEl.addEventListener('input', autosize);

questionEl.addEventListener('keydown', (e) => {
  if (!isSubmitShortcut(e)) return;
  e.preventDefault();
  if (!sendEl.disabled) form.requestSubmit();
});

propsToggle.addEventListener('click', () => {
  state.showProps = !state.showProps;
  render();
});

document.addEventListener('i18n:changed', () => {
  render();
});

render();
