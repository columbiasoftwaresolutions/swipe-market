// Exercise the form's event handlers offline with no browser dependencies.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');

const source = readFileSync(join(__dirname, '../static/listing-form.js'), 'utf8');

class Control {
  constructor(value = '') {
    this.value = value;
    this.handlers = {};
  }
  addEventListener(type, fn) { this.handlers[type] = fn; }
  setCustomValidity(message) { this.message = message; }
  focus() { this.focused = true; }
  get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); }
  fire(type, target = this) {
    const event = { target, preventDefault() { this.prevented = true; } };
    this.handlers[type]?.(event);
    return event;
  }
}

function fixture(editing = false, amount = '8.50', {
  search = '', postback = false, freeOnly = false, now = '2027-01-01T01:04:00Z',
  day = '2026-12-31', today = '2026-12-31', start = '11:00', end = '13:00',
} = {}) {
  const nodes = {};
  const get = id => freeOnly && ['free-swipe', 'free-option', 'payment-method-group', 'payment-terms',
    'price-label', 'amount-field'].includes(id) ? null : nodes[id] ??= new Control();
  const group = (id, options) => {
    const boxes = options.map(value => new Control(value));
    get(id).querySelectorAll = () => boxes;
    return boxes;
  };
  const halls = group('dining-hall-group', ['Any', 'John Jay', 'Ferris']);
  const methods = freeOnly ? [] : group('payment-method-group', ['Any', 'Venmo', 'Cash']);
  const form = get('listingForm');
  form.dataset = { editing: String(editing), postback: String(postback) };
  form.elements = {
    date: Object.assign(new Control(day), {min: today}),
    price: new Control(amount), start_time: new Control(start), end_time: new Control(end),
    listing_type: new Control('seller'), weeks: editing ? undefined : new Control('1'),
  };
  const ui = { get, form, halls, methods, window: new Control(), signedIn: true,
    toggle(box, groupId) {
      box.checked = !box.checked;
      box.fire('change');
      if (groupId) get(groupId).fire('change', box);
      form.fire('change', box);
    },
  };
  runInNewContext(source, {
    document: { getElementById: get }, window: ui.window, requireSignIn: () => ui.signedIn,
    location: {search}, URLSearchParams, Date: class extends Date {
      constructor(value = now) { super(value); }
    },
  });
  return ui;
}

test('Any and specific options are mutually exclusive in either order', () => {
  const ui = fixture();
  for (const [name, boxes] of [['dining-hall-group', ui.halls], ['payment-method-group', ui.methods]]) {
    assert(boxes[0].message);
    ui.toggle(boxes[1], name);
    ui.toggle(boxes[2], name);
    assert.equal(boxes[0].message, '');
    ui.toggle(boxes[0], name);
    assert.deepEqual(boxes.map(box => box.checked), [true, false, false]);
    ui.toggle(boxes[2], name);
    assert.deepEqual(boxes.map(box => box.checked), [false, false, true]);
    ui.toggle(boxes[2], name);
    assert(boxes[0].message);
  }
});

test('a filtered donation link selects a hall and tomorrow in New York, without payment fields', () => {
  const {get, form, halls} = fixture(false, '', {
    search: '?type=seller&hall=John+Jay&date=tomorrow&payment=Free',
  });
  assert.equal(form.elements.date.value, '2027-01-01');
  assert.equal(form.elements.price.value, '0');
  assert(halls[1].checked);
  assert(get('free-swipe').checked);
  for (const id of ['amount-field', 'payment-method-group', 'payment-terms']) assert(get(id).hidden);
  assert.equal(get('post-listing-submit').textContent, 'Post donation');
  assert.equal(get('repeat-summary').textContent, 'Repeat weekly');
});

test('a current request starts now in New York and preselects an available method', () => {
  const {get, form, halls, methods} = fixture(false, '', {
    search: '?type=buyer&hall=Ferris&date=now&payment=Venmo',
  });
  assert.equal(form.elements.listing_type.value, 'buyer');
  assert.equal(form.elements.date.value, '2026-12-31');
  assert.equal(form.elements.start_time.value, '20:04');
  assert.equal(form.elements.end_time.value, '21:04');
  assert.equal(form.elements.end_time.message, '');
  assert(halls[2].checked && methods[1].checked);
  assert(!get('payment-method-group').hidden && !get('payment-terms').hidden);
  assert.equal(get('post-listing-submit').textContent, 'Post request');
});

test('New York midnight keeps the last valid minute and rolls over when no time remains', () => {
  for (const when of ['today', 'now']) {
    const options = {search:'?date=' + when, day:'2027-01-01', start:'00:00', end:'01:00'};
    const late = fixture(false, '', {...options, now:'2027-01-01T04:58:00Z'}).form.elements;
    assert.equal(late.date.value, '2026-12-31');
    assert.equal(late.start_time.value, '23:58');
    assert.equal(late.end_time.value, '23:59');
    const rollover = fixture(false, '', {...options, now:'2027-01-01T04:59:00Z'}).form.elements;
    assert.equal(rollover.date.value, '2027-01-01');
    assert.equal(rollover.start_time.value, '00:00');
    assert.equal(rollover.end_time.value, '01:00');
  }
});

