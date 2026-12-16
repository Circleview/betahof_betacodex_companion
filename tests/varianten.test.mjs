import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderMarkdown } from '../static/markdown.js';
import { answerHtml, createRunGuard, formatCost, formatTotalCost, isSubmitShortcut, safeHref, safeImageSrc, splitAtImageMarker } from '../app/varianten/varianten-render.js';

test('javascript:-Link wird kein <a>', () => {
  const html = answerHtml('Klick [hier](javascript:alert(1)) jetzt', renderMarkdown);
  assert.ok(!html.includes('<a '));
  assert.ok(!html.includes('href'));
});

test('<script> in der Antwort bleibt Text', () => {
  const html = answerHtml('<script>alert(1)</script> und <img src=x onerror=alert(1)>', renderMarkdown);
  assert.ok(!html.includes('<script'));
  assert.ok(!html.includes('<img'));
  assert.ok(html.includes('&lt;script&gt;'));
});

test('https-Link bleibt Link, Beleg [n] wird eigener Span', () => {
  const html = answerHtml('Siehe [Quelle](https://example.org/a) [2].', renderMarkdown);
  assert.ok(html.includes('<a href="https://example.org/a">Quelle</a>'));
  assert.ok(html.includes('<span class="vr-cite">[2]</span>'));
});

test('safeHref nur http(s)', () => {
  assert.equal(safeHref('https://example.org/x'), 'https://example.org/x');
  assert.equal(safeHref('http://example.org/'), 'http://example.org/');
  for (const bad of ['javascript:alert(1)', 'data:text/html,x', '/relativ', 'ftp://x', '']) assert.equal(safeHref(bad), null);
});

test('safeImageSrc: https, eigene Bild-Pfade; sonst nichts', () => {
  assert.equal(safeImageSrc('https://cdn.example.org/a.png'), 'https://cdn.example.org/a.png');
  assert.ok(safeImageSrc('/api/sources/abc/images/0123456789abcdef0123456789abcdef.webp'));
  assert.ok(safeImageSrc('/api/varianten/bild?u=x&s=y'));
  for (const bad of ['http://x/a.png', 'javascript:alert(1)', '//evil.example/a.png', '/api/sources/../x', 'data:image/png;base64,AAA', null, 5])
    assert.equal(safeImageSrc(bad), null);
});

const SOURCES = [{ title: 'Quelle', url: 'https://q.example.org', images: [{ src: 'https://img.example.org/1.png', alt: 'Eins' }, { src: 'javascript:x' }] }];

test('Marker -> Bild hinter dem Absatz, Marker verschwinden', () => {
  const r = splitAtImageMarker('Erster Absatz [bild:1.1] mit Bild.\n\nZweiter Absatz.', SOURCES);
  assert.equal(r.image.src, 'https://img.example.org/1.png');
  assert.equal(r.before, 'Erster Absatz mit Bild.');
  assert.equal(r.after.trim(), 'Zweiter Absatz.');
});

test('ungültiger Marker, unsichere Bild-Quelle oder falsche Nummer: kein Bild, Marker weg', () => {
  for (const text of ['Text [bild:9.9] Ende', 'Text [bild:1.2] Ende', 'Text [bild:1.9] Ende']) {
    const r = splitAtImageMarker(text, SOURCES);
    assert.equal(r.image, null);
    assert.ok(!r.before.includes('[bild'));
  }
});

test('Kosten mit ≥ bei unvollständigem Verbrauch', () => {
  assert.equal(formatCost(0.0123, false, 'de'), '0,0123 €');
  assert.equal(formatCost(0.0123, true, 'en'), '≥ 0.0123 €');
});

test('Unbekannte Kosten (null) heißen "unbekannt", nie 0,0000 €', () => {
  assert.equal(formatCost(null, false, 'de'), 'unbekannt');
  assert.equal(formatCost(null, false, 'en'), 'unknown');
  assert.equal(formatCost(undefined, true, 'de'), 'unbekannt');
  assert.equal(formatCost(0, false, 'de'), '0,0000 €');
});

test('[n]-Ersetzen trifft nie Attribute (href mit [1])', () => {
  const html = answerHtml('[Quelle](https://real.example/a[1]b) und [2]', renderMarkdown);
  assert.ok(!/href="[^"]*<span/.test(html));
  assert.ok(html.includes('<span class="vr-cite">[2]</span>'));
});

test('Laufzähler verwirft veraltete Antworten', () => {
  const guard = createRunGuard();
  const first = guard.next();
  assert.equal(guard.isCurrent(first), true);
  const second = guard.next();
  assert.equal(guard.isCurrent(first), false);
  assert.equal(guard.isCurrent(second), true);
});

test('Cmd/Strg/Umschalt+Enter sendet, Enter allein und IME nicht', () => {
  assert.equal(isSubmitShortcut({ key: 'Enter', metaKey: true }), true);
  assert.equal(isSubmitShortcut({ key: 'Enter', ctrlKey: true }), true);
  assert.equal(isSubmitShortcut({ key: 'Enter', shiftKey: true }), true);
  assert.equal(isSubmitShortcut({ key: 'Enter' }), false);
  assert.equal(isSubmitShortcut({ key: 'Enter', metaKey: true, isComposing: true }), false);
  assert.equal(isSubmitShortcut({ key: 'a', metaKey: true }), false);
});

test('Gesamtsumme: unbekannte Kosten zählen nie als 0', () => {
  assert.equal(formatTotalCost([0.1, 0.2], false, 'de'), '0,3000 €');
  assert.equal(formatTotalCost([0.1, null], false, 'de'), '≥ 0,1000 €');
  assert.equal(formatTotalCost([null, undefined], false, 'de'), 'unbekannt');
  assert.equal(formatTotalCost([null], true, 'en'), 'unknown');
  assert.equal(formatTotalCost([0.1, 0.2], true, 'en'), '≥ 0.3000 €');
  assert.equal(formatTotalCost([], false, 'de'), '0,0000 €');
});

test('needsTitle: nur Fragen über 140 Zeichen bekommen Kurztitel (wie die Antwortbewertung)', async () => {
  const { needsTitle } = await import('../app/varianten/varianten-render.js');
  assert.equal(needsTitle('x'.repeat(140)), false);
  assert.equal(needsTitle('x'.repeat(141)), true);
  assert.equal(needsTitle('Was ist Beta?'), false);
});
