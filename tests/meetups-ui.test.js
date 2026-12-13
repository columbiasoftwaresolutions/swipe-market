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
  constructor(text, value) { this.textContent = text; this.value = value; }
  setAttribute(key, value) { this[key] = value; }
  dataset = {};
  children = [];
  classList = {toggle() {}, contains() { return false; }};
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(event, handler) { this[event] = handler; }
  elementsBySelector = {};
  querySelector(key) { return this.elementsBySelector[key] ??= new Element(); }
  querySelectorAll() { return []; }
  contains() { return false; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  focus() { this.focused = true; }
  scrollIntoView() {}
  find(label) {
    if (this.textContent === label) return this;
    for (const child of this.children) {
      const match = child.find?.(label);
      if (match) return match;
    }
  }
}

async function fixture(sandbox = false) {
  const page = {};
  const get = selector => page[selector] ??= new Element();
  const form = get('#mu-form');
  if (sandbox) form.dataset.sandbox = '1';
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
    wallet: sandbox ? {available_cents: 2500, held_cents: 0, earned_cents: 0} : null, messages: [],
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
    Option: Element, CustomEvent: class {}, location: {pathname: '/', search: '?type=seller'},
    AbortController, setTimeout, clearTimeout, setInterval(fn) { state.poll = fn; },
    async fetch(url, options) {
      if (!options.method) {
        const snapshot = state.meetups;
        if (state.waitRead) await state.waitRead;
        if (state.signedOut) return {ok: false, status: 401};
        return {ok: true, json: () => ({success: true, meetups: snapshot, wallet: state.wallet,
          messages: state.messages, delivery: state.delivery, delivery_due: state.deliveryDue})};
      }
      const body = JSON.parse(options.body);
      state.writes.push({url, body});
      if (state.fail) return {ok: false, status: 409, json: () => ({error: 'Unavailable'})};
      if (state.waitWrite) await state.waitWrite;
      if (url === '/api/meetups/delivery') {
        state.delivery = {...state.delivery, ...body};
        return {ok: true, json: () => ({success: true, delivery: state.delivery})};
      }
      if (url === '/api/meetups/delivery/check') {
        if (state.checkFailure) throw new Error('offline');
        return {ok: true};
      }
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

function demoMeeting(values) {
  return {id: 88, listing_type: 'seller', listing_id: 31, date: '2026-12-13', hall: 'Ferris',
    price: 9.5, payment: 'Test hold', time: '19:10', is_owner: false, status: 'accepted',
    hold: {amount_cents: 950, state: 'held'}, can_report: true, can_check_in: true, ...values};
}

test('only the buyer authorizes exact test cents, for either listing direction', async () => {
  for (const listing_type of ['seller', 'buyer']) {
    const ui = await fixture(true);
    const buyer = listing_type === 'seller';
    ui.card.payment = undefined;
    ui.open(listing_type);
    assert.equal(ui.get('#mu-pay').hidden, true);
    assert.equal(ui.fields.payment.disabled, true);
    assert.equal(ui.get('#mu-propose').textContent, buyer ? 'Propose & authorize $9.50' : 'Propose meetup');
    assert.match(ui.get('#mu-terms').textContent, /Test money only/);
    ui.result = demoMeeting({status: 'pending', listing_type, hold: {amount_cents: 950, state: 'pending'}});
    ui.submit();
    await flush();
    const request = ui.writes[0].body;
    assert.equal(request.payment, 'Test hold');
    assert.equal(request.authorize_cents, buyer ? 950 : undefined);
    ui.meetups = [{...ui.result, is_owner: true}];
    await ui.poll();
    ui.result = demoMeeting({listing_type, is_owner: true});
    await ui.find(buyer ? 'Accept' : 'Accept & hold $9.50').onclick();
    await flush();
    assert.deepEqual(ui.writes[1], {url: '/api/meetups/88/accept', body: buyer ? {} : {authorize_cents: 950}});
    assert(ui.find(buyer ? '$9.50 held in the buyer’s test wallet.' : '$9.50 held in your test wallet.'));
    assert(!ui.find('Mark complete'));
    await ui.find('I’m here').onclick();
    assert.deepEqual(ui.writes[2].body, {});
  }
});

test('changing from a paid proposal to a free one removes test authorization', async () => {
  const ui = await fixture(true);
  ui.open();
  ui.dialog.close();
  ui.card.price = '0';
  ui.open();
  assert.equal(ui.get('#mu-propose').textContent, 'Propose meetup');
  ui.submit();
  await flush();
  assert.equal(ui.writes[0].body.payment, 'None');
  assert(!('authorize_cents' in ui.writes[0].body));
});

test('test contacts stay hidden and neither participant is prompted to pay out of pocket', async () => {
  for (const buyer of [true, false]) {
    const ui = await fixture(true);
    const m = demoMeeting({is_owner: !buyer, contact_email: 'other@school.example',
      arrived: true, other_arrived: true});
    ui.meetups = [m];
    await ui.poll();
    assert(!ui.find('other@school.example'));
    ui.find('Mark complete').onclick();
    assert(ui.find(buyer ? 'Did you get in?' : 'Did you swipe them in?'));
    ui.find('Go back').onclick();
    ui.find('Report a problem').onclick();
    assert(ui.find(buyer ? 'I didn’t get in' : 'I swiped them in but they didn’t confirm'));
    ui.find('Go back').onclick();
    ui.result = {...m, completed: true};
    ui.find('Mark complete').onclick();
    await ui.find('Confirm swipe').onclick();
    await flush();
    assert(ui.find(buyer ? '$9.50 held in your test wallet.' : '$9.50 held in the buyer’s test wallet.'));
    ui.meetups = [{...m, completed: true, other_completed: true, status: 'completed',
      hold: {amount_cents: 950, state: 'released'}}];
    await ui.poll();
    assert(ui.get('#mu-history').open);
    assert(ui.get('#mu-history').querySelector('ul').find(buyer
      ? '$9.50 released to the seller’s test wallet.' : '$9.50 released to your test wallet.'));
  }
});

test('no-shows refund and missing confirmation freezes test credit until review', async () => {
  const ui = await fixture(true);
  ui.meetups = [demoMeeting({})];
  await ui.poll();
  const expired = {status: 'expired', can_check_in: false};
  ui.meetups = [demoMeeting({...expired, hold: {amount_cents: 950, state: 'refunded', reason: 'no_show'}})];
  await ui.poll();
  const history = ui.get('#mu-history').querySelector('ul');
  assert(ui.get('#mu-history').open);
  assert(history.find('Check-in window closed. $9.50 refunded to your test wallet.'));
  assert(!history.find('Report a problem'));
  ui.meetups = [demoMeeting({...expired, hold: {amount_cents: 950, state: 'disputed', reason: 'unconfirmed'}})];
  await ui.poll();
  assert(ui.find('Missing confirmation. $9.50 in test funds frozen for review.'));
  assert(ui.find('Report a problem'));
  assert(!ui.find('Mark complete'));
  ui.get('#mu-history').open = false;
  ui.meetups = [demoMeeting({flagged: true, hold: {amount_cents: 950, state: 'released', reason: 'review'}})];
  await ui.poll();
  assert(ui.get('#mu-history').open);
  assert(history.find('Review complete · Ferris entrance'));
  assert(!history.find('Report a problem'));
  assert(!ui.find('Report a problem'));
});

test('test wallet and message previews refresh independently, then clear on sign out', async () => {
  const ui = await fixture(true);
  const wallet = ui.get('#mu-wallet');
  const messages = ui.get('#mu-messages');
  assert.equal(ui.get('#my-meetups').hidden, false);
  assert(wallet.find('$25.00 available'));
  assert(wallet.find('$0.00 held'));
  ui.messages = [{id: '88', subject: '[Test] Check in', sms: 'Test SMS', email: '<b>Test email</b>'}];
  ui.wallet = {available_cents: 1550, held_cents: 950, earned_cents: 0};
  await ui.poll();
  assert(wallet.find('$15.50 available'));
  assert(wallet.find('$9.50 held'));
  assert(messages.find('Test SMS'));
  assert(messages.find('<b>Test email</b>'));
  ui.messages = [{id: '88', subject: '[Test] Update', sms: 'New SMS', email: 'New email'}];
  await ui.poll();
  assert(!messages.find('Test SMS'));
  assert(messages.find('New email'));
  ui.signedOut = true;
  await ui.poll();
  assert(ui.get('#mu-sandbox').hidden);
  assert.equal(wallet.children.length, 0);
  assert.equal(messages.children.length, 0);
});

test('delivery requires server eligibility and an explicit choice for each channel', async () => {
  const ui = await fixture(true);
  const group = ui.get('#mu-delivery');
  const sms = ui.get('#mu-sms');
  const email = ui.get('#mu-email');
  const save = ui.get('#mu-save-delivery');
  const stop = ui.get('#mu-stop-delivery');
  assert(group.hidden && group.disabled);
  assert.match(ui.get('#mu-preview-note').textContent, /Nothing is sent/);
  ui.delivery = {phone_suffix: '1234', sms: false, email: false};
  await ui.poll();
  assert(!group.hidden && !group.disabled);
  assert.equal(ui.get('#mu-suffix').textContent, '1234');
  assert.equal(sms.checked, false);
  assert.equal(email.checked, false);
  assert(save.disabled && stop.hidden);
  assert.match(ui.get('#mu-preview-note').textContent, /real messages/);
  sms.checked = true;
  sms.onchange();
  ui.messages = [{subject: 'Update', email: 'Example', sms: 'Example'}];
  await ui.poll();
  assert(sms.checked && !email.checked);
  assert(!save.disabled);
  assert.deepEqual(ui.writes, []);
  let release;
  ui.waitWrite = new Promise(resolve => { release = resolve; });
  const first = save.onclick();
  save.onclick();
  assert(group.disabled);
  release();
  await first;
  assert(!group.disabled && !stop.hidden);
  sms.checked = false;
  email.checked = true;
  email.onchange();
  await save.onclick();
  await stop.onclick();
  assert.deepEqual(ui.writes, [
    {url: '/api/meetups/delivery', body: {sms: true, email: false}},
    {url: '/api/meetups/delivery', body: {sms: false, email: true}},
    {url: '/api/meetups/delivery', body: {sms: false, email: false}}
  ]);
  assert(stop.hidden && save.disabled && !sms.checked && !email.checked);
  assert.match(ui.get('#mu-delivery-status').textContent, /updates are off/);
});

test('delivery failures, malformed settings and lost authorization do not claim success or expose numbers', async () => {
  const ui = await fixture(true);
  const group = ui.get('#mu-delivery');
  const suffix = ui.get('#mu-suffix');
  const sms = ui.get('#mu-sms');
  for (const data of [{phone_suffix: '1234567890', sms: false, email: true},
                       {phone_suffix: '0123', sms: 'true', email: false}, null]) {
    ui.delivery = data;
    await ui.poll();
    assert(group.hidden && group.disabled);
    assert.equal(suffix.textContent, '');
  }
  ui.delivery = {phone_suffix: '0123', sms: true, email: false};
  await ui.poll();
  assert(sms.checked);
  ui.fail = true;
  await ui.get('#mu-stop-delivery').onclick();
  assert.match(ui.get('#mu-delivery-status').textContent, /Couldn’t confirm/);
  assert(sms.checked);
  ui.delivery = undefined;
  await ui.poll();
  assert(group.hidden && group.disabled);
  assert(!sms.checked && !ui.get('#mu-email').checked);
  assert.equal(suffix.textContent, '');
  ui.delivery = {phone_suffix: '4567', sms: true, email: true};
  await ui.poll();
  assert.equal(suffix.textContent, '4567');
  ui.signedOut = true;
  await ui.poll();
  assert(group.hidden && group.disabled);
  assert.equal(suffix.textContent, '');
});

for (const channel of ['email', 'sms']) {
  test(channel + '-only delivery hides unavailable choices and never authorizes them', async () => {
    const ui = await fixture(true);
    const other = channel === 'email' ? 'sms' : 'email';
    const enabled = ui.get('#mu-' + channel);
    const disabled = ui.get('#mu-' + other);
    const save = ui.get('#mu-save-delivery');
    ui.delivery = {phone_suffix: channel === 'sms' ? '0123' : null, sms: false, email: false,
      sms_available: channel === 'sms', email_available: channel === 'email'};
    ui.messages = [{subject: 'Test', email: 'Email preview', sms: 'SMS preview'}];
    await ui.poll();
    assert(!ui.get('#mu-delivery').hidden);
    assert(!ui.get('#mu-' + channel + '-choice').hidden);
    assert(ui.get('#mu-' + other + '-choice').hidden);
    assert(!enabled.disabled && !enabled.checked);
    assert(disabled.disabled && !disabled.checked);
    assert.equal(ui.get('#mu-text-terms').hidden, channel !== 'sms');
    assert.equal(ui.get('#mu-suffix').textContent, channel === 'sms' ? '0123' : '');
    assert.equal(!!ui.get('#mu-messages').find('SMS preview'), channel === 'sms');
    assert.equal(!!ui.get('#mu-messages').find('Email preview'), channel === 'email');
    disabled.checked = true;
    disabled.onchange();
    assert(save.disabled && !disabled.checked);
    enabled.checked = true;
    enabled.onchange();
    disabled.checked = true;  // Even a stale form cannot submit a disabled channel as enabled.
    await save.onclick();
    await ui.get('#mu-stop-delivery').onclick();
    assert.deepEqual(ui.writes, [
      {url: '/api/meetups/delivery', body: {[channel]: true, [other]: false}},
      {url: '/api/meetups/delivery', body: {sms: false, email: false}}
    ]);
    ui.delivery = {...ui.delivery, [other]: true};
    ui.deliveryDue = true;
    await ui.poll();
    assert(!disabled.checked && disabled.disabled);
    assert.equal(ui.writes.length, 2);
    ui.delivery = {...ui.delivery, sms_available: false, email_available: false};
    await ui.poll();
    assert(ui.get('#mu-delivery').hidden);
  });
}

test('only an opted-in tester with a due timeout asks the server to check once per response', async () => {
  const ui = await fixture(true);
  ui.deliveryDue = true;
  await ui.poll();
  ui.delivery = {phone_suffix: '0123', sms: false, email: false};
  await ui.poll();
  ui.delivery = {...ui.delivery, email: true};
  for (const flag of [false, 'true', 1, null, undefined]) {
    ui.deliveryDue = flag;
    await ui.poll();
  }
  assert.deepEqual(ui.writes, []);
  ui.deliveryDue = true;
  ui.checkFailure = true;
  await ui.poll();
  await flush();
  const check = {url: '/api/meetups/delivery/check', body: {}};
  assert.deepEqual(ui.writes, [check]);
  assert(!ui.get('#mu-status').textContent);
  ui.checkFailure = false;
  ui.delivery = {...ui.delivery, email: false, sms: true};
  await ui.poll();
  assert.deepEqual(ui.writes, [check, check]);
  const outside = await fixture();
  outside.delivery = ui.delivery;
  outside.deliveryDue = true;
  await outside.poll();
  assert.deepEqual(outside.writes, []);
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
    hall: 'Ferris', price: 0, payment: 'None', time: '19:10', status: 'pending', is_owner: true};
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
  await ui.find('Confirm swipe').onclick();
  await flush();
  assert(!ui.find('Mark complete'));
  ui.result = {...pending, status: 'canceled'};
  await ui.find('Cancel meetup').onclick();
  await ui.find('Yes, cancel meetup').onclick();
  await flush();
  assert(!ui.find('test@school.example'));
  assert.equal(ui.card.reserved, 'true', 'a partly completed swipe must not reappear');
  assert.equal(ui.get('#mu-status').find('Refresh available listings').href, '/?type=seller');
  assert.deepEqual(ui.writes.map(r => r.url), ['accept', 'arrive', 'complete', 'cancel']
    .map(action => '/api/meetups/77/' + action));
});

test('in-page completion needs an explicit second step and shows both outcomes without browser prompts', async () => {
  const ui = await fixture();
  const meeting = {id: 77, listing_id: 31, listing_type: 'seller', date: ui.card.date, hall: 'Ferris',
    price: 0, payment: 'None', time: '19:10', status: 'accepted', is_owner: false, can_check_in: true};
  ui.meetups = [meeting];
  await ui.poll();
  ui.find('Mark complete').onclick();
  assert(ui.find('Go back').focused);
  ui.find('Go back').onclick();
  assert.equal(ui.writes.length, 0);
  assert(ui.find('Mark complete').focused);
  ui.find('Mark complete').onclick();
  ui.result = {...meeting, completed: true};
  let release;
  ui.waitWrite = new Promise(r => { release = r; });
  const yes = ui.find('Confirm swipe');
  const first = yes.onclick();
  yes.onclick();
  assert.equal(ui.writes.length, 1);
  release();
  await first;
  await flush();
  assert(ui.find('You confirmed this swipe. It counts once both students confirm.'));
  assert(!ui.find('Mark complete'));
  ui.meetups = [{...ui.result, status: 'completed', other_completed: true}];
  await ui.poll();
  assert.equal(ui.get('#mu-status').textContent, 'Swipe complete. Both students confirmed.');
  assert(ui.get('#mu-history').open);
  assert(!ui.find('Cancel meetup'));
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

test('paid swipes need both check-ins, explicit role-specific confirmations and no early contact', async () => {
  for (const listing_type of ['buyer', 'seller']) {
    for (const is_owner of [true, false]) {
      const ui = await fixture();
      const m = {id: 101, listing_id: 31, listing_type, is_owner, date: ui.card.date,
        hall: 'Ferris', price: 7, payment: 'Cash', time: '19:10', status: 'accepted',
        contact_email: 'sample@school.example', can_check_in: true, can_report: true};
      ui.meetups = [m];
      await ui.poll();
      assert(!ui.find('sample@school.example'));
      assert(!ui.find('Mark complete'));
      ui.result = {...m, arrived: true};
      await ui.find('I’m here').onclick();
      await flush();
      assert(!ui.find('Cancel meetup'));
      assert(!ui.find('Mark complete'));
      assert(!ui.find('sample@school.example'));
      ui.meetups = [{...ui.result, other_arrived: true}];
      await ui.poll();
      assert(ui.find('sample@school.example'));
      ui.find('Mark complete').onclick();
      const buyer = is_owner === (listing_type === 'buyer');
      assert(ui.find(buyer ? 'Did you get in and pay $7.00?' : 'Did you swipe them in and receive $7.00?'));
      ui.find('Go back').onclick();
      ui.find('Report a problem').onclick();
      assert(!ui.find('They didn’t show up'));
      assert(ui.find(buyer ? 'I paid but didn’t get in' : 'I swiped them in but wasn’t paid'));
      assert(!ui.find(buyer ? 'I swiped them in but wasn’t paid' : 'I paid but didn’t get in'));
      assert(ui.find('Save report').disabled);
      const input = ui.find('Choose a reason');
      assert(input);
      ui.find('Go back').onclick();
      assert.equal(ui.writes.length, 1);
      ui.meetups = [{...m, flagged: true, can_report: false, my_issue: 'no_exchange'}];
      await ui.poll();
      assert(!ui.find('Mark complete'));
      assert(!ui.find('I’m here'));
      assert(!ui.find('Cancel meetup'));
      assert(!ui.find('sample@school.example'));
      assert(!ui.find('Report a problem'));
    }
  }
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
