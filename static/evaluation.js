import { initI18n, t, getLang } from '/i18n.js';
import { initAuth } from '/auth.js';

// Idee 9d6a8257: Auswertung der Antwort-Varianten (nur System-Admins).
// Alle Diagramme sind SVG, per createElementNS + textContent gebaut
// (nie per HTML-String mit Daten). Das Backend liefert nur Aggregate.

await initI18n();
await initAuth();

const NS = 'http://www.w3.org/2000/svg';
const VARIANTS = ['a', 'b', 'c'];
const OFFSET = { a: -14, b: 0, c: 14 }; // px-Versatz, damit gleiche Punkte nicht verdecken
const MIN_N = 3; // r, σ und Kurve erst ab 3 Werten

const $ = (id) => document.getElementById(id);
const statusEl = $('eval-status');
const contentEl = $('eval-content');
const tooltipEl = $('eval-tooltip');
const hidden = new Set(); // abgewählte Varianten
let data = null;

const colorOf = (v) => `var(--cost-series-${VARIANTS.indexOf(v) + 1})`;
const locale = () => (getLang() === 'de' ? 'de-DE' : 'en-GB');
const fmt = (x, d = 2) => x.toLocaleString(locale(), { maximumFractionDigits: d });

function el(tag, attrs = {}, text) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
  if (text !== undefined) e.textContent = text;
  return e;
}

let statusKey = null; // Schlüssel merken, damit ein Sprachwechsel die Meldung neu übersetzt
function setStatus(key) {
  statusKey = key || null;
  statusEl.textContent = key ? t(key) : '';
  statusEl.hidden = !key;
}

// ---- Skalen -------------------------------------------------------------
const W = 820;
const M = { l: 64, r: 24, t: 24, b: 56 };
const PW = W - M.l - M.r;
// Nützlichkeit 1–5 links → rechts; Rang 4 → 1 (Rang 1 = beste = oben bzw. rechts).
const xUse = (u) => M.l + ((u - 1) / 4) * PW;
const xRank = (r) => M.l + ((4 - r) / 3) * PW;

function svgRoot(h, label, role = 'img') {
  const svg = el('svg', { viewBox: `0 0 ${W} ${h}`, role, 'aria-label': label, class: 'eval-svg' });
  return svg;
}

function axisText(svg, x, y, text, anchor = 'middle', cls = 'eval-tick') {
  svg.appendChild(el('text', { x, y, 'text-anchor': anchor, class: cls }, text));
}

// ---- Blasendiagramm -----------------------------------------------------
const BH = 480;
const BM = { t: 24, b: 64 };
const yRank = (r) => BM.t + ((r - 1) / 3) * (BH - BM.t - BM.b); // 1 oben, 4 unten

function showTip(target, v, b, variant) {
  const pct = variant.n ? (b.count / variant.n) * 100 : 0;
  tooltipEl.replaceChildren();
  const lines = [
    [t('evaluation.tipVariant', { v: v.toUpperCase() }), 'costs-tooltip-title'],
    [t('evaluation.tipCount', { n: b.count, pct: fmt(pct, 1) }), 'costs-tooltip-value'],
    [t('evaluation.tipUsefulness', { u: fmt(b.u) }), 'costs-tooltip-channel'],
    [t('evaluation.tipRank', { r: fmt(b.rank) }), 'costs-tooltip-channel'],
  ];
  for (const [text, cls] of lines) {
    const d = document.createElement('div');
    d.className = cls;
    d.textContent = text;
    tooltipEl.appendChild(d);
  }
  const fig = tooltipEl.parentElement.getBoundingClientRect();
  const r = target.getBoundingClientRect();
  tooltipEl.classList.remove('hidden');
  // Mitte unter der Blase, aber links und rechts mindestens 8 px vom Fensterrand.
  const w = tooltipEl.offsetWidth;
  const center = Math.min(Math.max(r.left + r.width / 2, 8 + w / 2), window.innerWidth - 8 - w / 2);
  tooltipEl.style.left = `${center - fig.left}px`;
  tooltipEl.style.top = `${r.bottom - fig.top + 6}px`;
}

const hideTip = () => tooltipEl.classList.add('hidden');

