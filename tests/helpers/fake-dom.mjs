// Kleines Fake-DOM für Node-Tests, die echte static/*.js-Module ausführen (ohne jsdom, ohne Browser).
// Unbekannte Methoden sind No-Ops, die ein weiteres Fake-Element liefern; unbekannte Eigenschaften sind undefined.
const noopEl = () => makeEl();

class ClassList {
  constructor() { this.set = new Set(); }
  add(...c) { c.forEach((x) => this.set.add(x)); }
  remove(...c) { c.forEach((x) => this.set.delete(x)); }
  toggle(c, force) { const on = force ?? !this.set.has(c); on ? this.set.add(c) : this.set.delete(c); return on; }
  contains(c) { return this.set.has(c); }
}

export function makeEl(tag = 'div') {
  const listeners = {};
  const el = {
    tagName: tag.toUpperCase(),
    value: '', readOnly: false, disabled: false, hidden: false, textContent: '', innerHTML: '', className: '', title: '', id: '', type: '',
    classList: new ClassList(), dataset: {}, style: {}, children: [], childNodes: [], attrs: {}, parentNode: null,
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener() {},
    async dispatch(type, ev = {}) {
      const event = { type, target: el, preventDefault() {}, stopPropagation() {}, ...ev };
      for (const fn of listeners[type] || []) await fn(event);
    },
    requestSubmit() { return el.dispatch('submit'); },
    appendChild(c) { c.parentNode = el; el.children.push(c); el.childNodes = el.children; return c; },
    append(...cs) { cs.forEach((c) => el.appendChild(typeof c === 'string' ? Object.assign(makeEl('#text'), { textContent: c }) : c)); },
    replaceChildren(...cs) { el.children = []; el.childNodes = el.children; cs.forEach((c) => el.appendChild(c)); },
    setAttribute(k, v) { el.attrs[k] = v; },
    getAttribute(k) { return el.attrs[k] ?? null; },
    removeAttribute(k) { delete el.attrs[k]; },
    closest() { return null; },
    querySelectorAll() { return []; },
    querySelector() { return makeEl(); },
    scrollIntoView() {}, focus() {}, blur() {}, remove() {}, before() {}, after() {}, prepend() {},
    getBoundingClientRect: () => ({ top: 0, left: 0, width: 0, height: 0, bottom: 0, right: 0 }),
  };
  // Alles Übrige: No-Op, damit seltene DOM-Aufrufe den Test nicht abbrechen.
  return new Proxy(el, { get: (t, p) => (p in t || typeof p === 'symbol' ? t[p] : noopEl) });
}

// Alle Nachfahren (Tiefensuche) - für Assertions auf erzeugte Elemente.
export function descendants(el) {
  return el.children.flatMap((c) => [c, ...descendants(c)]);
}

export function installDom({ ids = {}, search = '' } = {}) {
  const byId = { ...ids };
  const doc = {
    getElementById: (id) => (byId[id] ||= Object.assign(makeEl(), { id })),
    createElement: (tag) => makeEl(tag),
    createComment: noopEl, createTextNode: (text) => Object.assign(makeEl('#text'), { textContent: text }),
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {},
    body: makeEl('body'), documentElement: makeEl('html'),
  };
  const storage = () => { const s = {}; return { getItem: (k) => s[k] ?? null, setItem: (k, v) => { s[k] = String(v); }, removeItem: (k) => { delete s[k]; } }; };
  globalThis.document = doc;
  globalThis.localStorage = storage();
  globalThis.sessionStorage = storage();
  const win = {
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    addEventListener() {}, removeEventListener() {}, scrollTo() {}, getComputedStyle: () => ({}),
    location: { search, pathname: '/', hash: '', origin: 'http://localhost' },
    speechSynthesis: { getVoices: () => [], addEventListener() {}, cancel() {}, speak() {} },
    visualViewport: null,
  };
  globalThis.window = win;
  Object.defineProperty(globalThis, 'location', { value: win.location, configurable: true });
  Object.defineProperty(globalThis, 'history', { value: { replaceState() {} }, configurable: true });
  globalThis.getComputedStyle = () => ({});
  globalThis.SpeechSynthesisUtterance = class {};
  globalThis.Node = { TEXT_NODE: 3 };
  return { byId, doc, win };
}

// Simuliertes SpeechRecognition: start/stop/abort; stop und abort feuern onend asynchron (wie Browser).
export function installFakeRecognition() {
  const log = { starts: 0, stops: 0, aborts: 0, last: null };
  class FakeRecognition {
    start() { log.starts += 1; log.last = this; }
    stop() { log.stops += 1; queueMicrotask(() => this.onend?.()); }
    abort() { log.aborts += 1; queueMicrotask(() => this.onend?.()); }
  }
  globalThis.window.SpeechRecognition = FakeRecognition;
  log.say = (text) => log.last.onresult({ resultIndex: 0, results: [Object.assign([{ transcript: text }], { isFinal: true })] });
  log.fail = () => { log.last.onerror?.({ error: 'not-allowed' }); log.last.onend?.(); };
  return log;
}
