// Exercise account callbacks with fake provider responses and isolated tab storage.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');

const source = readFileSync(join(__dirname, '../static/functions.js'), 'utf8');
const profile = { authenticated: true, has_profile: true, email: 'student@columbia.edu', name: 'Lee' };
const tick = () => new Promise(resolve => setImmediate(resolve));

function control() {
  return {
    style: {}, handlers: {}, dataset: {},
    addEventListener(name, handler) { this.handlers[name] = handler; },
    scrollIntoView() {}, before() {},
    append(child) { this.child = child; },
    focus() { this.focused = true; },
    showModal() { this.open = true; },
    close() { this.open = false; },
  };
}

async function fixture({post = false, known = false, auth = profile, code = 200, tab = new Map(),
                        ready = true, hidden = false, statusRequest, deleteResults = []} = {}) {
  const ids = new Map();
  const get = id => {
    if (id === 'myForm' || (post ? id === 'market-feed' : id === 'listingForm')) return null;
    if (!ids.has(id)) ids.set(id, control());
    return ids.get(id);
  };
  const row = control();
  row.dataset = {listingType: 'buyer', listingId: '12'};
  row.closest = () => ({hidden});
  if (!post) {
    get('market-feed').dataset = {type: 'buyer', ready: String(ready)};
    for (const [key,value] of Object.entries({hall:'Ferris', payment:'Venmo', date:'today', sort:'soonest'})) {
      get('market-' + key).value = value;
    }
  }
  const document = Object.assign(control(), {
    getElementById: get, createElement: control,
    querySelector: name => name === '.lf-actions' && !post ? null : get(name),
    querySelectorAll: () => post ? [] : [row],
  });
  const calls = [];
  const ui = {window: control(), document, get, row, tab, calls, reloads: 0, reviews: []};
  ui.window.proposeMeetup = button => ui.reviews.push(button);
  runInNewContext(source, {
    window: ui.window, document, setInterval() {}, URLSearchParams, confirm: () => true,
    localStorage: {removeItem() {}},
    sessionStorage: {
      setItem: (k, v) => tab.set(k, v), getItem: k => tab.get(k) ?? null, removeItem: k => tab.delete(k),
    },
    location: {reload() { ui.reloads++; }},
    async fetch(url, options) {
      calls.push([url, options.body instanceof URLSearchParams ?
        Object.fromEntries(options.body) : options.body && JSON.parse(options.body)]);
      if (url === '/delete_listing/12') return {ok:deleteResults.shift()};
      if (url === '/api/auth/status' && statusRequest) return statusRequest;
      if (url === '/api/auth/status') return {ok:true, json:async () => known ? profile : {authenticated:false}};
      if (url === '/api/auth/google') return {ok:code === 200, status:code, json:async () => ({...auth})};
      if (url === '/api/save_user') return {ok:true, json:async () => ({success:true, name:'Lee'})};
      throw new Error('Unexpected request');
    },
  });
  await tick();
  return ui;
}

test('a new student returns to the filtered swipe for review only, after the feed is ready', async () => {
  const ui = await fixture({auth: {...profile, has_profile:false}});
  ui.row.handlers.click();
  await ui.window.handleCredentialResponse({credential:'fixture'});
  assert.equal(ui.get('display-name').value, 'Lee');
  assert(ui.get('welcome').open);
  await ui.get('welcome-form').handlers.submit({preventDefault() {}});
  assert.equal(ui.reloads, 1);
  assert.deepEqual(ui.calls.at(-1), ['/api/save_user', {email:profile.email, name:'Lee'}]);
  const {ts, ...filters} = JSON.parse(ui.tab.get('swipe-market.resume-filters.v1'));
  assert(Number.isFinite(ts));
  assert.deepEqual(filters, {type:'buyer', hall:'Ferris', payment:'Venmo', date:'today', sort:'soonest'});
  assert(!JSON.stringify([...ui.tab]).includes(profile.email));
  const resumed = await fixture({known:true, tab:ui.tab, ready:false});
  assert.equal(resumed.reviews.length, 0);
  resumed.document.handlers['market:ready']();
  await tick();
  assert.deepEqual(resumed.reviews, [resumed.row]);
  assert.equal(resumed.calls.length, 1);
  assert(!ui.tab.has('swipe-market.pending'));
});