test('now keeps the valid server default during either copy of the repeated New York hour', () => {
  for (const now of ['2026-11-01T05:30:00Z', '2026-11-01T06:30:00Z']) {
    const fields = fixture(false, '', {search:'?date=now', now, day:'2026-11-01', today:'2026-11-01',
      start:'02:00', end:'03:00'}).form.elements;
    assert.equal(fields.start_time.value, '02:00');
    assert.equal(fields.end_time.value, '03:00');
  }
});

test('the last repeat stays within the supported four-digit calendar year', () => {
  const {form} = fixture();
  for (const weeks of [4, 3, 2, 1]) {
    form.elements.weeks.value = String(weeks);
    form.fire('change');
    assert.equal(form.elements.date.max, '9999-12-' + (31 - 7 * (weeks - 1)));
  }
});

test('only new listings take defaults and unsupported options do not get selected', () => {
  const search = '?type=buyer&hall=Ferris&date=tomorrow&payment=Free';
  for (const editing of [true, false]) {
    const {form, halls} = fixture(editing, '7', {postback: !editing, search});
    assert.equal(form.elements.listing_type.value, 'seller');
    assert.equal(form.elements.date.value, '2026-12-31');
    assert.equal(form.elements.price.value, '7');
    assert(!halls.some(el => el.checked));
  }
  const {form, halls, methods} = fixture(false, '', {search:'?type=other&hall=Unknown&payment=Fake'});
  assert.equal(form.elements.listing_type.value, 'seller');
  assert(![...halls, ...methods].some(el => el.checked));
});

test('free-only forms omit the payment controls and still allow repeating donations', () => {
  const {get, form, halls} = fixture(false, '0', {freeOnly:true, search:'?hall=Ferris&payment=Venmo'});
  assert(halls[2].checked);
  assert.equal(get('post-listing-submit').textContent, 'Post donation');
  form.elements.weeks.value = '2';
  form.fire('change');
  assert.equal(get('repeat-summary').textContent, 'Weekly for 2 weeks');
  assert.equal(get('post-listing-submit').textContent, 'Post 2 listings');
  assert(!form.fire('submit').prevented);
});

test('editing a paid swipe as free and back restores amount and selected methods', () => {
  const { get, form, methods, toggle } = fixture(true);
  toggle(methods[1], 'payment-method-group');
  const group = get('payment-method-group');
  toggle(get('free-swipe'));
  assert(group.disabled && group.hidden);
  assert.equal(form.elements.price.value, '0');
  toggle(get('free-swipe'));
  assert(!group.disabled && !group.hidden);
  assert(methods[1].checked);
  assert.equal(form.elements.price.value, '8.50');
});

test('free listing switched to paid requires a method, and manual zero resets it', () => {
  const { get, form, methods, toggle } = fixture(true, '0');
  assert(get('free-swipe').checked);
  assert.equal(methods[0].message, '');
  toggle(get('free-swipe'));
  assert(methods[0].message);
  assert(form.elements.price.focused);
  form.elements.price.value = '0.00';
  form.elements.price.fire('input');
  assert(get('free-swipe').checked);
  assert.equal(methods[0].message, '');
});

test('malformed prices stay editable and never become accidental donations', () => {
  const {get, form, toggle} = fixture();
  const price = form.elements.price;
  for (const value of ['1e2', '1.000', '1e-999', '-0', '0000000000001', '-1', '.125']) {
    price.value = value;
    price.fire('input');
    price.fire('blur');
    assert(price.message, value);
    assert(!get('free-swipe').checked && !get('amount-field').hidden, value);
  }
  toggle(get('free-swipe'));
  assert.equal(price.message, '');
  toggle(get('free-swipe'));
  assert(price.message);
  for (const value of ['.50', '0.5', '999999999999.99', '0.00']) {
    price.value = value;
    price.fire('input');
    assert.equal(price.message, '', value);
  }
  assert(get('free-swipe').checked);
});

test('changing roles, weeks and time windows updates the form', () => {
  const { get, form } = fixture();
  form.elements.listing_type.value = 'buyer';
  form.fire('change');
  assert.equal(get('post-listing-submit').textContent, 'Post request');
  assert.equal(get('cancel-listing').href, '/?type=seller');
  form.elements.weeks.value = '4';
  form.fire('change');
  assert.equal(get('post-listing-submit').textContent, 'Post 4 listings');
  assert(!get('repeat-detail').hidden);
  const end = form.elements.end_time;
  end.value = '11:00';
  end.fire('input');
  assert(end.message);
  end.value = '11:01';
  end.fire('input');
  assert.equal(end.message, '');
});

test('signed-out and duplicate submissions are prevented on create and edit', () => {
  for (const editing of [false, true]) {
    const ui = fixture(editing);
    ui.signedIn = false;
    assert(ui.form.fire('submit').prevented);
    ui.signedIn = true;
    assert(!ui.form.fire('submit').prevented);
    assert(ui.form.fire('submit').prevented);
    ui.window.fire('pageshow');
    assert(!ui.get('post-listing-submit').disabled);
  }
});
