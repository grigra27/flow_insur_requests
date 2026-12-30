(() => {
  const form = document.getElementById('approval');
  if (form) {
    const confirm = form.querySelector('button[value="confirm"]');
    const checks = [...form.querySelectorAll('input[type=checkbox][required]')];
    const syncApproval = () => {
      if (confirm) confirm.disabled = checks.some(check => !check.checked);
    };
    form.addEventListener('change', syncApproval);
    syncApproval();
    form.addEventListener('submit', event => {
      const button = event.submitter;
      if (form.dataset.busy || !button) {
        event.preventDefault();
        return;
      }
      form.dataset.busy = '1';
      form.setAttribute('aria-busy', 'true');
      button.dataset.label = button.textContent;
      button.textContent = button.value === 'confirm' ? 'Подтверждаем отправку…' : 'Отменяем просмотр…';
      form.querySelectorAll('button').forEach(el => el.setAttribute('aria-disabled', 'true'));
    });
    window.addEventListener('pageshow', () => {
      delete form.dataset.busy;
      form.removeAttribute('aria-busy');
      form.querySelectorAll('button').forEach(el => {
        el.removeAttribute('aria-disabled');
        if (el.dataset.label) el.textContent = el.dataset.label;
      });
      form.querySelectorAll('input[type=checkbox]').forEach(el => el.checked = false);
      syncApproval();
    });
  }

  const refresh = document.querySelector('#refresh[data-watching]');
  if (!refresh) return;
  let delay = 5000;
  async function tick() {
    try {
      const res = await fetch(refresh.action, {
        method: 'POST', body: new FormData(refresh), headers: {'X-Requested-With': 'XMLHttpRequest'}
      });
      if (!res.ok) throw Error();
      const result = await res.json();
      if (result.changed) return location.reload();
      delay = result.unavailable ? Math.min(60000, delay * 2) : 5000;
    } catch {
      delay = Math.min(60000, delay * 2);
    }
    setTimeout(tick, delay);
  }
  setTimeout(tick, delay);
})();