test('an expired or unavailable listing is never reopened', async () => {
  for (const hidden of [false, true]) {
    const at = Date.now() - (hidden ? 0 : 610000);
    const tab = new Map([['swipe-market.pending', JSON.stringify({listingId:'12', listingType:'buyer', at})]]);
    const ui = await fixture({known:true, hidden, tab});
    assert.equal(ui.reviews.length, 0);
    assert(!tab.has('swipe-market.pending'));
  }
});

test('post resumes without reloading or auto-submitting a draft', async () => {
  const ui = await fixture({post:true});
  assert.equal(ui.window.requireSignIn(), false);
  await ui.window.handleCredentialResponse({credential:'fixture'});
  assert.equal(ui.reloads, 0);
  assert(ui.get('post-listing-submit').focused);
  assert(ui.window.requireSignIn());
  assert.deepEqual(ui.calls.map(([url]) => url), ['/api/auth/status', '/api/auth/google']);
});

test('a slow account check returns an already signed-in student to their draft', async () => {
  let resolveStatus;
  const statusRequest = new Promise(resolve => { resolveStatus = resolve; });
  const ui = await fixture({post:true, statusRequest});
  assert.equal(ui.window.requireSignIn(), false);
  resolveStatus({ok:true, json:async () => profile});
  await tick();
  assert.match(ui.get('account-notice').textContent, /Review your listing/);
  assert(ui.get('post-listing-submit').focused);
  assert.equal(ui.reloads, 0);
});

test('a stale account failure cannot overwrite successful sign-in or duplicate callbacks', async () => {
  let rejectStatus;
  const statusRequest = new Promise((resolve, reject) => { rejectStatus = reject; });
  const ui = await fixture({post:true, statusRequest});
  const signIn = () => ui.window.handleCredentialResponse({credential:'fixture'});
  await Promise.all([signIn(), signIn()]);
  rejectStatus(new Error('Offline'));
  await tick();
  assert.match(ui.get('account-notice').textContent, /Review your listing/);
  assert.equal(ui.calls.filter(([url]) => url === '/api/auth/google').length, 1);
});

test('repeated profile saves create one request and resume once', async () => {
  const ui = await fixture({auth:{...profile, has_profile:false}});
  await ui.window.handleCredentialResponse({credential:'fixture'});
  const save = () => ui.get('welcome-form').handlers.submit({preventDefault() {}});
  await Promise.all([save(), save()]);
  assert.equal(ui.calls.filter(([url]) => url === '/api/save_user').length, 1);
  assert.equal(ui.reloads, 1);
});

test('a failed removal allows retry and simultaneous taps remove a listing once', async () => {
  const ui = await fixture({known:true, deleteResults:[false, true]});
  const remove = () => ui.window.deleteListing(12, 'seller');
  await Promise.all([remove(), remove()]);
  assert.match(ui.get('account-notice').textContent, /Could not remove/);
  assert.equal(ui.reloads, 0);
  await remove();
  assert.equal(ui.reloads, 1);
  assert.equal(ui.calls.filter(([url]) => url === '/delete_listing/12').length, 2);
  assert.deepEqual(ui.calls.at(-1)[1], {listing_type:'seller'});
});

test('a private site explains the invitation requirement, other errors use safe text', async () => {
  for (const [code, error, expected] of [
    [403, 'This test site is invite only.', /invited/],
    [401, 'internal data', /Columbia or Barnard/],
    [503, 'internal data', /connection/],
  ]) {
    const ui = await fixture({auth:{error}, code});
    await ui.window.handleCredentialResponse({credential:'fixture'});
    assert.match(ui.get('account-notice').textContent, expected);
    assert.doesNotMatch(ui.get('account-notice').textContent, /internal data/);
    assert.equal(ui.reloads, 0);
  }
});

test('retry a failed Google script in place', async () => {
  const ui = await fixture({post:true});
  let replacement;
  const target = {tagName:'SCRIPT', src:'https://accounts.google.com/gsi/client',
    replaceWith(script) { replacement = script; }};
  ui.document.handlers.error({target});
  const notice = ui.get('account-notice');
  assert.equal(notice.child.textContent, 'Try again');
  notice.child.onclick();
  assert.equal(replacement.src, target.src);
  replacement.onload();
  assert(notice.hidden);
  assert.equal(ui.reloads, 0);
});
