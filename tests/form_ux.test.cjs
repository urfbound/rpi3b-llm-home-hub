const test = require('node:test');
const assert = require('node:assert/strict');
const { guardUnsavedForm, updatePeopleChoices, toggleListItem, setupRecipeRows,
  setupWizardImageOptions, setupWizardModelHints, modelDiscoveryChoices, setupVisionPromptEditor,
  revealRestoredVisionPrompt } = require('../homehub/static/form-ux.js');

test('discovery preserves explicit unavailable choices and never silently chooses a default', () => {
  assert.deepEqual(modelDiscoveryChoices(['new'], 'old', 'Choose an installed model'), [
    ['Choose an installed model', ''], ['new', 'new'], ['old (unavailable)', 'old'],
  ]);
  assert.deepEqual(modelDiscoveryChoices([], 'rss', 'Use App-wide default'), [
    ['Use App-wide default', ''], ['rss (unavailable)', 'rss'],
  ]);
  assert.deepEqual(modelDiscoveryChoices(['new'], '', 'Choose an installed model'), [
    ['Choose an installed model', ''], ['new', 'new'],
  ]);
});

test('restoring a vision prompt warns before discarding any unsaved prompt edits', () => {
  const answers = [];
  const decisions = [false, true];
  const prompts = [{value: 'saved', defaultValue: 'saved'}, {value: 'changed', defaultValue: 'saved'}];
  const form = new EventTarget();
  form.ownerDocument = {defaultView: {confirm(message) {
    answers.push(message);
    return decisions.shift();
  }}};
  form.querySelectorAll = () => prompts;
  setupVisionPromptEditor(form);
  function submit(name) {
    const event = new Event('submit', {cancelable: true});
    event.submitter = {name};
    return form.dispatchEvent(event);
  }
  assert.equal(submit(''), true);
  assert.equal(answers.length, 0);
  assert.equal(submit('restore_prompt'), false);
  assert.equal(submit('restore_prompt'), true);
  assert.equal(answers.length, 2);
  assert.match(answers[0], /unsaved/i);
  prompts[1].value = 'saved';
  assert.equal(submit('restore_prompt'), true);
  assert.equal(answers.length, 2);
});

test('restoring a vision prompt reveals its nested disclosure before focus', () => {
  const outer = {open: false, parentElement: {closest: () => null}};
  const inner = {open: false, parentElement: {closest: () => outer}};
  const textarea = {matches: selector => selector === '[data-vision-prompt]',
    closest: () => inner};
  assert.equal(revealRestoredVisionPrompt(textarea), textarea);
  assert.equal(inner.open, true);
  assert.equal(outer.open, true);
  assert.equal(revealRestoredVisionPrompt(null), null);
});

test('Wizard method radios show and submit vision options only in Vision mode', () => {
  const methods = new EventTarget();
  const options = {};
  let selected = 'vision';
  methods.form = {querySelector: () => options};
  methods.querySelector = selector => {
    assert.equal(selector, 'input:checked');
    return {value: selected};
  };
  setupWizardImageOptions(methods);
  assert.deepEqual(options, {hidden: false, disabled: false});
  selected = 'ocr';
  methods.dispatchEvent(new Event('change'));
  assert.deepEqual(options, {hidden: true, disabled: true});
  selected = 'vision';
  methods.dispatchEvent(new Event('change'));
  assert.deepEqual(options, {hidden: false, disabled: false});
});

test('Wizard vision hints follow the model selected without setting an override', () => {
  const model = new EventTarget();
  model.dataset = {defaultModel: 'home-vision'};
  const context = {value: '', placeholder: '4096',
    dataset: {templatePlaceholder: '4096', visionPlaceholder: '8192'}};
  model.closest = () => ({querySelectorAll: () => [context]});
  setupWizardModelHints(model);

  for (const [value, expected] of [['specialist', '8192'], ['home-vision', '4096'], ['', '4096']]) {
    model.value = value;
    model.dispatchEvent(new Event('change'));
    assert.equal(context.placeholder, expected);
    assert.equal(context.value, '');
  }
});

