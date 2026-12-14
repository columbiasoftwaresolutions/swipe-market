(() => {
  'use strict';
  const panel = document.getElementById('match-alert');
  const get = suffix => panel.querySelector('#match-alert-' + suffix);
  const save = get('save'), cancel = get('cancel');
  const sandbox = panel.dataset.sandbox === '1';
  const title = get('title').textContent;
  const describe = ({type, hall, payment}, when) => [
    type === 'seller' ? 'Offers' : 'Requests',
    hall === 'Any' ? 'Any hall' : hall,
    payment === 'Free' ? 'Free only' : payment === 'Any' ? 'Any payment' : payment + ' or free',
    when,
  ].join(' · ');

  let choice, verified = false, busy = false;
  document.addEventListener('market:change', ({detail}) => {
    const {type, hall, payment, date} = detail;
    choice = {type, hall, payment, date};
    if (!busy) save.disabled = false;
    const when = {all: 'All dates', now: 'Available now', today: 'Today', tomorrow: 'Tomorrow'};
    get('choice').textContent = 'Current filters · ' + describe(choice, when[date]);
  });

  async function update(method) {
    if (busy || (method !== 'GET' && (!verified || !choice))) return;
    busy = true;
    cancel.disabled = save.disabled = true;
    get('error').textContent = '';
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    let failure = 'Could not verify your alert. Check again before making changes.';
    try {
      const response = await fetch('/api/alerts', {
        method, cache: 'no-store', credentials: 'same-origin', signal: controller.signal,
        headers: {'Content-Type': 'application/json'},
        body: method === 'GET' ? undefined : JSON.stringify(method === 'PUT' ? choice : {}),
      });
      const {alert, error} = await response.json();
      if (!response.ok) {
        if (typeof error === 'string' && error) failure = error;
        throw new Error(failure);
      }
      if (alert !== null && (!['buyer', 'seller'].includes(alert?.type)
          || !alert.hall || !alert.payment || !Number.isFinite(Date.parse(alert.expires_at)))) {
        throw new Error('Invalid alert');
      }
      get('title').textContent = alert ? (sandbox ? 'Test email alert active' : 'Email alert active') : title;
      save.textContent = alert ? 'Replace with current filters' : 'Set alert';
      cancel.hidden = !alert;
      let status = method === 'DELETE' ? 'Alert canceled.' : '';
      if (alert) {
        const expiry = new Date(alert.expires_at).toLocaleString('en-US', {
          timeZone: 'America/New_York', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
        });
        const when = alert.available_now ? 'Available now' : alert.day || 'All dates';
        status = 'Watching · ' + describe(alert, when) + '. Ends ' + expiry + ' ET.';
      }
      get('status').textContent = status;
      verified = true;
    } catch {
      // A lost response may hide a successful write. Verify before replacing or canceling.
      verified = false;
      cancel.hidden = true;
      save.textContent = 'Check alert again';
      get('title').textContent = title;
      get('status').textContent = '';
      get('error').textContent = failure;
    } finally {
      clearTimeout(timer);
      busy = false;
      save.disabled = verified && !choice;
      cancel.disabled = !verified;
    }
  }
  save.addEventListener('click', () => update(verified ? 'PUT' : 'GET'));
  cancel.addEventListener('click', () => update('DELETE'));
  // An alert may have fired, expired, or been canceled on a different device.
  panel.addEventListener('toggle', () => {
    if (panel.open && !save.disabled) update('GET');
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !save.disabled) update('GET');
  });
  update('GET');
})();
