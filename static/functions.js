// Account state comes only from the server's verified, HttpOnly session.
'use strict';

const element = id => document.getElementById(id);
const profileMenu = element('profile-menu');
const profileIcon = element('profile-icon');
const pendingKey = 'swipe-market.pending';
const filterKey = 'swipe-market.resume-filters.v1';
let account = null;
let pendingAuth = 'status';
let waitingToPost = false;
let failedScript;

function notice(message, scroll = true) {
  const target = element('account-notice');
  const actions = document.querySelector('.lf-actions');
  if (actions) {
    actions.before(target);
    document.querySelector('.lf-signin').hidden = true;
  }
  target.hidden = false;
  target.textContent = message;
  if (scroll) target.scrollIntoView({block: 'nearest'});
  return target;
}

// Retry only the failed provider script so a student never loses the draft.
function googleUnavailable(scroll) {
  const target = notice('Sign in with Google is unavailable. Check your connection. ', scroll);
  const retry = document.createElement('button');
  retry.type = 'button';
  retry.textContent = 'Try again';
  retry.onclick = () => {
    const script = document.createElement('script');
    script.src = failedScript.src;
    script.onload = () => {
      target.hidden = true;
      const hint = document.querySelector('.lf-signin');
      if (hint && !account) hint.hidden = false;
    };
    target.textContent = 'Loading Google sign-in…';
    const previous = failedScript;
    failedScript = null;
    previous.replaceWith(script);
  };
  target.append(retry);
}

document.addEventListener('error', event => {
  const script = event.target;
  if (script?.tagName !== 'SCRIPT' || !script.src.endsWith('//accounts.google.com/gsi/client')) return;
  failedScript = script;
  if (!account && !pendingAuth) googleUnavailable(false);
}, true);

class SignInError extends Error {}

async function requestJSON(url, data) {
  const options = data === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)
  };
  const res = await fetch(url, options);
  if (!res.redirected && !res.ok && url === '/api/auth/google') {
    const {error} = await res.json();
    if (res.status === 403 && error === 'This test site is invite only.') {
      throw new SignInError('Use the Columbia or Barnard account invited to this test site.');
    }
    if (res.status === 401) throw new SignInError('Choose your Columbia or Barnard Google account to continue.');
    if (res.status === 403) throw new SignInError('This account is unavailable.');
  }
  if (res.redirected || !res.ok) throw new Error('Request failed');
  return res.json();
}

function profileOpen(open) {
  profileMenu.classList.toggle('active', open);
  profileIcon.setAttribute('aria-expanded', String(open));
}
profileIcon.addEventListener('click', () => profileOpen(!profileMenu.classList.contains('active')));
profileMenu.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    profileOpen(false);
    profileIcon.focus();
  }
});
document.addEventListener('click', event => {
  if (!profileMenu.contains(event.target)) profileOpen(false);
});

function drawAccount() {
  const hint = document.querySelector('.lf-signin');
  if (hint) hint.hidden = Boolean(account);
  document.querySelector('.signin-container').style.display = account ? 'none' : '';
  profileMenu.style.display = account ? 'inline-block' : 'none';
  if (account) profileIcon.textContent = (account.name || account.email).trim().slice(0, 1).toUpperCase();
}

function requireSignIn(event) {
  if (account?.has_profile) return true;
  event?.preventDefault();
  if (element('listingForm')) waitingToPost = true;
  if (account) {
    showWelcome();
  } else if (failedScript) {
    googleUnavailable(true);
  } else {
    notice(pendingAuth ? 'Checking your sign-in. Please try again in a moment.'
      : waitingToPost ? 'Sign in with your Columbia or Barnard account. Your listing is still here.'
      : 'Sign in with your Columbia or Barnard account to review this swipe.');
    element('g_id_signin').scrollIntoView({block: 'center'});
  }
  return false;
}

