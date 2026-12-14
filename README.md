# Swipe Market

[Swipe Market](https://swipemarketcu.com/) lets Columbia and Barnard students offer, request or donate a meal swipe. Students can browse without signing in. A verified university account is required to post and contact another student.

## Default behavior

The homepage shows current and upcoming offers or requests, sorted by New York date, availability and price. Filters can be remembered on this device. **Available now** and **Free now** use campus time. Match counts exclude the student's own listings, which remain available to edit. If the search is empty, posting carries over the relevant role, hall, time and payment choices. Signing in resumes a draft for review and never submits it automatically. A free swipe has no payment method. A weekly series creates up to four individual listings in one transaction. Each occurrence is independent.

Email mode supports free swipes only. Existing paid records remain intact, but paid introductions, new paid posts and paid alert matches are paused. Confirming an introduction shares both students’ names and university email addresses. Phone numbers stay private. The introduction does not reserve a swipe. Owners should remove filled listings. Expired listings are filtered on read, so visiting the homepage does not write to the database. Reports must consider the end time as well as the active flag.

## Meetups

- **View request** returns to a proposal that is already pending. Students can review competing requests for a single listing and see a warning about overlapping plans. Accepting reserves that listing for one person.
- After a cancellation, the requester can select **Choose another time** in **Past meetups**. The app checks the listing again and shows its current terms. A new request requires a separate submission.
- Students can compare the meetup number at the entrance. This reference is public to both participants. Keep private reply codes separate. **Block this match** hides the pair from each other and cancels open requests and unlocked meetups. The profile uses a meetup reference for a blocked match and allows the student who blocked them to undo it. Unblocking never revives canceled meetups.

## Paid exchanges

The meetup flow coordinates an in-person exchange. Swipe Market cannot see a dining hall scan, hold money, verify a payment, or issue refunds. Check-ins and completions are student statements. Before enabling paid exchanges, confirm campus rules and agree who will review reports and how long they will be retained.

- For a paid meetup, wait until both people are at the entrance to check in. Outside staging, neither email is shown before both check-ins. In staging each person can choose to share contact details after acceptance. The first check-in locks the reservation against cancellation and reopening. Never pay in advance. Verify funds in person without relying on a screenshot.
- Each participant uses **Mark complete** and **Confirm swipe** only after entry and payment. Only when both confirm does the exchange count as complete and move to **Past meetups**.
- If something goes wrong, use **Report a problem** instead. Each participant can save one reason on an accepted, unfinished paid exchange through 24 hours after its scheduled time. No-show reporting begins at the scheduled time. After the check-in window ends, find the exchange under **Past meetups**. A block after check-in preserves a limited reporting view.
- A report pauses the exchange, hides contact details, prevents completion and keeps that listing closed. The other participant cannot see the reason. The meetup record stores the report. Any staging notice says only that the exchange is paused. There are no automatic penalties or resolutions. Restricted review requires an authorized operator. The offline preview and local staging use disposable records only.

## Setup

The Flask application uses PostgreSQL, Google sign-in and Gmail. Set a stable private `SECRET_KEY`, `DATABASE_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN` in the host's secret manager. Use a randomly generated session key with at least 32 bytes of entropy. The web pages and server use the same configured Google client ID. The browser-based token setup routes have been retired. Provision or renew the sender's credentials privately. Keep credentials and database exports outside Git.

The production entry point is `app:app`. Use `/readyz` to check database availability and the columns required by the enabled features. It requests zero rows and returns a generic HTTP 503 if a check fails. The lighter `/healthz` checks only whether the application process is responding.

## Isolated staging

For a separate HTTPS service, select `staging.render.yaml` in a new Render Blueprint and verify the reviewed branch and commit. The template defines one free web service with automated deploys off and no database or mail credentials. Do not attach it to the live service. Configure a separate Google client for that origin and supply only `STAGING_GOOGLE_CLIENT_ID` and `STAGING_TESTERS` (comma-separated consenting university accounts). Keep production credentials and shared environment groups off this service. Start it with one synchronous worker.

```sh
gunicorn --workers 1 --threads 1 --bind "0.0.0.0:$PORT" staging:app
```

Staging uses an empty in-memory database, a separate session cookie and a random session key. Restarting clears all records. Unlisted accounts cannot sign in. Guests cannot see test listings. Analytics, introductions by email and outbound listing alerts are disabled. Staging refuses inherited production database, session or mail secrets. Test sign-in and a contact introduction first. Set `STAGING_MEETUPS=1` or `STAGING_ALERTS=1` to rehearse optional flows. Use synthetic listings. Keep real phone numbers out of profiles.

### Rehearse a Venmo exchange

Use two test accounts. Choose a paid Venmo offer or request, agree on the amount and accept it. In this rehearsal, **no money moves**. No checkout, payment link, bank login, receipt image or balance is collected.

1. The student giving the swipe can save a sample Venmo username for the current and future accepted Venmo meetups. Their buyer sees it only after both students check in. Changing or removing the username revokes existing shares. An old booking cannot silently switch to the new recipient. **Hide contact for this meetup** also hides that match’s phone and email shares. **Remove saved Venmo username** works after the meetup closes.
2. Check in on both accounts. On the buyer’s account, select **Review Venmo payment** with the listed amount. Confirm the recipient in person. A username is self-reported. Match the note to the meetup number and keep reply codes private. Never assume a second payment is needed when the first is pending.
3. On the seller’s account, select **Check Venmo receipt**. In a real exchange, the seller would check their own activity for a new incoming payment matching the payer, amount and meetup number before providing entry. A request, pending transfer or screenshot is insufficient. The rehearsal records only the seller’s statement. It cannot validate a payment or guarantee it will not be reversed.
4. Confirm entry separately on both accounts. Try **Report a problem** instead if entry or payment failed. Reports pause completion. A payment dispute must be taken up with the provider.

A separate reviewer can inspect flagged test exchanges. This is off by default. To rehearse it, set `STAGING_REPORT_REVIEWER` to one approved test account already in `STAGING_TESTERS`. Sign in as that account, finish the profile and choose **Review reports**. The view excludes the reviewer’s own meetups and omits names, contact information, Venmo usernames and reply codes. It displays the two accounts of the exchange and cannot transfer money, verify payment, resolve a case or penalize either student. No notifications go to a reviewer. All records disappear on restart.

### Test the meetup by text or email

Set `STAGING_MEETUPS=1`. Make a test profile before trying replies. Leave `STAGING_DELIVERY` unset for a private simulation with sample numbers and no sends. Under **My meetups**, open **Try replies by text and email**. Try a proposal as one tester and accept as another. Test prices and payment methods are for planning only. Never exchange money while testing. Staging keeps contact choices, Venmo preferences and the seller’s receipt check in memory only. Production needs no new table for this prototype.

| Goal | What to send |
| --- | --- |
| Turn on one channel | Send `START` and then `YES` with the new code. Repeat separately for the other channel. |
| Check a meetup | Send `STATUS`. If several meetups are open, use the numbered meetup and its current `STATUS` command. `STATUS 2` opens the next page. |
| Reply to a request | Use `ACCEPT` or `PASS` with its code. Use `LEAVE` to withdraw or cancel while allowed. `CANCEL` is an opt-out word. |
| Meet at the door | Both students send `HERE` with their own codes for paid swipes. For Venmo, the seller first sends `RECEIVED` with the code and confirms the receipt prompt with a fresh `CONFIRM` code. After entry, both use `DONE` and their own new `CONFIRM` commands. Free swipes also need both confirmations. |
| Report a problem | Use `PROBLEM` with the code for a paid exchange, or `NOSHOW` from the scheduled time. Reports are available up to 24 hours after the appointment. |
| Coordinate directly | After acceptance, use `SHARE EMAIL` or `SHARE PHONE` with the code and then confirm. Only the chosen detail goes to this match. The phone must come from the verified test directory. |
| Withdraw sharing | Use `HIDE` with the meetup code, or `HIDE ALL` without a code to hide your details on all current meetups. Previously seen, delivered or in-flight details cannot be recalled. |
| Stop updates | Send `STOP` for that channel. Contact sharing is separate. You can also change preferences in **My meetups**. |

Email action buttons open a draft with the command filled in. Review it and press Send from your university address. Opening an email or a draft cannot confirm an exchange. Opting in returns the current choices for that channel.

Send exactly one command per message. Use the latest code for your own account, meetup and channel. Menu codes last up to 30 minutes. An action on another device, a change in contact sharing, or a new check-in window can invalidate them. Both students can check in or confirm at the same time using their individual codes. Enrollment, sharing and completion confirmations use a separate five-minute code. A new confirmation prompt replaces the previous prompt on that channel. Send `STATUS` to refresh. Unanswered requests expire. A missed check-in or confirmation leaves the exchange incomplete. A report pauses it. None of these actions moves money.

### Optional delivery to consenting testers

The standalone demo has no delivery path. Staging can send actual test notices using the existing Swipe Market Gmail integration and, separately, Twilio. Leave `STAGING_DELIVERY` unset to keep all delivery off.

- To enable a controlled rehearsal, choose `email`, `sms` or `both` for `STAGING_DELIVERY`. Store `STAGING_DELIVERY_RECIPIENTS` privately as a JSON object mapping each consenting test account to its verified E.164 phone number or JSON null for email only. All recipients must also belong to `STAGING_TESTERS`. Never use a profile phone as verification.
- Email uses the existing `trades@swipemarketcu.com` Workspace sender and Gmail send-only scope. Configure a separate authorization for that mailbox with `STAGING_GMAIL_CLIENT_ID`, `STAGING_GMAIL_CLIENT_SECRET` and `STAGING_GMAIL_REFRESH_TOKEN` in the private service settings. Keep the live refresh token, credentials and mailbox password out of staging.
- SMS requires `STAGING_TWILIO_ACCOUNT_SID`, `STAGING_TWILIO_KEY_SID`, `STAGING_TWILIO_KEY_SECRET` and an approved `STAGING_SMS_FROM` number. Confirm sender registration, tester ownership and consent, opt-out handling and potential charges before enabling. Keep sender and recipient details out of Git.
- Each student must enable their own channels in **My meetups** or by verified reply. Both start off and reset on restart. A provider opt-out is independent of the in-app preference. Never re-enroll someone who withdrew consent.
- Explicit actions trigger best-effort notices after commit. Automatic withdrawals on listing edits are preview-only. While the single test worker is awake, it checks every 30 seconds. For paid meetups booked in advance, the worker can send a fresh check-in prompt 15 minutes before the appointment. It skips prompts delayed by five minutes or more, students who joined at or after opening, and meetups with an existing check-in. It also checks for missed check-ins or missing confirmations from the last hour. The inbox can also request a check. The queue drops expired or superseded updates and does not retry uncertain sends. A restart loses records and pending notices. Each channel allows 20 outbound attempts per tester per hour, including replies. A failed or delayed message never proves a meetup was completed.

### Enable inbound replies only for a controlled test

Keep the inbound flags off until the matching outbound service, consenting tester map and private HTTPS host are ready. Configure `STAGING_REPLY_ORIGIN` as the exact public HTTPS origin without a trailing slash, path or query. Real delivery disables the browser reply simulator. The signed callbacks look up a preverified tester who already has a staging profile. The server limits ordinary incoming commands to 20 per minute per tester and channel. Opt-out and bulk revocation remain available.

- For SMS, set `STAGING_SMS_REPLIES=1` and the private `STAGING_TWILIO_AUTH_TOKEN` for signature checks. Configure the approved sending number to POST inbound messages to `/hooks/meetups/sms` at that origin. Check carrier and provider opt-outs in a consenting rehearsal. Provider-side blocks can prevent a text from reaching the app.
- For email, set `STAGING_EMAIL_REPLIES=1`, a dedicated test inbox as `STAGING_REPLY_EMAIL` and a separate high-entropy `STAGING_REPLY_SECRET` of at least 32 printable non-space characters. The existing sender keeps send-only access. Its Reply-To points to the test inbox. Email actions open drafts that the tester must send.
- Install `scripts/MeetupReplies.gs` only on that separate inbox. Enable the Gmail v1 advanced service and scopes `gmail.readonly` and `script.external_request`. Keep the script private. Set the same origin, inbox and secret as private script properties plus `STAGING_REPLY_SENDERS` as a comma-separated list of verified university addresses. Run `pollMeetupReplies` every minute during the approved test only. It signs commands for `/hooks/meetups/email`. Remove the trigger to stop polling.
- For the first email, use the subject **Swipe Market** with just `START` in the body. Reply from the same university address with one plain-text command above the quote. Omit signatures, attachments, other recipients and forwarding. Ambiguous, automated or unauthenticated replies are ignored. The relay checks aligned SPF, DKIM and DMARC and accepts mail received within five minutes. Test each mailbox before relying on replies.

## Local checks

Use Python 3.12 and Node 22 or later.

```sh
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
node --test tests/*.test.js
```

The default suite uses disposable SQLite databases. Two tests require PostgreSQL row locking and run in the separate PostgreSQL check. With PostgreSQL server and client binaries installed, run as an unprivileged user.

```sh
PATH="$(pg_config --bindir):$PATH" python tests/run_postgres.py
```

This starts a private socket-only cluster, seeds synthetic legacy rows and compares their checksums after backup, restore and both SQL scripts. It also forces each migration to fail just before commit and checks that no partial tables remain. It tests incompatible schemas, competing acceptances and simultaneous alert workers. It ignores inherited connection settings. No pre-existing database is used.

For browser checks, install Playwright and Chromium, then run the test with simulated sessions and mail. It starts a disposable Flask server on a random loopback port and blocks external sites. Only the test server uses HTTP so Chromium can exercise real form redirects locally.

```sh
python -m pip install playwright
python -m playwright install chromium
python tests/browser_smoke.py
```

## Optional rollout

Both features default to off. No automatic migrations run at application startup. The existing five tables are sufficient for email mode. Verify the deployed revision and environment first. Check that the deployment has a stable secret key before switching releases.

Use the read-only schema check on a verified target through a privately configured PostgreSQL service. Run it on the restored copy first, then before rollout and after each selected migration. It inspects catalog metadata without selecting student records. Stop if it fails. A notice about a missing optional table means its corresponding feature must stay disabled.

```sh
psql -X -v ON_ERROR_STOP=1 -f scripts/preflight.sql
```

1. Run the PostgreSQL and browser checks. Record the current deployed revision. Create a private provider snapshot or encrypted database backup immediately before release. Restore it into an isolated instance and verify table counts and representative rows. Never commit a dump or point automated tests at the restored student database.
2. Rehearse each selected SQL file in staging with a matching schema and synthetic records. Verify that the five existing tables and their data are unchanged. The scripts only create new tables and indexes, with a short lock timeout. They fail if their table already exists. If any step fails, stop and inspect the schema. Do not rerun the legacy migration history on a populated database.
3. Deploy with both flags off and verify the existing workflows. Apply the selected additive SQL scripts once with a migration role and a client set to stop on errors. Verify the application role can read and write the new tables and use the meetup ID sequence. Confirm the app still works with both flags off.
4. Set `MEETUPS_ENABLED=1` only after `scripts/meetups.sql` is present in the database. A listing represents one swipe. Proposing does not reserve it. Acceptance closes it. Email addresses are shared on acceptance for free swipes and after both check-ins for paid swipes. Check-in opens 15 minutes before the appointment and closes 30 minutes afterward. Completion requires both participants. A timely cancellation can reopen an unconsumed, unexpired listing. A no-show leaves the listing closed. Review open introductions before changing modes. The new table must include the nullable owner_issue and requester_issue fields. If a prototype table already exists, keep the flag off and review its schema separately. Never replace it by dropping the table.
5. Set `ALERTS_ENABLED=1` only after `scripts/alerts.sql` is present and the same release is ready to run `flask --app app send-alerts` every minute. Each account can watch for one new matching listing for up to 24 hours. It replaces the previous watch. The worker consumes a match before sending to avoid repeated emails after uncertain delivery. Monitor failures, since an interrupted send can lose an alert.
6. Confirm sign-in and mail in a designated test environment with consenting test accounts. Monitor failures and duplicate reservations before wider rollout. No payment processing is included.

## Rollback

Stop the alert schedule. Turn off the corresponding flags or restore the previous release. Preserve the additive tables and all student data. An accepted or completed listing stays inactive when the feature is disabled. Reconcile open meetups and expired alerts before reenabling. Do not restore over newer student activity. If data recovery is necessary, restore to a separate instance first and reconcile only the affected records.
