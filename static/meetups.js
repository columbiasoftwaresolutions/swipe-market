/* Loaded only for authenticated users when the meetup feature is enabled. */
(() => {
  const panel = document.querySelector('#my-meetups');
  const active = document.querySelector('#mu-active');
  const history = document.querySelector('#mu-history');
  const status = document.querySelector('#mu-status');
  const dialog = document.querySelector('#meetup-dialog');
  const form = document.querySelector('#mu-form');
  const sandbox = form.dataset.sandbox === '1';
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
  let lastPreview;
  const renderDelivery = sandbox && deliverySettings();

  function node(tag, text, className) {
    const el = document.createElement(tag);
    el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  // Only preconfigured testers have a delivery object. Never submit an
  // address or number, and never infer permission from profile information.
  function deliverySettings() {
    const group = document.querySelector('#mu-delivery');
    const sms = document.querySelector('#mu-sms');
    const email = document.querySelector('#mu-email');
    const saveButton = document.querySelector('#mu-save-delivery');
    const stopButton = document.querySelector('#mu-stop-delivery');
    const note = document.querySelector('#mu-preview-note');
    const feedback = document.querySelector('#mu-delivery-status');
    let saved;

    function settings(value) {
      if (!value || typeof value.sms !== 'boolean' || typeof value.email !== 'boolean') return null;
      const {sms_available = true, email_available = true, phone_suffix} = value;
      if (typeof sms_available !== 'boolean' || typeof email_available !== 'boolean' ||
          (!sms_available && !email_available)) return null;
      if (sms_available && (typeof phone_suffix !== 'string' || !/^[0-9]{4}$/.test(phone_suffix))) return null;
      return {sms_available, email_available, phone_suffix: sms_available ? phone_suffix : '',
        sms: sms_available && value.sms, email: email_available && value.email};
    }

    function render(value, force = false) {
      value = settings(value);
      // Don't erase a choice in progress on a regular inbox refresh.
      if (!force && JSON.stringify(saved) === JSON.stringify(value)) return;
      saved = value;
      group.disabled = group.hidden = !saved;
      sms.disabled = document.querySelector('#mu-sms-choice').hidden = !saved?.sms_available;
      email.disabled = document.querySelector('#mu-email-choice').hidden = !saved?.email_available;
      document.querySelector('#mu-text-terms').hidden = sms.disabled;
      sms.checked = saved?.sms ?? false;
      email.checked = saved?.email ?? false;
      document.querySelector('#mu-suffix').textContent = saved?.phone_suffix || '';
      feedback.textContent = '';
      note.textContent = saved
        ? 'Latest updates for each meetup. Enabled channels can receive real messages. Previews don’t confirm delivery.'
        : 'Latest text and email for each meetup. Nothing is sent.';
      stopButton.hidden = !sms.checked && !email.checked;
      saveButton.disabled = true;
    }

    sms.onchange = email.onchange = () => {
      if (!saved?.sms_available) sms.checked = false;
      if (!saved?.email_available) email.checked = false;
      saveButton.disabled = !saved || (saved.sms === sms.checked && saved.email === email.checked);
      feedback.textContent = saveButton.disabled ? '' : 'Save to apply your changes.';
    };

    async function update(choices) {
      if (!saved || working) return;
      working = group.disabled = true;
      reading?.abort();
      reading = null;
      feedback.textContent = 'Saving…';
      try {
        const result = await api('/delivery', {
          sms: saved.sms_available && choices.sms,
          email: saved.email_available && choices.email
        }, new AbortController());
        render(result.delivery, true);
        if (!saved) throw new Error('Delivery settings are unavailable.');
        feedback.textContent = saved.sms || saved.email
          ? 'Saved. Your selected channels can receive real messages.' : 'Meetup updates are off.';
      } catch (err) {
        if (saved) {
          render(saved, true);
          feedback.textContent = 'Couldn’t confirm your choices. Refresh to check your settings.';
        } else announce(err.message, true);
      } finally {
        group.disabled = !saved;
        working = false;
      }
    }
    saveButton.onclick = () => !saveButton.disabled && update({sms: sms.checked, email: email.checked});
    stopButton.onclick = () => !stopButton.hidden && update({sms: false, email: false});
    return (value, due) => {
      render(value);
      // The server selects a single due update for this tester and deduplicates
      // attempts. Never schedule local retries or let a send block the inbox.
      if (due === true && (saved?.sms || saved?.email)) {
        fetch('/api/meetups/delivery/check', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}', redirect: 'error'
        }).catch(() => {});
      }
      return saved;
    };
  }

  function renderPreview({wallet, messages = [], delivery, delivery_due}) {
    if (!sandbox) return;
    const channels = renderDelivery(wallet && delivery, delivery_due);
    const showSMS = channels?.sms_available ?? true;
    const showEmail = channels?.email_available ?? true;
    const section = document.querySelector('#mu-sandbox');
    const balance = document.querySelector('#mu-wallet');
    const inbox = document.querySelector('#mu-messages');
    const snapshot = JSON.stringify([wallet, messages, showSMS, showEmail]);
    if (snapshot === lastPreview) return;
    lastPreview = snapshot;
    section.hidden = !wallet;
    if (!wallet) {
      balance.replaceChildren();
      inbox.replaceChildren();
      document.querySelector('#mu-inbox').open = false;
      return;
    }
    panel.hidden = false;
    balance.replaceChildren(...['available', 'held', 'earned'].map(label =>
      node('span', money.format(wallet[label + '_cents'] / 100) + ' ' + label)));
    const label = showSMS && showEmail ? 'Text and email' : showSMS ? 'Text' : 'Email';
    document.querySelector('#mu-message-count').textContent = label + ' previews (' + messages.length + ')';
    inbox.replaceChildren(...messages.map(message => {
      const item = node('li', '');
      item.append(node('strong', message.subject));
      if (showSMS) item.append(node('small', 'Text message (SMS)'), node('p', message.sms));
      if (showEmail) item.append(node('small', 'Email'), node('p', message.email));
      return item;
    }));
  }

  function holdSummary(hold, buyer) {
    const amount = money.format(hold.amount_cents / 100);
    const states = {
      pending: 'No test funds held yet.',
      held: amount + ' held in ' + (buyer ? 'your' : 'the buyer’s') + ' test wallet.',
      disputed: (hold.reason === 'unconfirmed' ? 'Missing confirmation. ' : '') +
        amount + ' in test funds frozen for review.',
      refunded: (hold.reason === 'no_show' ? 'Check-in window closed. ' : '') +
        amount + ' refunded to ' + (buyer ? 'your' : 'the buyer’s') + ' test wallet.',
      released: amount + ' released to ' + (buyer ? 'the seller’s' : 'your') + ' test wallet.',
      void: 'No test funds were taken.'
    };
    const label = node('p', states[hold.state], 'mu-hold');
    label.dataset.state = hold.state;
    return label;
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
    const hasPayment = sandbox || !price || choices(fields.payment, card.payment, form.dataset.methods, '#market-payment');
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
    fields.payment.disabled = sandbox || price === 0;
    document.querySelector('#mu-pay').hidden = fields.payment.disabled;
    const propose = document.querySelector('#mu-propose');
    const terms = document.querySelector('#mu-terms');
    propose.textContent = 'Propose meetup';
    if (sandbox && price) {
      const buyer = selected.listing_type === 'seller';
      const amount = money.format(price);
      if (buyer) {
        selected.authorize_cents = Math.round(price * 100);
        propose.textContent = 'Propose & authorize ' + amount;
      }
      terms.textContent = 'Test money only. Never send real money. ' +
        (buyer ? 'If accepted, this holds ' + amount + ' in your test wallet.'
          : 'If accepted, this holds ' + amount + ' in the buyer’s test wallet.') +
        ' Both students must check in and confirm entry to release it. A dispute freezes the hold.';
    } else {
      terms.textContent = price
        ? 'Meet at the entrance. Never pay in advance. Both students must check in before sharing emails. Swipe Market cannot verify payment or entry.'
        : 'This swipe is free. Don’t send money. You’ll share university emails when the meetup is accepted.';
    }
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
      b.onclick = () => {
        if (key === 'complete' || key === 'report' || (key === 'cancel' && m.status === 'accepted')) {
          return askInRow(actions, b, m, key, buyer);
        }
        const consent = key === 'accept' && testPaid && buyer ? {authorize_cents: Math.round(m.price * 100)} : {};
        return save('/' + m.id + '/' + key, consent);
      };
      actions.append(b);
    };
    const buyer = m.is_owner === (m.listing_type === 'buyer');
    const testPaid = sandbox && m.price > 0;
    const hold = testPaid && m.hold;
    const summary = !m.price ? 'Free' : money.format(m.price) +
      (testPaid ? ' · Test money only' : ' · ' + m.payment + ' in person');
    const bothHere = m.arrived && m.other_arrived;
    const labels = {
      pending: m.is_owner ? 'New request' : 'Waiting for a reply',
      accepted: m.completed ? 'Waiting for the other student' : m.other_completed ? 'Your confirmation needed' : 'Confirmed',
      completed: 'Completed', declined: 'Declined', canceled: 'Canceled', expired: 'Expired'
    };
    const resolved = hold && ['released', 'refunded'].includes(hold.state);
    const frozen = hold?.state === 'disputed';
    const title = resolved && hold.reason === 'review' ? 'Review complete'
      : frozen ? 'In dispute' : m.flagged ? 'Exchange paused' : labels[m.status];
    info.append(node('strong', title + ' · ' + m.hall + ' entrance'));
    info.append(node('p', formatDay(m.date) + ' at ' + clock(m.time) + ' ET'));
    info.append(node('p', (buyer ? 'Get swiped in' : 'Swipe them in') + ' · ' + summary));
    if (hold) info.append(holdSummary(hold, buyer));
    if (testPaid && (!hold || hold.amount_cents !== Math.round(m.price * 100))) {
      info.append(node('p', 'Test hold unavailable. Refresh before continuing.', 'mu-error'));
      row.append(info);
      return row;
    }
    if (resolved) {
      row.append(info);
      return row;
    }
    if (m.status === 'pending') {
      if (m.is_owner) {
        info.append(node('p', testPaid
          ? 'Accepting holds ' + money.format(m.price) + ' in ' + (buyer ? 'your' : 'the buyer’s') +
            ' test wallet until both students confirm entry. A dispute freezes the hold. Never send real money.'
          : m.price
          ? 'Accepting reserves the swipe. Meet in person and check in together. Never pay in advance.'
          : 'Accepting reserves this free swipe and shares both university email addresses.'));
        action('accept', testPaid && buyer ? 'Accept & hold ' + money.format(m.price) : 'Accept', true);
        action('pass', 'Pass');
      } else {
        action('cancel', 'Withdraw');
      }
    }
    if (frozen) {
      if (m.my_issue) info.append(node('p', 'Your report was saved. Your reason stays private.'));
    } else if (m.flagged) {
      info.append(node('p', m.my_issue ? 'Your report was saved. This swipe cannot be completed or relisted.'
        : 'An issue was flagged. Don’t send money or use a swipe.'));
    } else if (m.report_only) {
      info.append(node('p', 'Only reporting is available for this meetup.'));
    } else if (m.status === 'accepted') {
      if (!testPaid && m.contact_email && (!m.price || bothHere)) {
        const contact = node('a', m.contact_email);
        contact.href = 'mailto:' + encodeURIComponent(m.contact_email).replace('%40', '@');
        info.append(contact);
      }
      if (testPaid) {
        info.append(node('p', !bothHere
          ? 'Check in together. Without both check-ins by 30 minutes past the meetup, the buyer gets a test refund unless there’s a dispute.'
          : 'Confirm only after entry. Both confirmations release the test funds. If either is missing 30 minutes past the meetup, the funds freeze for review.'));
      } else if (m.price) {
        info.append(node('p', !bothHere
          ? 'Meet at the entrance before paying or swiping. Check in when you see each other. Never pay in advance.'
          : buyer ? 'Exchange payment and entry together at the door. Confirm only if you got in and paid.'
          : 'Exchange the swipe and payment together at the door. Check the cash or your own account. A screenshot isn’t proof.'));
        if (bothHere) info.append(node('p', 'Check-ins are self-reported. Swipe Market cannot verify entry or payment.'));
      }
      if (m.other_arrived) info.append(node('p', 'The other student checked in.'));
      if (m.completed) info.append(node('p', 'You confirmed this swipe. It counts once both students confirm.'));
      else if (m.can_check_in) {
        if (m.other_completed) info.append(node('p', 'The other student marked this swipe complete.'));
        if (!m.arrived) action('arrive', 'I’m here', true);
        else info.append(node('p', 'You’ve checked in.'));
        if (m.price && !bothHere) {
          info.append(node('p', m.arrived ? 'Waiting for the other check-in. Tap Refresh when they arrive.'
            : 'Both students must check in to finish a paid exchange.'));
        } else action('complete', 'Mark complete', m.arrived);
      } else info.append(node('p', 'Check-in opens 15 minutes before the meetup and closes 30 minutes after.'));
      if (!m.price || (!m.arrived && !m.other_arrived)) action('cancel', 'Cancel meetup');
    }
    if (m.can_report) action('report', 'Report a problem');
    row.append(info, actions);
    return row;
  }

  function render(meetups) {
    const previouslyAccepted = new Set(current.filter(m => m.status === 'accepted').map(m => m.id));
    if (meetups.some(m => m.status === 'completed' && previouslyAccepted.has(m.id))) {
      announce('Swipe complete. Both students confirmed.');
      history.open = true;
    }
    if (meetups.some(m => m.status === 'canceled' && previouslyAccepted.has(m.id))) {
      announce('A confirmed meetup was canceled.');
      offerReload();
    }
    if (sandbox) {
      const unsettled = new Set(current.filter(m => ['held', 'disputed'].includes(m.hold?.state)).map(m => m.id));
      if (meetups.some(m => unsettled.has(m.id) && ['released', 'refunded'].includes(m.hold?.state))) {
        history.open = true;
      }
    }
    current = meetups;
    const open = [], past = [];
    for (const m of meetups) {
      const show = m.hold?.state === 'disputed' ||
        (['pending', 'accepted'].includes(m.status) && !['released', 'refunded'].includes(m.hold?.state));
      (show ? open : past).push(m);
    }
    active.replaceChildren(...open.map(meetupRow));
    history.querySelector('ul').replaceChildren(...past.map(meetupRow));
    history.hidden = !past.length;
    history.querySelector('summary').textContent = 'Past meetups (' + past.length + ')';
    panel.hidden = !sandbox && !meetups.length && !status.textContent;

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
        renderPreview({});
        render([]);
        throw new Error('Please reload the page and sign in again.');
      }
      if (response.status === 403) {
        renderPreview({});
        render([]);
      }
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
      renderPreview(data);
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

  // Embedded browsers may silently dismiss window.confirm. Require a visible
  // second step on this exact meetup before sending either action.
  function askInRow(actions, trigger, m, action, buyer) {
    if (working) return;
    const original = [...actions.children];
    const complete = action === 'complete';
    const report = action === 'report';
    const prompt = !m.price ? 'Did the swipe take place?'
      : sandbox ? (buyer ? 'Did you get in?' : 'Did you swipe them in?')
      : buyer ? 'Did you get in and pay ' + money.format(m.price) + '?'
      : 'Did you swipe them in and receive ' + money.format(m.price) + '?';
    const question = node('strong', report ? 'What happened?' : complete ? prompt : 'Cancel for both students?');
    const back = node('button', 'Go back');
    const yes = node('button', report ? 'Save report' : complete ? 'Confirm swipe' : 'Yes, cancel meetup', 'mu-primary');
    back.type = yes.type = 'button';
    const choices = [];
    let reason;
    if (report) {
      reason = node('select', '');
      reason.setAttribute('aria-label', 'Reason for reporting');
      reason.append(new Option('Choose a reason', ''));
      if (m.can_report_no_show) reason.append(new Option('They didn’t show up', 'no_show'));
      if (buyer) {
        reason.append(new Option(sandbox ? 'I didn’t get in' : 'I paid but didn’t get in', 'no_swipe'));
        reason.append(new Option('They requested advance payment', 'advance_payment'));
      } else reason.append(new Option(sandbox ? 'I swiped them in but they didn’t confirm' : 'I swiped them in but wasn’t paid', 'no_payment'));
      reason.append(new Option('We couldn’t finish the exchange', 'no_exchange'));
      yes.disabled = true;
      reason.onchange = () => { yes.disabled = !reason.value; };
      choices.push(reason, node('p', sandbox
        ? 'This freezes the test funds for review. Your reason stays private from the other student.'
        : 'This stops the exchange and records the issue. No money will move. Your reason stays private from the other student.'));
    }
    function restore() {
      actions.onkeydown = null;
      actions.replaceChildren(...original);
      trigger.focus();
    }
    back.onclick = restore;
    actions.onkeydown = event => {
      if (event.key === 'Escape') restore();
    };
    yes.onclick = () => {
      if (report && !reason.value) return;
      restore();
      return save('/' + m.id + '/' + action, report ? {reason: reason.value} : {});
    };
    actions.replaceChildren(question, ...choices, back, yes);
    (reason || back).focus();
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
      announce(meetup.my_issue ? 'Report saved. This exchange is paused.'
        : meetup.status === 'accepted' && meetup.completed ? 'Your confirmation was saved.'
        : path ? 'Meetup updated.' : 'Proposal sent. You’ll see the reply here.');
      render([meetup, ...current.filter(m => m.id !== meetup.id)]);
      if (notification_sent === false && !sandbox) status.append(' Email was not sent.');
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
      payment: !selected.price ? 'None' : sandbox ? 'Test hold' : fields.payment.value});
  });
  dialog.addEventListener('cancel', event => { if (working) event.preventDefault(); });
  document.querySelector('#mu-close').onclick = () => dialog.close();
  refreshButton.onclick = () => refresh(true);
  document.addEventListener('visibilitychange', () => refresh());
  setInterval(() => refresh(), 30000);
  refresh();
})();