function finishSignIn() {
  if (element('market-feed')) {
    // Recheck ownership and blocks on the server. Restore this view once,
    // independently of the student's preference for saving filters long term.
    try {
      const filters = {type: element('market-feed').dataset.type, ts: Date.now()};
      for (const key of ['hall', 'date', 'payment', 'sort']) filters[key] = element('market-' + key).value;
      sessionStorage.setItem(filterKey, JSON.stringify(filters));
    } catch { /* Storage is optional. */ }
    location.reload();
  } else if (element('listingForm')) {
    const expired = element('expired-signin');
    if (expired) expired.hidden = true;
    notice('You’re signed in. Review your listing before submitting.', waitingToPost);
    if (waitingToPost) element('post-listing-submit').focus();
    waitingToPost = false;
  } else location.reload();
}

function showWelcome() {
  const dialog = element('welcome');
  const name = element('display-name');
  name.value = account.name || '';
  element('welcome-error').textContent = '';
  if (!dialog.open) dialog.showModal();
}

element('welcome-form').addEventListener('submit', async event => {
  event.preventDefault();
  const save = element('welcome-save');
  if (save.disabled || !account) return;
  const name = element('display-name').value.trim();
  const error = element('welcome-error');
  if (!name) {
    error.textContent = 'Enter a display name.';
    return;
  }
  save.disabled = true;
  try {
    const result = await requestJSON('/api/save_user', {email: account.email, name});
    if (!result.success) throw new Error('Save failed');
    account.has_profile = true;
    account.name = result.name;
    element('welcome').close();
    drawAccount();
    finishSignIn();
  } catch {
    error.textContent = 'Could not save your name. Try again or sign in again.';
  } finally {
    save.disabled = false;
  }
});

async function handleCredentialResponse(response) {
  if (pendingAuth === 'google') return;
  pendingAuth = 'google';
  try {
    const info = await requestJSON('/api/auth/google', {id_token: response.credential});
    if (!info.authenticated) throw new Error('Sign-in failed');
    account = info;
    drawAccount();
    if (!info.has_profile) showWelcome();
    else finishSignIn();
  } catch (error) {
    notice(error instanceof SignInError ? error.message : 'Could not sign in. Check your connection and try again.');
  } finally {
    pendingAuth = null;
  }
}

async function handleSignOut() {
  try {
    await requestJSON('/api/auth/logout', {});
    forgetPending();
    try { sessionStorage.removeItem(filterKey); } catch { /* Storage is optional. */ }
    window.google?.accounts?.id?.disableAutoSelect?.();
    location.replace('/');
  } catch {
    notice('Could not sign out. Please try again.');
  }
}

function forgetPending() {
  try { sessionStorage.removeItem(pendingKey); } catch { /* Storage is optional. */ }
}

function openForm(button) {
  if (button.disabled || button.nextElementSibling?.dataset.isOwner === 'true') return;
  const {listingId, listingType} = button.dataset;
  if (!requireSignIn()) {
    try {
      sessionStorage.setItem(pendingKey, JSON.stringify({listingId, listingType, at: Date.now()}));
    } catch { /* A private browser can still select the listing after sign-in. */ }
    return;
  }
  if (window.proposeMeetup) return window.proposeMeetup(button);
  const details = button.closest('.market-card').dataset;
  element('listing_id').value = listingId;
  element('listing_type').value = listingType;
  const price = Number(details.price) ? '$' + Number(details.price).toFixed(2) : 'Free';
  const halls = details.halls === 'Any' ? 'Any dining hall' : details.halls;
  element('contact-details').textContent = [price, halls, details.date,
    details.start + ' – ' + details.end + ' ET'].join(' · ');
  element('contact-submit').disabled = false;
  element('myForm').showModal();
}

function closeForm() {
  element('myForm').close();
}

