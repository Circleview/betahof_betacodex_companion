import { test } from 'node:test';
import assert from 'node:assert/strict';
import { initMoreMenu, moreMenuState } from '../static/nav-more.js';

const LINKS = [
  { id: 'conversation-link', gated: false },
  { id: 'explore-link', gated: false, more: true },
  { id: 'question-log-link', gated: 'system_admin', more: true },
  { id: 'changelog-link', gated: 'quellen_pfleger', more: true },
  { id: 'varianten-link', gated: 'system_admin', more: true },
];
const rolesOf = (...roles) => (role) => roles.includes('system_admin') || roles.includes(role);

test('Gast: Menü zeigt nur "Erkunden", Knopf bleibt sichtbar', () => {
  const state = moreMenuState(LINKS, rolesOf());
  assert.deepEqual(state.entries.map((l) => l.id), ['explore-link']);
  assert.equal(state.showButton, true);
});

test('gated Einträge fehlen ohne Rolle, erscheinen mit Rolle', () => {
  assert.deepEqual(moreMenuState(LINKS, rolesOf('quellen_pfleger')).entries.map((l) => l.id), ['explore-link', 'changelog-link']);
  assert.deepEqual(
    moreMenuState(LINKS, rolesOf('system_admin')).entries.map((l) => l.id),
    ['explore-link', 'question-log-link', 'changelog-link', 'varianten-link'],
  );
});

test('ohne sichtbare Einträge kein Mehr-Knopf', () => {
  const state = moreMenuState(LINKS.filter((l) => l.gated), rolesOf());
  assert.deepEqual(state.entries, []);
  assert.equal(state.showButton, false);
});

function fakeEnv() {
  const listeners = {};
  const doc = {
    addEventListener: (type, fn) => { (listeners[type] ||= []).push(fn); },
    removeEventListener: () => {},
    activeElement: null,
  };
  const attrs = {};
  const focused = [];
  const firstLink = { focus: () => focused.push('link') };
  const button = {
    attrs,
    setAttribute: (k, v) => { attrs[k] = String(v); },
    focus: () => focused.push('button'),
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    contains: (el) => el === button,
  };
  const wrapper = { contains: (el) => el === button || el === firstLink || el === menu };
  const menu = { hidden: true, querySelector: () => firstLink };
  const fire = (type, event) => (listeners[type] || []).forEach((fn) => fn(event));
  return { doc, button, wrapper, menu, focused, fire, attrs, firstLink };
}

test('Knopf ändert aria-expanded, fokussiert den ersten Link, zweiter Klick schließt', () => {
  const env = fakeEnv();
  initMoreMenu(env);
  assert.equal(env.attrs['aria-expanded'], 'false');
  env.button.listeners.click();
  assert.equal(env.attrs['aria-expanded'], 'true');
  assert.equal(env.menu.hidden, false);
  assert.deepEqual(env.focused, ['link']);
  env.button.listeners.click();
  assert.equal(env.attrs['aria-expanded'], 'false');
  assert.equal(env.menu.hidden, true);
});

test('Escape schließt und gibt den Fokus an den Knopf zurück', () => {
  const env = fakeEnv();
  initMoreMenu(env);
  env.button.listeners.click();
  env.fire('keydown', { key: 'Escape' });
  assert.equal(env.menu.hidden, true);
  assert.equal(env.attrs['aria-expanded'], 'false');
  assert.equal(env.focused.at(-1), 'button');
});

test('Escape bei geschlossenem Menü tut nichts', () => {
  const env = fakeEnv();
  initMoreMenu(env);
  env.fire('keydown', { key: 'Escape' });
  assert.deepEqual(env.focused, []);
});

test('Klick außerhalb schließt, Klick innen nicht', () => {
  const env = fakeEnv();
  initMoreMenu(env);
  env.button.listeners.click();
  env.fire('click', { target: env.firstLink });
  assert.equal(env.menu.hidden, false);
  env.fire('click', { target: {} });
  assert.equal(env.menu.hidden, true);
  assert.equal(env.attrs['aria-expanded'], 'false');
});

import { navFitsInOneRow } from '../static/nav-more.js';

const fit = (o) => navFitsInOneRow({ available: 500, brand: 100, items: [40, 40], gap: 10, headerGap: 20, ...o });

test('navFitsInOneRow: genau passend passt (100+20+80+10 = 210)', () => {
  assert.equal(fit({ available: 210 }), true);
});
test('navFitsInOneRow: 1 px zu schmal passt nicht', () => {
  assert.equal(fit({ available: 209 }), false);
});
test('navFitsInOneRow: Breite 0 zählt nicht, auch nicht im Abstand', () => {
  assert.equal(fit({ items: [40, 0, 40], available: 210 }), true);
  assert.equal(fit({ items: [40, 0, 40], available: 209 }), false);
});
test('navFitsInOneRow: keine Elemente nur Marke', () => {
  assert.equal(fit({ items: [], headerGap: 0, available: 100 }), true);
  assert.equal(fit({ items: [], headerGap: 0, available: 99 }), false);
});
test('navFitsInOneRow: available 0 passt nicht', () => {
  assert.equal(fit({ available: 0, items: [], brand: 0 }), false);
});