test('recipe rows can add and remove the first row, but always keep one row', () => {
  const rows = {children: [], append(row) { this.children.push(row); }};
  const add = new EventTarget();
  function makeRow() {
    const remove = new EventTarget();
    const input = {focus() { this.focused = true; }};
    return {removeButton: remove, input, remove() {
      rows.children.splice(rows.children.indexOf(this), 1);
    }, querySelector(selector) { return selector === '[data-remove-row]' ? remove : input; }};
  }
  const first = makeRow();
  rows.append(first);
  const template = {content: {get firstElementChild() { return {cloneNode: makeRow}; }}};
  const fields = {'[data-recipe-rows]': rows, '[data-add-row]': add, template};
  setupRecipeRows({dataset: {limit: '2'}, querySelector: selector => fields[selector]});
  assert.equal(first.removeButton.hidden, true);
  add.dispatchEvent(new Event('click'));
  const second = rows.children[1];
  assert.equal(second.input.focused, true);
  assert.equal(add.disabled, true);
  first.removeButton.dispatchEvent(new Event('click'));
  assert.deepEqual(rows.children, [second]);
  assert.equal(second.removeButton.hidden, true);
  second.removeButton.dispatchEvent(new Event('click'));
  assert.equal(rows.children.length, 1);
});

function setupForm({draft = false} = {}) {
  const view = new EventTarget();
  const form = new EventTarget();
  form.ownerDocument = {defaultView: view};
  form.hasAttribute = name => name === 'data-unsaved-draft' && draft;
  form.values = [['title', 'Original']];
  view.FormData = function (form) { return form.values; };
  let mutation;
  view.MutationObserver = class {
    constructor(callback) { mutation = callback; }
    observe() {}
  };
  guardUnsavedForm(form);
  return {
    form,
    mutation: () => mutation(),
    wouldWarn: () => !view.dispatchEvent(new Event('beforeunload', {cancelable: true})),
    submit: () => form.dispatchEvent(new Event('submit', {cancelable: true})),
    restore: () => view.dispatchEvent(new Event('pageshow')),
  };
}

test('unsaved guard warns for edits and structural changes but not untouched forms or a save', async () => {
  const {form, wouldWarn, mutation, submit, restore} = setupForm();
  assert.equal(wouldWarn(), false);
  form.values[0][1] = 'Edited';
  form.dispatchEvent(new Event('input'));
  assert.equal(wouldWarn(), true);
  form.values[0][1] = 'Original';
  form.dispatchEvent(new Event('input'));
  assert.equal(wouldWarn(), false);
  form.values.push(['step', '']);
  mutation();
  assert.equal(wouldWarn(), true);
  submit();
  await Promise.resolve();
  assert.equal(wouldWarn(), false);
  restore();
  assert.equal(wouldWarn(), true);
});

test('server-returned drafts are guarded even before another edit', () => {
  assert.equal(setupForm({draft: true}).wouldWarn(), true);
});

test('household sharing hides and disables private grants without clearing selections', () => {
  const form = {elements: {visibility: {value: 'shared'}}};
  const group = {dataset: {peopleWhen: 'private'}, hidden: false, disabled: false};
  updatePeopleChoices(form, group);
  assert.equal(group.hidden, true);
  assert.equal(group.disabled, true);
  form.elements.visibility.value = 'private';
  updatePeopleChoices(form, group);
  assert.equal(group.hidden, false);
  assert.equal(group.disabled, false);
});

test('in-place list completion updates only the submitted row and keeps the same button', async () => {
  const button = {
    getAttribute(name) { return this[name]; },
    setAttribute(name, value) { this[name] = value; },
  };
  const item = {textContent: 'Water plants', classList: {
    toggle(name, value) { this[name] = value; },
  }};
  const status = {textContent: '', removeAttribute() {}};
  const form = {
    action: '/shopping/3/toggle',
    querySelector: selector => selector === 'button' ? button : item,
    ownerDocument: {defaultView: {
      FormData: function () {},
      fetch: async (url, options) => {
        assert.equal(url, '/shopping/3/toggle');
        assert.equal(options.headers.Accept, 'application/json');
        return {ok: true, json: async () => ({done: true})};
      },
    }},
  };
  await toggleListItem(form, status);
  assert.equal(item.classList.done, true);
  assert.equal(button['aria-label'], 'Mark incomplete: Water plants');
  assert.match(status.textContent, /Water plants.*complete/i);
});
