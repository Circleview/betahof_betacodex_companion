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
