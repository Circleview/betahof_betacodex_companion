import { initI18n, t, getLang } from '/i18n.js';
import { initAuth, hasRole, onAuthChange, currentUserEmail } from '/auth.js';
import { buildSummaryTable, formatCurrency, formatMoney } from '/cost-format.js';

// 2026-09-26: Kostenübersicht als eigene Seite (vorher Kostenblock auf der
// MCP-Seite). System-Admins: alle Kosten über alle Konten (/api/costs).
// Alle anderen Angemeldeten: nur die eigenen (/api/costs/mine).

await initI18n();
await initAuth();

const headingEl = document.getElementById('costs-heading');
const statusEl = document.getElementById('costs-status');
const contentEl = document.getElementById('costs-content');
const monthInput = document.getElementById('costs-month');
monthInput.value = new Date().toISOString().slice(0, 7);

// Nutzerwunsch (2026-09-26): Monatsverlauf als Balkengrafik (eine Reihe,
// Gesamtkosten in EUR). Hover/Fokus zeigt einen Tooltip mit Kosten, Aufrufen
// und den größten Kanälen, Klick/Enter wählt den Monat für die Tabelle.
const SVG_NS = 'http://www.w3.org/2000/svg';
// Nutzerwunsch (2026-09-26): Balken nach Nutzungsart gestapelt (Reihenfolge
// = Stapel von unten nach oben = Farbslot, validiert per dataviz-Validator),
// Anbieter im Tooltip. Unbekannte Kanäle zählen zu "Hintergrund & Pflege".
const USAGE_GROUPS = [
  { key: 'conversation', channels: ['ask', 'mcp_ask'] },
  { key: 'creative', channels: ['ui', 'mcp'] },
  { key: 'tts', channels: ['tts'] },
  { key: 'background', channels: ['summary', 'ocr', 'stt', 'discovery'] },
];
const PROVIDER_OF_CHANNEL = { tts: 'google', stt: 'openai' }; // sonst Anthropic

function groupOf(channel) {
  const index = USAGE_GROUPS.findIndex((g) => g.channels.includes(channel));
  return index >= 0 ? index : USAGE_GROUPS.length - 1;
}

function groupValues(entry) {
  const values = USAGE_GROUPS.map(() => 0);
  Object.entries(entry.by_channel).forEach(([ch, eur]) => {
    values[groupOf(ch)] += eur;
  });
  return values;
}
const CHART = { width: 960, height: 220, left: 64, right: 8, top: 12, bottom: 32 };
let history = [];

function svgEl(name, attrs) {
  const el = document.createElementNS(SVG_NS, name);
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
  return el;
}

function niceMax(value) {
  if (value <= 0) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(value));
  const step = [1, 2, 2.5, 5, 10].find((f) => f * magnitude >= value);
  return step * magnitude;
}

function monthLabel(month, withYear) {
  const locale = getLang() === 'de' ? 'de-DE' : 'en-GB';
  const date = new Date(`${month}-01T00:00:00`);
  return date.toLocaleDateString(locale, withYear ? { month: 'short', year: '2-digit' } : { month: 'short' });
}

function showTooltip(entry, x) {
  const tooltip = document.getElementById('costs-tooltip');
  const byProvider = {};
  Object.entries(entry.by_channel).forEach(([ch, eur]) => {
    const provider = PROVIDER_OF_CHANNEL[ch] || 'anthropic';
    byProvider[provider] = (byProvider[provider] || 0) + eur;
  });
  const channels = Object.entries(byProvider)
    .sort((a, b) => b[1] - a[1])
    .map(([provider, eur]) => `${t(`costs.provider.${provider}`)}: ${formatCurrency(eur, 'EUR')}`);
  tooltip.replaceChildren(
    ...[
      [monthLabel(entry.month, true), 'costs-tooltip-title'],
      [formatMoney(entry.cost_eur, entry.cost_usd), 'costs-tooltip-value'],
      [t('costs.tooltipCalls', { n: entry.calls }), ''],
      ...channels.map((c) => [c, 'costs-tooltip-channel']),
    ].map(([text, className]) => {
      const line = document.createElement('div');
      line.textContent = text;
      if (className) line.className = className;
      return line;
    })
  );
  tooltip.style.left = `${(x / CHART.width) * 100}%`;
  tooltip.classList.remove('hidden');
}

function hideTooltip() {
  document.getElementById('costs-tooltip').classList.add('hidden');
}

