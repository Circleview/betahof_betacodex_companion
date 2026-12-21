import { test } from 'node:test';
import assert from 'node:assert/strict';
import { renderMarkdown } from '../static/markdown.js';

test('external:false rendert absolute http(s)-Links als reinen Text', () => {
  for (const url of ['https://evil.example/x', 'http://evil.example/x']) {
    const html = renderMarkdown(`Siehe [Quelle](${url}) hier`, { external: false });
    assert.ok(!html.includes('<a '), html);
    assert.ok(!html.includes('href'), html);
    assert.ok(html.includes('Siehe Quelle hier'), html);
  }
});

test('external:false behaelt relative Links', () => {
  const html = renderMarkdown('[Kreativ](/creative.html)', { external: false });
  assert.equal(html, '<p><a href="/creative.html">Kreativ</a></p>');
});

test('Standard bleibt: absoluter Link ist <a>', () => {
  assert.equal(renderMarkdown('[a](https://x.example/p)'), '<p><a href="https://x.example/p">a</a></p>');
});

test('javascript:-Link bleibt blockiert (beide Modi)', () => {
  for (const opt of [undefined, { external: false }]) {
    const html = renderMarkdown('[a](javascript:alert(1))', opt);
    assert.ok(!html.includes('<a '), html);
  }
});

test('F2: /\\host und //host sind fremd, kein Link', () => {
  for (const url of ['/\\evil.example/x', '//evil.example/x']) {
    for (const opt of [undefined, { external: false }]) {
      const html = renderMarkdown(`[a](${url})`, opt);
      assert.ok(!html.includes('<a '), html);
    }
  }
});

test('external:false: nicht erlaubte Linkziele werden zum Linktext', () => {
  for (const url of ['/\\evil.example/y', '//evil.example/z', 'javascript:alert(1)', 'ftp://evil.example/x']) {
    const html = renderMarkdown(`[hier](${url})`, { external: false });
    assert.equal(html, '<p>hier</p>', html);
  }
});

test('Codeblock: feste Darstellung mit allen Leerzeichen, HTML bleibt Text, Umgebung normal', () => {
  const html = renderMarkdown('Hier **so**:\n\n```\n┌───┐\n│ A   │ **x** <b>\n\n└───┘\n```\n\nEnde', { external: false });
  assert.equal(html, '<p>Hier <strong>so</strong>:</p><pre class="md-code" tabindex="0">┌───┐\n│ A   │ **x** &lt;b&gt;\n\n└───┘</pre><p>Ende</p>');
});

test('Offener Codeblock (Stream) reicht bis zum Ende; leerer Block schluckt nichts', () => {
  assert.equal(renderMarkdown('A\n```\n  x'), '<p>A</p><pre class="md-code" tabindex="0">  x</pre>');
  assert.ok(renderMarkdown('```\n```\nDanach').endsWith('<p>Danach</p>'));
});

const svgSource = (html) => decodeURIComponent(html.match(/<img src="data:image\/svg\+xml,([^"]*)"/)[1]);

test('SVG-Block wird Bild, der vom Link-Filter geleerte xmlns wird ergänzt', () => {
  const html = renderMarkdown('```svg\n<svg xmlns="" xmlns:xlink="" width="5"><!-- c --><text>MARKT</text></svg>\n```');
  assert.ok(html.startsWith('<figure class="md-svg"><img '), html);
  assert.ok(html.includes('alt="MARKT"'), html);
  const svg = svgSource(html);
  assert.equal(svg.match(/xmlns="http:\/\/www\.w3\.org\/2000\/svg"/g).length, 1);
  assert.ok(!svg.includes('=""'), svg);
  const ok = '<svg xmlns="http://www.w3.org/2000/svg"></svg>';
  assert.equal(svgSource(renderMarkdown('```\n' + ok + '\n```')).match(/xmlns=/g).length, 1);
});

test('SVG kommt nie als Markup in die Seite; unfertiges SVG bleibt Code', () => {
  const evil = '<svg onload="alert(1)"><script>alert(2)</script><text>"&gt;<img src=x onerror=alert(3)></text></svg>';
  const html = renderMarkdown('```svg\n' + evil + '\n```');
  assert.ok(!html.includes('<svg') && !html.includes('<script') && html.match(/<img/g).length === 1, html);
  assert.ok(renderMarkdown('```svg\n<svg width="5">').includes('<pre class="md-code" tabindex="0">&lt;svg'));
});

test('Code im Satz', () => {
  assert.equal(renderMarkdown('als `a<b.svg` sichern'), '<p>als <code>a&lt;b.svg</code> sichern</p>');
});

test('Tabelle: Kopf, Zeilen, Fettdruck, fehlende Zellen, HTML bleibt Text', () => {
  const html = renderMarkdown('**Vorher:**\n\n| Pyramide | Zelle |\n|---|:---:|\n| **Push** [1] | a \\| b |\n| <i>x</i> |\n\nDanach');
  assert.equal(html, '<p><strong>Vorher:</strong></p><div class="md-table" tabindex="0"><table><thead><tr><th>Pyramide</th><th>Zelle</th></tr></thead>'
    + '<tbody><tr><td><strong>Push</strong> [1]</td><td>a | b</td></tr><tr><td>&lt;i&gt;x&lt;/i&gt;</td><td></td></tr></tbody></table></div><p>Danach</p>');
});

test('Kein Tabellen-Fehlalarm: Strich im Satz, Trennlinie, Tabelle im Codeblock, Links-Regeln gelten in Zellen', () => {
  assert.equal(renderMarkdown('A | B\nund weiter'), '<p>A | B<br>und weiter</p>');
  assert.ok(!renderMarkdown('A | B\n---\nText').includes('<table'));
  assert.ok(!renderMarkdown('```\n| a |\n|---|\n```').includes('<table'));
  assert.ok(!renderMarkdown('| [x](https://e.example) |\n|---|', { external: false }).includes('<a '));
});

test('Zitatblock und eingerückte Liste', () => {
  assert.equal(renderMarkdown('A\n\n> **B**\n> C\n\nD'), '<p>A</p><blockquote class="md-quote"><p><strong>B</strong><br>C</p></blockquote><p>D</p>');
  assert.equal(renderMarkdown('- a\n  - b'), '<p>&bull;&nbsp;a<br>&nbsp;&nbsp;&nbsp;&nbsp;&bull;&nbsp;b</p>');
});

test('Lange Eingaben bleiben schnell', () => {
  const start = performance.now();
  for (const t of ['|'.repeat(20000), '-|'.repeat(10000), '>'.repeat(20000), 'a|\n'.repeat(7000), `x|\n${'-'.repeat(20000)}x`, `x|\n${' '.repeat(20000)}x`]) renderMarkdown(t);
  assert.ok(performance.now() - start < 1500, `${performance.now() - start} ms`);
});
