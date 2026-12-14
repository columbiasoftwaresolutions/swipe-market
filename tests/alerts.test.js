// Run with node --test tests/alerts.test.js. The API and clock timers are local stubs.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {runInNewContext} = require('node:vm');
const source = readFileSync(join(__dirname, '../static/alerts.js'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
const filter = {type: 'seller', hall: 'Ferris', payment: 'Cash', date: 'now'};
const active = {...filter, available_now: true, day: null, expires_at: '2027-01-01T04:15:00Z'};
const response = alert => ({ok: true, json: async () => ({alert})});

function fixture(replies) {
  const requests = [];
  const elements = new Map();
  const el = id => {
    if (!elements.has(id)) elements.set(id, {
      dataset: {sandbox: '1'}, addEventListener(name, handler) { this[name] = handler; },
      querySelector(selector) { return el(selector.slice(1)); },
    });
    return elements.get(id);
  };
  const get = suffix => el('match-alert-' + suffix);
  const document = el('document');
  document.getElementById = el;
  get('title').textContent = 'Test a match alert';
  const timers = new Set();
  runInNewContext(source, {document, AbortController,
    setTimeout(callback) { timers.add(callback); return callback; },
    clearTimeout(callback) { timers.delete(callback); },
    async fetch(url, {method, body, signal}) {
      requests.push({url, method, body});
      const next = replies.shift();
      if (next instanceof Error) throw next;
      if (next === 'hang') return new Promise((_, reject) =>
        signal.addEventListener('abort', () => reject(new Error('timeout'))));
      return next;
    },
  });
  document['market:change']({detail: filter});
  return {get, requests, document, timers};
}

test('test alerts name the selected method and free matches, with expiration in Eastern time', async () => {
  const {get, requests, document, timers} = fixture([response(null), response(active), response(null)]);
  await tick();
  assert.match(get('choice').textContent, /Offers · Ferris · Cash or free · Available now/);
  get('save').click();
  await tick();
  assert.deepEqual(JSON.parse(requests[1].body), filter);
  assert.match(get('status').textContent, /Cash or free · Available now.*Dec 31, 11:15 PM ET/);
  document['market:change']({detail: {...filter, payment: 'Free', type: 'buyer'}});
  assert.match(get('choice').textContent, /Requests · Ferris · Free only/);
  assert.match(get('status').textContent, /Cash or free/);
  get('cancel').click();
  await tick();
  assert.equal(get('status').textContent, 'Alert canceled.');
  assert.equal(timers.size, 0);
});

test('failed, malformed and timed-out reads can only retry, never overwrite an unknown alert', async () => {
  for (const failure of [new Error('offline'), {ok: false, json: async () => ({error: 'Sign in'})},
    {ok: true, json: async () => ({})}, 'hang']) {
    const {get, requests, timers} = fixture([failure, response(active)]);
    await tick();
    for (const callback of timers) callback();
    await tick();
    assert.ok(get('error').textContent);
    assert.equal(get('save').disabled, false);
    assert.equal(get('save').textContent, 'Check alert again');
    get('save').click();
    await tick();
    assert.deepEqual(requests.map(r => r.method), ['GET', 'GET']);
    assert.equal(get('save').textContent, 'Replace with current filters');
    assert.equal(get('error').textContent, '');
    assert.equal(timers.size, 0);
  }
});

test('a lost save response must be verified before any subsequent changes', async () => {
  const {get, requests} = fixture([response(null), new Error('lost response'), response(active)]);
  await tick();
  get('save').click();
  await tick();
  get('save').click();
  await tick();
  assert.deepEqual(requests.map(r => r.method), ['GET', 'PUT', 'GET']);
  assert.equal(get('cancel').hidden, false);
});
