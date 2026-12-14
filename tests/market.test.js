// Run with node --test tests/market.test.js. No network, database or DOM package required.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');
const source = readFileSync(join(__dirname, '../static/market.js'), 'utf8');

class Element {
  constructor(dataset = {}) { this.dataset = dataset; }
  parts = {};
  querySelector(key) { return this.parts[key] ??= new Element(); }
  setAttribute(name, value) { this[name] = value; }
  addEventListener(name, handler) { this[name] = handler; }
  focus() { this.focused = true; }
  scrollIntoView() { this.scrolled = true; }
}

function fixture({search = '', hash = '', stored = null, resume = null, owners = [], alerts = true} = {}) {
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const ui = {el, stored, resume, time: '2027-01-01T00:15:00Z'}; // Dec 31 at 7:15 PM in New York
  const tabs = ['seller', 'buyer'].map(type => new Element({type}));
  const feed = el('market-feed');
  feed.dataset.type = 'seller';
  feed.querySelectorAll = () => tabs;
  const selections = {hall: ['Any', 'Ferris', 'John Jay'], date: ['all', 'now', 'today', 'tomorrow'],
    payment: ['Any', 'Free', 'Venmo', 'Cash'], sort: ['price', 'soonest']};
  for (const [name, values] of Object.entries(selections)) {
    const field = el('market-' + name);
    field.options = values.map(value => ({value}));
    field.selectedIndex = 0;
    Object.defineProperty(field, 'value', {
      get: () => values[field.selectedIndex], set: value => { field.selectedIndex = values.indexOf(value); },
    });
  }
  const list = el('market-list');
  list.children = [];
  list.querySelectorAll = () => list.children;
  list.insertBefore = (node, before) => {
    list.children.splice(list.children.indexOf(node), 1);
    list.children.splice(list.children.indexOf(before), 0, node);
  };
  const row = (id, price, options = {}) => {
    const card = new Element({id, type: 'seller', date: '2026-12-31', start: '12:00', end: '20:00',
      payment: 'Any', halls: 'Any', price: String(price), ...options});
    list.children.push(card);
    card.id = 'listing-' + card.dataset.type + '-' + id;
    card.querySelector('.listing-actions').dataset.isOwner = String(owners.includes(card.id));
    elements.set(card.id, card);
  };
  row(1, 10, {start: '00:00'});
  row(2, 8, {halls: 'John Jay, Ferris', payment: 'PayPal, Cash', start: '19:15'});
  row(3, 9, {payment: 'Venmo'});
  row(4, 0, {start: '19:30', halls: 'John Jay', payment: 'Free'});
  row(5, 5, {date: '2027-01-01'});
  row(6, 6, {end: '19:15'});
  row(7, 1, {date: '2027-02-30'});
  row(8, 1, {start: '20:30', end: '19:00'});
  row(9, 'NaN');
  row(1, 7, {type: 'buyer'});
  row(2, 11, {type: 'buyer'});
  const document = new Element();
  document.getElementById = id => {
    if (!alerts && id === 'market-empty-alert') return null;
    return elements.get(id) || (!id.startsWith('listing-') && el(id));
  };
  document.dispatchEvent = event => {
    if (event.type === 'market:change') ui.filters = event.detail;
    if (event.type === 'market:ready') ui.ready = feed.dataset.ready === 'true' && !!ui.filters;
  };
  class Clock extends Date {
    constructor(t) { super(t ?? ui.time); }
    static now() { return Date.parse(ui.time); }
  }
  runInNewContext(source, {document, Date: Clock, URLSearchParams, location: {search, hash},
    CustomEvent: class { constructor(name, props) { this.type = name; Object.assign(this, props); } },
    setInterval(fn) { ui.tick = fn; },
    sessionStorage: {
      getItem: key => key === 'swipe-market.resume-filters.v1' ? ui.resume : null,
      removeItem(key) { if (key === 'swipe-market.resume-filters.v1') ui.resume = null; }
    },
    localStorage: {getItem: () => ui.stored, setItem(key, v) { ui.stored = v; }, removeItem() { ui.stored = null; }}});
  ui.ids = () => list.children.filter(card => !card.hidden).map(card => card.dataset.id);
  ui.select = (name, value) => { const field = el('market-' + name); field.value = value; field.change(); };
  return {...ui, get stored() { return ui.stored; }, get filters() { return ui.filters; }, tabs, document,
    advance(time) { ui.time = time; ui.tick(); }};
}