function renderChart() {
  const { width, height, left, right, top, bottom } = CHART;
  const plotW = width - left - right;
  const plotH = height - top - bottom;
  const max = niceMax(Math.max(...history.map((h) => h.cost_eur)));
  const y = (v) => top + plotH - (v / max) * plotH;
  const slot = plotW / history.length;
  const barW = Math.min(slot * 0.62, 40);
  const svg = svgEl('svg', {
    viewBox: `0 0 ${width} ${height}`,
    role: 'img',
    'aria-label': t('costs.chartLabel'),
  });

  // Recessives Raster mit 4 Stufen, Beschriftung in EUR.
  for (let i = 0; i <= 4; i += 1) {
    const value = (max / 4) * i;
    svg.appendChild(svgEl('line', { x1: left, x2: width - right, y1: y(value), y2: y(value), class: 'costs-grid' }));
    const label = svgEl('text', { x: left - 8, y: y(value) + 4, class: 'costs-axis-label', 'text-anchor': 'end' });
    label.textContent = formatCurrency(value, 'EUR');
    svg.appendChild(label);
  }

  const selected = monthInput.value;
  history.forEach((entry, i) => {
    const cx = left + slot * i + slot / 2;
    // Gestapelt von unten nach oben; nur das oberste Segment bekommt die
    // 4px-Rundung, 2px Hintergrund-Fuge zwischen den Segmenten.
    const x0 = cx - barW / 2;
    let stackTop = 0;
    const segments = groupValues(entry)
      .map((value, g) => ({ value, g }))
      .filter((seg) => seg.value > 0);
    segments.forEach((seg, k) => {
      const yBottom = y(stackTop);
      stackTop += seg.value;
      const yTop = y(stackTop);
      const gap = k > 0 ? 2 : 0;
      const bottom = yBottom - gap;
      if (bottom - yTop <= 0) return;
      const isTop = k === segments.length - 1;
      const r = isTop ? Math.min(4, bottom - yTop, barW / 2) : 0;
      svg.appendChild(
        svgEl('path', {
          d: `M${x0},${bottom} V${yTop + r} Q${x0},${yTop} ${x0 + r},${yTop} H${x0 + barW - r} Q${x0 + barW},${yTop} ${x0 + barW},${yTop + r} V${bottom} Z`,
          class: `costs-bar costs-bar--${seg.g + 1}`,
        })
      );
    });
    const withYear = i === 0 || entry.month.endsWith('-01');
    const label = svgEl('text', {
      x: cx,
      y: height - 10,
      'text-anchor': 'middle',
      class: `costs-axis-label${entry.month === selected ? ' costs-axis-label--selected' : ''}`,
    });
    label.textContent = monthLabel(entry.month, withYear);
    svg.appendChild(label);

    // Trefferfläche über den ganzen Monats-Slot - größer als der Balken.
    const hit = svgEl('rect', {
      x: left + slot * i,
      y: top,
      width: slot,
      height: plotH,
      class: 'costs-hit',
      tabindex: 0,
      role: 'button',
      'aria-label': `${monthLabel(entry.month, true)}: ${formatMoney(entry.cost_eur, entry.cost_usd)}`,
    });
    const select = () => {
      monthInput.value = entry.month;
      loadMonth();
      renderChart();
    };
    hit.addEventListener('mouseenter', () => showTooltip(entry, cx));
    hit.addEventListener('focus', () => showTooltip(entry, cx));
    hit.addEventListener('mouseleave', hideTooltip);
    hit.addEventListener('blur', hideTooltip);
    hit.addEventListener('click', select);
    hit.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        select();
      }
    });
    svg.appendChild(hit);
  });
  svg.appendChild(svgEl('line', { x1: left, x2: width - right, y1: top + plotH, y2: top + plotH, class: 'costs-baseline' }));
  document.getElementById('costs-chart').replaceChildren(svg);
}

function renderLegend() {
  document.getElementById('costs-legend').replaceChildren(
    ...USAGE_GROUPS.map((group, g) => {
      const item = document.createElement('span');
      item.className = 'costs-legend-item';
      const swatch = document.createElement('span');
      swatch.className = `costs-legend-swatch costs-bar--${g + 1}`;
      item.append(swatch, t(`costs.group.${group.key}`));
      return item;
    })
  );
}

async function loadHistory(base) {
  const res = await fetch(`${base}/history`, { headers: { 'X-Lang': getLang() } });
  if (!res.ok) return;
  history = await res.json();
  renderLegend();
  renderChart();
}

async function refresh() {
  const all = hasRole('system_admin');
  headingEl.textContent = t(all ? 'costs.heading' : 'costs.mineHeading');
  if (!currentUserEmail()) {
    contentEl.classList.add('hidden');
    statusEl.textContent = t('costs.noAccess');
    statusEl.classList.remove('hidden');
    return;
  }
  const base = all ? '/api/costs' : '/api/costs/mine';
  await Promise.all([loadMonth(), loadHistory(base)]);
}

