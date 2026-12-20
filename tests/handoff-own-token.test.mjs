// Audit 2678e2a0: nur Handoff-Token aus einem offenen Tab dieses Browsers werden übernommen.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('../static/conversation-handoff.js', import.meta.url), 'utf8');
const NodeChannel = globalThis.BroadcastChannel;
let run = 0;

// Ein "Tab" = eigene Modul-Instanz; browser trennt die Kanäle (Embed, fremder Browser).
async function openTab({ browser = 'a', opener = null, search = '' } = {}) {
  const requests = [];
  globalThis.BroadcastChannel = class extends NodeChannel {
    constructor(name) { super(`${browser}:${name}`); this.unref(); }
  };
  globalThis.window = { location: { search, pathname: '/' }, opener };
  globalThis.history = { replaceState() {} };
  globalThis.fetch = async (url, options) => {
    requests.push(url);
    return { ok: true, json: async () => (options?.method === 'POST' ? { token: `tok-${browser}` } : { history: [{ question: 'f' }] }) };
  };
  const mod = await import(`data:text/javascript;base64,${Buffer.from(`${source}\n//${run++}`).toString('base64')}`);
  return { mod, requests };
}

test('eigener Link: der offene Tab bestätigt das Token (noopener, Mittelklick)', async () => {
  await (await openTab()).mod.createConversationHandoffToken([{ question: 'f' }]);
  const tab = await openTab({ search: '?handoff=tok-a' });
  assert.equal((await tab.mod.consumeConversationHandoffToken()).history.length, 1);
});

test('fremder Link wird nicht übernommen und nicht abgerufen', async () => {
  const tab = await openTab({ search: '?handoff=fremd' }); // der Tab von oben lauscht noch
  assert.equal(await tab.mod.consumeConversationHandoffToken(), null);
  assert.deepEqual(tab.requests, []);
});

test('Embed: getrennter Kanal, Nachweis über opener', async () => {
  await (await openTab({ browser: 'embed' })).mod.createConversationHandoffToken([{ question: 'f' }]);
  const opener = { bcxHandoffTokens: globalThis.bcxHandoffTokens };
  const tab = await openTab({ browser: 'top', opener, search: '?handoff=tok-embed' });
  assert.equal((await tab.mod.consumeConversationHandoffToken()).history.length, 1);
});

test('opener einer fremden Seite wirft: nichts übernehmen', async () => {
  const opener = new Proxy({}, { get() { throw new Error('SecurityError'); } });
  const tab = await openTab({ browser: 'top', opener, search: '?handoff=fremd' });
  assert.equal(await tab.mod.consumeConversationHandoffToken(), null);
});