test('active offers lead each date, then upcoming offers. Midnight follows New York', () => {
  const page = fixture();
  assert.deepEqual(page.ids(), [2, 3, 1, 4, 5]);
  assert.match(page.el('listing-seller-5').querySelector('.market-day').textContent, /Tomorrow/);
  page.select('date', 'now');
  assert.deepEqual(page.ids(), [2, 3, 1]);
  page.advance('2027-01-01T00:30:00Z');
  assert.deepEqual(page.ids(), [4, 2, 3, 1]);
  page.advance('2027-01-01T01:00:00Z');
  assert.deepEqual(page.ids(), []);
  page.select('date', 'tomorrow');
  assert.deepEqual(page.ids(), [5]);
  page.advance('2027-01-01T05:00:00Z');
  assert.deepEqual(page.ids(), []);
  page.select('date', 'today');
  assert.deepEqual(page.ids(), [5]);
});

test('hall, payment, free and exact list membership compose with Any', () => {
  const page = fixture();
  page.select('payment', 'Venmo');
  assert.deepEqual(page.ids(), [3, 1, 4, 5]);
  page.select('hall', 'Ferris');
  assert.deepEqual(page.ids(), [3, 1, 5]);
  page.select('payment', 'Cash');
  assert.deepEqual(page.ids(), [2, 1, 5]);
  page.select('payment', 'Free');
  assert.deepEqual(page.ids(), []);
  assert.equal(page.el('market-empty-post').href, '/post_listings?type=buyer&hall=Ferris&payment=Free');
  page.select('hall', 'John Jay');
  assert.deepEqual(page.ids(), [4]);
  page.el('market-reset').click();
  page.select('sort', 'soonest');
  assert.deepEqual(page.ids(), [1, 3, 2, 4, 5]);
});

test('quick searches update the selects, alerts and both posting links without dropping the hall', () => {
  const page = fixture();
  const {el} = page;
  assert.equal(el('postListingsButton').href, '/post_listings?type=buyer');
  page.select('hall', 'John Jay');
  el('market-free-now').click();
  assert.equal(page.filters.payment, 'Free');
  assert.equal(page.filters.date, 'now');
  assert.equal(el('market-free-now')['aria-pressed'], 'true');
  assert.equal(el('market-now')['aria-pressed'], 'false');
  assert.equal(el('market-empty').hidden, false);
  assert.equal(el('market-empty-reset').hidden, false);
  assert.equal(el('postListingsButton').href, '/post_listings?type=buyer&hall=John+Jay&date=now&payment=Free');
  assert.equal(el('market-empty-post').href, el('postListingsButton').href);
  el('market-empty-alert').click();
  assert.equal(el('match-alert').open, true);
  assert.equal(el('match-alert-title').focused, true);
  assert.equal(page.filters.payment, 'Free');
  page.advance('2027-01-01T00:30:00Z');
  assert.deepEqual(page.ids(), [4]);
  el('market-now').click();
  assert.equal(el('market-now')['aria-pressed'], 'true');
  assert.equal(el('market-free-now')['aria-pressed'], 'false');
  assert.equal(page.filters.hall, 'John Jay');
  assert.equal(page.filters.payment, 'Any');
  assert.deepEqual(page.ids(), [4, 2, 3, 1]);
  el('market-now').click();
  assert.equal(page.filters.date, 'all');
  page.tabs[1].click();
  page.select('payment', 'Cash');
  page.select('date', 'tomorrow');
  assert.equal(el('market-empty-post').href, '/post_listings?type=seller&hall=John+Jay&date=tomorrow&payment=Cash');
  assert.equal(el('market-empty-post').textContent, 'Post an offer');
  el('market-empty-reset').click();
  assert.equal(el('market-results').focused, true);
  assert.equal(el('market-empty-reset').hidden, true);
  assert.equal(el('postListingsButton').href, '/post_listings?type=seller');
});

test('own posts can be managed but do not hide the empty state or inflate counts', () => {
  const page = fixture({owners: ['listing-seller-4', 'listing-buyer-1'], alerts: false});
  assert.equal(page.el('market-count').textContent, '4 swipe offers');
  page.select('payment', 'Free');
  assert.deepEqual(page.ids(), [4]);
  assert.equal(page.el('market-count').textContent, '0 swipe offers');
  assert.equal(page.el('market-empty').hidden, false);
  assert.match(page.el('market-empty-title').textContent, /other students/);
  assert.equal(page.el('market-own-link').hidden, false);
  page.el('market-own-link').click();
  assert.equal(page.el('listing-seller-4').querySelector('.edit-button').focused, true);
  page.tabs[1].click();
  assert.equal(page.el('market-own-link').hidden, true);
  page.el('market-empty-reset').click();
  assert.equal(page.el('market-count').textContent, '1 buyer request');
  assert.equal(page.el('market-empty').hidden, true);
});