async function prepareListings() {
  if (element('market-feed').dataset.ready !== 'true') {
    await new Promise(resolve => document.addEventListener('market:ready', resolve, {once: true}));
  }
  const buttons = [...document.querySelectorAll('.contact-button')];
  if (!window.proposeMeetup) {
    try {
      const data = await requestJSON('/api/get_contacted_listings', {});
      const sent = new Set(data.contacted_listings.map(item => item.type + ':' + item.id));
      for (const button of buttons) {
        if (sent.has(button.dataset.listingType + ':' + button.dataset.listingId)) {
          button.disabled = true;
          button.classList.add('contacted');
          button.textContent = 'Contacted';
        }
      }
    } catch {
      notice('Could not check your previous introductions. Refresh to try again.');
    }
  }
  // Restore a confirmation step, never send anything just because a user signed in.
  let pending;
  try { pending = JSON.parse(sessionStorage.getItem(pendingKey)); } catch { return; }
  forgetPending();
  if (!pending || !Number.isFinite(pending.at) || pending.at > Date.now() ||
      Date.now() - pending.at >= 10 * 60 * 1000) return;
  const selected = buttons.find(button => button.dataset.listingType === pending.listingType
    && button.dataset.listingId === pending.listingId);
  if (selected && !selected.disabled && !selected.closest('.market-card').hidden &&
      selected.nextElementSibling?.dataset.isOwner !== 'true') {
    selected.focus();
    openForm(selected);
  } else notice('That listing is no longer available or you’ve already contacted it.');
}

for (const button of document.querySelectorAll('.contact-button')) {
  button.addEventListener('click', () => openForm(button));
}
element('myForm')?.querySelector('form').addEventListener('submit', event => {
  if (!requireSignIn(event) || element('contact-submit').disabled) event.preventDefault();
  else element('contact-submit').disabled = true;
});

const removingListings = new Set();
async function deleteListing(id, type) {
  const key = type + ':' + id;
  if (removingListings.has(key) || !requireSignIn() || !confirm('Remove this listing?')) return;
  removingListings.add(key);
  try {
    const res = await fetch('/delete_listing/' + id, {
      method: 'POST', body: new URLSearchParams({listing_type: type})
    });
    if (!res.ok) throw new Error();
    location.reload();
  } catch {
    removingListings.delete(key);
    notice('Could not remove this listing. Refresh to check if it’s still available.');
  }
}

function editListing(id, type) {
  if (requireSignIn()) location.href = '/edit_listing/' + id + '?listing_type=' + encodeURIComponent(type);
}

function updateTime() {
  const label = element('current-time');
  if (label) label.textContent = new Date().toLocaleString('en-US', {
    timeZone: 'America/New_York', weekday: 'short', month: 'short', day: 'numeric',
    hour: 'numeric', minute: '2-digit', timeZoneName: 'short'
  });
}

async function initializeAccount() {
  // Retire values stored by older versions on shared devices.
  try {
    for (const key of ['googleCredential', 'userName', 'userImage', 'userEmail', 'userPhone']) {
      localStorage.removeItem(key);
    }
  } catch { /* Storage is optional. */ }
  try {
    const info = await requestJSON('/api/auth/status');
    // A Google callback supersedes this check, even if it hasn't finished.
    if (pendingAuth !== 'status') return;
    account = info.authenticated ? info : null;
    drawAccount();
    if (!account) {
      if (failedScript) googleUnavailable(false);
      return;
    }
    if (!account.has_profile) showWelcome();
    else if (element('market-feed')) await prepareListings();
    else if (waitingToPost) finishSignIn();
  } catch {
    if (pendingAuth === 'status') notice('Could not check your account. Refresh the page to try again.');
  } finally {
    if (pendingAuth === 'status') pendingAuth = null;
  }
}

window.addEventListener('pageshow', event => {
  if (event.persisted) location.reload();
});
updateTime();
setInterval(updateTime, 30000);
initializeAccount();

// These are referenced by the Google sign-in callback and native template controls.
Object.assign(window, {handleCredentialResponse, handleSignOut, closeForm,
  deleteListing, editListing, requireSignIn});
