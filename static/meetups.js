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
  let lastPreview, channels;
  const byId = id => document.querySelector('#mu-' + id);
  const validPhone = value => typeof value === 'string' && /^\+[1-9][0-9]{7,14}$/.test(value);
  const validEmail = value => typeof value === 'string' && /^[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(value);
  const emailLink = address => 'mailto:' + encodeURIComponent(address).replace('%40', '@');
  const renderDelivery = sandbox && deliverySettings();

  function node(tag, text, className) {
    const el = document.createElement(tag);
    el.textContent = text;
    if (className) el.className = className;
    return el;
  }

  // Only the server supplies destinations. Saving delivery choices never
  // shares contact details with a match or reads an editable profile number.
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
        revision: value.revision,
        sms: sms_available && value.sms, email: email_available && value.email,
        simulated: value.simulated, offline: value.offline === true,
        sms_replies: value.sms_replies === true, email_replies: value.email_replies === true,
        sms_to: sms_available && value.sms_replies === true && validPhone(value.sms_to) ? value.sms_to : null,
        email_to: email_available && value.email_replies === true && validEmail(value.email_to) ? value.email_to : null};
    }

    function render(value, force = false) {
      value = settings(value);
      // Don't erase a choice in progress on a regular inbox refresh.
      if (!force && JSON.stringify(saved) === JSON.stringify(value)) return;
      saved = channels = value;
      const simulated = saved?.simulated;
      group.disabled = group.hidden = !saved;
      sms.disabled = document.querySelector('#mu-sms-choice').hidden = !saved?.sms_available;
      email.disabled = document.querySelector('#mu-email-choice').hidden = !saved?.email_available;
      byId('text-terms').hidden = sms.disabled || simulated === true;
      byId('delivery-title').textContent = 'Text and email updates' + (simulated ? ' · Simulation' : '');
      byId('consent-note').textContent = simulated
        ? 'Try opting in here or reply START below. No texts or emails will be sent. Contact sharing is separate.'
        : 'Choose how to receive real Swipe Market test updates. Frequency varies. You can opt out anytime. Your match won’t get your contact details unless you choose to share.';
      byId('email-label').textContent = simulated ? 'Email preview' : 'University email';
      const compose = byId('compose');
      compose.replaceChildren();
      if (saved && simulated === false && (saved.sms_to || saved.email_to)) {
        compose.append(node('p', 'Send START and reply YES with the code. Send STATUS for updates or STOP to opt out of that channel. To stop sharing contact details, send HIDE with a meetup code or HIDE ALL for every match.'));
        if (saved.sms_to) {
          const text = node('a', 'Text START');
          text.href = 'sms:' + saved.sms_to + '?body=START';
          compose.append(text);
        }
        if (saved.email_to) {
          const email = node('a', 'Email START');
          email.href = emailLink(saved.email_to) + '?subject=Swipe%20Market&body=START';
          compose.append(email);
        }
      }
      byId('reply').hidden = simulated !== true;
      byId('option-sms').disabled = sms.disabled;
      byId('option-email').disabled = email.disabled;
      const picker = byId('reply-channel');
      if (!(picker.value === 'email' && !email.disabled)) picker.value = sms.disabled && !email.disabled ? 'email' : 'sms';
      clearReply(true);
      sms.checked = saved?.sms ?? false;
      email.checked = saved?.email ?? false;
      document.querySelector('#mu-suffix').textContent = saved?.phone_suffix || '';
      feedback.textContent = '';
      note.textContent = simulated
        ? 'Send START, then YES with your code. Choose a reply or enter a command. STATUS checks meetups. STOP turns off this channel. HIDE with a meetup code stops sharing contact details with one match. HIDE ALL stops sharing with everyone.'
        : saved ? 'Latest updates for each meetup. Enabled channels can receive real messages. Previews don’t confirm delivery.'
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
          ...(Number.isInteger(saved.revision) ? {revision: saved.revision} : {}),
          sms: saved.sms_available && choices.sms,
          email: saved.email_available && choices.email
        }, new AbortController());
        if (panel.isConnected === false) return;
        render(result.delivery, true);
        if (!saved) throw new Error('Delivery settings are unavailable.');
        feedback.textContent = !saved.sms && !saved.email ? 'Meetup updates are off.'
          : saved.simulated ? 'Saved for this simulation only. Nothing was sent.'
          : 'Saved. Your selected channels can receive real messages.';
      } catch (err) {
        if (panel.isConnected === false) return;
        if (saved) {
          render(saved, true);
          feedback.textContent = 'Couldn’t confirm your choices. Refresh to check your settings.';
        } else announce(err.message, true);
      } finally {
        group.disabled = !saved;
        working = false;
        if (panel.isConnected !== false && saved?.simulated) refresh(true, true);
      }
    }
    saveButton.onclick = () => !saveButton.disabled && update({sms: sms.checked, email: email.checked});
    stopButton.onclick = () => !stopButton.hidden && update({sms: false, email: false});
    return (value, due) => {
      render(value);
      // The server selects a single due update for this tester and deduplicates
      // attempts. Never schedule local retries or let a send block the inbox.
      if (due === true && !saved?.simulated && (saved?.sms || saved?.email)) {
        fetch('/api/meetups/delivery/check', {
          method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}', redirect: 'error'
        }).catch(() => {});
      }
      return saved;
    };
  }

  function renderPreview({messages, delivery, delivery_due}) {
    if (!sandbox) return;
    const available = Array.isArray(messages);
    renderDelivery(available && delivery, delivery_due);
    const showSMS = channels?.sms_available ?? true;
    const showEmail = channels?.email_available ?? true;
    const section = document.querySelector('#mu-sandbox');
    const inbox = document.querySelector('#mu-messages');
    const snapshot = JSON.stringify([messages, channels]);
    if (snapshot === lastPreview) return;
    lastPreview = snapshot;
    clearReply(!available);
    section.hidden = !available;
    if (!available) {
      inbox.replaceChildren();
      document.querySelector('#mu-inbox').open = false;
      return;
    }
    panel.hidden = false;
    const label = showSMS && showEmail ? 'Text and email' : showSMS ? 'Text' : 'Email';
    byId('message-count').textContent = (channels?.simulated ? 'Try replies by ' + label.toLowerCase() : label + ' previews') +
      (messages.length ? ' (' + messages.length + ')' : '');
    inbox.replaceChildren(...messages.map(message => {
      const item = node('li', '');
      item.append(node('strong', message.subject));
      for (const channel of ['sms', 'email']) {
        if (!(channel === 'sms' ? showSMS : showEmail)) continue;
        item.append(node('small', channel === 'sms' ? 'Text message (SMS)' : 'Email'), node('p', message[channel]));
        if (channels?.simulated === true) {
          const actions = node('div', '', 'mu-actions');
          quickReplies(actions, channel, message.commands?.[channel]);
          item.append(actions);
        }
      }
      return item;
    }));
  }

  function clearReply(clearDraft = false) {
    if (!sandbox) return;
    byId('response').textContent = '';
    byId('suggestions').replaceChildren();
    if (clearDraft) byId('command').value = '';
  }

  function quickReplies(container, channel, commands) {
    if (!Array.isArray(commands)) return;
    for (const command of commands) {
      if (typeof command !== 'string' || !command.trim() || command.length > 80 || /[\r\n]/.test(command)) continue;
      const button = node('button', command);
      button.type = 'button';
      button.dataset.channel = channel;
      button.dataset.command = command;
      button.onclick = () => button.isConnected !== false && reply(channel, command);
      container.append(button);
    }
  }

  async function reply(channel, command) {
    if (working || channels?.simulated !== true || !['sms', 'email'].includes(channel) ||
        !channels[channel + '_available'] || !command?.trim()) return;
    working = true;
    reading?.abort();
    reading = null;
    clearReply(true);
    const output = byId('response');
    const picker = byId('reply-channel');
    picker.value = channel;
    picker.disabled = byId('command').disabled = true;
    output.textContent = 'Checking your reply…';
    try {
      const result = await api('/reply', {channel, command: command.trim()}, new AbortController());
      if (panel.isConnected === false) return;
      // A reply can change the student’s preferences, contact access,
      // proposals and available commands in one transaction.
      const data = await api('', null, new AbortController());
      if (panel.isConnected === false) return;
      renderPreview(data);
      render(data.meetups);
      if (channels?.simulated !== true || !channels[channel + '_available']) return;
      let {reply: text, commands} = result;
      if (result.confirmation_for != null && (!channels[channel] || !data.meetups.some(m =>
        m.id === result.confirmation_for && m.status === 'accepted' && !m.flagged && !m.report_only))) {
        text = 'This confirmation is no longer available. Send STATUS for updates.';
        commands = [];
      }
      if (result.meeting_id != null) {
        // A match can hide contact details between the reply and this refresh.
        const latest = data.messages?.find(item => item.meeting_id === result.meeting_id);
        text = latest?.[channel] || 'This meetup is no longer in your previews. Send STATUS for updates.';
        commands = latest?.commands?.[channel];
      }
      output.textContent = (channel === 'sms' ? 'Text · ' : 'Email · ') + text;
      quickReplies(byId('suggestions'), channel, commands);
      output.focus();
    } catch (err) {
      if (panel.isConnected === false) return;
      if (channels?.simulated) output.textContent = err.message;
      else announce(err.message, true);
    } finally {
      if (panel.isConnected !== false) picker.disabled = byId('command').disabled = false;
      working = false;
    }
  }

  if (sandbox) {
    const picker = byId('reply-channel');
    picker.onchange = () => clearReply(true);
    byId('reply').addEventListener('submit', event => {
      event.preventDefault();
      return reply(picker.value, byId('command').value);
    });
    byId('start').onclick = () => reply(picker.value, 'START');
    byId('stop').onclick = () => reply(picker.value, 'STOP');
    byId('check').onclick = () => reply(picker.value, 'STATUS');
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
    if (typeof group !== 'string') return false;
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
    if (!range || !hasHall || !hasPayment || !card.price?.trim() || !Number.isFinite(price) || price < 0) {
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
    document.querySelector('#mu-pay').hidden = fields.payment.disabled;
    const terms = document.querySelector('#mu-terms');
    terms.textContent = (price
      ? 'Meet at the entrance and check in together. Never pay in advance. Swipe Market cannot verify payment or entry.'
      : 'This swipe is free. Don’t send money.') +
      (sandbox ? ' You can choose whether to share contact details after acceptance.'
        : price ? ' Both students must check in before sharing emails.'
        : ' You’ll share university emails when the meetup is accepted.');
    error.textContent = '';
    dialog.showModal();
  };

  function contactOptions(info, m) {
    const sharing = m.sharing;
    if (!sharing || typeof sharing.phone !== 'boolean' || typeof sharing.email !== 'boolean' ||
        typeof sharing.phone_available !== 'boolean') return;
    const card = node('div', '', 'mu-contact');
    const buttons = node('div', '', 'mu-actions');
    const disclosure = [sharing.email && 'email', sharing.phone && 'phone'].filter(Boolean).join(' and ');
    card.append(node('strong', disclosure ? 'Sharing your ' + disclosure : 'Contact sharing is off'));
    if (validEmail(m.contact_email) || validPhone(m.contact_phone)) {
      card.append(node('p', 'Your match shared these details for this meetup.'));
      for (const type of ['email', 'phone']) {
        const address = m['contact_' + type];
        if (!(type === 'email' ? validEmail(address) : validPhone(address))) continue;
        const clickable = channels?.simulated === false;
        const link = node(clickable ? 'a' : 'span', address);
        if (clickable) link.href = type === 'email' ? emailLink(address) : 'sms:' + address;
        card.append(link);
      }
    }
    card.append(node('p', 'Share only with this match. Stopping updates doesn’t stop sharing.'));
    function control(label, run) {
      const button = node('button', label);
      button.type = 'button';
      button.onclick = () => !working && button.isConnected !== false && run(button);
      buttons.append(button);
      return button;
    }
    function setSharing(email, phone) {
      const payload = {email, phone};
      if (Number.isInteger(sharing.revision)) payload.revision = sharing.revision;
      return save('/' + m.id + '/share', payload);
    }
    function confirm(trigger, type) {
      const original = [...buttons.children];
      const email = sharing.email || type === 'email';
      const phone = sharing.phone || type === 'phone';
      const details = [
        email && (channels?.offline ? 'sample email' : 'university email'),
        phone && (channels?.simulated ? 'sample phone number' : 'verified phone number')
      ].filter(Boolean).join(' and ');
      function restore() {
        buttons.onkeydown = null;
        buttons.replaceChildren(...original);
        trigger.focus();
      }
      buttons.replaceChildren(node('p', 'Share your ' + details + ' with this match? They may save it. You can stop future sharing, but can’t take back copies.'));
      const back = control('Go back', restore);
      control('Confirm sharing', () => setSharing(email, phone));
      buttons.onkeydown = event => { if (event.key === 'Escape') restore(); };
      back.focus();
    }
    if (!sharing.email) control('Share email', trigger => confirm(trigger, 'email'));
    if (!sharing.phone && sharing.phone_available) control('Share phone', trigger => confirm(trigger, 'phone'));
    if (disclosure) control('Stop sharing', () => setSharing(false, false));
    card.append(buttons);
    info.append(card);
  }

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
        return save('/' + m.id + '/' + key, {});
      };
      actions.append(b);
    };
    const buyer = m.is_owner === (m.listing_type === 'buyer');
    const summary = !m.price ? 'Free' : money.format(m.price) + ' · ' + m.payment + ' in person';
    const bothHere = m.arrived && m.other_arrived;
    const labels = {
      pending: m.is_owner ? 'New request' : 'Waiting for a reply',
      accepted: m.completed ? 'Waiting for the other student' : m.other_completed ? 'Your confirmation needed' : 'Confirmed',
      completed: 'Completed', declined: 'Declined', canceled: 'Canceled', expired: 'Expired'
    };
    const title = m.flagged ? 'Exchange paused' : labels[m.status];
    info.append(node('strong', title + ' · ' + m.hall + ' entrance' + (sandbox ? ' · #' + m.id : '')));
    info.append(node('p', formatDay(m.date) + ' at ' + clock(m.time) + ' ET'));
    info.append(node('p', (buyer ? 'Get swiped in' : 'Swipe them in') + ' · ' + summary));
    if (m.status === 'pending' && !m.flagged && !m.report_only) {
      if (m.is_owner) {
        info.append(node('p', m.price
          ? 'Accepting reserves the swipe. Meet in person and check in together. Never pay in advance.'
          : sandbox ? 'Accepting reserves this free swipe. Contact sharing is optional.'
          : 'Accepting reserves this free swipe and shares both university email addresses.'));
        action('accept', 'Accept', true);
        action('pass', 'Pass');
      } else {
        action('cancel', 'Withdraw');
      }
    }
    if (m.flagged) {
      info.append(node('p', m.my_issue ? 'Your report was saved. This swipe cannot be completed or relisted.'
        : 'An issue was flagged. Don’t send money or use a swipe.'));
    } else if (m.report_only) {
      info.append(node('p', 'Only reporting is available for this meetup.'));
    } else if (m.status === 'accepted') {
      if (!sandbox && m.contact_email && (!m.price || bothHere)) {
        const contact = node('a', m.contact_email);
        contact.href = 'mailto:' + encodeURIComponent(m.contact_email).replace('%40', '@');
        info.append(contact);
      }
      if (m.price) {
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
      if (sandbox) contactOptions(info, m);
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
    current = meetups;
    const open = [], past = [];
    for (const m of meetups) {
      const show = ['pending', 'accepted'].includes(m.status);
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
      if (panel.isConnected === false || controller.signal.aborted) throw new Error('This view is no longer active.');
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
    if (working || reading || document.hidden || dialog.open || panel.isConnected === false) return;
    const controller = new AbortController();
    reading = controller;
    try {
      const data = await api('', null, controller);
      if (controller !== reading || dialog.open || panel.isConnected === false) return;
      const previousChannels = channels;
      renderPreview(data);
      const changed = JSON.stringify(data.meetups) !== JSON.stringify(current);
      // Revoke visible contact details even while someone is using another
      // action. Preserve in-progress prompts when the server state is unchanged.
      if (changed || previousChannels !== channels) clearReply(true);
      if (manual || changed || previousChannels !== channels || status.classList.contains('mu-error')) {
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
        reason.append(new Option('I paid but didn’t get in', 'no_swipe'));
        reason.append(new Option('They requested advance payment', 'advance_payment'));
      } else reason.append(new Option('I swiped them in but wasn’t paid', 'no_payment'));
      reason.append(new Option('We couldn’t finish the exchange', 'no_exchange'));
      yes.disabled = true;
      reason.onchange = () => { yes.disabled = !reason.value; };
      choices.push(reason, node('p', 'This pauses the exchange and records the issue. Your reason stays private. Swipe Market can’t reverse a payment.'));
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
    clearReply(true);
    // A pre-mutation response must never overwrite a newer accepted/canceled meetup.
    reading?.abort();
    reading = null;
    const controls = [...panel.querySelectorAll('button'), ...form.elements].filter(el => !el.disabled);
    controls.forEach(el => el.disabled = true);
    error.textContent = '';
    try {
      const {meetup, notification_sent} = await api(path, payload, new AbortController());
      if (dialog.open) dialog.close();
      announce(path.endsWith('/share') ? (payload.email || payload.phone ? 'Contact sharing updated for this meetup.' : 'Contact sharing stopped for this meetup.')
        : meetup.my_issue ? 'Report saved. This exchange is paused.'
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
      payment: selected.price ? fields.payment.value : 'None'});
  });
  dialog.addEventListener('cancel', event => { if (working) event.preventDefault(); });
  document.querySelector('#mu-close').onclick = () => dialog.close();
  refreshButton.onclick = () => refresh(true);
  document.addEventListener('visibilitychange', () => refresh());
  setInterval(() => refresh(), 30000);
  refresh();
})();
