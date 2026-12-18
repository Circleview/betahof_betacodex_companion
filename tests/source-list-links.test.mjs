// Idee daea2459: Quellenseite - Aktionsspalte zeigt nur das Original-Symbol (die zwei beschrifteten Links stehen in der aufgeklappten Kurzbeschreibung, appendOpenLink).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { descendants, installDom } from './helpers/fake-dom.mjs';
import { importStatic } from './helpers/load-static.mjs';

globalThis.__lang = 'en';
globalThis.__stubs = {
  'i18n.js': { getLang: () => globalThis.__lang, t: (k, p) => (p ? `${k}|${JSON.stringify(p)}` : k) },
  'import-state.js': { pendingDeletions: new Set(), expandedSourceIds: new Set(), state: {} },
  'source-edit.js': { EXTERNAL_LINK_ICON: '<svg></svg>', MAGIC_ICON: '<svg></svg>', WARNING_ICON: '<svg></svg>', hasPflegerRole: () => false },
};
installDom();
const { buildSourceEntries } = await importStatic('import-list.js');

const SRC = (extra = {}) => ({ id: 'a1', title: 'Titel', text_lang: 'de', url: 'https://beispiel.org/a', authors: [], date: null, summary: 'Kurz.', ...extra });
const links = (root, sel) => descendants(root).filter((e) => e.tagName === 'A' && String(e.className).includes(sel));

test('Aktionsspalte: genau ein Link-Symbol (Original), nie Google', () => {
  const [li] = buildSourceEntries(SRC(), 0, {});
  const icons = links(li, 'icon-button');
  assert.equal(icons.length, 1);
  assert.equal(icons[0].href, 'https://beispiel.org/a');
});
