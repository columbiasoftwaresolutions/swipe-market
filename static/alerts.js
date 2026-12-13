(() => {
  'use strict';
  const get = suffix => document.getElementById('match-alert-' + suffix);
  const save = get('save'), cancel = get('cancel');
  const panel = document.getElementById('match-alert');
  const sandbox = panel.dataset.sandbox === '1';
  const title = get('title').textContent;
  const describe = ({type, hall, payment}, when) => [
    type === 'seller' ? 'Offers' : 'Requests',
    hall === 'Any' ? 'Any hall' : hall,
    sandbox ? (payment === 'Free' ? 'Free only' : 'All prices') : payment === 'Any' ? 'Any payment' : payment,
    when,
  ].join(' · ');

  let choice;
  document.addEventListener('market:change', ({detail}) => {
    const {type, hall, payment, date} = detail;
    choice = {type, hall, payment, date};
    const when = {all: 'All dates', now: 'Available now', today: 'Today', tomorrow: 'Tomorrow'};
    get('choice').textContent = 'Current filters · ' + describe(choice, when[date]);
  });

  async function update(method) {
    cancel.disabled = save.disabled = true;
    get('error').textContent = '';
    try {
      const response = await fetch('/api/alerts', {
        method, cache: 'no-store', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: method === 'GET' ? undefined : JSON.stringify(method === 'PUT' ? choice : {}),
      });
      const {alert, error} = await response.json();
      if (!response.ok) {
        get('error').textContent = error || 'Refresh to check your alert.';
        return;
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
    } catch {
      get('error').textContent = 'Could not verify your alert. Refresh and try again.';
    } finally {
      cancel.disabled = save.disabled = false;
    }
  }
  save.addEventListener('click', () => update('PUT'));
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