function renderBubbles() {
  const svg = svgRoot(BH, t('evaluation.bubblesAria'), 'group');
  for (let u = 1; u <= 5; u++) {
    svg.appendChild(el('line', { x1: xUse(u), x2: xUse(u), y1: BM.t, y2: BH - BM.b, class: 'eval-grid' }));
    axisText(svg, xUse(u), BH - BM.b + 20, String(u));
  }
  for (let r = 1; r <= 4; r += 0.5) {
    const whole = Number.isInteger(r);
    svg.appendChild(el('line', { x1: M.l, x2: W - M.r, y1: yRank(r), y2: yRank(r), class: whole ? 'eval-grid' : 'eval-grid eval-grid--half' }));
    if (whole) axisText(svg, M.l - 10, yRank(r) + 4, String(r), 'end');
  }
  axisText(svg, M.l + PW / 2, BH - 12, t('evaluation.axisX'));
  const yl = el('text', { transform: `translate(16 ${BM.t + (BH - BM.t - BM.b) / 2}) rotate(-90)`, 'text-anchor': 'middle', class: 'eval-tick' }, t('evaluation.axisY'));
  svg.appendChild(yl);
  axisText(svg, W - M.r - 4, BM.t + 16, t('evaluation.bestHint'), 'end', 'eval-best');

  for (const v of VARIANTS) {
    if (hidden.has(v)) continue;
    const variant = data.variants[v];
    const color = colorOf(v);
    const g = el('g', { class: 'eval-bubble-group' });
    for (const b of variant.bubbles) {
      const c = el('circle', {
        cx: xUse(b.u) + OFFSET[v], cy: yRank(b.rank), r: 5 + Math.sqrt(b.count) * 3.2,
        fill: color, class: 'eval-bubble', tabindex: 0, role: 'img',
        'aria-label': t('evaluation.bubbleAria', { v: v.toUpperCase(), n: b.count, u: fmt(b.u), r: fmt(b.rank) }),
      });
      c.addEventListener('mouseenter', () => showTip(c, v, b, variant));
      c.addEventListener('focus', () => showTip(c, v, b, variant));
      c.addEventListener('mouseleave', hideTip);
      c.addEventListener('blur', hideTip);
      g.appendChild(c);
    }
    if (variant.mu != null && variant.mr != null) {
      const cx = xUse(variant.mu) + OFFSET[v];
      const cy = yRank(variant.mr);
      g.appendChild(el('rect', {
        x: cx - 5.5, y: cy - 5.5, width: 11, height: 11, fill: color, class: 'eval-centroid',
        transform: `rotate(45 ${cx} ${cy})`,
      }, undefined)).appendChild(el('title', {}, t('evaluation.centroidTip', { v: v.toUpperCase() })));
    }
    svg.appendChild(g);
  }
  $('eval-bubbles').replaceChildren(svg);
}

// ---- Balken der Nützlichkeit ---------------------------------------------
// Je Variante eine eigene Zeile: Balken = Anzahl Konversationen je Note (halbe Schritte vom Backend).
const LANE = 96;
const LT = 16;
const LB = 44;
const BAR_W = 40;

function renderStats(host, shown, key) {
  host.replaceChildren();
  for (const v of shown) {
    const s = data.variants[v][key];
    const li = document.createElement('li');
    li.textContent = t('evaluation.stats', {
      v: v.toUpperCase(), n: s.n, mean: fmt(s.mean),
      sd: s.n >= MIN_N && s.sd != null ? fmt(s.sd) : '–',
    });
    li.style.setProperty('--eval-color', colorOf(v));
    host.appendChild(li);
  }
}

