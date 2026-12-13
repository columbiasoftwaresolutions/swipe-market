// node --test tests/meetups-ui.test.js (Node 18+, no network or third-party dependencies)
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');

const script = readFileSync(join(__dirname, '../static/meetups.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

// Only the DOM operations used by the meetup panel. Every test gets its own clock and inbox.
class Element {
  dataset = {};
  children = [];
  classList = {toggle() {}, contains() { return false; }};
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(event, handler) { this[event] = handler; }
  querySelector() { return new Element(); }
  querySelectorAll() { return []; }
  contains() { return false; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  scrollIntoView() {}
  find(label) {
    if (this.textContent === label) return this;
    for (const child of this.children) {
      const match = child.find?.(label);
      if (match) return match;
    }
  }
}

async function fixture() {
  const page = {};
  const get = selector => page[selector] ??= new Element();
  const form = get('#mu-form');
  form.dataset.halls = JSON.stringify(['Any', 'John Jay', "JJ's", 'Ferris']);
  form.dataset.methods = JSON.stringify(['Any', 'Cash', 'Venmo']);
  const fields = form.elements = [];
  for (const key of ['hall', 'time', 'payment']) fields.push(fields[key] = new Element());
  get('#market-hall').value = 'Ferris';
  get('#market-payment').value = 'Venmo';
  const card = new Element();
  Object.assign(card.dataset, {date: '2026-12-13', start: '13:00', end: '21:00',
    halls: 'Any', payment: 'Any', price: '9.50'});
  const button = type => ({closest: () => card, dataset: {listingId: '31', listingType: type}});
  const state = {time: '2026-12-13T23:59:30Z', meetups: [], writes: [], fields, get,
    card: card.dataset, dialog: get('#meetup-dialog'),
    submit: () => form.submit({preventDefault() {}}),
    find: label => get('#mu-active').find(label)};
  class Clock extends Intl.DateTimeFormat {
    formatToParts() { return super.formatToParts(new Date(state.time)); }
  }
  const window = {};
  runInNewContext(script, {
    window, document: {querySelector: get, createElement: () => new Element(),
      querySelectorAll: () => [button('seller')], addEventListener() {}, dispatchEvent() {}},
    Intl: {DateTimeFormat: Clock, NumberFormat: Intl.NumberFormat},
    Option: Element, CustomEvent: class {}, location: {pathname: '/', search: '?type=seller'}, confirm: () => true,
    AbortController, setTimeout, clearTimeout, setInterval(fn) { state.poll = fn; },
    async fetch(url, options) {
      if (!options.method) {
        const snapshot = state.meetups;
        if (state.waitRead) await state.waitRead;
        return {ok: true, json: () => ({success: true, meetups: snapshot})};
      }
      const body = JSON.parse(options.body);
      state.writes.push({url, body});
      if (state.fail) return {ok: false, status: 409, json: () => ({error: 'Unavailable'})};
      if (state.waitWrite) await state.waitWrite;
      const meetup = state.result || {...body, id: 77, status: 'pending', is_owner: false};
      state.meetups = [meetup];
      return {ok: true, json: () => ({success: true, meetup, notification_sent: true})};
    }
  });
  state.open = (type = 'seller') => window.proposeMeetup(button(type));
  await flush();
  return state;
}

test('the NYC evening date and selected filters survive one submission despite two taps', async () => {
  const ui = await fixture();
  ui.open();
  assert.equal(ui.fields.time.min, '18:59');
  assert.equal(ui.fields.time.max, '20:59');
  let release;
  ui.waitWrite = new Promise(resolve => { release = resolve; });
  ui.submit();
  ui.submit();
  assert.equal(ui.fields.hall.disabled, true);
  assert.deepEqual(ui.writes, [{url: '/api/meetups', body: {listing_id: 31, listing_type: 'seller',
    payment: 'Venmo', price: 9.5, date: '2026-12-13', time: '19:10', hall: 'Ferris'}}]);
  release();
  await flush();
  assert(ui.find('Withdraw'));
  assert(!ui.find('Accept'));
  ui.open();
  assert(!ui.dialog.open);
  ui.open('buyer');
  assert(ui.dialog.open, 'a separate buyer listing can share a seller ID');
});

test('free swipe, single minute remaining, server rejection and local expiry', async () => {
  const ui = await fixture();
  Object.assign(ui.card, {halls: "JJ's", payment: 'None', price: '0', end: '19:00'});
  ui.open('buyer');
  assert.equal(ui.fields.time.value, '18:59');
  assert.equal(ui.fields.hall.value, "JJ's");
  assert(ui.fields.payment.disabled);
  ui.fail = true;
  ui.submit();
  await flush();
  assert.equal(ui.writes[0].body.payment, 'None');
  assert(ui.dialog.open);
  assert.equal(ui.get('#mu-error').textContent, 'Unavailable');
  assert(ui.fields.payment.disabled);
  ui.dialog.close();
  ui.time = '2026-12-14T00:00:30Z';
  ui.open('buyer');
  assert(!ui.dialog.open);
  ui.card.date = '2026-12-14';
  ui.open('buyer');
  assert.equal(ui.fields.time.value, '13:00');
});

test('a stale read cannot undo acceptance, and cancellation removes the contact', async () => {
  const ui = await fixture();
  const pending = {id: 77, listing_id: 31, listing_type: 'seller', date: ui.card.date,
    hall: 'Ferris', price: 9.50, payment: 'Venmo', time: '19:10', status: 'pending', is_owner: true};
  ui.meetups = [pending];
  await ui.poll();
  assert(ui.find('Pass'));
  assert(!ui.find('Withdraw'));
  assert(!ui.find('test@school.example'));
  let release;
  ui.waitRead = new Promise(resolve => { release = resolve; });
  const old = ui.poll();
  ui.waitRead = null;
  ui.result = {...pending, status: 'accepted', contact_email: 'test@school.example', can_check_in: true};
  await ui.find('Accept').onclick();
  await flush();
  release();
  await old;
  assert(ui.find('test@school.example'));
  assert.equal(ui.card.reserved, 'true');
  ui.result = {...ui.result, arrived: true};
  await ui.find('I’m here').onclick();
  await flush();
  assert(!ui.find('I’m here'));
  ui.result = {...ui.result, completed: true};
  await ui.find('Mark complete').onclick();
  await flush();
  assert(!ui.find('Mark complete'));
  ui.result = {...pending, status: 'canceled'};
  await ui.find('Cancel meetup').onclick();
  await flush();
  assert(!ui.find('test@school.example'));
  assert.equal(ui.card.reserved, 'true', 'a partly completed swipe must not reappear');
  assert.equal(ui.get('#mu-status').find('Refresh available listings').href, '/?type=seller');
  assert.deepEqual(ui.writes.map(r => r.url), ['accept', 'arrive', 'complete', 'cancel']
    .map(action => '/api/meetups/77/' + action));
});

test('an expiry or empty history cannot restore inventory without a fresh listings response', async () => {
  const ui = await fixture();
  const accepted = {id: 91, listing_id: 31, listing_type: 'seller', date: ui.card.date,
    hall: 'Ferris', price: 9.50, payment: 'Venmo', time: '19:10', status: 'accepted', is_owner: false};
  ui.meetups = [accepted];
  await ui.poll();
  assert.equal(ui.card.reserved, 'true');
  ui.meetups = [{...accepted, status: 'expired'}];
  await ui.poll();
  assert.equal(ui.card.reserved, 'true');
  ui.meetups = [];
  await ui.poll();
  assert.equal(ui.card.reserved, 'true');
});

test('a cancellation on another device offers a refresh without assuming new availability', async () => {
  const ui = await fixture();
  const accepted = {id: 92, listing_id: 31, listing_type: 'seller', date: ui.card.date,
    hall: 'Ferris', price: 9.50, payment: 'Venmo', time: '19:10', status: 'accepted', is_owner: true};
  ui.meetups = [accepted];
  await ui.poll();
  ui.meetups = [{...accepted, status: 'canceled'}];
  await ui.poll();
  assert.equal(ui.card.reserved, 'true');
  assert.equal(ui.get('#mu-status').find('Refresh available listings').href, '/?type=seller');
  assert(!ui.find('Cancel meetup'));
});
