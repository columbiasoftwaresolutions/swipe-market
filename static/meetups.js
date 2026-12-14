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
  let selected, reading, working = false, staleInbox = false;
  let current = [];
  let lastPreview, channels;
  const byId = id => document.querySelector('#mu-' + id);
  const validPhone = value => typeof value === 'string' && /^\+[1-9][0-9]{7,14}$/.test(value);
  const validEmail = value => typeof value === 'string' && /^[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}$/i.test(value);
  const emailLink = address => 'mailto:' + encodeURIComponent(address).replace('%40', '@');
  const renderDelivery = sandbox && deliverySettings();
  const savedVenmo = sandbox && node('div', '', 'mu-venmo-profile');
  if (sandbox) byId('sandbox').append(savedVenmo);
  let closeReview;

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

  function renderPreview({messages, delivery, delivery_due, venmo_profile}) {
    if (!sandbox) return;
    const available = Array.isArray(messages);
    renderDelivery(available && delivery, delivery_due);
    const showSMS = channels?.sms_available ?? true;
    const showEmail = channels?.email_available ?? true;
    const section = document.querySelector('#mu-sandbox');
    const inbox = document.querySelector('#mu-messages');
    const snapshot = JSON.stringify([messages, channels, venmo_profile]);
    if (snapshot === lastPreview) return;
    lastPreview = snapshot;
    renderVenmoProfile(available && venmo_profile);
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

  // A successful change can invalidate contact details and action codes before
  // the next read finishes. Keep the delivery settings and open inbox in place.
  function clearMessages() {
    if (!sandbox) return;
    lastPreview = undefined;
    byId('messages').replaceChildren();
    byId('message-count').textContent = 'Refreshing previews…';
    clearReply(true);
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
    closeReview?.();
    reading?.abort();
    reading = null;
    clearReply(true);
    const output = byId('response');
    const picker = byId('reply-channel');
    picker.value = channel;
    picker.disabled = byId('command').disabled = true;
    output.textContent = 'Checking your reply…';
    let submitted = false;
    try {
      const result = await api('/reply', {channel, command: command.trim()}, new AbortController());
      if (panel.isConnected === false) return;
      submitted = true;
      clearMessages();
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
        // The API separates the action receipt from potentially stale contact
        // details and command codes. Never reuse the original message body.
        text = latest?.[channel] ? [result.acknowledgment, latest[channel]].filter(Boolean).join('\n')
          : 'This meetup is no longer in your previews. Send STATUS for updates.';
        commands = latest?.commands?.[channel];
      }
      output.textContent = (channel === 'sms' ? 'Text · ' : 'Email · ') + text;
      quickReplies(byId('suggestions'), channel, commands);
      output.focus();
    } catch (err) {
      if (panel.isConnected === false) return;
      if (submitted) {
        staleDetails(err.message, 'Reply submitted.');
        showPanel();
      } else if (channels?.simulated) output.textContent = err.message;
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

  function deadline(m, offset) {
    // Use the server instant for elapsed time across midnight and DST.
    // Older previews only have an Eastern wall clock.
    const instant = new Date(m.at_utc || m.date + 'T' + m.time + ':00Z');
    instant.setUTCMinutes(instant.getUTCMinutes() + offset);
    const zone = m.at_utc ? 'America/New_York' : 'UTC';
    const day = instant.toLocaleDateString('en-US', {timeZone: zone, month: 'short', day: 'numeric'});
    const time = instant.toLocaleTimeString('en-US', {timeZone: zone, hour: 'numeric', minute: '2-digit'});
    return day + ' at ' + time + ' ET';
  }

  function overlap(candidate) {
    const other = current.find(m => m.date === candidate.date && m.time === candidate.time &&
      (m.status === 'pending' || m.status === 'accepted') && !m.flagged && !m.report_only &&
      (m.listing_type !== candidate.listing_type || m.listing_id !== candidate.listing_id));
    return other ? 'You also have a ' + (other.status === 'pending' ? 'request' : 'meetup') +
      ' at ' + other.hall + ' (#' + other.id + ') at this time. Both could be booked.' : '';
  }
  function checkOverlap() {
    byId('overlap').textContent = overlap({...selected, time: fields.time.value});
  }
  fields.time.addEventListener('input', checkOverlap);
  fields.time.addEventListener('change', checkOverlap);

  function easternTime(instant) {
    const now = Object.fromEntries(nyClock.formatToParts(instant).map(p => [p.type, p.value]));
    return {today: [now.year, now.month, now.day].join('-'), thisMinute: minutes(now.hour + ':' + now.minute)};
  }

  // A campus time must round-trip with exactly one of New York's two UTC
  // offsets. During a clock change the skipped hour has zero matches and
  // the repeated hour has two, neither of which can identify a reservation.
  function uniqueMinute(day, minute) {
    const wall = Date.parse(day + 'T' + hhmm(minute) + ':00Z');
    if (!Number.isFinite(wall)) return false;
    return [4, 5].filter(offset => {
      const local = easternTime(wall + offset * 3600000);
      return local.today === day && local.thisMinute === minute;
    }).length === 1;
  }

  function windowFor(card) {
    const {today, thisMinute} = easternTime();
    const start = minutes(card.start);
    let first = card.date === today ? Math.max(start, thisMinute) : start;
    let last = minutes(card.end) - 1;
    if (card.date < today || !Number.isFinite(first + last) || first > last) return null;
    if (!uniqueMinute(card.date, first)) first = first - first % 60 + 60;
    if (!uniqueMinute(card.date, last)) last = last - last % 60 - 1;
    if (first > last) return null;
    // Allow a short walk for same-day requests, even near the end of a listing.
    const ideal = card.date === today ? Math.ceil((thisMinute + 10) / 5) * 5 : first;
    let time = Math.min(last, Math.max(first, ideal));
    if (!uniqueMinute(card.date, time)) time = time - time % 60 + 60;
    if (time > last || !uniqueMinute(card.date, time)) return null;
    return {min: hhmm(first), max: hhmm(last), time: hhmm(time)};
  }

  function choices(input, group, all, filter, previous) {
    if (typeof group !== 'string') return false;
    const allowed = group.split(',').map(x => x.trim());
    const options = JSON.parse(all).filter(v => v !== 'Any' && (allowed.includes('Any') || allowed.includes(v)));
    const preference = options.includes(previous) ? previous : document.querySelector(filter)?.value;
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
    (status.textContent ? status : panel).scrollIntoView({block: 'nearest'});
  }

  const reload = byId('reload');
  reload.href = location.pathname + location.search;
  reload.onclick = () => {
    const values = {type: document.querySelector('#market-feed').dataset.type, ts: Date.now()};
    for (const key of ['hall', 'date', 'payment', 'sort']) values[key] = document.querySelector('#market-' + key).value;
    try {
      sessionStorage.setItem('swipe-market.resume-filters.v1', JSON.stringify(values));
    } catch { /* Reloading listings still works when storage is disabled. */ }
  };

  function findAnother(buyer) {
    const tab = document.querySelector(buyer ? '#need-tab' : '#have-tab');
    if (tab.getAttribute('aria-selected') !== 'true') tab.click();
    const results = document.querySelector('#market-results');
    results.focus();
    results.scrollIntoView({block: 'start'});
  }

  window.proposeMeetup = button => {
    if (working || dialog.open) return;
    openProposal({...button.closest('.market-card').dataset,
      type: button.dataset.listingType, id: Number(button.dataset.listingId)});
  };

  function openProposal(card, previous) {
    const existing = current.find(m => m.listing_type === card.type &&
      m.listing_id === card.id && ['pending', 'accepted'].includes(m.status));
    if (existing) {
      const match = byId('meetup-' + existing.id);
      match.focus();
      match.scrollIntoView({block: 'nearest'});
      return;
    }
    const price = Number(card.price);
    const range = windowFor(card);
    const hasHall = choices(fields.hall, card.halls, form.dataset.halls, '#market-hall', previous?.hall);
    const hasPayment = !price || choices(fields.payment, card.payment, form.dataset.methods, '#market-payment', previous?.payment);
    if (!range || !hasHall || !hasPayment || !String(card.price ?? '').trim() || !Number.isFinite(price) || price < 0) {
      announce('This listing is no longer available. Select Reload listings to see current options.', true);
      showPanel();
      return;
    }
    selected = {listing_type: card.type, listing_id: card.id,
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
    checkOverlap();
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
  }

  function contactOptions(info, m) {
    const sharing = m.sharing;
    if (!sharing || typeof sharing.phone !== 'boolean' || typeof sharing.email !== 'boolean' ||
        typeof sharing.phone_available !== 'boolean') return;
    const card = node('div', '', 'mu-contact');
    const buttons = node('div', '', 'mu-actions');
    const disclosure = [sharing.email && 'email', sharing.phone && 'phone'].filter(Boolean).join(' and ');
    if (validEmail(m.contact_email) || validPhone(m.contact_phone)) {
      card.append(node('strong', 'Your match shared'));
      for (const type of ['email', 'phone']) {
        const address = m['contact_' + type];
        if (!(type === 'email' ? validEmail(address) : validPhone(address))) continue;
        const clickable = channels?.simulated === false;
        const link = node(clickable ? 'a' : 'span', address);
        if (clickable) link.href = type === 'email' ? emailLink(address) : 'sms:' + address;
        card.append(link);
      }
    }
    card.append(node('strong', disclosure ? 'Sharing your ' + disclosure
      : m.venmo?.sharing ? 'Email and phone sharing is off' : 'Your contact sharing is off'));
    card.append(node('p', disclosure ? 'Stopping updates doesn’t stop sharing.' : 'Optional, just for this match.'));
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
    if (disclosure) control(m.venmo?.sharing ? 'Stop sharing email and phone' : 'Stop sharing', () => setSharing(false, false));
    card.append(buttons);
    info.append(card);
  }

  const validUsername = value => typeof value === 'string' && /^[a-zA-Z0-9_-]{5,30}$/.test(value);
  const revision = value => Number.isSafeInteger(value) && value >= 0;

  function venmoButton(label, onClick) {
    const button = node('button', label);
    button.type = 'button';
    button.onclick = () => !working && button.isConnected !== false && onClick(button);
    return button;
  }

  // The preference can outlive the last active meetup. Leave a way to remove
  // it without having to book another swipe or display the handle in history.
  function renderVenmoProfile(profile) {
    savedVenmo.replaceChildren();
    if (!validUsername(profile?.username) || !revision(profile.revision)) return;
    savedVenmo.append(
      node('p', 'Removing your saved Venmo username hides it from every match.'),
      venmoButton('Remove saved Venmo username', () =>
        save('/venmo', {username: '', revision: profile.revision}))
    );
  }

  function venmoSettings(row, m) {
    const v = m.venmo;
    if (!revision(v.revision) || !revision(v.share_revision) || typeof v.sharing !== 'boolean' ||
        (v.username !== null && !validUsername(v.username))) return;
    const settings = node('details', '', 'mu-venmo-settings');
    const input = node('input', '');
    input.type = 'text';
    input.autocomplete = 'off';
    input.autocapitalize = 'none';
    input.spellcheck = false;
    input.placeholder = '@sample-name';
    input.value = v.username || '';
    input.setAttribute('aria-label', 'Venmo username');
    const feedback = node('p', '', 'mu-error');
    feedback.setAttribute('role', 'alert');
    feedback.id = 'mu-venmo-error-' + m.id;
    input.setAttribute('aria-describedby', feedback.id);
    const buttons = node('div', '', 'mu-actions');
    function share(username) {
      return save('/' + m.id + '/venmo', {username, revision: v.revision, share_revision: v.share_revision}, m);
    }
    const submit = venmoButton('Save and share', () => {
      const username = input.value.trim().replace(/^@/, '');
      if (!validUsername(username)) {
        feedback.textContent = 'Use 5–30 letters, numbers, hyphens or underscores. Don’t paste a link.';
        input.focus();
        return;
      }
      return share(username);
    });
    input.oninput = () => { feedback.textContent = ''; };
    buttons.append(input, submit);
    if (v.username) buttons.append(venmoButton('Remove username', () => share('')));
    const summary = !v.sharing ? 'Venmo username (optional)' : m.arrived && m.other_arrived
      ? 'Sharing your Venmo username' : 'Venmo username saved for check-in';
    settings.append(
      node('summary', summary),
      node('p', 'Use a sample username. Saving shares it with this buyer and future Venmo buyers only after both check-ins.'),
      buttons, feedback
    );
    if (v.username) settings.append(node('p', 'Changing or removing it hides the old name everywhere. Copies can’t be recalled.'));
    if (v.sharing) {
      const hide = venmoButton('Hide contact for this meetup', () => save('/' + m.id + '/hide', {}, m));
      settings.append(node('p', 'Hiding your username for this meetup also hides your email and phone here.'), hide);
    }
    row.append(settings);
  }

  function canReview(m) {
    return sandbox && m?.status === 'accepted' && !m.flagged && !m.report_only &&
      m.can_check_in === true && m.arrived === true && m.other_arrived === true &&
      !m.completed && !m.other_completed && m.payment === 'Venmo' && Number.isFinite(m.price) && m.price > 0 &&
      ['seller', 'buyer'].includes(m.listing_type) && m.is_owner === (m.listing_type === 'buyer') &&
      m.venmo?.received === false && (m.venmo.username == null || validUsername(m.venmo.username));
  }

  function reviewPayment(info, trigger, prior, fresh) {
    // Never use an old handle or silently redirect a buyer to a new one.
    // This preview has no external link, payment request or "paid" callback.
    if (!canReview(fresh) || !canReview(prior) || trigger.isConnected === false || document.hidden ||
        ['id', 'listing_type', 'listing_id', 'is_owner', 'date', 'time', 'at_utc', 'hall', 'price', 'payment']
          .some(field => fresh[field] !== prior[field]) || fresh.venmo.username !== prior.venmo.username) {
      throw new Error('The meetup or recipient changed. Refresh and check with your match.');
    }
    const box = node('div', '', 'mu-venmo-review');
    box.tabIndex = -1;
    box.setAttribute('role', 'region');
    box.setAttribute('aria-label', 'Venmo payment review');
    function close() {
      box.remove();
      trigger.hidden = false;
      closeReview = null;
    }
    closeReview = close;
    trigger.hidden = true;
    const dismiss = () => { close(); trigger.focus(); };
    box.onkeydown = event => { if (event.key === 'Escape') dismiss(); };
    box.append(
      node('strong', 'Simulation only · ' + money.format(fresh.price) + ' · Meetup #' + fresh.id),
      node('p', 'Do not send money. Swipe Market can’t verify this account or payment.', 'mu-warning'),
      node('strong', fresh.venmo.username ? '@' + fresh.venmo.username : 'No username shared'),
      node('p', 'Confirm the recipient in person or scan the seller’s own QR code. For a personal profile, only proceed if you can tag the payment as a purchase.'),
      node('p', 'Match the payment note to meetup #' + fresh.id + '. Never share a private reply code.'),
      node('p', 'If a payment is pending or you’re unsure, don’t pay again. Check your own activity.'),
      venmoButton('Close review', dismiss)
    );
    info.append(box);
    box.focus();
  }

  function expiredReason(m) {
    if (m.report_only) return 'Exchange closed';
    if (m.was_accepted === false) return 'No reply in time';
    if (m.price && !(m.arrived && m.other_arrived)) return 'Check-in window closed';
    return 'Missing confirmation';
  }

  function meetupRow(m, requestCount = 1) {
    const row = node('li', '');
    row.id = 'mu-meetup-' + m.id;
    row.tabIndex = -1;
    const info = node('div', '', 'mu-info');
    const actions = node('div', '', 'mu-actions');
    const buyer = m.is_owner === (m.listing_type === 'buyer');
    const action = (key, label, primary = false, container = actions) => {
      const b = node('button', label, primary ? 'mu-primary' : '');
      b.type = 'button';
      b.onclick = () => {
        if (working || b.isConnected === false) return;
        if (key === 'find') return findAnother(buyer);
        if (key === 'review') return save('/' + m.id + '/review', {}, m, fresh => reviewPayment(info, b, m, fresh));
        if (['received', 'complete', 'report', 'block'].includes(key) || (key === 'cancel' && m.status === 'accepted')) {
          return askInRow(container, b, m, key, buyer);
        }
        return save('/' + m.id + '/' + key, {}, m);
      };
      container.append(b);
    };
    const summary = !m.price ? 'Free' : money.format(m.price) + ' · ' + m.payment + ' in person';
    const bothHere = m.arrived && m.other_arrived;
    const venmo = sandbox && m.payment === 'Venmo' && m.price > 0;
    const seller = ['buyer', 'seller'].includes(m.listing_type) && m.is_owner === (m.listing_type === 'seller');
    const labels = {
      pending: m.is_owner ? 'New request' : 'Waiting for a reply',
      accepted: m.completed ? 'Waiting for the other student' : m.other_completed ? 'Your confirmation needed' : 'Confirmed',
      completed: 'Completed', declined: 'Declined', canceled: 'Canceled', expired: 'Expired'
    };
    const title = m.flagged ? 'Exchange paused' : labels[m.status];
    info.append(node('strong', title + ' · ' + m.hall + ' entrance · #' + m.id));
    info.append(node('p', formatDay(m.date) + ' at ' + clock(m.time) + ' ET'));
    info.append(node('p', (buyer ? 'Get swiped in' : 'Swipe them in') + ' · ' + summary));
    row.append(info, actions);
    if (staleInbox) {
      info.append(node('p', 'Last known details. Refresh meetups before continuing.', 'mu-warning'));
      return row;
    }
    const next = text => info.append(node('p', text, 'mu-next'));
    if (m.flagged) {
      next(m.my_issue ? 'Your report was saved. This swipe cannot be completed or relisted.'
        : 'An issue was flagged. Don’t send money or use a swipe.');
    } else if (m.report_only) {
      next('Only reporting is available for this meetup.');
    } else if (m.status === 'pending') {
      if (m.is_owner) {
        if (requestCount > 1) info.append(node('p', requestCount + ' requests for the same listing (#' + m.listing_id + ').'));
        next('Reply by ' + clock(m.time) + ' ET. Accepting reserves this swipe and closes other requests for this listing.');
        if (m.price) info.append(node('p', 'Check in together at the entrance. Never pay in advance.'));
        else info.append(node('p', sandbox ? 'Contact sharing is optional.' : 'Accepting shares both university email addresses.'));
        const warning = overlap(m);
        if (warning) info.append(node('p', warning, 'mu-warning'));
        action('accept', 'Accept', true);
        action('pass', 'Pass');
      } else {
        next('Wait for acceptance before heading over. This request expires at ' + clock(m.time) + ' ET.');
        action('cancel', 'Withdraw');
      }
    } else if (m.status === 'accepted') {
      if (m.completed) {
        next('You confirmed this swipe. It counts once both students confirm.');
      } else {
        if (m.other_completed) info.append(node('p', 'The other student marked this swipe complete.'));
        if (m.other_arrived) info.append(node('p', 'The other student checked in.'));
        if (!m.can_check_in) {
          next('Check-in opens ' + deadline(m, -15) + '.');
        } else if (m.price && !bothHere && m.arrived) {
          next('You’ve checked in. Waiting for the other student to check in.');
        } else if (venmo && bothHere && m.venmo?.received !== true) {
          if (m.venmo?.received !== false || m.other_completed || !Number.isFinite(m.price) ||
              m.arrived !== true || m.other_arrived !== true || m.can_check_in !== true || (!seller && !canReview(m))) {
            next('Venmo review unavailable. Refresh before proceeding.');
          } else if (buyer) {
            next('Test only. Don’t send money. Wait for the seller to check their own Venmo activity.');
            action('review', 'Review ' + money.format(m.price) + ' Venmo payment', true);
          } else {
            next('Test only. Check your own Venmo activity before swiping them in. A screenshot isn’t proof.');
            action('received', 'Check Venmo receipt', true);
          }
        } else if (!m.price || bothHere) {
          next(!m.price ? 'Confirm only after the free swipe. No payment is needed.'
            : venmo ? buyer ? 'The seller reported receiving payment. Don’t pay again. Confirm only after entry.'
              : 'You reported receiving payment. Confirm the swipe separately once they’re in.'
            : buyer ? 'Exchange payment and entry together. Confirm only once you’re in and have paid.'
            : 'Check the cash or your own account. Confirm only after entry and payment. A screenshot isn’t proof.');
          if (m.price) info.append(node('p', 'Check-ins are self-reported. Swipe Market cannot verify payment or entry.'));
          if (!m.arrived) action('arrive', 'I’m here');
          action('complete', 'Mark complete', true);
        } else {
          next('Check in together at the entrance. Never pay in advance.');
          action('arrive', 'I’m here', true);
        }
        if (!bothHere) info.append(node('p', 'Compare meetup #' + m.id + ' in person to find each other.' + (sandbox ? ' Keep reply codes private.' : '')));
        if (m.price && !m.arrived && !m.other_arrived) {
          info.append(node('p', 'Once either of you checks in, neither can cancel.', 'mu-warning'));
        }
      }
      info.append(node('p', 'Both must confirm by ' + deadline(m, 30) + '.'));
      if (!m.price || (!m.arrived && !m.other_arrived)) action('cancel', 'Cancel meetup');
      if (venmo && seller && !m.completed && !m.other_completed && m.venmo?.received === false) venmoSettings(row, m);
      if (sandbox) contactOptions(row, m);
      else if (m.contact_email && (!m.price || bothHere)) {
        const contact = node('a', m.contact_email);
        contact.href = 'mailto:' + encodeURIComponent(m.contact_email).replace('%40', '@');
        const details = node('div', '', 'mu-contact');
        details.append(node('strong', 'Your match’s university email'), contact);
        row.append(details);
      }
    } else if (['declined', 'expired', 'canceled'].includes(m.status)) {
      if (m.status === 'expired') next(expiredReason(m) + '. This swipe didn’t count.');
      if (m.status === 'canceled' && !m.is_owner) action('availability', 'Choose another time');
      action('find', buyer ? 'Find another swipe' : 'Find another buyer');
    }
    if (m.can_report) {
      action('report', 'Report a problem');
      info.append(node('p', 'Report a problem through ' + deadline(m, 1440) + '.'));
    }
    if (!m.report_only && (m.status === 'accepted' || m.status === 'pending' || m.can_report)) {
      const more = node('details', '', 'mu-secondary');
      const options = node('div', '', 'mu-actions');
      action('block', 'Block this match', false, options);
      more.append(node('summary', 'More options'), options);
      row.append(more);
    }
    return row;
  }

  function render(meetups, preserveNotice = false) {
    closeReview?.();
    const prior = new Map(current.map(m => [m.id, m.status]));
    const ended = meetups.find(m => ['accepted', 'pending'].includes(prior.get(m.id)) &&
      !['accepted', 'pending'].includes(m.status));
    const latest = meetups.reduce((last, m) => !last || last.id < m.id ? m : last, null);
    // A returning student may have missed the transition while the tab was closed.
    const recent = !current.length && latest && ['declined', 'expired', 'canceled'].includes(latest.status) &&
      (latest.can_report || latest.date >= easternTime().today) ? latest : null;
    const changed = ended || recent;
    if (changed && !preserveNotice) {
      history.open = true;
      if (changed.status === 'completed') announce('Swipe complete. Both students confirmed.');
      else if (!changed.flagged && !changed.report_only) {
        const outcome = changed.status === 'expired' ? expiredReason(changed)
          : changed.status === 'declined' ? 'Request declined'
          : prior.get(changed.id) === 'accepted' ? 'Meetup canceled' : 'Request canceled';
        announce(outcome + ' · ' + changed.hall + ' at ' + clock(changed.time) + ' ET. See Past meetups for options.');
      }
    }
    current = meetups;
    const open = [], past = [];
    const pending = new Set();
    const unavailable = new Set();
    const groups = new Map();
    for (const m of meetups) {
      const key = m.listing_type + ':' + m.listing_id;
      if (m.status === 'pending') {
        if (!m.is_owner) pending.add(key);
        if (!groups.has(key)) {
          const group = [];
          groups.set(key, group);
          open.push(group);
        }
        groups.get(key).push(m);
      } else if (m.status === 'accepted') open.push([m]);
      else past.push(m);
      if (['accepted', 'completed'].includes(m.status)) unavailable.add(key);
    }
    active.replaceChildren(...open.flatMap(group => group.map(m => meetupRow(m, group.length))));
    history.querySelector('ul').replaceChildren(...past.map(m => meetupRow(m)));
    history.hidden = !past.length;
    history.querySelector('summary').textContent = 'Past meetups (' + past.length + ')';
    panel.hidden = !sandbox && !meetups.length && !status.textContent;

    // A fresh listing response is required before restoring reserved inventory.
    document.querySelectorAll('.market-card .contact-button').forEach(button => {
      const key = button.dataset.listingType + ':' + button.dataset.listingId;
      if (unavailable.has(key)) button.closest('.market-card').dataset.reserved = 'true';
      if (pending.has(key)) {
        button.dataset.proposalLabel ??= button.textContent.trim();
        button.textContent = 'View request';
      } else if (button.dataset.proposalLabel) {
        button.textContent = button.dataset.proposalLabel;
        delete button.dataset.proposalLabel;
      }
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
      if (panel.isConnected === false || controller.signal.aborted) throw new Error('This view is no longer active.');
      if (!response.ok || !result.success) throw new Error(result.error || 'Unable to update this meetup.');
      if (!path && !payload && !Array.isArray(result.meetups)) throw new Error('Meetup details unavailable.');
      return result;
    } catch (err) {
      if (err.name !== 'Error') throw new Error('Check your connection and refresh your meetups before trying again.');
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  function staleDetails(message, notice = '') {
    // Keep the time and location available, but don't expose expired commands
    // or a contact that the other person might have just revoked.
    staleInbox = true;
    renderPreview({});
    render(current, true);
    announce([notice, message, 'Refresh meetups to check the latest status.'].filter(Boolean).join(' '), true);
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
      if (manual || staleInbox || changed || previousChannels !== channels || status.classList.contains('mu-error')) {
        staleInbox = false;
        if (!preserveNotice) announce('');
        render(data.meetups, preserveNotice);
      }
    } catch (err) {
      if (controller === reading) {
        staleDetails(err.message, preserveNotice ? status.textContent : '');
      }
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
    const received = action === 'received';
    const report = action === 'report';
    const block = action === 'block';
    const prompt = !m.price ? 'Did the swipe take place?'
      : buyer ? 'Did you get in and pay ' + money.format(m.price) + '?'
      : 'Did you swipe them in and receive ' + money.format(m.price) + '?';
    const question = node('strong', block ? 'Block this match?' : report ? 'What happened?' : complete ? prompt
      : received ? 'Does your own Venmo activity show this payment?' : 'Cancel for both students?');
    const back = node('button', 'Go back');
    const yes = node('button', block ? 'Yes, block match' : report ? 'Save report' : complete ? 'Confirm swipe'
      : received ? 'I received ' + money.format(m.price) : 'Yes, cancel meetup', 'mu-primary');
    back.type = yes.type = 'button';
    const choices = [];
    let reason;
    if (received) {
      choices.push(node('p', 'Simulation only. Match the payer and ' + money.format(m.price) + ' in your own Venmo app. Check that the payment is new and the note matches meetup #' + m.id + '. A request, pending transfer or screenshot doesn’t count.'),
        node('p', 'This records your statement only. You’ll both confirm entry separately.'));
    }
    if (block) {
      choices.push(node('p', 'This hides your listings and contact details from each other and cancels open requests and cancelable meetups between you. Paid meetups already checked in or flagged stay open for reports only. Previously saved contact details can’t be recalled.'));
    }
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
      choices.push(reason, node('p', 'This pauses the exchange for both students and prevents completion or relisting. Your match won’t see the reason. A designated reviewer may see it. Swipe Market can’t reverse a payment.'));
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
      if (working || yes.isConnected === false || (report && !reason.value)) return;
      restore();
      return save('/' + m.id + '/' + action, report ? {reason: reason.value} : {}, m);
    };
    actions.replaceChildren(question, ...choices, back, yes);
    (reason || back).focus();
  }

  function receipt(path, payload, meetup, previous) {
    const key = path.split('/').pop();
    switch (key) {
      case 'venmo': return payload.username ? 'Username saved for this and future Venmo meetups.' : 'Venmo username removed for all matches.';
      case 'hide': return 'You hid your Venmo username, email and phone for this meetup.';
      case 'received': return 'Receipt recorded as your statement. Both students still need to confirm entry.';
      case 'share': return payload.email || payload.phone ? 'Contact sharing updated for this meetup.' : 'You stopped sharing your contact details.';
      case 'report': return 'Report saved. This exchange is paused. For a payment issue, check your own activity and contact the payment provider. Don’t pay again.';
      case 'complete': return meetup.status === 'completed' ? 'Swipe complete. Both students confirmed.' : 'Your confirmation was saved. Waiting for your match.';
      case 'accept': return 'Meetup accepted. The swipe is reserved.';
      case 'arrive': return 'You checked in at ' + meetup.hall + '.';
      case 'pass': return 'You declined this request.';
      case 'cancel': return previous?.status === 'pending' ? 'Request withdrawn.' : 'Meetup canceled for both students. Reload listings to check availability.';
      default: return 'Proposal sent. You’ll see the reply here.';
    }
  }

  async function save(path, payload, previous, review) {
    if (working) return;
    working = true;
    closeReview?.();
    clearReply(true);
    // A pre-mutation response must never overwrite a newer accepted/canceled meetup.
    reading?.abort();
    reading = null;
    const controls = [...panel.querySelectorAll('button'), ...(dialog.open ? form.elements : [])].filter(el => !el.disabled);
    controls.forEach(el => el.disabled = true);
    error.textContent = '';
    try {
      const {meetup, notification_sent, listing, venmo_profile} = await api(path, payload, new AbortController());
      if (review) {
        announce('');
        review(meetup);
        return;
      }
      if (path === '/venmo') {
        renderVenmoProfile(venmo_profile);
        // Clear usernames embedded in any cached settings before reloading.
        render([]);
        announce(receipt(path, payload));
        showPanel();
        return;
      }
      if (path.endsWith('/availability')) {
        openProposal(listing, previous);
        return;
      }
      if (path.endsWith('/block')) {
        // A block affects every shared meetup. Remove all contact details
        // immediately, even if the subsequent inbox fetch fails.
        renderPreview({});
        render([]);
        announce('Match blocked. Reload listings to update your feed.');
        showPanel();
        return;
      }
      if (dialog.open) dialog.close();
      clearMessages();
      const accepted = path.endsWith('/accept') && meetup.status === 'accepted';
      render([meetup, ...current.filter(m => m.id !== meetup.id &&
        !(accepted && m.status === 'pending' && m.listing_type === meetup.listing_type &&
          m.listing_id === meetup.listing_id))]);
      announce(receipt(path, payload, meetup, previous));
      if (notification_sent === false && !sandbox) status.append(' Email was not sent.');
      showPanel();
    } catch (err) {
      if (dialog.open) error.textContent = err.message;
      else {
        announce(err.message, true);
        if (path.endsWith('/availability')) {
          const buyer = previous.is_owner === (previous.listing_type === 'buyer');
          const another = node('button', buyer ? 'Find another swipe' : 'Find another buyer');
          another.type = 'button';
          another.onclick = () => findAnother(buyer);
          status.append(' ', another);
        }
        showPanel();
      }
    } finally {
      working = false;
      controls.forEach(el => el.disabled = false);
      // Reconcile competing requests without hiding an action or delivery error.
      refresh(false, true);
    }
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    if (working || !selected || !dialog.open) return;
    const {today, thisMinute} = easternTime();
    const minute = minutes(fields.time.value);
    if (!uniqueMinute(selected.date, minute)) {
      error.textContent = 'Choose a different time outside the New York clock change.';
      fields.time.focus();
      return;
    }
    if (selected.date < today || (selected.date === today && minute < thisMinute)) {
      error.textContent = 'That time has passed. Choose a later time or reload listings.';
      fields.time.focus();
      return;
    }
    save('', {...selected, time: fields.time.value, hall: fields.hall.value,
      payment: selected.price ? fields.payment.value : 'None'});
  });
  dialog.addEventListener('cancel', event => { if (working) event.preventDefault(); });
  document.querySelector('#mu-close').onclick = () => dialog.close();
  refreshButton.onclick = () => refresh(true);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) closeReview?.();
    else refresh();
  });
  setInterval(() => refresh(), 30000);
  refresh();
})();
