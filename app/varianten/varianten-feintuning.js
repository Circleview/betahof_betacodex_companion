// Idee 9f755652: Feintuning je Karte - Feedback, Vorschlag (Opus), Diff, Übernehmen, Gegenprobe, Versionen, Live.
// Je Variante lebt ein Feld dauerhaft im Speicher (panelFor); die Karte hängt es nur ein. Fremdtext
// (Feedback, Fragen, Antworten, Prompts) kommt ausschließlich über textContent in die Seite.
import { t, getLang } from '/i18n.js';
import { renderMarkdown } from '/markdown.js';
import { editState, el, formatCost, isSubmitShortcut, lineDiff, markdownEl, openAdoptIds, proposalState, recheckHintKey } from '/varianten/varianten-render.js?v=643cc250';

const MAX_RECHECK = 5;
const panels = {};

function button(className, label, onClick) {
  const b = el('button', className, label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

async function api(path, body, method = body === undefined ? 'GET' : 'POST') {
  const res = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-Lang': getLang() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(typeof data.detail === 'string' && data.detail ? data.detail : `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

const formatDate = (iso) => (iso ? new Date(iso).toLocaleString(getLang() === 'en' ? 'en-GB' : 'de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '');

function fillLines(lines, ops, kind) {
  lines.replaceChildren(...ops.flatMap((op) => {
    if (op.type === 'same') return [el('div', 'vr-diff-same', op.text || ' ')];
    if (op.type !== kind) return [];
    return [el(op.type === 'del' ? 'del' : 'ins', op.type === 'del' ? 'vr-diff-del' : 'vr-diff-add', op.text || ' ')];
  }));
}

function diffPane(label, ops, kind) {
  const pane = el('div', `vr-diff-pane vr-diff-pane--${kind === 'del' ? 'old' : 'new'}`);
  pane.append(el('div', 'vr-diff-head', label));
  const lines = el('div', 'vr-diff-lines');
  fillLines(lines, ops, kind);
  pane.append(lines);
  return pane;
}

// editTa: steht das Bearbeiten-Feld, ersetzt es an Ort und Stelle die rechte Zeilenliste.
function diffNode(label, oldText, newText, oldLabel, editTa) {
  const ops = lineDiff(oldText, newText);
  const box = el('div', 'vr-diff');
  if (label) box.append(el('div', 'vr-diff-title', label));
  const same = el('p', 'vr-fb-hint vr-diff-same-hint', t('varianten.fbDiffSame'));
  same.hidden = ops.some((o) => o.type !== 'same');
  box.append(same);
  const grid = el('div', 'vr-diff-grid');
  const right = diffPane(t('varianten.fbDiffNew'), ops, 'add');
  if (editTa) right.querySelector('.vr-diff-lines').replaceWith(editTa);
  grid.append(diffPane(oldLabel, ops, 'del'), right);
  box.append(grid);
  return box;
}

function createPanel(k) {
  const letter = k.toUpperCase();
  const p = { k, st: null, ctx: null, proposal: null, busy: false, error: '', notice: '', versionsOpen: false, confirmV: null, confirmDel: null, recheck: null, textOpen: new Set() };
  const root = el('section', 'vr-fb');
  root.dataset.variant = k;

  // Bearbeiten-Feld des Vorschlags: einmal angelegt, damit Fokus, Cursor und Rückgängig fremde draw()-Aufrufe überstehen.
  const editTa = el('textarea', 'vr-diff-lines vr-diff-edit');
  editTa.spellcheck = false;
  editTa.addEventListener('input', onEdit);
  editTa.addEventListener('keydown', (e) => { // nur Cmd/Strg+Enter übernimmt; Shift+Enter ist Zeilenumbruch
    if (!isSubmitShortcut(e, true)) return;
    e.preventDefault();
    if (p.proposal && editState(p.proposal, maxLen(p.proposal)).adoptable) adopt();
  });

  const form = el('div', 'vr-fb-form');
  const labelEl = el('label', 'vr-fb-label');
  const textEl = el('textarea', 'vr-fb-text');
  textEl.id = `vr-fb-text-${k}`;
  labelEl.htmlFor = textEl.id;
  textEl.rows = 2;
  textEl.maxLength = 2000;
  const grow = () => { textEl.style.height = 'auto'; textEl.style.height = `${textEl.scrollHeight + 2}px`; }; // +2 = Rahmen (border-box)
  textEl.addEventListener('input', grow);
  textEl.addEventListener('keydown', (e) => { // Cmd/Strg+Enter speichert wie der Knopf
    if (!isSubmitShortcut(e) || saveBtn.disabled) return;
    e.preventDefault();
    save();
  });
  const saveBtn = button('vr-fb-save', '', () => save());
  form.append(labelEl, textEl, saveBtn);

  const status = el('p', 'vr-fb-status');
  status.setAttribute('role', 'status');
  const errorEl = el('p', 'vr-fb-error');
  errorEl.setAttribute('role', 'alert');
  const listTitle = el('div', 'vr-sources-title');
  const list = el('ul', 'vr-fb-list');
  // Eingearbeitetes Feedback zugeklappt, damit die Seite kurz bleibt; Zustand übersteht das Neuzeichnen
  const doneBox = el('details', 'vr-fb-done');
  const doneSummary = el('summary');
  const doneList = el('ul', 'vr-fb-list');
  doneBox.append(doneSummary, doneList);
  doneBox.addEventListener('toggle', () => { if (p.doneOpen !== doneBox.open) { p.doneOpen = doneBox.open; draw(); } });
  const suggestBtn = button('vr-fb-suggest', '', () => suggest());
  const loading = el('p', 'vr-fb-loading');
  loading.setAttribute('role', 'status');
  const proposalEl = el('div', 'vr-fb-proposal');
  const noticeEl = el('div', 'vr-fb-notice');
  noticeEl.setAttribute('role', 'status');
  const recheckEl = el('div', 'vr-fb-recheck-box');
  const versionsBtn = button('vr-fb-versions', '', () => { p.versionsOpen = !p.versionsOpen; p.confirmV = null; draw(); });
  versionsBtn.setAttribute('aria-expanded', 'false');
  const hintEl = el('p', 'vr-fb-hint');
  const versionList = el('ul', 'vr-ver-list');
  root.append(form, status, errorEl, listTitle, list, doneBox, suggestBtn, loading, proposalEl, noticeEl, recheckEl, versionsBtn, hintEl, versionList);

  const openFeedback = () => (p.st?.feedback || []).filter((f) => f.status === 'open');
  const nextV = () => (p.st?.versions?.length ? p.st.next_v : 2); // erste Übernahme legt den Repo-Text als v1 an
  // Noch nichts gespeichert: v1 = Repo-Datei, current und live zugleich.
  const view = () => (p.st && !p.st.versions.length ? { ...p.st, versions: [{ v: 1, author: 'Repo', created_at: null }], current: 1, live: 1 } : p.st);

  function fail(err) {
    const edited = Boolean(p.proposal && editState(p.proposal, maxLen(p.proposal)).edited);
    p.error = err.status === 409 ? t(edited ? 'varianten.fbStaleEdited' : 'varianten.fbStale') : t('varianten.fbError', { detail: err.message });
    if (err.status === 409 && !edited) p.proposal = null; // bearbeiteter Text bleibt stehen
  }

  async function reload() {
    try { p.st = await api(`/api/varianten/prompt/${k}`); } catch (err) { fail(err); }
  }

  async function run(fn) {
    p.busy = true; p.error = ''; draw();
    try { await fn(); } catch (err) { fail(err); }
    p.busy = false;
    draw();
  }

  const save = () => run(async () => {
    const text = textEl.value.trim();
    if (!text || !p.ctx) return;
    await api('/api/varianten/feedback', { variant: k, question: p.ctx.question, answer: p.ctx.answer, text, prompt_version: p.ctx.promptVersion });
    textEl.value = '';
    textEl.style.height = '';
    status.textContent = t('varianten.fbSaved');
    await reload();
  });

  // Offenes Feedback zurücknehmen (zweistufig wie „Live schalten“); eingearbeitetes bleibt.
  const removeFeedback = (f) => run(async () => {
    await api(`/api/varianten/prompt/${k}/feedback/${f.id}`, undefined, 'DELETE');
    p.confirmDel = null;
    status.textContent = t('varianten.fbDeleted');
    await reload();
  });

  const suggest = () => run(async () => {
    p.notice = ''; p.recheck = null; p.proposal = null; p.confirmDiscard = false;
    p.loading = true; draw();
    try { p.proposal = await api(`/api/varianten/prompt/${k}/vorschlag`, {}); } finally { p.loading = false; }
    await reload();
  });

  const adopt = () => (p.busy ? undefined : run(async () => {
    const pr = p.proposal;
    if (!editState(pr, maxLen(pr)).adoptable) return;
    const text = pr.prompt;
    const ids = openAdoptIds(proposalState(pr).adoptIds, openFeedback().map((f) => f.id));
    let res;
    try {
      res = await api(`/api/varianten/prompt/${k}/versionen`, { base_v: pr.base_v, text, feedback_ids: ids });
    } catch (err) {
      await reload(); // frischer Stand für die nächste IDs-Auswahl; der Text bleibt
      throw err;
    }
    const { v, answers = {} } = res;
    p.proposal = null;
    await reload();
    const questions = [...new Set((p.st.feedback || []).filter((f) => f.done_in === v && f.question).map((f) => f.question))];
    p.notice = { v, live: p.st.live || 1, questions: questions.slice(0, MAX_RECHECK), feedback: p.st.feedback.filter((f) => f.done_in === v).map((f) => ({ ...f, answer: answers[f.id] || '' })) };
  }));

  // Frühere Version als neue Version anlegen (Verlauf bleibt vollständig); wird current, nicht live
  const restore = (ver) => run(async () => {
    const { v } = await api(`/api/varianten/prompt/${k}/versionen`, { base_v: p.st.current, text: ver.text, feedback_ids: [] });
    await reload();
    status.textContent = t('varianten.fbRestored', { v, from: ver.v });
  });

  const maxLen = (pr) => pr.max_len; // kommt immer vom Server
  const discard = () => {
    if (p.busy) return;
    if (!p.confirmDiscard && editState(p.proposal, maxLen(p.proposal)).edited) { p.confirmDiscard = true; draw(); root.querySelector('.vr-fb-discard-yes')?.focus(); return; }
    p.proposal = null; p.error = ''; p.confirmDiscard = false; draw();
  };

  // Bearbeiten: rechte Spalte wird zum Feld (gleiche Höhe und Scrollstand), „Fertig“ macht sie wieder zur Diff-Spalte.
  const rightLines = () => proposalEl.querySelector('.vr-diff-pane--new .vr-diff-lines');
  function toggleEdit() {
    const pr = p.proposal;
    const cur = rightLines();
    const { offsetHeight: h, scrollTop: top } = cur;
    if (pr.editing) { pr.editing = false; draw(); const back = rightLines(); if (back) back.scrollTop = top; return; }
    pr.opus ??= pr.prompt;
    pr.editing = true;
    draw();
    editTa.style.height = `${h}px`;
    editTa.focus({ preventScroll: true });
    editTa.setSelectionRange(0, 0);
    editTa.scrollTop = top; // nach dem Fokus: sonst springt das Feld zum Cursor
  }

  function onEdit() {
    const pr = p.proposal;
    pr.prompt = editTa.value;
    p.error = ''; errorEl.textContent = '';
    const left = proposalEl.querySelector('.vr-diff-pane--old .vr-diff-lines');
    const top = left.scrollTop;
    const ops = lineDiff(pr.base ?? '', pr.prompt);
    fillLines(left, ops, 'del');
    left.scrollTop = top;
    proposalEl.querySelector('.vr-diff-same-hint').hidden = ops.some((o) => o.type !== 'same');
    p.update();
  }

  function resetEdit() {
    const pr = p.proposal;
    pr.prompt = pr.opus;
    pr.editing = true;
    draw();
    onEdit();
    editTa.focus({ preventScroll: true });
  }

  async function recheck() {
    if (p.recheck && !p.recheck.done) return;
    const info = p.notice;
    const total = info.questions.length;
    p.recheck = { i: 0, total, items: [], cost: [] };
    draw();
    for (const question of info.questions) {
      p.recheck.i += 1; draw();
      try {
        const data = await api(`/api/varianten/${k}`, { question });
        p.recheck.items.push({ question, data });
        p.recheck.cost.push(data.cost_eur ?? null);
      } catch (err) {
        p.recheck.items.push({ question, error: err.message });
      }
      draw();
    }
    p.recheck.done = true;
    draw();
  }

  const point = (route, v, afterFocus) => run(async () => {
    p.confirmV = null;
    p.st = await api(`/api/varianten/prompt/${k}/${route}`, { v });
    if (afterFocus) queueMicrotask(() => versionsBtn.focus());
  });

  function proposalNode() {
    const pr = p.proposal;
    const max = maxLen(pr);
    const box = el('div', 'vr-fb-proposal-inner');
    box.append(el('h5', 'vr-fb-subtitle', t('varianten.fbProposalTitle')));
    const cur = p.st?.current || 1;
    if (pr.editing && editTa.value !== pr.prompt) editTa.value = pr.prompt;
    editTa.readOnly = p.busy; // nicht disabled: sonst geht der Fokus verloren
    editTa.setAttribute('aria-label', t('varianten.fbEditLabel'));
    box.append(diffNode('', pr.base ?? '', pr.prompt, t('varianten.fbDiffOld', { v: cur }), pr.editing ? editTa : null));

    const bar = el('div', 'vr-fb-editbar');
    const editBtn = button('vr-fb-edit', '', toggleEdit);
    editBtn.setAttribute('aria-expanded', String(Boolean(pr.editing)));
    editBtn.textContent = t(pr.editing ? 'varianten.fbEditDone' : 'varianten.fbEdit');
    editBtn.title = t(pr.editing ? 'varianten.fbEditDoneTitle' : 'varianten.fbEditTitle');
    editBtn.disabled = p.busy;
    const resetBtn = button('vr-fb-reset', t('varianten.fbEditReset'), resetEdit);
    resetBtn.title = t('varianten.fbEditResetTitle');
    resetBtn.disabled = p.busy;
    const count = el('span', 'vr-fb-count');
    count.setAttribute('aria-live', 'polite');
    editTa.setAttribute('aria-describedby', 'vr-fb-count-' + k);
    count.id = `vr-fb-count-${k}`;
    bar.append(editBtn, resetBtn, count);
    box.append(bar);

    const rules = el('div', 'vr-fb-rules');
    rules.setAttribute('role', 'alert');
    box.append(rules);
    box.append(el('h5', 'vr-fb-subtitle', t('varianten.fbImplTitle')));
    const ul = el('ul', 'vr-fb-umsetzung');
    (pr.umsetzung || []).forEach((u) => {
      const f = (p.st?.feedback || []).find((x) => x.id === u.feedback_id);
      const li = el('li');
      li.append(el('span', 'vr-fb-quote', f ? f.text : ''), el('span', 'vr-fb-arrow', ' → '), el('span', null, u.satz));
      ul.append(li);
    });
    proposalState(pr).missingIds.forEach((id) => {
      const f = (p.st?.feedback || []).find((x) => x.id === id);
      const li = el('li', 'vr-fb-missing');
      li.append(el('span', 'vr-fb-quote', f ? f.text : ''), el('span', 'vr-pill vr-pill--missing', t('varianten.fbMissing')));
      ul.append(li);
    });
    box.append(ul);
    const idsHint = el('p', 'vr-fb-hint', t('varianten.fbEditIdsHint'));
    box.append(idsHint);
    const actions = el('div', 'vr-fb-actions');
    const adoptBtn = button('vr-fb-adopt', t('varianten.fbAdopt', { v: nextV() }), adopt);
    actions.append(adoptBtn, button('vr-fb-discard', t('varianten.fbDiscard'), discard));
    box.append(actions);
    if (p.confirmDiscard) {
      const conf = el('div', 'vr-ver-confirm-box');
      conf.setAttribute('role', 'group');
      conf.append(el('p', null, t('varianten.fbDiscardConfirm')));
      conf.append(button('vr-ver-confirm vr-fb-discard-yes', t('varianten.fbDiscardYes'), discard));
      conf.append(button('vr-ver-cancel', t('varianten.fbCancel'), () => { p.confirmDiscard = false; draw(); root.querySelector('.vr-fb-discard')?.focus(); }));
      box.append(conf);
    }

    // Zähler, Regelhinweise, Knöpfe: ändert sich bei jedem Tastendruck, ohne den Rest neu zu bauen.
    const update = () => {
      const st = editState(pr, max);
      const n = st.length;
      const tooLong = st.problems.includes('tooLong');
      count.hidden = !pr.editing && !tooLong; // zu lang bleibt als Grund für das gesperrte Übernehmen sichtbar
      count.classList.toggle('vr-fb-count--over', tooLong);
      count.textContent = tooLong ? t('varianten.fbEditTooLong', { n, max }) : t('varianten.fbEditCount', { n, max });
      resetBtn.hidden = !st.edited;
      idsHint.hidden = !st.edited;
      rules.replaceChildren();
      const hint = st.edited && (pr.rule_errors || []).length > 0;
      rules.hidden = !(st.reasons.length || st.problems.includes('empty') || hint);
      if (st.reasons.length) {
        rules.append(el('p', null, t('varianten.fbRuleErrors')));
        const rl = el('ul');
        st.reasons.forEach((r) => rl.append(el('li', null, r)));
        rules.append(rl);
      }
      if (st.problems.includes('empty')) rules.append(el('p', null, t('varianten.fbEditEmpty')));
      if (hint) rules.append(el('p', null, t('varianten.fbEditRulesHint')));
      adoptBtn.disabled = p.busy || !st.adoptable;
    };
    p.update = update;
    update();
    return box;
  }

  function recheckNode() {
    const r = p.recheck;
    const box = el('div', 'vr-fb-recheck-out');
    const state = el('p', 'vr-fb-hint', r.done
      ? t('varianten.fbRecheckDone', { n: r.items.filter((x) => x.data).length, total: r.total, v: p.notice.v, cost: formatCost(r.cost.some((c) => c != null) ? r.cost.reduce((a, c) => a + (c || 0), 0) : null, r.cost.some((c) => c == null), getLang()) })
      : t('varianten.fbRecheckRunning', { i: r.i, n: r.total }));
    state.setAttribute('role', 'status');
    box.append(state);
    r.items.forEach((item) => {
      const d = el('details', 'vr-fb-recheck-item');
      const sum = el('summary', null, t('varianten.fbRecheckQuestion', { q: item.question }));
      const fbs = p.notice.feedback.filter((f) => f.question === item.question);
      d.append(sum); // Feedback steht schon oben; hier nur alte und neue Antwort
      // Alt (Antwort, zu der das Feedback geschrieben wurde) neben neu, damit die Wirkung direkt sichtbar ist
      const prev = fbs.find((f) => f.answer) || {};
      const pane = (label, text) => {
        const box = el('div', 'vr-diff-pane');
        box.append(el('div', 'vr-diff-head', label), markdownEl('vr-fb-recheck-answer', text, renderMarkdown));
        return box;
      };
      const grid = el('div', 'vr-diff-grid');
      grid.append(
        pane(t('varianten.fbRecheckOldAnswer', { v: prev.prompt_version ?? '?' }), prev.answer || ''),
        pane(t('varianten.fbRecheckNewAnswer', { v: p.notice.v }), item.data ? item.data.answer || item.data.error || '' : item.error),
      );
      d.append(grid);
      box.append(d);
    });
    return box;
  }

  function versionRow(ver, st) {
    const li = el('li', 'vr-ver');
    li.dataset.v = String(ver.v);
    const head = el('div', 'vr-ver-head');
    head.append(el('span', 'vr-ver-line', [`v${ver.v}`, ver.author === 'Repo' ? t('varianten.fbVerRepo') : ver.author, formatDate(ver.created_at)].filter(Boolean).join(' · ')));
    if (ver.v === st.current) head.append(el('span', 'vr-pill vr-pill--current', t('varianten.fbPillCurrent')));
    if (ver.v === st.live) head.append(el('span', 'vr-pill vr-pill--live', t('varianten.fbPillLive')));
    li.append(head);
    if (ver.text) {
      const d = el('details', 'vr-ver-text');
      d.open = p.textOpen.has(ver.v);
      d.addEventListener('toggle', () => (d.open ? p.textOpen.add(ver.v) : p.textOpen.delete(ver.v)));
      d.append(el('summary', null, t('varianten.fbVerText', { v: ver.v })), el('pre', 'vr-ver-text-body', ver.text));
      li.append(d);
    }
    if (ver.v === st.live && st.live_at) li.append(el('div', 'vr-fb-hint', t('varianten.fbLiveBy', { date: formatDate(st.live_at), author: st.live_by || '' })));
    const actions = el('div', 'vr-ver-actions');
    if (ver.v !== st.current) actions.append(button('vr-ver-back', t(ver.v < st.current ? 'varianten.fbBack' : 'varianten.fbForward', { v: ver.v }), () => point('aktuell', ver.v, true)));
    if (ver.v !== st.current && ver.text) {
      const rb = button('vr-ver-restore', t('varianten.fbRestore', { v: ver.v, n: nextV() }), () => restore(ver));
      rb.title = t('varianten.fbRestoreTitle', { v: ver.v, n: nextV() });
      actions.append(rb);
    }
    if (ver.v !== st.live) actions.append(button('vr-ver-live', t('varianten.fbGoLive'), () => { p.confirmV = ver.v; draw(); root.querySelector('.vr-ver-confirm')?.focus(); }));
    li.append(actions);
    if (p.confirmV === ver.v) {
      const box = el('div', 'vr-ver-confirm-box');
      box.setAttribute('role', 'group');
      box.append(el('p', null, t('varianten.fbConfirmText', { v: ver.v })));
      box.append(button('vr-ver-confirm', t('varianten.fbConfirm'), () => point('live', ver.v, true)));
      box.append(button('vr-ver-cancel', t('varianten.fbCancel'), () => { p.confirmV = null; draw(); root.querySelector(`.vr-ver[data-v="${ver.v}"] .vr-ver-live`)?.focus(); }));
      li.append(box);
    }
    return li;
  }

  function draw() {
    const open = openFeedback();
    const feedback = [...(p.st?.feedback || [])].reverse();
    labelEl.textContent = t('varianten.fbLabel');
    textEl.placeholder = t('varianten.fbPlaceholder');
    saveBtn.textContent = t('varianten.fbSave');
    saveBtn.disabled = p.busy || !p.ctx;
    saveBtn.title = t(p.ctx ? 'varianten.fbSaveTitle' : 'varianten.fbSaveNeedsAnswer');
    errorEl.textContent = p.error;
    listTitle.textContent = t('varianten.fbListTitle');
    const item = (f) => {
      const li = el('li', `vr-fb-item vr-fb-item--${f.status}`);
      li.dataset.id = f.id;
      li.append(el('div', 'vr-fb-meta', f.status === 'open'
        ? t('varianten.fbItemOpen', { letter, ver: f.prompt_version == null ? t('varianten.fbVerRepo') : `v${f.prompt_version}`, author: f.author })
        : t('varianten.fbItemDone', { v: f.done_in, author: f.author })), el('div', 'vr-fb-body', f.text));
      if (f.status === 'open') {
        const x = button('vr-fb-del', '×', () => { p.confirmDel = f.id; draw(); root.querySelector('.vr-fb-del-confirm')?.focus(); });
        x.title = t('varianten.fbDeleteTitle');
        x.setAttribute('aria-label', t('varianten.fbDeleteTitle'));
        x.disabled = p.busy;
        li.append(x);
        if (p.confirmDel === f.id) {
          const box = el('div', 'vr-ver-confirm-box');
          box.setAttribute('role', 'group');
          box.append(el('p', null, t('varianten.fbDeleteText')));
          box.append(button('vr-ver-confirm vr-fb-del-confirm', t('varianten.fbDeleteConfirm'), () => removeFeedback(f)));
          box.append(button('vr-ver-cancel', t('varianten.fbCancel'), () => { p.confirmDel = null; draw(); root.querySelector(`.vr-fb-item[data-id="${f.id}"] .vr-fb-del`)?.focus(); }));
          li.append(box);
        }
      }
      return li;
    };
    const openItems = feedback.filter((f) => f.status === 'open');
    const doneItems = feedback.filter((f) => f.status !== 'open');
    list.replaceChildren(...(openItems.length ? openItems.slice(0, 30).map(item) : [el('li', 'vr-fb-empty', t('varianten.fbEmpty'))]));
    doneBox.hidden = !doneItems.length;
    doneBox.open = Boolean(p.doneOpen);
    doneSummary.textContent = t('varianten.fbDoneTitle', { n: doneItems.length });
    doneList.replaceChildren(...(doneBox.open ? doneItems.slice(0, 30).map(item) : []));
    suggestBtn.textContent = t('varianten.fbSuggest');
    // Während ein Vorschlag begutachtet wird, kein zweiter (erst übernehmen oder verwerfen)
    suggestBtn.disabled = p.busy || !open.length || Boolean(p.proposal);
    suggestBtn.title = p.proposal ? t('varianten.fbSuggestReviewing') : open.length ? '' : t('varianten.fbSuggestNeedsFeedback');
    loading.textContent = p.loading ? t('varianten.fbLoading') : '';
    loading.hidden = !p.loading;
    const hadFocus = document.activeElement === editTa;
    const { selectionStart, selectionEnd, scrollTop } = editTa;
    proposalEl.replaceChildren(...(p.proposal ? [proposalNode()] : []));
    if (p.proposal?.editing) { // Entfernen aus dem DOM nimmt Fokus und Scrollstand: wiederherstellen
      if (hadFocus) { editTa.focus({ preventScroll: true }); editTa.setSelectionRange(selectionStart, selectionEnd); }
      editTa.scrollTop = scrollTop;
    }
    proposalEl.hidden = !p.proposal;
    noticeEl.replaceChildren();
    noticeEl.hidden = !p.notice;
    if (p.notice) {
      noticeEl.append(el('p', null, t('varianten.fbAdopted', { v: p.notice.v, live: p.notice.live })));
      const n = p.notice.questions.length;
      if (n) {
        const running = Boolean(p.recheck && !p.recheck.done);
        const rb = button('vr-fb-recheck', t(n === 1 ? 'varianten.fbRecheckOne' : 'varianten.fbRecheck', { n }), recheck);
        rb.disabled = running;
        rb.setAttribute('aria-busy', String(running));
        noticeEl.append(rb, el('p', 'vr-fb-hint vr-fb-recheck-cost', t(recheckHintKey(k))));
      }
    }
    recheckEl.replaceChildren(...(p.recheck ? [recheckNode()] : []));
    const shown = view();
    versionsBtn.textContent = t('varianten.fbVersions', { n: shown?.versions.length || 1 });
    versionsBtn.setAttribute('aria-expanded', String(p.versionsOpen));
    hintEl.textContent = p.st?.repo_differs ? t('varianten.fbRepoDiffers') : '';
    hintEl.hidden = !p.st?.repo_differs;
    versionList.hidden = !p.versionsOpen;
    versionList.replaceChildren(...(p.versionsOpen && shown ? [...shown.versions].reverse().map((ver) => versionRow(ver, shown)) : []));
    root.dataset.busy = String(p.busy);
  }

  p.root = root;
  p.draw = draw;
  p.reload = async () => { await reload(); draw(); };
  p.setContext = (ctx) => { p.ctx = ctx; };
  draw();
  p.reload();
  return p;
}

// Die Karte ruft das bei jedem Neuaufbau: Feld bleibt (samt Eingabe), nur Kontext und Beschriftung werden frisch.
// Bearbeiten-Feld über ein Neu-Einhängen der Seite retten (varianten.js render): Fokus, Auswahl, Scrollstand.
export function keepEditField(root) {
  const ta = root.querySelector('.vr-diff-edit');
  if (!ta) return () => {};
  const kept = { focus: document.activeElement === ta, start: ta.selectionStart, end: ta.selectionEnd, top: ta.scrollTop };
  return () => {
    if (!ta.isConnected) return;
    if (kept.focus) { ta.focus({ preventScroll: true }); ta.setSelectionRange(kept.start, kept.end); }
    ta.scrollTop = kept.top;
  };
}

export function panelFor(variant, ctx) {
  const p = panels[variant] || (panels[variant] = createPanel(variant));
  p.setContext(ctx);
  p.draw();
  return p.root;
}