function renderBars() {
  const shown = VARIANTS.filter((v) => !hidden.has(v) && data.variants[v].usefulness.n > 0);
  const h = LT + shown.length * LANE + LB;
  const svg = svgRoot(h, t('evaluation.usefulnessAria'), 'group');
  for (let u = 1; u <= 5; u++) {
    svg.appendChild(el('line', { x1: xUse(u), x2: xUse(u), y1: LT, y2: h - LB, class: 'eval-grid' }));
    axisText(svg, xUse(u), h - LB + 18, String(u));
  }
  axisText(svg, M.l + PW / 2, h - 6, t('evaluation.axisUsefulness'));
  const max = Math.max(1, ...shown.flatMap((v) => data.variants[v].usefulness_bars.map((b) => b.count)));

  shown.forEach((v, i) => {
    const { usefulness: s, usefulness_bars: bars } = data.variants[v];
    const base = LT + (i + 1) * LANE - 8;
    const heightOf = (b) => (b.count / max) * (LANE - 36);
    const color = colorOf(v);
    svg.appendChild(el('line', { x1: M.l, x2: W - M.r, y1: base, y2: base, class: 'eval-grid' }));
    axisText(svg, 14, base - 4, v.toUpperCase(), 'start', 'eval-best');
    if (s.n >= MIN_N && s.sd > 0) {
      const lo = xUse(Math.max(1, s.mean - s.sd));
      const hi = xUse(Math.min(5, s.mean + s.sd));
      svg.appendChild(el('rect', { x: lo, y: base, width: hi - lo, height: 6, fill: color, class: 'eval-bar-sigma' }));
    }
    for (const b of bars) {
      svg.appendChild(el('rect', {
        x: xUse(b.u) - BAR_W / 2, y: base - heightOf(b), width: BAR_W, height: heightOf(b), fill: color, class: 'eval-bar',
        role: 'img', 'aria-label': t('evaluation.barAria', { v: v.toUpperCase(), n: b.count, u: fmt(b.u) }),
      }));
    }
    svg.appendChild(el('line', { x1: xUse(s.mean), x2: xUse(s.mean), y1: base - LANE + 18, y2: base + 6, class: 'eval-bar-mean' }));
    // Zahlen zuletzt, damit die Ø-Linie sie nicht verdeckt.
    for (const b of bars) {
      svg.appendChild(el('text', { x: xUse(b.u), y: base - heightOf(b) - 5, 'text-anchor': 'middle', class: 'eval-bar-count', 'aria-hidden': 'true' }, fmt(b.count, 0)));
    }
  });
  $('eval-usefulness').replaceChildren(svg);
  renderStats($('eval-usefulness-stats'), shown, 'usefulness');
}

// ---- Gauß-Kurven --------------------------------------------------------
const GH = 244;
const GM = { t: 16, b: 52 };

function renderGauss(host, statsHost, key, xOf, lo, hi, ticks, axisLabel) {
  const svg = svgRoot(GH, t(`evaluation.${key}Aria`));
  const base = GH - GM.b;
  svg.appendChild(el('line', { x1: M.l, x2: W - M.r, y1: base, y2: base, class: 'eval-grid' }));
  for (const x of ticks) axisText(svg, xOf(x), base + 18, String(x));
  axisText(svg, M.l + PW / 2, GH - 6, axisLabel);

  const shown = VARIANTS.filter((v) => !hidden.has(v) && data.variants[v][key].n > 0);
  const pdf = (s, x) => Math.exp(-0.5 * ((x - s.mean) / s.sd) ** 2) / (s.sd * Math.sqrt(2 * Math.PI));
  const curved = shown.filter((v) => { const s = data.variants[v][key]; return s.n >= MIN_N && s.sd > 0; });
  const peak = Math.max(0, ...curved.map((v) => pdf(data.variants[v][key], data.variants[v][key].mean)));

  for (const v of shown) {
    const s = data.variants[v][key];
    const color = colorOf(v);
    const ok = s.n >= MIN_N && s.sd > 0;
    if (ok) {
      const pts = [];
      for (let i = 0; i <= 80; i++) {
        const x = lo + ((hi - lo) * i) / 80;
        pts.push([xOf(x), base - (pdf(s, x) / peak) * (base - GM.t)]);
      }
      svg.appendChild(el('path', {
        d: `M${xOf(lo)} ${base} ` + pts.map(([px, py]) => `L${px.toFixed(1)} ${py.toFixed(1)}`).join(' ') + ` L${xOf(hi)} ${base} Z`,
        fill: color, class: 'eval-curve',
      }));
      for (const d of [-1, 1]) {
        const sx = xOf(Math.min(hi, Math.max(lo, s.mean + d * s.sd)));
        svg.appendChild(el('line', { x1: sx, x2: sx, y1: GM.t + 20, y2: base, stroke: color, class: 'eval-sigma' }));
      }
    }
    const mx = xOf(Math.min(hi, Math.max(lo, s.mean)));
    svg.appendChild(el('line', { x1: mx, x2: mx, y1: GM.t, y2: base, stroke: color, class: 'eval-mean' }));
  }
  renderStats(statsHost, shown, key);
  host.replaceChildren(svg);
}

