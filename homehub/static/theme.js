(() => {
  const system = matchMedia('(prefers-color-scheme: dark)');
  const valid = ['system', 'light', 'dark'];
  let choice = 'system';
  try {
    const saved = localStorage.getItem('theme');
    if (valid.includes(saved)) choice = saved;
  } catch (_) { /* This tab may not have access to local storage. */ }

  function apply() {
    document.documentElement.dataset.theme = choice === 'system'
      ? (system.matches ? 'dark' : 'light')
      : choice;
  }
  apply();
  system.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', () => {
    const picker = document.querySelector('#theme-choice');
    if (!picker) return;
    picker.value = choice;
    picker.disabled = false;
    picker.addEventListener('change', () => {
      choice = valid.includes(picker.value) ? picker.value : 'system';
      try { localStorage.setItem('theme', choice); } catch (_) { /* Apply for this page. */ }
      apply();
    });
  });
})();
