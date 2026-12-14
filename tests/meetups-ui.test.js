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
  append(...children) {
    for (const child of children) if (child instanceof Element) child.parent = this;
    this.children.push(...children);
  }
  replaceChildren(...children) { this.children = []; this.append(...children); }
  remove() { this.parent.children = this.parent.children.filter(child => child !== this); }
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
    if (this.textContent === label || this['aria-label'] === label) return this;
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
  const button = type => ({closest: () => card, textContent: type === 'seller' ? 'Request swipe' : 'Offer swipe',
    dataset: {listingId: '31', listingType: type}});
  const contact = button('seller');
  const state = {time: '2026-12-13T23:59:30Z', meetups: [], writes: [], fields, get,
    card: card.dataset, contact, dialog: get('#meetup-dialog'),
    messages: sandbox ? [] : undefined,
    submit: () => form.submit({preventDefault() {}}),
    find: label => get('#mu-active').find(label)};
  class Clock extends Intl.DateTimeFormat {
    formatToParts(instant = new Date(state.time)) { return super.formatToParts(instant); }
  }
  const window = {};
  runInNewContext(script, {
    window, document: {querySelector: get, createElement: () => new Element(),
      get hidden() { return !!state.hidden; },
      querySelectorAll: () => [contact], addEventListener(key, fn) { state[key] = fn; }, dispatchEvent() {}},
    sessionStorage: {setItem(key, value) { state.stored = {key, value: JSON.parse(value)}; }},
    Intl: {DateTimeFormat: Clock, NumberFormat: Intl.NumberFormat},
    Option: Element, CustomEvent: class {}, location: {pathname: '/', search: '?type=seller'},
    AbortController, setTimeout, clearTimeout, setInterval(fn) { state.poll = fn; },
    async fetch(url, options) {
      if (!options.method) {
        const snapshot = state.meetups;
        if (state.waitRead) await state.waitRead;
        if (state.offline) throw new Error('Offline');
        if (state.signedOut) return {ok: false, status: 401};
        return {ok: true, json: () => ({success: true, meetups: snapshot,
          venmo_profile: state.profile,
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
      if (url === '/api/meetups/reply') {
        return {ok: true, json: () => ({success: true, ...state.reply})};
      }
      if (url.endsWith('/review')) return {ok: true, json: () => ({success: true, meetup: state.result})};
      if (url === '/api/meetups/venmo') {
        state.profile = {username: null, revision: state.profile.revision + 1};
        return {ok: true, json: () => ({success: true, venmo_profile: state.profile})};
      }
      if (url.endsWith('/availability')) return {ok: true, json: () => ({success: true, listing: state.listing})};
      if (url.endsWith('/block')) {
        state.meetups = [];
        state.messages = [];
        return {ok: true, json: () => ({success: true})};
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
    price: 9.5, payment: 'Venmo', time: '19:10', is_owner: false, status: 'accepted',
    can_report: true, can_check_in: true, ...values};
}

test('paid proposals use a listed in-person method in both listing directions', async () => {
  for (const listing_type of ['seller', 'buyer']) {
    const ui = await fixture(true);
    const payment = listing_type === 'buyer' ? 'Cash' : 'Venmo';
    ui.card.payment = payment;
    ui.open(listing_type);
    assert.equal(ui.get('#mu-pay').hidden, false);
    assert.equal(ui.fields.payment.disabled, false);
    assert.equal(ui.fields.payment.value, payment);
    assert.match(ui.get('#mu-terms').textContent, /Never pay in advance/);
    assert.match(ui.get('#mu-terms').textContent, /choose whether to share/);
    ui.result = demoMeeting({status: 'pending', listing_type, payment});
    ui.submit();
    await flush();
    assert.deepEqual(ui.writes[0].body, {listing_id: 31, listing_type,
      payment, price: 9.5, date: '2026-12-13', time: '19:10', hall: 'Ferris'});
    ui.meetups = [{...ui.result, is_owner: true}];
    await ui.poll();
    ui.result = demoMeeting({listing_type, is_owner: true, payment});
    await ui.find('Accept').onclick();
    await flush();
    assert.deepEqual(ui.writes[1], {url: '/api/meetups/88/accept', body: {}});
    assert(ui.find((listing_type === 'buyer' ? 'Get swiped in' : 'Swipe them in') + ' · $9.50 · ' + payment + ' in person'));
    assert(!ui.find('Mark complete'));
    ui.result = {...ui.result, arrived: true};
    await ui.find('I’m here').onclick();
    await flush();
    assert.deepEqual(ui.writes[2].body, {});
    assert(!ui.find('Mark complete'));
    assert(!ui.find('Cancel meetup'));
  }
});

test('an unavailable payment choice blocks paid proposals, while free proposals ignore it', async () => {
  const ui = await fixture(true);
  ui.open();
  ui.dialog.close();
  for (const value of [undefined, '', 'None', 'not a method']) {
    ui.card.payment = value;
    ui.open();
    assert(!ui.dialog.open);
    assert(!ui.writes.length);
  }
  ui.card.price = '0';
  ui.open();
  assert(ui.dialog.open);
  assert(ui.get('#mu-pay').hidden && ui.fields.payment.disabled);
  ui.submit();
  await flush();
  assert.deepEqual(ui.writes[0].body, {listing_id: 31, listing_type: 'seller',
    payment: 'None', price: 0, date: '2026-12-13', time: '19:10', hall: 'Ferris'});
});

test('staging requires payment and entry confirmation from both students without automatic contact sharing', async () => {
  for (const buyer of [true, false]) {
    const ui = await fixture(true);
    const m = demoMeeting({is_owner: !buyer, contact_email: 'other@school.example', venmo: {received: true},
      arrived: true, other_arrived: true});
    ui.meetups = [m];
    await ui.poll();
    assert(!ui.find('other@school.example'));
    ui.find('Mark complete').onclick();
    assert(ui.find(buyer ? 'Did you get in and pay $9.50?' : 'Did you swipe them in and receive $9.50?'));
    ui.find('Go back').onclick();
    ui.find('Report a problem').onclick();
    assert(ui.find(buyer ? 'I paid but didn’t get in' : 'I swiped them in but wasn’t paid'));
    ui.find('Go back').onclick();
    ui.result = {...m, completed: true};
    ui.find('Mark complete').onclick();
    await ui.find('Confirm swipe').onclick();
    await flush();
    assert(ui.find('You confirmed this swipe. It counts once both students confirm.'));
    assert(!ui.find('Mark complete'));
    ui.meetups = [{...m, completed: true, other_completed: true, status: 'completed', can_report: false}];
    await ui.poll();
    assert(ui.get('#mu-history').open);
    assert(ui.get('#mu-history').querySelector('ul').find('Completed · Ferris entrance · #88'));
  }
});

test('no-show reports require an eligible window and prevent further exchanges', async () => {
  const ui = await fixture(true);
  ui.meetups = [demoMeeting({can_report_no_show: true, arrived: true, sharing: sharingOff})];
  await ui.poll();
  ui.find('Report a problem').onclick();
  assert(ui.find('They didn’t show up'));
  assert(ui.find('Save report').disabled);
  const select = ui.find('Reason for reporting');
  select.value = 'no_show';
  select.onchange();
  ui.result = demoMeeting({flagged: true, my_issue: 'no_show', can_report: false, sharing: sharingOff});
  await ui.find('Save report').onclick();
  await flush();
  assert.deepEqual(ui.writes, [{url: '/api/meetups/88/report', body: {reason: 'no_show'}}]);
  assert(ui.find('Exchange paused · Ferris entrance · #88'));
  for (const action of ['Share email', 'Mark complete', 'I’m here', 'Report a problem']) assert(!ui.find(action));
  ui.meetups = [demoMeeting({status: 'expired', report_only: true, can_report_no_show: true})];
  await ui.poll();
  const history = ui.get('#mu-history').querySelector('ul');
  assert(history.find('Report a problem'));
  assert(!history.find('Mark complete'));
});

test('message previews refresh independently, then clear on sign out', async () => {
  const ui = await fixture(true);
  const messages = ui.get('#mu-messages');
  assert.equal(ui.get('#my-meetups').hidden, false);
  assert.equal(ui.get('#mu-sandbox').hidden, false);
  ui.messages = [{id: '88', subject: '[Test] Check in', sms: 'Test SMS', email: '<b>Test email</b>'}];
  await ui.poll();
  assert(messages.find('Test SMS'));
  assert(messages.find('<b>Test email</b>'));
  ui.messages = [{id: '88', subject: '[Test] Update', sms: 'New SMS', email: 'New email'}];
  await ui.poll();
  assert(!messages.find('Test SMS'));
  assert(messages.find('New email'));
  ui.signedOut = true;
  await ui.poll();
  assert(ui.get('#mu-sandbox').hidden);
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

const sampleDelivery = {simulated: true, phone_suffix: '0101', sms_available: true, email_available: true,
  email: false, sms: false, sms_replies: true, email_replies: true};
const sharingOff = {phone: false, email: false, phone_available: true};

test('a STOP in another session invalidates unsaved delivery choices and replaces the revision', async () => {
  const ui = await fixture(true);
  ui.delivery = {...sampleDelivery, sms: true, revision: 0};
  await ui.poll();
  const email = ui.get('#mu-email');
  const sms = ui.get('#mu-sms');
  const save = ui.get('#mu-save-delivery');
  email.checked = true;
  email.onchange();
  assert(!save.disabled);
  ui.delivery = {...sampleDelivery, revision: 1};
  await ui.poll();
  assert(!sms.checked && !email.checked && save.disabled);
  await save.onclick();
  assert(!ui.writes.length);
  email.checked = true;
  email.onchange();
  await save.onclick();
  assert.deepEqual(ui.writes, [
    {url: '/api/meetups/delivery', body: {sms: false, email: true, revision: 1}}
  ]);
});

test('simulated signup works without a meetup, requires a second reply and supports custom replies', async () => {
  const ui = await fixture(true);
  ui.delivery = sampleDelivery;
  await ui.poll();
  assert(!ui.get('#mu-reply').hidden);
  assert.match(ui.get('#mu-delivery-title').textContent, /Simulation/);
  assert(!ui.get('#mu-email').checked);
  assert(!ui.get('#mu-compose').children.length);
  const picker = ui.get('#mu-reply-channel');
  picker.value = 'email';
  picker.onchange();
  ui.reply = {reply: 'Reply YES T4AB2', commands: ['YES T4AB2']};
  await ui.get('#mu-start').onclick();
  assert(!ui.get('#mu-email').checked);
  assert.match(ui.get('#mu-response').textContent, /Email · Reply YES T4AB2/);
  ui.reply = {reply: 'Enabled.', commands: ['STATUS']};
  ui.delivery = {...sampleDelivery, email: true};
  await ui.get('#mu-suggestions').find('YES T4AB2').onclick();
  assert(ui.get('#mu-email').checked);
  assert(!ui.get('#mu-sms').checked);
  assert(!ui.get('#mu-suggestions').find('YES T4AB2'));
  ui.get('#mu-command').value = '   STATUS ';
  await ui.get('#mu-reply').submit({preventDefault() {}});
  assert.equal(ui.get('#mu-command').value, '');
  assert.equal(ui.get('#mu-reply-channel').value, 'email');
  ui.delivery = sampleDelivery;
  ui.reply = {reply: 'Email stopped.'};
  await ui.get('#mu-stop').onclick();
  assert(!ui.get('#mu-email').checked);
  assert.deepEqual(ui.writes, ['START', 'YES T4AB2', 'STATUS', 'STOP'].map(command =>
    ({url: '/api/meetups/reply', body: {channel: 'email', command}})));
});

test('quick replies keep channel and action codes together, suppress double taps and clear stale confirmations', async () => {
  const ui = await fixture(true);
  ui.delivery = {...sampleDelivery, sms: true, email: true};
  ui.meetups = [demoMeeting({sharing: sharingOff})];
  ui.messages = [{subject: 'Meetup accepted', sms: 'Text', email: 'Email',
    commands: {sms: ['SHARE PHONE A1234'], email: ['SHARE EMAIL E5678', 'STOP\nSTART', null]}}];
  await ui.poll();
  const messages = ui.get('#mu-messages');
  assert(!messages.find('STOP\nSTART'));
  const action = messages.find('SHARE EMAIL E5678');
  ui.reply = {confirmation_for: 88, reply: 'Share your email?', commands: ['CONFIRM T4AB2']};
  let release;
  ui.waitWrite = new Promise(resolve => { release = resolve; });
  const first = action.onclick();
  action.onclick();
  release();
  await first;
  assert.equal(ui.get('#mu-reply-channel').value, 'email');
  assert(ui.get('#mu-suggestions').find('CONFIRM T4AB2'));
  assert.deepEqual(ui.writes, [{url: '/api/meetups/reply', body: {channel: 'email', command: 'SHARE EMAIL E5678'}}]);
  ui.reply = {reply: 'Shared', commands: []};
  ui.meetups = [demoMeeting({sharing: {...sharingOff, email: true}})];
  await ui.get('#mu-suggestions').find('CONFIRM T4AB2').onclick();
  assert(ui.find('Stop sharing'));
  assert.equal(ui.writes[1].body.command, 'CONFIRM T4AB2');
  assert.equal(ui.writes[1].body.channel, 'email');
  ui.reply = {reply: 'Your match shared contact details.', commands: ['HIDE A1234']};
  await messages.find('SHARE PHONE A1234').onclick();
  assert.equal(ui.writes[2].body.channel, 'sms');
  ui.messages = [];
  ui.meetups = [];
  await ui.poll();
  assert(!ui.get('#mu-response').textContent);
  assert(!ui.get('#mu-suggestions').children.length);
  assert(!ui.get('#mu-messages').children.length);
  ui.reply = {confirmation_for: 88, reply: 'Confirm entry?', commands: ['CONFIRM STALE']};
  ui.get('#mu-command').value = 'DONE STALE';
  await ui.get('#mu-reply').submit({preventDefault() {}});
  assert.match(ui.get('#mu-response').textContent, /no longer available/);
  assert(!ui.get('#mu-suggestions').children.length);
});

test('a contact revoked during a simulated reply cannot reappear with an old action code', async () => {
  const ui = await fixture(true);
  ui.delivery = {...sampleDelivery, sms: true};
  ui.meetups = [demoMeeting({sharing: sharingOff})];
  ui.messages = [{meeting_id: 88, subject: 'Accepted', sms: 'Updated meetup', email: 'Email',
    commands: {sms: ['HERE FRESH']}}];
  ui.reply = {meeting_id: 88, reply: 'Shared contact user@example.edu', commands: ['HERE STALE']};
  await ui.poll();
  await ui.get('#mu-check').onclick();
  assert.equal(ui.get('#mu-response').textContent, 'Text · Updated meetup');
  assert(ui.get('#mu-suggestions').find('HERE FRESH'));
  assert(!ui.get('#mu-suggestions').find('HERE STALE'));
  ui.messages = [];
  await ui.get('#mu-check').onclick();
  assert.match(ui.get('#mu-response').textContent, /no longer in your previews/);
  assert(!ui.get('#mu-suggestions').children.length);
});

test('real enrollment composers require trusted destinations and never simulate actions or send automatically', async () => {
  const ui = await fixture(true);
  const real = {...sampleDelivery, simulated: false, email_to: 'inbox+test@example.edu', sms_to: '+12025550123'};
  ui.delivery = real;
  ui.messages = [{subject: 'Request', sms: 'Text', email: 'Email', commands: {sms: ['PASS X123']}}];
  await ui.poll();
  const composer = ui.get('#mu-compose');
  assert.equal(composer.find('Text START').href, 'sms:+12025550123?body=START');
  assert.equal(composer.find('Email START').href, 'mailto:inbox%2Btest@example.edu?subject=Swipe%20Market&body=START');
  assert(ui.get('#mu-reply').hidden);
  assert(!ui.get('#mu-messages').find('PASS X123'));
  await ui.get('#mu-start').onclick();
  for (const overrides of [{email_replies: false, sms_replies: false},
    {sms_to: '+12025550123?body=STOP', email_to: 'inbox@test.edu?bcc=other@test.edu'},
    {sms_to: 'javascript:alert(1)', email_to: 'inbox@test.edu\nBcc: student@test.edu'}]) {
    ui.delivery = {...real, ...overrides};
    await ui.poll();
    assert(!composer.children.length);
  }
  assert.deepEqual(ui.writes, []);
});

test('contact sharing stays opt-in per meetup, includes explicit confirmation and stops independently of subscriptions', async () => {
  const ui = await fixture(true);
  ui.delivery = {...sampleDelivery, sms: true};
  ui.open();
  ui.dialog.close();
  ui.card.price = '0';
  ui.open();
  assert.match(ui.get('#mu-terms').textContent, /choose whether to share/);
  ui.dialog.close();
  const m = demoMeeting({sharing: sharingOff, price: 0, contact_email: 'user@school.edu',
    contact_phone: '+12025550123'});
  ui.meetups = [m];
  await ui.poll();
  assert(!ui.find('user@school.edu').href && !ui.find('+12025550123').href);
  ui.find('Share email').onclick();
  assert(ui.find('Confirm sharing'));
  ui.find('Go back').onclick();
  assert.deepEqual(ui.writes, []);
  ui.find('Share phone').onclick();
  ui.result = {...m, sharing: {...sharingOff, phone: true}};
  await ui.find('Confirm sharing').onclick();
  await flush();
  assert(!ui.find('Share phone'));
  ui.find('Share email').onclick();
  ui.result = {...m, sharing: {...sharingOff, email: true, phone: true}};
  await ui.find('Confirm sharing').onclick();
  await flush();
  assert(ui.find('Sharing your email and phone'));
  ui.result = m;
  await ui.find('Stop sharing').onclick();
  await flush();
  assert(ui.get('#mu-sms').checked);
  assert.deepEqual(ui.writes, [
    {url: '/api/meetups/88/share', body: {phone: true, email: false}},
    {url: '/api/meetups/88/share', body: {phone: true, email: true}},
    {url: '/api/meetups/88/share', body: {phone: false, email: false}}
  ]);
  assert(ui.find('user@school.edu'), 'the other student controls their own contact');
});

test('sharing and revocation send the exact server revision, including zero', async () => {
  const ui = await fixture(true);
  ui.delivery = sampleDelivery;
  const m = demoMeeting({sharing: {...sharingOff, revision: 0}});
  ui.meetups = [m];
  await ui.poll();
  ui.find('Share email').onclick();
  ui.result = {...m, sharing: {...sharingOff, email: true, revision: 2}};
  await ui.find('Confirm sharing').onclick();
  await flush();
  ui.result = {...m, sharing: {...sharingOff, revision: 3}};
  await ui.find('Stop sharing').onclick();
  assert.deepEqual(ui.writes, [
    {url: '/api/meetups/88/share', body: {phone: false, email: true, revision: 0}},
    {url: '/api/meetups/88/share', body: {phone: false, email: false, revision: 2}}
  ]);
});

test('verified contact links only appear on a currently accepted and unrestricted meetup', async () => {
  const ui = await fixture(true);
  ui.delivery = {...sampleDelivery, simulated: false};
  const m = demoMeeting({contact_email: 'user+test@school.edu', contact_phone: '+12025550123',
    sharing: {...sharingOff, phone_available: false}});
  ui.meetups = [m];
  await ui.poll();
  assert.equal(ui.find(m.contact_email).href, 'mailto:user%2Btest@school.edu');
  assert.equal(ui.find(m.contact_phone).href, 'sms:+12025550123');
  assert(!ui.find('Share phone'));
  for (const patch of [{status: 'pending'}, {report_only: true}, {flagged: true}, {sharing: null},
                        {status: 'completed'}, {status: 'expired'}, {status: 'canceled'}]) {
    ui.meetups = [{...m, ...patch}];
    await ui.poll();
    for (const root of [ui.get('#mu-active'), ui.get('#mu-history').querySelector('ul')]) {
      assert(!root.find(m.contact_email) && !root.find(m.contact_phone));
      assert(!root.find('Share phone') && !root.find('Share email'));
    }
  }
  ui.meetups = [m];
  await ui.poll();
  ui.signedOut = true;
  await ui.poll();
  assert(!ui.find(m.contact_email) && !ui.find(m.contact_phone));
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

for (const [instant, skipped, expected] of [
  ['2030-03-10T06:59Z', '02:10', '03:00'],
  ['2030-11-03T04:59Z', '01:10', '02:00']
]) {
  test('proposal skips the missing or repeated New York hour on ' + instant, async () => {
    const ui = await fixture(true);
    ui.time = instant;
    Object.assign(ui.card, {date: instant.slice(0, 10), start: '00:00', end: '04:00'});
    ui.open();
    assert.equal(ui.fields.time.value, expected);
    ui.fields.time.value = skipped;
    ui.submit();
    assert(!ui.writes.length && ui.dialog.open);
    assert.match(ui.get('#mu-error').textContent, /clock change/);
    ui.fields.time.value = expected;
    ui.submit();
    await flush();
    assert.equal(ui.writes[0].body.time, expected);
  });
}

test('a listing that ends at a clock change only offers the remaining valid minutes', async () => {
  const ui = await fixture();
  ui.time = '2030-03-10T06:59Z';
  Object.assign(ui.card, {date: '2030-03-10', start: '00:00', end: '03:00'});
  ui.open();
  assert.equal(ui.fields.time.max, '01:59');
  assert.equal(ui.fields.time.value, '01:59');
  ui.time = '2030-03-10T07:00Z';
  ui.submit();
  assert(!ui.writes.length && ui.dialog.open);
  assert.match(ui.get('#mu-error').textContent, /passed/);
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
  assert.equal(ui.get('#mu-reload').href, '/?type=seller');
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
  assert.equal(ui.get('#mu-reload').href, '/?type=seller');
  await ui.get('#mu-refresh').onclick();
  assert.equal(ui.get('#mu-reload').href, '/?type=seller');
  assert(!ui.find('Cancel meetup'));
});

test('pending listing links to the correct request and restores its label after a decline', async () => {
  const ui = await fixture();
  const pending = demoMeeting({status: 'pending', can_report: false});
  ui.meetups = [pending];
  await ui.poll();
  assert.equal(ui.contact.textContent, 'View request');
  ui.open();
  assert(ui.get('#mu-meetup-88').focused);
  assert(!ui.dialog.open && !ui.writes.length);
  ui.meetups = [{...pending, status: 'declined'}];
  await ui.poll();
  assert.equal(ui.contact.textContent, 'Request swipe');
  assert.match(ui.get('#mu-status').textContent, /Request declined.*Ferris/);
  const history = ui.get('#mu-history');
  assert(history.open);
  const tab = ui.get('#need-tab');
  tab.getAttribute = () => 'false';
  tab.click = () => { tab.clicked = true; };
  history.querySelector('ul').find('Find another swipe').onclick();
  assert(tab.clicked && ui.get('#market-results').focused);
  assert.equal(ui.get('#market-hall').value, 'Ferris');
});

test('overlap warning follows the time without preventing submission', async () => {
  const ui = await fixture();
  ui.meetups = [demoMeeting({listing_id: 99, id: 101})];
  await ui.poll();
  ui.open();
  assert.match(ui.get('#mu-overlap').textContent, /Ferris.*#101/);
  ui.fields.time.value = '19:11';
  ui.fields.time.input();
  assert.equal(ui.get('#mu-overlap').textContent, '');
  ui.fields.time.value = '19:10';
  ui.fields.time.change();
  ui.submit();
  await flush();
  assert.equal(ui.writes.length, 1);
});

test('check-in and confirmation deadlines cross midnight and the reporting deadline respects DST', async () => {
  const ui = await fixture(true);
  const m = demoMeeting({date: '2026-03-07', time: '23:50', at_utc: '2026-03-08T04:50:00Z',
    sharing: sharingOff, can_check_in: false});
  ui.meetups = [m];
  await ui.poll();
  assert(ui.find('Check-in opens Mar 7 at 11:35 PM ET.'));
  assert(ui.find('Both must confirm by Mar 8 at 12:20 AM ET.'));
  assert(ui.find('Report a problem through Mar 9 at 12:50 AM ET.'));
  assert(ui.find('Once either of you checks in, neither can cancel.'));
  assert(!ui.find('I’m here'));
  ui.meetups = [{...m, can_check_in: true}];
  await ui.poll();
  const row = ui.get('#mu-active').children[0];
  const primary = row.children.findIndex(el => el.find('I’m here'));
  assert(primary >= 0 && primary < row.children.findIndex(el => el.find('Share email')));
});

test('expired proposals, missing arrivals and incomplete confirmations explain distinct next steps', async () => {
  for (const [fields, reason] of [
    [{was_accepted: false, can_report: false}, 'No reply in time'],
    [{was_accepted: true, arrived: true}, 'Check-in window closed'],
    [{was_accepted: true, arrived: true, other_arrived: true}, 'Missing confirmation']
  ]) {
    const ui = await fixture(true);
    ui.meetups = [demoMeeting({status: fields.was_accepted ? 'accepted' : 'pending'})];
    await ui.poll();
    ui.meetups = [demoMeeting({...fields, status: 'expired'})];
    await ui.poll();
    const history = ui.get('#mu-history');
    assert(history.open && ui.get('#mu-status').textContent.includes(reason));
    assert.equal(!!history.querySelector('ul').find('Report a problem'), fields.was_accepted);
    assert(!history.querySelector('ul').find('Mark complete'));
  }
});

test('rescheduling checks current availability, prefills valid choices, and waits for submission', async () => {
  const ui = await fixture();
  const m = demoMeeting({status: 'canceled', can_report: false, hall: 'John Jay', payment: 'Cash'});
  ui.meetups = [m];
  ui.listing = {...ui.card, type: 'seller', id: 31, price: 11, start: '19:30'};
  await ui.poll();
  const history = ui.get('#mu-history').querySelector('ul');
  await history.find('Choose another time').onclick();
  assert(ui.dialog.open);
  assert.equal(ui.fields.hall.value, 'John Jay');
  assert.equal(ui.fields.time.value, '19:30');
  assert.equal(ui.fields.payment.value, 'Cash');
  assert.match(ui.get('#mu-summary').textContent, /\$11.00/);
  assert.deepEqual(ui.writes, [{url: '/api/meetups/88/availability', body: {}}]);
  ui.dialog.close();
  ui.listing = {...ui.listing, halls: 'Ferris', payment: 'Venmo'};
  await history.find('Choose another time').onclick();
  assert.equal(ui.fields.hall.value, 'Ferris');
  assert.equal(ui.fields.payment.value, 'Venmo');
  ui.dialog.close();
  ui.fail = true;
  await history.find('Choose another time').onclick();
  assert(!ui.dialog.open && ui.get('#mu-status').find('Find another swipe'));
});

test('blocking a match clears contacts even before a delayed inbox read', async () => {
  const ui = await fixture(true);
  ui.delivery = sampleDelivery;
  ui.meetups = [demoMeeting({sharing: sharingOff, contact_email: 'student@example.edu'})];
  ui.messages = [{subject: 'Shared', sms: 'student@example.edu'}];
  await ui.poll();
  assert(ui.find('student@example.edu'));
  ui.find('Block this match').onclick();
  ui.find('Go back').onclick();
  assert(!ui.writes.length);
  let release;
  ui.waitRead = new Promise(resolve => { release = resolve; });
  ui.find('Block this match').onclick();
  await ui.find('Yes, block match').onclick();
  assert(!ui.find('student@example.edu'));
  assert(!ui.get('#mu-messages').find('student@example.edu'));
  assert.deepEqual(ui.writes, [{url: '/api/meetups/88/block', body: {}}]);
  release();
  await flush();
  ui.meetups = [demoMeeting({report_only: true, contact_email: 'student@example.edu'})];
  await ui.poll();
  assert(!ui.find('Block this match'));
  assert(!ui.find('student@example.edu'));
  assert(ui.find('Report a problem'));
});

test('simulated acknowledgment survives a fresh preview without restoring revoked details', async () => {
  const ui = await fixture(true);
  ui.delivery = {...sampleDelivery, sms: true};
  ui.messages = [{meeting_id: 88, sms: 'Fresh preview'}];
  ui.reply = {meeting_id: 88, acknowledgment: 'Sharing stopped.', reply: 'Old student@example.edu'};
  await ui.poll();
  await ui.get('#mu-check').onclick();
  assert.equal(ui.get('#mu-response').textContent, 'Text · Sharing stopped.\nFresh preview');
});

test('reload carries the current filters once without changing long-term preferences', async () => {
  const ui = await fixture();
  ui.get('#market-feed').dataset.type = 'buyer';
  ui.get('#market-sort').value = 'soonest';
  ui.get('#market-date').value = 'today';
  ui.get('#mu-reload').onclick();
  assert.equal(ui.stored.key, 'swipe-market.resume-filters.v1');
  const {ts, ...filter} = ui.stored.value;
  assert(Number.isFinite(ts));
  assert.deepEqual(filter, {type: 'buyer', hall: 'Ferris', date: 'today', payment: 'Venmo', sort: 'soonest'});
});

test('competing requests are grouped, and accepting one preserves the reservation receipt', async () => {
  const ui = await fixture();
  const first = demoMeeting({status: 'pending', can_report: false, is_owner: true});
  const second = {...first, id: 89, time: '19:20'};
  const separate = {...first, id: 90, listing_type: 'buyer', time: '19:15'};
  ui.meetups = [first, separate, second];
  await ui.poll();
  const rows = ui.get('#mu-active').children;
  assert.deepEqual(rows.map(row => row.id), ['mu-meetup-88', 'mu-meetup-89', 'mu-meetup-90']);
  assert(rows[0].find('2 requests for the same listing (#31).'));
  assert(rows[1].find('Reply by 7:20 PM ET. Accepting reserves this swipe and closes other requests for this listing.'));
  assert(!rows[2].find('2 requests for the same listing (#31).'));
  ui.result = {...first, status: 'accepted'};
  await ui.find('Accept').onclick();
  await flush();
  assert.equal(ui.get('#mu-status').textContent, 'Meetup accepted. The swipe is reserved.');
});

const venmoMeeting = overrides => demoMeeting({
  arrived: true, other_arrived: true,
  venmo: {received: false, username: 'Mock-seller_01'}, ...overrides
});
const reviewLabel = 'Review $9.50 Venmo payment';

test('Venmo settings require seller consent and current revisions in either listing direction', async () => {
  for (const listing_type of ['buyer', 'seller']) {
    const ui = await fixture(true);
    const v = {received: false, sharing: false, revision: 3, share_revision: 7, username: null};
    const m = demoMeeting({listing_type, is_owner: listing_type === 'seller', venmo: v});
    ui.meetups = [m];
    await ui.poll();
    assert(!ui.find(reviewLabel) && !ui.find('Check Venmo receipt'));
    const input = ui.find('Venmo username');
    for (const value of ['', '@', '@@invalid', 'a'.repeat(31), 'abcd', 'example.com', 'sample?txn=pay', 'my username']) {
      input.value = value;
      await ui.find('Save and share').onclick();
      assert.equal(ui.writes.length, 0);
      assert(input.focused);
    }
    const username = 'Mock-seller_01';
    input.value = ' @' + username + ' ';
    ui.result = {...m, venmo: {...v, sharing: true, username, revision: 4, share_revision: 8}};
    await ui.find('Save and share').onclick();
    await flush();
    assert.deepEqual(ui.writes[0], {url: '/api/meetups/88/venmo', body: {username, revision: 3, share_revision: 7}});
    assert.equal(ui.find('Venmo username').value, username);
    ui.result = {...m, venmo: {...v, username, revision: 4, share_revision: 9}};
    await ui.find('Hide contact for this meetup').onclick();
    await flush();
    assert.deepEqual(ui.writes[1], {url: '/api/meetups/88/hide', body: {}});
    assert(!ui.find('Hide contact for this meetup'));
    ui.result = m;
    await ui.find('Remove username').onclick();
    await flush();
    assert.deepEqual(ui.writes[2], {url: '/api/meetups/88/venmo', body: {username: '', revision: 4, share_revision: 9}});
  }
});

test('Venmo username can be removed even when there are no active meetups', async () => {
  const ui = await fixture(true);
  const panel = ui.get('#mu-sandbox');
  ui.profile = {username: 'SampleUser', revision: 8};
  await ui.poll();
  assert(!panel.find('SampleUser'));
  await panel.find('Remove saved Venmo username').onclick();
  await flush();
  assert.deepEqual(ui.writes, [{url: '/api/meetups/venmo', body: {username: '', revision: 8}}]);
  assert(!panel.find('Remove saved Venmo username'));
});

test('buyer only sees a fresh simulated review after both check-ins, with no payment or confirmation action', async () => {
  for (const listing_type of ['seller', 'buyer']) {
    const ui = await fixture(true);
    const m = venmoMeeting({listing_type, is_owner: listing_type === 'buyer'});
    ui.meetups = [{...m, other_arrived: false}];
    await ui.poll();
    assert(!ui.find(reviewLabel) && !ui.find('@Mock-seller_01'));
    ui.meetups = [m];
    await ui.poll();
    assert(!ui.find('Venmo username') && !ui.find('Check Venmo receipt') && !ui.find('Mark complete'));
    assert(!ui.find('@Mock-seller_01'));
    ui.result = m;
    let release;
    ui.waitWrite = new Promise(resolve => { release = resolve; });
    const trigger = ui.find(reviewLabel);
    const review = trigger.onclick();
    trigger.onclick();
    assert(!ui.find('@Mock-seller_01'));
    release();
    await review;
    await flush();
    assert.deepEqual(ui.writes, [{url: '/api/meetups/88/review', body: {}}]);
    assert.equal(ui.find('@Mock-seller_01').href, undefined);
    assert(!ui.find('Mark complete'));
    assert(ui.find('Report a problem'));
    ui.find('Close review').onclick();
    assert(!ui.find('@Mock-seller_01') && trigger.focused);
    ui.result = {...m, venmo: {received: false}};
    ui.meetups = [ui.result];
    await ui.poll();
    await ui.find(reviewLabel).onclick();
    await flush();
    assert(ui.find('No username shared'));
    ui.meetups = [{...m, venmo: {received: true}}];
    await ui.poll();
    assert(!ui.find('Close review') && !ui.find(reviewLabel));
    assert(ui.find('Mark complete'));
  }
});

test('a stale or retargeted review never displays the old or new recipient', async () => {
  const ui = await fixture(true);
  const m = venmoMeeting();
  ui.meetups = [m];
  await ui.poll();
  for (const change of [{status: 'expired'}, {id: 90}, {listing_id: 5}, {listing_type: 'buyer'},
    {price: 9.51}, {time: '19:11'}, {hall: 'John Jay'}, {payment: 'Cash'}, {is_owner: true},
    {can_check_in: false}, {other_arrived: false}, {completed: true}, {other_completed: true},
    {flagged: true}, {report_only: true}, {venmo: {received: true}}, {venmo: {received: false}},
    {venmo: {received: false, username: 'DifferentName'}}]) {
    ui.result = {...m, ...change};
    await ui.find(reviewLabel).onclick();
    await flush();
    assert(!ui.find('Close review') && !ui.find('@Mock-seller_01') && !ui.find('@DifferentName'));
    assert.match(ui.get('#mu-status').textContent, /recipient changed/);
  }
});

test('review closes on backgrounding, connectivity loss, signout, and revocation', async () => {
  for (const condition of ['hidden', 'offline', 'signedOut', 'revoke', 'flagged', 'report_only']) {
    const ui = await fixture(true);
    ui.meetups = [ui.result = venmoMeeting()];
    await ui.poll();
    await ui.find(reviewLabel).onclick();
    await flush();
    assert(ui.find('@Mock-seller_01'));
    if (condition === 'revoke') ui.meetups = [venmoMeeting({venmo: {received: false}})];
    else if (['flagged', 'report_only'].includes(condition)) ui.meetups = [venmoMeeting({[condition]: true})];
    else ui[condition] = true;
    if (condition === 'hidden') ui.visibilitychange();
    else await ui.poll();
    assert(!ui.find('@Mock-seller_01') && !ui.find('Close review'));
  }
});

test('manual receipt is seller-only, explicit, and distinct from both students confirming entry', async () => {
  for (const listing_type of ['seller', 'buyer']) {
    const ui = await fixture(true);
    const m = venmoMeeting({listing_type, is_owner: listing_type === 'seller'});
    ui.meetups = [m];
    await ui.poll();
    assert(!ui.find(reviewLabel) && !ui.find('Mark complete'));
    ui.find('Check Venmo receipt').onclick();
    assert(ui.find('I received $9.50'));
    ui.find('Go back').onclick();
    assert.equal(ui.writes.length, 0);
    ui.find('Check Venmo receipt').onclick();
    ui.result = {...m, venmo: {received: true}};
    const confirm = ui.find('I received $9.50');
    const first = confirm.onclick();
    confirm.onclick();
    await first;
    await flush();
    assert.deepEqual(ui.writes, [{url: '/api/meetups/88/received', body: {}}]);
    assert(!ui.find(reviewLabel) && !ui.find('Check Venmo receipt'));
    assert(ui.find('Mark complete') && ui.find('Report a problem'));
  }
});

test('Venmo rehearsal is absent from production, cash, free, malformed and closed meetups', async () => {
  for (const sandbox of [false, true]) {
    const ui = await fixture(sandbox);
    const cases = [{payment: 'Cash'}, {price: 0}, {flagged: true}, {report_only: true}, {status: 'expired'},
      {status: 'canceled'}, {status: 'pending'}, {status: 'completed'}, {venmo: undefined},
      {venmo: {received: false, username: '../bad-name'}}];
    if (!sandbox) cases.push({});
    for (const change of cases) {
      ui.meetups = [venmoMeeting(change)];
      await ui.poll();
      assert(!ui.find(reviewLabel) && !ui.find('Check Venmo receipt') && !ui.find('Venmo username'));
      if (sandbox && 'venmo' in change) assert(!ui.find('Mark complete'));
    }
  }
});

test('accept closes competing requests immediately, including during a slow or failed refresh', async () => {
  const ui = await fixture(true);
  const request = demoMeeting({status: 'pending', can_report: false, is_owner: true});
  ui.meetups = [request, {...request, id: 89}, {...request, id: 90, listing_type: 'buyer'}];
  ui.messages = [{subject: 'Request 89', sms: 'Another request', commands: {sms: ['ACCEPT 89']}}];
  ui.delivery = {...sampleDelivery, sms: true};
  await ui.poll();
  assert(ui.get('#mu-messages').find('ACCEPT 89'));
  let release;
  ui.waitRead = new Promise(resolve => { release = resolve; });
  ui.result = {...request, status: 'accepted'};
  const accept = ui.find('Accept');
  const first = accept.onclick();
  accept.onclick();
  await first;
  assert.equal(ui.writes.length, 1);
  assert.deepEqual(ui.get('#mu-active').children.map(row => row.id), ['mu-meetup-88', 'mu-meetup-90']);
  assert(!ui.get('#mu-messages').find('ACCEPT 89'));
  ui.offline = true;
  release();
  await flush();
  assert.match(ui.get('#mu-status').textContent, /Meetup accepted.*Refresh meetups/);
  assert(!ui.find('Accept'));
  ui.offline = false;
  ui.messages = [];
  await ui.get('#mu-refresh').onclick();
  assert(ui.find('I’m here'));
});

test('a lost inbox refresh hides contacts and old commands until a successful read', async () => {
  for (const mode of ['poll', 'reply', 'report']) {
    const ui = await fixture(true);
    const email = 'test@example.org';
    ui.delivery = {...sampleDelivery, sms: true};
    ui.meetups = [demoMeeting({sharing: sharingOff, contact_email: email})];
    ui.messages = [{subject: 'Match', sms: email, commands: {sms: ['HIDE ALL']}}];
    await ui.poll();
    assert(ui.find(email) && ui.get('#mu-messages').find(email));
    ui.offline = true;
    if (mode === 'reply') {
      await ui.get('#mu-messages').find('HIDE ALL').onclick();
    } else if (mode === 'report') {
      ui.find('Report a problem').onclick();
      const reason = ui.find('Reason for reporting');
      reason.value = 'advance_payment';
      reason.onchange();
      ui.result = demoMeeting({flagged: true, my_issue: reason.value, can_report: false});
      await ui.find('Save report').onclick();
      await flush();
      assert.match(ui.get('#mu-status').textContent, /Report saved/);
    } else await ui.poll();
    assert(!ui.find(email) && !ui.get('#mu-messages').find(email), mode);
    assert(!ui.find('Share email') && !ui.get('#mu-messages').find('HIDE ALL'), mode);
    assert.match(ui.get('#mu-status').textContent, /Refresh meetups/);
    ui.offline = false;
    ui.messages = [];
    ui.meetups = [demoMeeting({sharing: sharingOff})];
    await ui.poll();
    assert(ui.find('Share email') && !ui.find(email));
  }
});

test('Escape closes the payment review and returns focus without recording payment', async () => {
  const ui = await fixture(true);
  ui.meetups = [ui.result = venmoMeeting()];
  await ui.poll();
  const trigger = ui.find(reviewLabel);
  await trigger.onclick();
  await flush();
  const review = ui.find('Venmo payment review');
  review.onkeydown({key: 'Tab'});
  assert(ui.find('Close review'));
  review.onkeydown({key: 'Escape'});
  assert(!ui.find('Close review') && !ui.find('@Mock-seller_01'));
  assert(trigger.focused && !trigger.hidden);
  assert.deepEqual(ui.writes, [{url: '/api/meetups/88/review', body: {}}]);
});
