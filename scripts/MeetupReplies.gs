/**
 * OPTIONAL. Install only in a separate, private, reply-only Gmail account.
 * Never grant this script access to the live trades mailbox. Enable Gmail
 * advanced service (v1). Use explicit gmail.readonly and script.external_request
 * OAuth scopes. Do not publish a web app or grant other people edit access.
 * Set private Script Properties STAGING_REPLY_ORIGIN (exact HTTPS origin),
 * STAGING_REPLY_EMAIL (this mailbox), STAGING_REPLY_SECRET (unique random key,
 * 32+ characters), STAGING_REPLY_SENDERS (comma-separated verified testers).
 * Use the same origin, inbox and secret as staging. Enable a one-minute trigger
 * for pollMeetupReplies only after approval. Remove the trigger to stop.
 *
 * Send the first email with subject "Swipe Market" and only START in the
 * body. Subsequent replies must contain one command above the quoted message.
 * Unsupported clients or missing authentication evidence fail closed.
 */
function mailboxAddress(value) {
  const match = /^(?:(?:"[^<>"\r\n]*"\s*|[^<>,;@"]*)<([^<>]+)>|([^<>,; ]+))$/.exec(value || '');
  const address = match ? (match[1] || match[2]).toLowerCase() : '';
  return /^[a-z0-9_+.-]+@[a-z0-9.-]+\.[a-z]+$/.test(address) ? address : '';
}

function authenticatedSender(headers, inbox) {
  const byName = Object.create(null);
  for (const field of headers) {
    const key = field.name.toLowerCase();
    if (!byName[key]) byName[key] = [];
    byName[key].push(field.value.replace(/\r?\n[ \t]+/g, ' ').trim());
  }
  const one = key => byName[key]?.length === 1 ? byName[key][0] : '';
  const from = mailboxAddress(one('from'));
  if (!from || mailboxAddress(one('to')) !== inbox || mailboxAddress(one('delivered-to')) !== inbox ||
      (byName['reply-to'] && mailboxAddress(one('reply-to')) !== from) ||
      !/^(?:re:\s*)*swipe market(?: \[test\] [^\r\n]{1,100})?$/i.test(one('subject')) ||
      Object.keys(byName).some(k => /^(?:cc$|bcc$|sender$|auto-submitted$|precedence$|list-|resent-|x-forwarded|x-auto)/.test(k))) return '';

  // Require a single Gmail verdict. Do not use ARC results, the visible From
  // address alone, or a header injected alongside Google's own assessment.
  const result = one('authentication-results').toLowerCase().replace(/\([^()]*\)/g, ' ');
  const [issuer, ...checks] = result.split(';').map(v => v.trim());
  if (issuer !== 'mx.google.com' || /[()]/.test(result)) return '';
  const domain = from.split('@')[1];
  const passed = (kind, field, accepted) => {
    const found = checks.filter(c => c.startsWith(kind + '='));
    if (found.length !== 1 || !found[0].startsWith(kind + '=pass ')) return false;
    const values = found[0].split(/\s+/).filter(s => s.startsWith(field + '='));
    return values.length === 1 && accepted.includes(values[0].slice(field.length + 1));
  };
  return passed('spf', 'smtp.mailfrom', [from]) && passed('dmarc', 'header.from', [domain]) &&
    (passed('dkim', 'header.i', ['@' + domain, from]) || passed('dkim', 'header.d', [domain]))
    ? from : '';
}

function plainCommand(payload) {
  const parts = payload.mimeType === 'multipart/alternative' ? payload.parts || [] : [payload];
  const plain = parts.filter(p => p.mimeType === 'text/plain');
  if (plain.length !== 1 || parts.some(p => p.filename || !['text/plain','text/html'].includes(p.mimeType))) return '';
  const body = plain[0].body;
  if (!body?.data || body.size > 16384) return '';
  const lines = Utilities.newBlob(Utilities.base64DecodeWebSafe(body.data)).getDataAsString('UTF-8')
    .replace(/\r\n/g, '\n').trim().split('\n');
  const first = lines.shift();
  if (!/^[A-Za-z0-9 .]{1,80}$/.test(first)) return '';
  const tail = lines.join('\n').trim().replace(/^On [^\n]{1,250}(?:\n[^\n]{1,250})? wrote:\n(?=>)/i, '');
  if (tail.split('\n').some(line => line.trim() && !line.trimStart().startsWith('>'))) return '';
  return first.trim().toUpperCase();
}

function pollMeetupReplies() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(100)) return;
  try {
    const props = PropertiesService.getScriptProperties();
    const cfg = props.getProperties();
    const inbox = mailboxAddress(cfg.STAGING_REPLY_EMAIL);
    const secret = cfg.STAGING_REPLY_SECRET || '';
    const origin = cfg.STAGING_REPLY_ORIGIN || '';
    const allowed = new Set((cfg.STAGING_REPLY_SENDERS || '').split(',').map(s => s.trim().toLowerCase()));
    if (!inbox || /^trades(?:\+.*)?@swipemarketcu\.com$/.test(inbox) || allowed.has(inbox) ||
        !/^https:\/\/[a-z0-9.-]+\.[a-z]+$/.test(origin) || !/^[!-~]{32,256}$/.test(secret) ||
        Gmail.Users.getProfile('me').emailAddress.toLowerCase() !== inbox) return;

    const url = origin + '/hooks/meetups/email';
    const now = Math.floor(Date.now() / 1000);
    const seen = JSON.parse(cfg.RECENT_MEETUP_IDS || '{}');
    for (const [key, at] of Object.entries(seen)) if (at < now - 330) delete seen[key];
    const page = Gmail.Users.Messages.list('me', {
      labelIds: ['INBOX'], q: 'after:' + (now - 300) + ' subject:"Swipe Market"', maxResults: 50
    });
    const batch = (page.messages || []).filter(ref => !seen[ref.id])
      .map(ref => Gmail.Users.Messages.get('me', ref.id, {format: 'full'}))
      .sort((a, b) => Number(a.internalDate) - Number(b.internalDate));
    for (const mail of batch) {
      const received = Math.floor(Number(mail.internalDate) / 1000);
      if (!Number.isFinite(received) || received > now || received < now - 300 ||
          !mail.labelIds?.includes('INBOX') || mail.labelIds.some(x => ['SPAM','TRASH','SENT','DRAFT'].includes(x))) continue;
      const sender = authenticatedSender(mail.payload.headers, inbox);
      if (!sender || !allowed.has(sender)) continue;
      const command = plainCommand(mail.payload);
      if (!command) continue;
      const payload = JSON.stringify({id: mail.id, received, to: inbox, sender, command});
      const signature = Utilities.base64Encode(Utilities.computeHmacSha256Signature(
        url + '\n' + payload, secret, Utilities.Charset.UTF_8));
      // Save only opaque IDs and receipt times. Never replay an ambiguous send.
      seen[mail.id] = received;
      props.setProperty('RECENT_MEETUP_IDS', JSON.stringify(seen));
      UrlFetchApp.fetch(url, {method: 'post', contentType: 'application/json', payload,
        followRedirects: false, muteHttpExceptions: true, headers: {'X-Swipe-Signature': signature}});
    }
  } catch (ignored) {
    throw new Error('Reply polling failed. Check the private test configuration.');
  } finally {
    lock.releaseLock();
  }
}
