(() => {
  'use strict';

  const byId = id => document.getElementById(id);
  const feed = byId('market-feed');
  const tabs = [...feed.querySelectorAll('[role=tab]')];
  const fields = {
    hall: byId('market-hall'), date: byId('market-date'),
    payment: byId('market-payment'), sort: byId('market-sort'),
  };
  const list = byId('market-list');
  const remember = byId('market-remember');
  const availableNow = byId('market-now');
  const freeNow = byId('market-free-now');
  const ownLink = byId('market-own-link');
  const storageKey = 'swipe-market.filters.v1';
  const resumeKey = 'swipe-market.resume-filters.v1';
  const nyTime = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York', hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
    year: 'numeric', month: '2-digit', day: '2-digit',
  });
  const dateLabel = new Intl.DateTimeFormat('en-US', {
    timeZone: 'UTC', weekday: 'short', month: 'short', day: 'numeric',
  });

  // Work with local calendar days. UTC is only used for arithmetic on those
  // days, so neither the device time zone nor a DST change shifts the date.
  function clock(now) {
    const p = Object.fromEntries(nyTime.formatToParts(now).map(part => [part.type, part.value]));
    const today = p.year + '-' + p.month + '-' + p.day;
    const next = new Date(Date.UTC(+p.year, p.month - 1, +p.day + 1));
    return {today, tomorrow: next.toISOString().slice(0, 10), time: p.hour + ':' + p.minute};
  }

  function dayLabel(day, now) {
    const label = dateLabel.format(new Date(day + 'T00:00:00Z'));
    if (day === now.today) return 'Today · ' + label;
    if (day === now.tomorrow) return 'Tomorrow · ' + label;
    return day.slice(0, 4) === now.today.slice(0, 4) ? label : label + ', ' + day.slice(0, 4);
  }

  function timeLabel(value) {
    const [hour, minute] = value.split(':');
    return (hour % 12 || 12) + ':' + minute + (hour < 12 ? ' AM' : ' PM');
  }

  function choices(value) {
    return value.split(',').map(item => item.trim()).filter(Boolean);
  }

  function matches(options, selected) {
    return selected === 'Any' || options.includes('Any') || options.includes(selected);
  }

  function available(row, now, filter) {
    if (!row.valid || row.el.dataset.reserved === 'true' || row.day < now.today) return false;
    if (row.day === now.today && row.end <= now.time) return false;
    if (filter.date === 'now' && !row.active) return false;
    if (filter.date === 'today' && row.day !== now.today) return false;
    if (filter.date === 'tomorrow' && row.day !== now.tomorrow) return false;
    if (!matches(row.halls, filter.hall)) return false;
    if (filter.payment === 'Free') return row.price === 0;
    // A free swipe does not require any particular payment method.
    return row.price === 0 || matches(row.methods, filter.payment);
  }

  function compare(a, b, filter) {
    const byPrice = filter.type === 'seller' ? a.price - b.price : b.price - a.price;
    const byStart = a.start.localeCompare(b.start);
    return a.day.localeCompare(b.day) || Number(b.active) - Number(a.active)
      || (filter.sort === 'price' ? byPrice : byStart)
      || (filter.sort === 'price' ? byStart : byPrice) || a.end.localeCompare(b.end);
  }

  const rows = [...list.querySelectorAll('.market-card')].map(el => {
    const {date: day, type, halls, price, payment} = el.dataset;
    const start = el.dataset.start.padStart(5, '0');
    const end = el.dataset.end.padStart(5, '0');
    const iso = new Date(day + 'T00:00:00Z');
    const timePattern = /^([01]\d|2[0-3]):[0-5]\d$/;
    // Legacy entries can contain malformed dates. One bad row must not
    // prevent everyone else from seeing their listings.
    const valid = Number.isFinite(iso.getTime()) && iso.toISOString().slice(0, 10) === day
      && timePattern.test(start) && timePattern.test(end) && start < end
      && price.trim() !== '' && Number.isFinite(+price) && +price >= 0;
    if (valid) el.querySelector('.market-range').textContent = timeLabel(start) + ' – ' + timeLabel(end);
    const own = el.querySelector('.listing-actions').dataset.isOwner === 'true';
    return {el, type, day, start, end, valid, own, price: +price, halls: choices(halls), methods: choices(payment)};
  });

  function currentFilters() {
    return {
      type: feed.dataset.type, hall: fields.hall.value, date: fields.date.value,
      payment: fields.payment.value, sort: fields.sort.value,
    };
  }

  function showListings() {
    const now = clock(new Date());
    const filter = currentFilters();
    const focused = document.activeElement;
    const focusedCard = focused?.closest('.market-card');
    const buying = filter.type === 'seller';
    const visible = [];
    for (const row of rows) {
      row.active = row.day === now.today && row.start <= now.time && now.time < row.end;
      row.el.hidden = row.type !== filter.type || !available(row, now, filter);
      if (!row.el.hidden) visible.push(row);
    }
    visible.sort((a, b) => compare(a, b, filter));
    let prevDay = null;
    for (const [i, row] of visible.entries()) {
      const el = row.el;
      const day = el.querySelector('.market-day');
      day.hidden = row.day === prevDay;
      if (!day.hidden) day.textContent = dayLabel(row.day, now);
      prevDay = row.day;
      el.querySelector('.market-now').hidden = !row.active;
      el.querySelector('.market-halls').textContent = filter.hall !== 'Any'
        ? filter.hall : row.halls.includes('Any') ? 'Any dining hall' : row.halls.join(', ');
      // Move existing nodes only when the order changes. Keep sign-in,
      // contact and owner handlers as well as keyboard focus intact.
      if (list.children[i] !== el) list.insertBefore(el, list.children[i]);
    }
    // Moving a focused node with insertBefore can send keyboard focus back to the body.
    if (focusedCard?.hidden) byId('market-results').focus({preventScroll: true});
    else if (focusedCard && focused !== document.activeElement) focused.focus({preventScroll: true});
    if (linkedId) {
      const card = byId(linkedId);
      byId('market-unavailable').hidden = !!card && !card.hidden;
    }
    // Keep owner controls reachable without counting a student's own post as a match.
    const mine = visible.filter(row => row.own);
    ownLink.hidden = !mine.length;
    if (mine.length) {
      ownLink.textContent = mine.length === 1 ? 'View your listing' : 'View your listings (' + mine.length + ')';
      ownLink.dataset.target = mine[0].el.id;
    }
    const count = visible.length - mine.length;
    const description = count + (buying ? ' swipe offer' : ' buyer request') + (count === 1 ? '' : 's');
    if (byId('market-count').textContent !== description) byId('market-count').textContent = description;
    byId('market-empty').hidden = count !== 0;
    if (!count) {
      byId('market-empty-title').textContent = mine.length
        ? 'No matching ' + (buying ? 'offers' : 'requests') + ' from other students'
        : 'No matching ' + (buying ? 'swipe offers' : 'requests');
      byId('market-empty-copy').textContent = buying
        ? 'Post a request so someone can offer you a swipe.'
        : 'Post an offer so someone can request your swipe.';
    }
  }

  ownLink.addEventListener('click', () => {
    const card = byId(ownLink.dataset.target);
    if (!card || card.hidden) return;
    card.scrollIntoView({block: 'center'});
    card.querySelector('.edit-button').focus();
  });

  function updatePostLinks(filter) {
    // The feed shows the opposite side of the transaction.
    const buying = filter.type === 'seller';
    const params = new URLSearchParams({type: buying ? 'buyer' : 'seller'});
    if (filter.hall !== 'Any') params.set('hall', filter.hall);
    if (filter.date !== 'all') params.set('date', filter.date);
    if (filter.payment !== 'Any') params.set('payment', filter.payment);
    const href = '/post_listings?' + params;
    byId('postListingsButton').href = href;
    byId('market-empty-post').href = href;
    byId('market-empty-post').textContent = buying ? 'Post a request' : 'Post an offer';
  }

  function updateFilters(save) {
    if (save && linkedId) {
      // Hiding a post through an intentional new search is not an availability change.
      linkedId = null;
      byId('market-unavailable').hidden = true;
    }
    const filter = currentFilters();
    for (const tab of tabs) {
      const selected = tab.dataset.type === filter.type;
      tab.setAttribute('aria-selected', String(selected));
      tab.tabIndex = selected ? 0 : -1;
      if (selected) byId('market-results').setAttribute('aria-labelledby', tab.id);
    }
    byId('price-sort-label').textContent = filter.type === 'seller' ? 'Lowest price' : 'Highest offer';
    const filtered = Object.values(fields).some(field => field.selectedIndex > 0);
    byId('market-reset').disabled = !filtered;
    byId('market-empty-reset').hidden = !filtered;
    availableNow.setAttribute('aria-pressed', String(filter.date === 'now' && filter.payment !== 'Free'));
    freeNow.setAttribute('aria-pressed', String(filter.date === 'now' && filter.payment === 'Free'));
    updatePostLinks(filter);
    if (save && remember.checked) {
      try {
        localStorage.setItem(storageKey, JSON.stringify(filter));
        byId('market-storage-error').textContent = '';
      } catch {
        remember.checked = false;
        byId('market-storage-error').textContent = 'Your browser could not save these filters.';
      }
    }
    showListings();
    document.dispatchEvent(new CustomEvent('market:change', {detail: filter}));
  }

  function selectTab(tab) {
    feed.dataset.type = tab.dataset.type;
    updateFilters(true);
  }

  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener('click', () => selectTab(tab));
    tab.addEventListener('keydown', event => {
      const targets = {ArrowRight: 1 - index, ArrowLeft: 1 - index, Home: 0, End: 1};
      const next = tabs[targets[event.key]];
      if (next) {
        event.preventDefault();
        next.focus();
        selectTab(next);
      }
    });
  }
  for (const field of Object.values(fields)) field.addEventListener('change', () => updateFilters(true));
  for (const shortcut of [availableNow, freeNow]) {
    shortcut.addEventListener('click', () => {
      const free = shortcut === freeNow;
      const toggleOff = fields.date.value === 'now' && (fields.payment.value === 'Free') === free;
      fields.date.value = toggleOff ? 'all' : 'now';
      if (free || fields.payment.value === 'Free') fields.payment.value = free && !toggleOff ? 'Free' : 'Any';
      updateFilters(true);
    });
  }
  function resetFilters() {
    for (const field of Object.values(fields)) field.selectedIndex = 0;
    updateFilters(true);
  }
  byId('market-reset').addEventListener('click', resetFilters);
  byId('market-empty-reset').addEventListener('click', () => {
    resetFilters();
    byId('market-results').focus();
  });
  byId('market-empty-alert')?.addEventListener('click', () => {
    // Open the existing consent step so a saved alert is never silently replaced.
    const alert = byId('match-alert');
    alert.open = true;
    byId('match-alert-title').focus();
    alert.scrollIntoView({block: 'nearest'});
  });
  remember.addEventListener('change', () => {
    if (!remember.checked) {
      try {
        localStorage.removeItem(storageKey);
        byId('market-storage-error').textContent = '';
      } catch {
        byId('market-storage-error').textContent = 'Your browser could not clear saved filters.';
      }
    }
    updateFilters(true);
  });

  const help = byId('howItWorksPopup');
  byId('howItWorksButton').addEventListener('click', () => help.showModal());
  help.addEventListener('click', event => {
    if (event.target !== help) return;
    const rect = help.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) help.close();
  });
  function restoreFilters(stored) {
    if (!stored || !['buyer', 'seller'].includes(stored.type)) return false;
    feed.dataset.type = stored.type;
    for (const [key, field] of Object.entries(fields)) {
      if ([...field.options].some(option => option.value === stored[key])) field.value = stored[key];
    }
    return true;
  }
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey));
    if (restoreFilters(stored)) remember.checked = true;
  } catch { /* Unavailable storage is fine. Filtering remains local. */ }

  const target = /^#listing-(buyer|seller)-\d+$/.exec(location.hash);
  let linkedId = target ? location.hash.slice(1) : null;
  const requested = target ? target[1] : new URLSearchParams(location.search).get('type');
  if (['buyer', 'seller'].includes(requested)) {
    // A direct link to a posted or edited listing must not be hidden
    // by a previously saved filter for a different day or hall.
    feed.dataset.type = requested;
    for (const field of Object.values(fields)) field.selectedIndex = 0;
  }
  try {
    // A sign-in or explicit inventory refresh can resume a search once, even
    // if the user did not opt into remembering it on this device.
    const raw = sessionStorage.getItem(resumeKey);
    sessionStorage.removeItem(resumeKey);
    const saved = JSON.parse(raw);
    const age = Date.now() - saved?.ts;
    if (!target && age >= 0 && age < 10 * 60 * 1000) restoreFilters(saved);
  } catch { /* Ignore inaccessible storage and malformed data. */ }
  updateFilters(false);
  document.addEventListener('meetups:change', showListings);
  feed.dataset.ready = 'true';
  document.dispatchEvent(new CustomEvent('market:ready'));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) showListings(); });
  setInterval(() => { if (!document.hidden) showListings(); }, 30000);
})();
