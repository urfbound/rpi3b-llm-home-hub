function updatePeopleChoices(form, group) {
  const applies = group.dataset.peopleWhen === 'private'
    ? form.elements.visibility.value === 'private'
    : !form.elements.everyone.checked;
  group.hidden = !applies;
  group.disabled = !applies;
}

function guardUnsavedForm(form) {
  const view = form.ownerDocument.defaultView;
  const snapshot = () => JSON.stringify([...new view.FormData(form)]);
  const initial = snapshot();
  const isDraft = form.hasAttribute('data-unsaved-draft');
  let submitting = false;
  function warn(event) {
    event.preventDefault();
    event.returnValue = true;
  }
  function updateGuard() {
    view.removeEventListener('beforeunload', warn);
    if (!submitting && (isDraft || snapshot() !== initial)) {
      view.addEventListener('beforeunload', warn);
    }
  }
  form.addEventListener('input', updateGuard);
  form.addEventListener('change', updateGuard);
  // Adding or removing a recipe row changes the draft even without typing.
  new view.MutationObserver(updateGuard).observe(form, {childList: true, subtree: true});
  form.addEventListener('submit', event => queueMicrotask(() => {
    if (!event.defaultPrevented) {
      submitting = true;
      updateGuard();
    }
  }));
  view.addEventListener('pageshow', () => {
    submitting = false;
    updateGuard();
  });
  updateGuard();
}

async function toggleListItem(form, status) {
  const button = form.querySelector('button');
  const item = form.querySelector('[data-item-text]');
  const name = item.textContent;
  const view = form.ownerDocument.defaultView;
  // Keep the button focused, but ignore another activation while saving.
  if (button.getAttribute('aria-disabled') === 'true') return;
  button.setAttribute('aria-disabled', 'true');
  try {
    const response = await view.fetch(form.action, {
      method: 'POST',
      headers: {Accept: 'application/json'},
      body: new view.FormData(form),
      redirect: 'error',
    });
    if (!response.ok) throw new Error('List update rejected');
    const {done} = await response.json();
    if (typeof done !== 'boolean') throw new Error('Unexpected list update');
    button.textContent = done ? '✓' : '◯';
    button.setAttribute('aria-label', `${done ? 'Mark incomplete' : 'Mark complete'}: ${name}`);
    item.classList.toggle('done', done);
    status.removeAttribute('data-update-error');
    status.textContent = done ? `${name} marked complete.` : `${name} marked incomplete.`;
  } catch (_) {
    // The hub may already have committed the toggle; don't retry a mutation blindly.
    status.setAttribute('data-update-error', '');
    status.textContent = `Could not confirm the update for ${name}. Reload the list to check its state.`;
  } finally {
    button.setAttribute('aria-disabled', 'false');
  }
}

function setupRecipeRows(group) {
  const rows = group.querySelector('[data-recipe-rows]');
  const add = group.querySelector('[data-add-row]');
  const template = group.querySelector('template');
  const limit = Number(group.dataset.limit);

  function updateButtons() {
    add.disabled = rows.children.length >= limit;
    for (const row of rows.children) {
      row.querySelector('[data-remove-row]').hidden = rows.children.length === 1;
    }
  }
  function allowRemoval(row) {
    row.querySelector('[data-remove-row]').addEventListener('click', () => {
      if (rows.children.length === 1) return;
      const index = Array.from(rows.children).indexOf(row);
      row.remove();
      updateButtons();
      rows.children[Math.min(index, rows.children.length - 1)].querySelector('[data-row-focus]').focus();
    });
  }
  for (const row of rows.children) allowRemoval(row);
  add.hidden = false;
  add.addEventListener('click', () => {
    if (rows.children.length >= limit) return;
    const row = template.content.firstElementChild.cloneNode(true);
    allowRemoval(row);
    rows.append(row);
    updateButtons();
    row.querySelector('[data-row-focus]').focus();
  });
  updateButtons();
}

function setupWizardImageOptions(methods) {
  const options = methods.form.querySelector('[data-wizard-vision-options]');
  const updateOptions = () => {
    const useVision = methods.querySelector('input:checked')?.value === 'vision';
    options.hidden = !useVision;
    options.disabled = !useVision;
  };
  methods.addEventListener('change', updateOptions);
  updateOptions();
}

function setupWizardModelHints(model) {
  const options = model.closest('[data-wizard-vision-options]');
  model.addEventListener('change', () => {
    const inherits = !model.value || model.value === model.dataset.defaultModel;
    for (const input of options.querySelectorAll('[data-template-placeholder]')) {
      input.placeholder = inherits ? input.dataset.templatePlaceholder : input.dataset.visionPlaceholder;
    }
  });
}