// ---- Seite --------------------------------------------------------------
function renderLegend() {
  const host = $('eval-legend');
  host.setAttribute('aria-label', t('evaluation.legendAria'));
  host.replaceChildren();
  for (const v of VARIANTS) {
    const variant = data.variants[v];
    const label = document.createElement('label');
    label.className = 'eval-legend-item';
    label.title = t('evaluation.legendTip');
    label.style.setProperty('--eval-color', colorOf(v));
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = !hidden.has(v);
    box.addEventListener('change', () => {
      if (box.checked) hidden.delete(v); else hidden.add(v);
      renderCharts();
    });
    const r = variant.r != null ? t('evaluation.rValue', { r: fmt(variant.r) }) : t('evaluation.rNone');
    const text = document.createElement('span');
    text.textContent = t('evaluation.legend', { v: v.toUpperCase(), n: variant.n, r });
    label.append(box, text);
    host.appendChild(label);
  }
}

function renderCharts() {
  hideTip();
  renderBubbles();
  renderBars();
  renderGauss($('eval-rank'), $('eval-rank-stats'), 'rank', xRank, 1, 4, [4, 3, 2, 1], t('evaluation.axisRank'));
}

const hasData = (d) => VARIANTS.some((v) => d.variants[v].usefulness.n > 0 || d.variants[v].rank.n > 0 || d.variants[v].bubbles.length);

function render() {
  document.title = t('evaluation.pageTitle');
  const notices = $('eval-notices');
  notices.replaceChildren();
  const add = (key) => { const li = document.createElement('li'); li.textContent = t(key); notices.appendChild(li); };
  add('evaluation.servedNote');
  const any = hasData(data);
  $('eval-empty').hidden = any;
  $('eval-charts').hidden = !any;
  if (!any) return;
  renderLegend();
  renderCharts();
}

// ---- Filter nach Version der Anweisung (Idee 9f755652) -------------------
const filters = { a: '', b: '', c: '' }; // '' = alle, 'repo' = Repo-Text, sonst Nummer
let filterBox = null;

function optionLabel(o) {
  if (o.value === 'repo') return t('evaluation.promptRepo');
  return t(o.removed ? 'evaluation.promptRemoved' : 'evaluation.promptVersion', { n: o.value });
}

function renderFilters() {
  if (!filterBox) {
    filterBox = document.createElement('div');
    filterBox.className = 'eval-filters';
    filterBox.setAttribute('role', 'group');
    filterBox.dataset.testid = 'eval-filters';
    contentEl.prepend(filterBox);
  }
  filterBox.setAttribute('aria-label', t('evaluation.promptFilterAria'));
  filterBox.replaceChildren();
  for (const v of VARIANTS) {
    const label = document.createElement('label');
    label.className = 'eval-filter';
    label.style.setProperty('--eval-color', colorOf(v));
    const name = document.createElement('span');
    name.textContent = t('evaluation.promptFilterLabel', { v: v.toUpperCase() });
    const select = document.createElement('select');
    select.dataset.variant = v;
    const options = [{ value: '' }, ...(data.prompt_versions?.[v] || [])];
    for (const o of options) {
      const opt = document.createElement('option');
      opt.value = String(o.value);
      opt.textContent = o.value === '' ? t('evaluation.promptAll') : optionLabel(o);
      select.appendChild(opt);
    }
    select.value = filters[v];
    select.addEventListener('change', () => { filters[v] = select.value; load(); });
    label.append(name, select);
    filterBox.appendChild(label);
  }
}

async function load() {
  setStatus('evaluation.loading');
  const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value)).toString();
  try {
    const res = await fetch(`/api/evaluation${query ? `?${query}` : ''}`, { headers: { 'X-Lang': getLang() } });
    if (res.status === 403) {
      setStatus('evaluation.noAccess');
    } else if (res.status === 409) {
      setStatus(null);
      $('eval-disabled').hidden = false;
    } else if (!res.ok) {
      setStatus('evaluation.loadFailed');
    } else {
      data = await res.json();
      setStatus(null);
      contentEl.hidden = false;
      renderFilters();
      render();
    }
  } catch {
    setStatus('evaluation.loadFailed');
  }
}