async function loadMonth() {
  const all = hasRole('system_admin');
  const base = all ? '/api/costs' : '/api/costs/mine';
  const month = encodeURIComponent(monthInput.value);
  document.getElementById('costs-csv-link').href = `${base}.csv?month=${month}`;
  document.getElementById('costs-hint').textContent = t(all ? 'mcp.costScopeHint' : 'costs.mineHint');
  const res = await fetch(`${base}?month=${month}`, { headers: { 'X-Lang': getLang() } });
  if (!res.ok) {
    statusEl.textContent = t('common.errorPrefix') + res.statusText;
    statusEl.classList.remove('hidden');
    return;
  }
  const summary = await res.json();
  document.getElementById('costs-summary').replaceChildren(buildSummaryTable(summary, { showAccounts: all }));
  statusEl.classList.add('hidden');
  contentEl.classList.remove('hidden');
  await loadVariants();
}

// Idee c17c5b0f: Tabelle "Antwort-Varianten" (nur System-Admins), Daten aus dem Fragen-Log.
function variantRow(v, s, formatCost, locale) {
  const num = (x, digits = 1) => (x == null ? '–' : x.toLocaleString(locale, { maximumFractionDigits: digits }));
  const pct = (x) => (x == null ? '–' : `${Math.round(x * 100)} %`);
  const lang = getLang();
  const notes = [
    s.unknown && t('costs.variants.unknown', { n: s.unknown }),
    s.incomplete && t('costs.variants.incomplete', { n: s.incomplete }),
    s.failed_with_cost && t('costs.variants.failed', { n: s.failed_with_cost }),
  ].filter(Boolean);
  const questions = notes.length ? `${s.n_cost} (${notes.join(', ')})` : String(s.n_cost);
  const reviews = s.n_reviews === 0;
  return [
    t('costs.variants.variant', { v: v.toUpperCase() }),
    questions,
    s.avg_eur == null ? '–' : formatCost(s.avg_eur, false, lang),
    s.n_cost + s.failed_with_cost === 0 ? '–' : formatCost(s.cost_eur_sum, false, lang),
    s.avg_input_tokens == null ? '–' : `${num(s.avg_input_tokens, 0)} / ${num(s.avg_output_tokens, 0)}`,
    num(s.avg_searches),
    num(s.avg_seconds),
    reviews ? t('costs.variants.noReviews') : String(s.n_reviews),
    reviews ? '–' : num(s.avg_rank, 2),
    pct(s.win_share),
    pct(s.bad_share),
    s.cost_per_win_eur == null ? '–' : formatCost(s.cost_per_win_eur, false, lang),
  ];
}

async function loadVariants() {
  const section = document.getElementById('costs-variants');
  if (!hasRole('system_admin')) {
    section.classList.add('hidden');
    return;
  }
  const month = encodeURIComponent(monthInput.value);
  document.getElementById('costs-variants-csv-link').href = `/api/costs/variants.csv?month=${month}`;
  section.classList.remove('hidden');
  const target = document.getElementById('costs-variants-table');
  const res = await fetch(`/api/costs/variants?month=${month}`, { headers: { 'X-Lang': getLang() } });
  if (!res.ok) {
    target.textContent = t('costs.variants.error');
    return;
  }
  // Nur für System-Admins ausgeliefert (403 sonst): darum erst hier laden, nicht oben.
  const { formatCost } = await import('/varianten/varianten-render.js');
  const { variants } = await res.json();
  const locale = getLang() === 'de' ? 'de-DE' : 'en-GB';
  const table = document.createElement('table');
  table.className = 'mcp-summary-table';
  const caption = document.createElement('caption');
  caption.textContent = t('costs.variants.caption');
  const head = document.createElement('tr');
  ['Variant', 'Questions', 'Cost', 'CostSum', 'Tokens', 'Searches', 'Seconds', 'Reviews', 'Rank', 'Wins', 'Trash', 'PerWin'].forEach(
    (key) => {
      const th = document.createElement('th');
      th.scope = 'col';
      th.textContent = t(`costs.variants.col${key}`);
      head.appendChild(th);
    }
  );
  table.append(caption, head);
  Object.entries(variants).forEach(([v, s]) => {
    const tr = document.createElement('tr');
    variantRow(v, s, formatCost, locale).forEach((text) => {
      const td = document.createElement('td');
      td.textContent = text;
      tr.appendChild(td);
    });
    table.appendChild(tr);
  });
  target.replaceChildren(table);
}

monthInput.addEventListener('change', () => {
  loadMonth();
  if (history.length) renderChart();
});
onAuthChange(refresh);
document.addEventListener('i18n:changed', refresh);
await refresh();
