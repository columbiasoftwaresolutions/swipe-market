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
  focus() {}
}

function fixture({search = '', hash = '', stored = null} = {}) {
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const ui = {el, stored, time: '2027-01-01T00:15:00Z'}; // Dec 31 at 7:15 PM in New York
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
    elements.set('listing-' + card.dataset.type + '-' + id, card);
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
  document.getElementById = id => elements.get(id) || (!id.startsWith('listing-') && el(id));
  document.dispatchEvent = event => { ui.filters = event.detail; };
  class Clock extends Date { constructor(t) { super(t ?? ui.time); } }
  runInNewContext(source, {document, Date: Clock, URLSearchParams, location: {search, hash},
    CustomEvent: class { constructor(name, props) { Object.assign(this, props); } },
    setInterval(fn) { ui.tick = fn; },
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
  assert.equal(page.el('market-empty-post').href, '/post_listings?type=buyer');
  page.select('hall', 'John Jay');
  assert.deepEqual(page.ids(), [4]);
  page.el('market-reset').click();
  page.select('sort', 'soonest');
  assert.deepEqual(page.ids(), [1, 3, 2, 4, 5]);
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