// ---- Quellen-Nutzung (Idee ec21da55) --------------------------------------
let tracking = null;

// Tooltip je Klickart: Maus, Tab-Fokus und Antippen öffnen, Escape und Tippen daneben schließen (Idee daea2459).
const trackingTip = $('eval-tracking-tip');
let tipOwner = null;
function showTrackingTip(btn, text) {
  tipOwner = btn;
  trackingTip.textContent = text;
  const section = trackingTip.parentElement.getBoundingClientRect();
  const r = btn.getBoundingClientRect();
  trackingTip.classList.remove('hidden');
  // Linksbündig unter dem Label, aber links und rechts mindestens 8 px vom Fensterrand.
  const w = trackingTip.offsetWidth;
  const center = Math.min(Math.max(r.left, 8), window.innerWidth - 8 - w) + w / 2; // CSS: translateX(-50%)
  trackingTip.style.left = `${center - section.left}px`;
  trackingTip.style.top = `${r.bottom - section.top + 6}px`;
}
function hideTrackingTip() {
  tipOwner = null;
  trackingTip.classList.add('hidden');
}
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hideTrackingTip(); });
document.addEventListener('pointerdown', (e) => { if (tipOwner && e.target !== tipOwner) hideTrackingTip(); });

function renderTracking() {
  if (!tracking) return;
  const rows = $('eval-tracking-rows');
  rows.replaceChildren();
  const conv = tracking.counts.conversation;
  // Zeitraum je Variante (A/B/C); die Quellenseite gehört zu keiner Variante: "–".
  const perVariant = (event) => ['a', 'b', 'c'].map((v) =>
    event.startsWith('list_') ? '–' : fmt(tracking.by_variant?.[event]?.[v]?.period ?? 0, 0));
  hideTrackingTip();
  const addRow = (event, label, period, total, per100, variants) => {
    const tr = document.createElement('tr');
    if (event.endsWith('_translation_link') || event === 'cite_summary_original') tr.className = 'eval-sub-row'; // Teilmenge der Zeile darüber
    [label, fmt(period, 0), ...variants, fmt(total, 0), per100].forEach((text, i) => {
      const td = document.createElement('td');
      if (i) {
        td.textContent = text;
        td.className = 'eval-num';
      } else {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'eval-tip-btn';
        btn.textContent = text;
        btn.id = `eval-tip-btn-${event}`;
        btn.setAttribute('aria-describedby', 'eval-tracking-tip');
        const tip = () => showTrackingTip(btn, t(`evaluation.tracking.tip.${event}`));
        for (const type of ['mouseenter', 'focus', 'click']) btn.addEventListener(type, tip);
        for (const type of ['mouseleave', 'blur']) btn.addEventListener(type, hideTrackingTip);
        td.appendChild(btn);
      }
      tr.appendChild(td);
    });
    rows.appendChild(tr);
  };
  for (const [event, c] of Object.entries(tracking.counts)) {
    if (event === 'conversation') continue;
    addRow(event, t(`evaluation.tracking.event.${event}`), c.period, c.total, conv.period && !event.startsWith('list_') ? fmt((c.period / conv.period) * 100, 1) : '–', perVariant(event));
  }
  addRow('conversation', t('evaluation.tracking.conversations'), conv.period, conv.total, '', perVariant('conversation'));
  $('eval-tracking').hidden = false;
}

let trackingReq = 0;
async function loadTracking() {
  const req = ++trackingReq; // schneller Zeitraumwechsel: nur die letzte Antwort zählt
  try {
    const days = $('eval-tracking-days').value;
    const res = await fetch(`/api/source-tracking?days=${days}`, { headers: { 'X-Lang': getLang() } });
    if (!res.ok) return; // 403 zeigt die Seite ohnehin über /api/evaluation
    const body = await res.json();
    if (req !== trackingReq) return;
    tracking = body;
    renderTracking();
  } catch {
    // Zählung ist Beiwerk: Fehler bleibt still, Abschnitt bleibt verborgen.
  }
}

document.title = t('evaluation.pageTitle');
document.addEventListener('i18n:changed', () => {
  document.title = t('evaluation.pageTitle');
  setStatus(statusKey);
  if (data) { renderFilters(); render(); }
  renderTracking();
});

$('eval-tracking-days').addEventListener('change', loadTracking);

await Promise.all([load(), loadTracking()]);
