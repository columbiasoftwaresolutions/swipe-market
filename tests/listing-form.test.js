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

function fixture(editing = false, amount = '8.50') {
  const nodes = {};
  const get = id => nodes[id] ??= new Control();
  const group = (id, options) => {
    const boxes = options.map(value => new Control(value));
    get(id).querySelectorAll = () => boxes;
    return boxes;
  };
  const halls = group('dining-hall-group', ['Any', 'John Jay', 'Ferris']);
  const methods = group('payment-method-group', ['Any', 'Venmo', 'Cash']);
  const form = get('listingForm');
  form.dataset = { editing: String(editing) };
  form.elements = {
    price: new Control(amount), start_time: new Control('11:00'), end_time: new Control('13:00'),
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
