/* Loaded only for authenticated users when the meetup feature is enabled. */
(() => {
  const panel = document.querySelector('#my-meetups');
  const active = document.querySelector('#mu-active');
  const history = document.querySelector('#mu-history');
  const status = document.querySelector('#mu-status');
  const dialog = document.querySelector('#meetup-dialog');
  const form = document.querySelector('#mu-form');
  const fields = form.elements;
  const error = document.querySelector('#mu-error');
  const refreshButton = document.querySelector('#mu-refresh');
  const nyClock = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', year: 'numeric', month: '2-digit',
    day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  });
  const money = new Intl.NumberFormat('en-US', {style: 'currency', currency: 'USD'});
  let selected, reading, working = false;
  let current = [];

  function node(tag, text, className) {
    const el = document.createElement(tag);
    el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  function formatDay(iso) {
    return new Date(iso + 'T12:00:00Z').toLocaleDateString('en-US', {
      timeZone: 'UTC', weekday: 'short', month: 'short', day: 'numeric', year: 'numeric'
    });
  }

  function minutes(text) {
    const [hours, mins] = text.split(':').map(Number);
    return hours * 60 + mins;
  }

  function hhmm(n) {
    return [Math.floor(n / 60), n % 60].map(v => String(v).padStart(2, '0')).join(':');
  }

  function clock(text) {
    const [hours, mins] = text.split(':');
    return (Number(hours) % 12 || 12) + ':' + mins + (Number(hours) < 12 ? ' AM' : ' PM');
  }

  function windowFor(card) {
    const now = Object.fromEntries(nyClock.formatToParts().map(p => [p.type, p.value]));
    const today = [now.year, now.month, now.day].join('-');
    const thisMinute = minutes(now.hour + ':' + now.minute);
    const start = minutes(card.start);
    const first = card.date === today ? Math.max(start, thisMinute) : start;
    const last = minutes(card.end) - 1;
    if (card.date < today || !Number.isFinite(first + last) || first > last) return null;
    // Allow a short walk for same-day requests, even near the end of a listing.
    const ideal = card.date === today ? Math.ceil((thisMinute + 10) / 5) * 5 : first;
    return {min: hhmm(first), max: hhmm(last), time: hhmm(Math.min(last, Math.max(first, ideal)))};
  }

  function choices(input, group, all, filter) {
    const allowed = group.split(',').map(x => x.trim());
    const options = JSON.parse(all).filter(v => v !== 'Any' && (allowed.includes('Any') || allowed.includes(v)));
    const preference = document.querySelector(filter)?.value;
    const pick = options.includes(preference) ? preference : (options.length === 1 ? options[0] : '');
    input.replaceChildren(new Option('Choose one', ''), ...options.map(v => new Option(v, v)));
    input.value = pick;
    return options.length > 0;
  }

  function announce(message, failed = false) {
    panel.hidden = false;
    status.textContent = message;
    status.classList.toggle('mu-error', failed);
  }

  function showPanel() {
    panel.scrollIntoView({block: 'nearest'});
  }

  function offerReload() {
    const reload = node('a', 'Refresh available listings');
    reload.href = location.pathname + location.search;
    status.append(' ', reload);
  }

  window.proposeMeetup = button => {
    if (working || dialog.open) return;
    const card = button.closest('.market-card').dataset;
    const existing = current.find(m => m.listing_type === button.dataset.listingType &&
      m.listing_id === Number(button.dataset.listingId) && ['pending', 'accepted'].includes(m.status));
    if (existing) {
      announce('You already have a meetup for this listing.');
      showPanel();
      return;
    }
    const price = Number(card.price);
    const range = windowFor(card);
    const hasHall = choices(fields.hall, card.halls, form.dataset.halls, '#market-hall');
    const hasPayment = !price || choices(fields.payment, card.payment, form.dataset.methods, '#market-payment');
    if (!range || !hasHall || !hasPayment || !card.price.trim() || !Number.isFinite(price) || price < 0) {
      announce('This listing is no longer available. Reload the page for current listings.', true);
      showPanel();
      return;
    }
    selected = {listing_type: button.dataset.listingType, listing_id: Number(button.dataset.listingId),
      date: card.date, price};
    document.querySelector('#mu-title').textContent = selected.listing_type === 'seller'
      ? 'Request a swipe' : 'Offer a swipe';
    document.querySelector('#mu-summary').textContent = formatDay(card.date) + ' · ' +
      (price ? money.format(price) : 'Free');
    document.querySelector('#mu-window').textContent = 'Choose ' + clock(range.min) +
      (range.min === range.max ? '' : ' to ' + clock(range.max)) + '.';
    fields.time.min = range.min;
    fields.time.max = range.max;
    fields.time.value = range.time;
    fields.payment.disabled = price === 0;
    document.querySelector('#mu-pay').hidden = price === 0;
    error.textContent = '';
    dialog.showModal();
  };

  function meetupRow(m) {
    const row = node('li', '');
    const info = node('div', '', 'mu-info');
    const actions = node('div', '', 'mu-actions');
    const action = (key, label, primary = false) => {
      const b = node('button', label, primary ? 'mu-primary' : '');
      b.type = 'button';
      b.onclick = () => respond(m, key);
      actions.append(b);
    };
    const buyer = m.is_owner === (m.listing_type === 'buyer');
    const summary = m.price ? (buyer ? 'Pay ' : 'Receive ') + money.format(m.price) + ' via ' + m.payment : 'Free';
    const labels = {
      pending: m.is_owner ? 'New request' : 'Waiting for a reply', accepted: 'Confirmed',
      completed: 'Completed', declined: 'Declined', canceled: 'Canceled', expired: 'Expired'
    };
    info.append(node('strong', labels[m.status] + ' · ' + m.hall + ' entrance'));
    info.append(node('p', formatDay(m.date) + ' at ' + clock(m.time) + ' ET'));
    info.append(node('p', (buyer ? 'Get swiped in' : 'Swipe them in') + ' · ' + summary));
    if (m.status === 'pending') {
      if (m.is_owner) {
        info.append(node('p', 'Accepting reserves this swipe and shares both university email addresses.'));
        action('accept', 'Accept', true);
        action('pass', 'Pass');
      } else {
        action('cancel', 'Withdraw');
      }
    }
    if (m.status === 'accepted') {
      if (m.contact_email) {
        const contact = node('a', m.contact_email);
        contact.href = 'mailto:' + encodeURIComponent(m.contact_email).replace('%40', '@');
        info.append(contact);
      }
      if (m.other_arrived) info.append(node('p', 'The other student is here.'));
      if (m.completed) info.append(node('p', 'Waiting for the other student to confirm completion.'));
      else if (m.can_check_in) {
        if (m.other_completed) info.append(node('p', 'The other student marked this swipe complete.'));
        if (!m.arrived) action('arrive', 'I’m here', true);
        else info.append(node('p', 'You’ve checked in.'));
        action('complete', 'Mark complete', m.arrived);
      } else info.append(node('p', 'Check-in opens 15 minutes before the meetup.'));
      action('cancel', 'Cancel meetup');
    }
    row.append(info, actions);
    return row;
  }

  function render(meetups) {
    const previouslyAccepted = new Set(current.filter(m => m.status === 'accepted').map(m => m.id));
    if (meetups.some(m => m.status === 'canceled' && previouslyAccepted.has(m.id))) {
      announce('A confirmed meetup was canceled.');
      offerReload();
    }
    current = meetups;
    const open = [], past = [];
    for (const m of meetups) {
      (['pending', 'accepted'].includes(m.status) ? open : past).push(m);
    }
    active.replaceChildren(...open.map(meetupRow));
    history.querySelector('ul').replaceChildren(...past.map(meetupRow));
    history.hidden = !past.length;
    history.querySelector('summary').textContent = 'Past meetups (' + past.length + ')';
    panel.hidden = !meetups.length && !status.textContent;

    // The inbox is not an inventory feed. An expired reservation, a truncated
    // history or a canceled, partially completed swipe may still be unavailable.
    // Only a fresh page load can safely restore a previously reserved card.
    const unavailable = new Set(meetups.filter(m => ['accepted', 'completed'].includes(m.status))
      .map(m => m.listing_type + ':' + m.listing_id));
    document.querySelectorAll('.market-card .contact-button').forEach(button => {
      const key = button.dataset.listingType + ':' + button.dataset.listingId;
      if (unavailable.has(key)) button.closest('.market-card').dataset.reserved = 'true';
    });
    document.dispatchEvent(new CustomEvent('meetups:change'));
  }

  async function api(path, payload, controller) {
    const timer = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch('/api/meetups' + path, {
        signal: controller.signal, cache: 'no-store',
        ...(payload && {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)})
      });
      if (response.redirected || response.status === 401) {
        render([]);
        throw new Error('Please reload the page and sign in again.');
      }
      if (response.status === 403) render([]);
      const result = await response.json();
      if (!response.ok || !result.success) throw new Error(result.error || 'Unable to update this meetup.');
      return result;
    } catch (err) {
      if (err.name !== 'Error') throw new Error('Check your connection and refresh your meetups before trying again.');
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  async function refresh(manual = false, preserveNotice = false) {
    if (working || reading || document.hidden || dialog.open) return;
    if (!manual && active.contains(document.activeElement)) return;
    const controller = new AbortController();
    reading = controller;
    try {
      const data = await api('', null, controller);
      if (controller !== reading || dialog.open || (!manual && active.contains(document.activeElement))) return;
      const changed = JSON.stringify(data.meetups) !== JSON.stringify(current);
      if (manual || changed || status.classList.contains('mu-error')) {
        if (!preserveNotice) announce('');
        render(data.meetups);
      }
    } catch (err) {
      if (controller === reading) announce(err.message, true);
    } finally {
      if (controller === reading) reading = null;
    }
  }

  async function respond(m, action) {
    if (action === 'cancel' && m.status === 'accepted' && !confirm('Cancel this meetup for both students?')) return;
    if (action === 'complete' && !confirm('Did the swipe take place? Both students must confirm.')) return;
    await save('/' + m.id + '/' + action, {});
  }

  async function save(path, payload) {
    if (working) return;
    working = true;
    // A pre-mutation response must never overwrite a newer accepted/canceled meetup.
    reading?.abort();
    reading = null;
    const controls = [...panel.querySelectorAll('button'), ...form.elements].filter(el => !el.disabled);
    controls.forEach(el => el.disabled = true);
    error.textContent = '';
    try {
      const {meetup, notification_sent} = await api(path, payload, new AbortController());
      if (dialog.open) dialog.close();
      announce(path ? 'Meetup updated.' : 'Proposal sent. You’ll see the reply here.');
      render([meetup, ...current.filter(m => m.id !== meetup.id)]);
      if (notification_sent === false) status.append(' Email was not sent.');
      showPanel();
    } catch (err) {
      if (dialog.open) error.textContent = err.message;
      else announce(err.message, true);
    } finally {
      working = false;
      controls.forEach(el => el.disabled = false);
      // Reconcile competing requests without hiding an action or delivery error.
      refresh(false, true);
    }
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    save('', {...selected, time: fields.time.value, hall: fields.hall.value,
      payment: selected.price ? fields.payment.value : 'None'});
  });
  dialog.addEventListener('cancel', event => { if (working) event.preventDefault(); });
  document.querySelector('#mu-close').onclick = () => dialog.close();
  refreshButton.onclick = () => refresh(true);
  document.addEventListener('visibilitychange', () => refresh());
  setInterval(() => refresh(), 30000);
  refresh();
})();