test('sign-in restores a recent search once, without persisting it or hiding direct links', () => {
  const ts = Date.parse('2027-01-01T00:14:00Z');
  const filters = {type: 'buyer', hall: 'John Jay', date: 'now', payment: 'Cash', sort: 'soonest', ts};
  const resume = JSON.stringify(filters);
  const page = fixture({search: '?type=seller', resume});
  assert.equal(page.ready, true);
  assert.equal(page.resume, null);
  assert.equal(page.stored, null);
  assert.equal(page.filters.type, 'buyer');
  assert.equal(page.filters.hall, 'John Jay');
  assert.equal(page.filters.sort, 'soonest');
  assert.equal(page.el('market-now')['aria-pressed'], 'true');
  assert.equal(page.el('postListingsButton').href, '/post_listings?type=seller&hall=John+Jay&date=now&payment=Cash');
  assert.equal(fixture({hash: '#listing-seller-4', resume}).filters.type, 'seller');
  for (const value of ['bad data', JSON.stringify({...filters, ts: ts - 600000})]) {
    const stale = fixture({resume: value});
    assert.equal(stale.resume, null);
    assert.equal(stale.filters.type, 'seller');
  }
  const unknown = fixture({resume: JSON.stringify({...filters, payment: 'unlisted', hall: 'wrong'})});
  assert.equal(unknown.filters.hall, 'Any');
  assert.equal(unknown.filters.payment, 'Any');
});

test('keyboard switching prioritizes highest buyer offer and respects reservations by type', () => {
  const page = fixture();
  page.tabs[0].keydown({key: 'ArrowRight', preventDefault() {}});
  assert.equal(page.filters.type, 'buyer');
  assert.deepEqual(page.ids(), [2, 1]);
  page.el('listing-buyer-2').dataset.reserved = 'true';
  page.document['meetups:change']();
  assert.deepEqual(page.ids(), [1]);
  page.tabs[0].click();
  assert.equal(page.ids()[0], 2);
});

test('an alert link updates when its post expires or is reserved, until the next search', () => {
  const page = fixture({hash: '#listing-seller-2'});
  assert.equal(page.el('market-unavailable').hidden, true);
  page.el('listing-seller-2').dataset.reserved = 'true';
  page.document['meetups:change']();
  assert.equal(page.el('market-unavailable').hidden, false);
  page.tabs[1].click();
  assert.equal(page.el('market-unavailable').hidden, true);
  const expired = fixture({hash: '#listing-seller-2'});
  expired.advance('2027-01-01T01:00:00Z');
  assert.equal(expired.el('market-unavailable').hidden, false);
  const filtered = fixture({hash: '#listing-seller-2'});
  filtered.select('payment', 'Free');
  assert.equal(filtered.el('market-unavailable').hidden, true);
});

test('keyboard focus survives reordering and returns to results when its own card disappears', () => {
  const page = fixture();
  const card = page.el('listing-seller-3');
  const action = card.querySelector('.contact-button');
  action.closest = () => card;
  page.document.activeElement = action;
  const list = page.el('market-list');
  const insert = list.insertBefore;
  list.insertBefore = (node, before) => {
    if (node === card) page.document.activeElement = null;
    insert(node, before);
  };
  page.el('listing-seller-2').dataset.reserved = 'true';
  page.document['meetups:change']();
  assert.equal(action.focused, true);
  page.document.activeElement = action;
  page.advance('2027-01-01T01:00:00Z');
  assert.equal(page.el('market-results').focused, true);
});

test('filter storage is opt-in, can be cleared and cannot hide direct alert links', () => {
  const page = fixture({stored: 'invalid JSON'});
  page.select('payment', 'Free');
  assert.equal(page.stored, 'invalid JSON');
  const remember = page.el('market-remember');
  remember.checked = true;
  remember.change();
  assert.deepEqual(fixture({stored: page.stored}).ids(), [4]);
  assert.deepEqual(fixture({stored: page.stored, hash: '#listing-buyer-2'}).ids(), [2, 1]);
  assert.equal(fixture({hash: '#listing-seller-88'}).el('market-unavailable').hidden, false);
  remember.checked = false;
  remember.change();
  assert.equal(page.stored, null);
});
