const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function startTheme({saved, dark, offline = false}) {
  const preference = new EventTarget();
  preference.matches = dark;
  const picker = new EventTarget();
  const document = new EventTarget();
  document.documentElement = {dataset: {}};
  document.querySelector = () => offline ? null : picker;
  const storage = {
    getItem: () => saved,
    setItem: (key, value) => { assert.equal(key, 'theme'); saved = value; },
  };
  const source = fs.readFileSync(require.resolve('../homehub/static/theme.js'), 'utf8');
  vm.runInNewContext(source, {document, localStorage: storage, matchMedia: () => preference});
  document.dispatchEvent(new Event('DOMContentLoaded'));
  return {picker, preference, theme: () => document.documentElement.dataset.theme,
    saved: () => saved};
}

test('theme defaults to system, reacts to system changes, and preserves explicit choices', () => {
  const {picker, preference, theme, saved} = startTheme({dark: true});
  assert.equal(theme(), 'dark');
  assert.equal(picker.value, 'system');
  picker.value = 'light';
  picker.dispatchEvent(new Event('change'));
  assert.equal(theme(), 'light');
  assert.equal(saved(), 'light');
  picker.value = 'system';
  picker.dispatchEvent(new Event('change'));
  assert.equal(theme(), 'dark');
  preference.matches = false;
  preference.dispatchEvent(new Event('change'));
  assert.equal(theme(), 'light');
});

test('a stored dark choice is respected even on the offline page without a picker', () => {
  assert.equal(startTheme({saved: 'dark', dark: false, offline: true}).theme(), 'dark');
});
