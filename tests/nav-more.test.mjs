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