function modelDiscoveryChoices(models, selected, emptyLabel) {
  const choices = [[emptyLabel, ''], ...models.map(model => [model, model])];
  if (selected && !models.includes(selected)) choices.push([`${selected} (unavailable)`, selected]);
  return choices;
}

function setupRuntimeSummary(output) {
  const form = output.closest('form');
  const runtimes = JSON.parse(output.dataset.runtimes);
  const update = () => {
    const defaultModel = form.elements.namedItem('model')?.value ?? output.dataset.savedDefault;
    const model = form.elements.namedItem(output.dataset.runtimeSummary).value || defaultModel;
    const value = option => {
      const field = form.elements.namedItem(`model_runtime_${option}:${model}`);
      const setting = field?.value ?? (Object.hasOwn(runtimes, model) ? runtimes[model][option] : '');
      return setting || 'Automatic';
    };
    output.textContent = `Context window: ${value('num_ctx')}; keep-alive: ${value('keep_alive')}`;
  };
  form.addEventListener('change', update);
  form.addEventListener('input', update);
}

function setupVisionPromptEditor(form) {
  form.addEventListener('submit', event => {
    if (event.submitter?.name !== 'restore_prompt') return;
    const edited = [...form.querySelectorAll('[data-vision-prompt]')]
      .some(prompt => prompt.value !== prompt.defaultValue);
    if (edited && !form.ownerDocument.defaultView.confirm(
      'Restoring the default will discard unsaved edits in the vision prompt editor. Continue?'
    )) {
      event.preventDefault();
    }
  });
}

function revealRestoredVisionPrompt(target) {
  if (!target?.matches('[data-vision-prompt]')) return null;
  for (let section = target.closest('details'); section; section = section.parentElement.closest('details')) {
    section.open = true;
  }
  return target;
}

if (typeof module !== 'undefined') module.exports = {
  guardUnsavedForm, updatePeopleChoices, toggleListItem, setupRecipeRows, setupWizardImageOptions,
  setupWizardModelHints, modelDiscoveryChoices, setupVisionPromptEditor, revealRestoredVisionPrompt,
};

if (typeof document !== 'undefined') (() => {
  for (const group of document.querySelectorAll('[data-people-when]')) {
    const form = group.closest('form');
    updatePeopleChoices(form, group);
    form.addEventListener('change', () => updatePeopleChoices(form, group));
  }
  document.querySelectorAll('[data-unsaved-form]').forEach(guardUnsavedForm);
  document.querySelectorAll('[data-recipe-editor]').forEach(setupRecipeRows);
  document.querySelectorAll('[data-wizard-image-method]').forEach(setupWizardImageOptions);
  document.querySelectorAll('[data-wizard-vision-options] [data-default-model]').forEach(setupWizardModelHints);
  document.querySelectorAll('[data-runtime-summary]').forEach(setupRuntimeSummary);
  for (const link of document.querySelectorAll('a[href="#llm-model-runtime"]')) {
    link.addEventListener('click', () => { document.getElementById('llm-model-runtime').open = true; });
  }
  document.querySelectorAll('[data-vision-prompt-form]').forEach(setupVisionPromptEditor);

  const status = document.querySelector('[data-list-update-status]');
  if (status && typeof fetch === 'function') {
    // Away mode already intercepts cached shopping toggles on the form itself.
    document.addEventListener('submit', event => {
      if (event.defaultPrevented || !event.target.matches('[data-list-toggle]')) return;
      event.preventDefault();
      toggleListItem(event.target, status);
    });
  }

  for (const dismiss of document.querySelectorAll('[data-dismiss-notices]')) {
    dismiss.hidden = false;
    dismiss.addEventListener('click', () => {
      const notices = dismiss.closest('[data-notice-stack]');
      notices.hidden = true;
      const heading = document.querySelector('main h1');
      if (heading) {
        heading.tabIndex = -1;
        heading.focus({preventScroll: true});
      }
    });
  }
  const fragment = document.getElementById(location.hash.slice(1));
  if (fragment?.matches('[data-vision-prompt-panel]')) fragment.open = true;
  const restored = revealRestoredVisionPrompt(fragment);
  const feedback = document.querySelector('[data-focus-feedback]') ||
    (fragment?.matches('[data-action-feedback]') ? fragment : fragment?.querySelector('[data-action-feedback]'));
  const invalid = document.querySelector(
    '[data-wizard-settings-error] [aria-invalid="true"], [data-llm-settings-error] [aria-invalid="true"]'
  ) ||
    feedback?.closest('form')?.querySelector('input[aria-invalid="true"], select[aria-invalid="true"], textarea[aria-invalid="true"]');
  if (restored || invalid || feedback) {
    (restored || invalid || feedback).focus({
      preventScroll: !restored && !invalid && Boolean(feedback?.closest('[data-notice-stack]')),
    });
  }
})();
