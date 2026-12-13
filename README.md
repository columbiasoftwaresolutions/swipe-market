# Swipe Market

[Swipe Market](https://swipemarketcu.com/) lets Columbia and Barnard students offer, request or donate a meal swipe. Students can browse without signing in. A verified university account is required to post and contact another student.

## Default behavior

The homepage shows current and upcoming offers or requests, sorted by New York date, availability and price. Filters can be remembered on this device. A free swipe has no payment method. A weekly series creates up to four individual listings in one transaction. Each occurrence is independent.

Email mode supports free swipes only. Existing paid records remain intact, but paid introductions, new paid posts and paid alert matches are paused. Confirming an introduction shares both students’ names and university email addresses. Phone numbers stay private. The introduction does not reserve a swipe. Owners should remove filled listings. Expired listings are filtered on read, so visiting the homepage does not write to the database. Reports must consider the end time as well as the active flag.

## Paid exchanges outside staging

The meetup flow coordinates an in-person exchange. Swipe Market cannot see a dining hall scan, hold money, verify a payment, or issue refunds. Check-ins and completions are student statements. Before enabling paid exchanges, confirm campus rules and agree who will review reports and how long they will be retained.

- For a paid meetup, wait until both people are at the entrance to check in. Neither email is shown before both check-ins. The first check-in locks the reservation against cancellation and reopening. Never pay in advance. Verify funds in person without relying on a screenshot.
- Each participant uses **Mark complete** and **Confirm swipe** only after entry and payment. A single confirmation gives neither person credit. Both confirmations move the exchange to **Past meetups**.
- If something goes wrong, use **Report a problem** instead. Each participant can save one reason on an accepted, unfinished paid exchange through 24 hours after its scheduled time. No-show reporting begins at the scheduled time. After the check-in window ends, find the exchange under **Past meetups**. A block after check-in preserves a limited reporting view.
- A report pauses the exchange, hides contact details, prevents completion and keeps that listing closed. The other participant cannot see the reason. Reports are stored on the meetup record, without email, automatic penalties, or automatic resolution. Restricted review requires an authorized operator. The offline preview and local staging use disposable records only.

## Setup

The Flask application uses PostgreSQL, Google sign-in and Gmail. Set a stable private `SECRET_KEY`, `DATABASE_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN` in the host's secret manager. Use a randomly generated session key with at least 32 bytes of entropy. The web pages and server use the same configured Google client ID. The browser-based token setup routes have been retired. Provision or renew the sender's credentials privately. Keep credentials and database exports outside Git.

The production entry point is `app:app`. Use `/readyz` to check database availability and the columns required by the enabled features. It requests zero rows and returns a generic HTTP 503 if a check fails. The lighter `/healthz` checks only whether the application process is responding.

## Isolated staging

For a separate HTTPS service, select `staging.render.yaml` in a new Render Blueprint and verify the reviewed branch and commit. The template defines one free web service with automated deploys off and no database or mail credentials. Do not attach it to the live service. Configure a separate Google client for that origin and supply only `STAGING_GOOGLE_CLIENT_ID` and `STAGING_TESTERS` (comma-separated consenting university accounts). Keep production credentials and shared environment groups off this service. Start it with one synchronous worker.

```sh
gunicorn --workers 1 --threads 1 --bind "0.0.0.0:$PORT" staging:app
```

Staging uses an empty in-memory database, a separate session cookie and a random session key. Restarting clears all records. Unlisted accounts cannot sign in. Guests cannot see test listings. Analytics, introductions by email and outbound listing alerts are disabled. Staging refuses inherited production database, session or mail secrets. Test sign-in and a contact introduction first. Set `STAGING_MEETUPS=1` or `STAGING_ALERTS=1` to rehearse optional flows. Use synthetic listings. Keep real phone numbers out of profiles.

### Test wallet and disputes

With staging meetups on, each user starts with $25 of simulated credit. The staging entry point creates one extra in-memory table. There is no payment provider or live migration for the test wallet. Use exactly one synchronous web worker with one request thread. The balance check and reservation depend on serial request handling.

1. The buyer authorizes the exact price in cents on proposing a purchase or accepting a seller's offer. Acceptance rechecks available credit and creates a single hold in the reservation transaction. A pending proposal moves no credit. A cancellation before anyone checks in returns the hold.
2. Both students check in before using the swipe. After entry, each chooses **Mark complete** and **Confirm swipe**. Both confirmations release the hold. A duplicate action cannot transfer credit twice.
3. A problem report freezes the credit. After the 30-minute check-in window, an unreported meetup with fewer than two check-ins automatically returns credit to the buyer. With both check-ins and a missing confirmation, credit stays frozen for review. Timeout outcomes are computed on read. The simulation cannot independently verify entry.
4. To rehearse a decision, designate a separate nonparticipating tester as `STAGING_REVIEWER`. That signed-in tester can list disputed IDs using `GET /api/meetups/review` and post a JSON object with a single `decision` field of `refund` or `release` to `/api/meetups/<id>/review`. Decisions are final for that test hold and do not award completion credit. With no reviewer, disputes remain frozen until restart.

### Optional delivery to consenting testers

By default **Text and email previews** shows only a private simulation of the latest update per meetup. The standalone demo has no delivery path. Staging can send actual test notices using the existing Swipe Market Gmail integration and, separately, Twilio. Leave `STAGING_DELIVERY` unset to keep all delivery off.

- To enable a controlled rehearsal, choose `email`, `sms` or `both` for `STAGING_DELIVERY`. Store `STAGING_DELIVERY_RECIPIENTS` privately as a JSON object mapping each consenting test account to its verified E.164 phone number or JSON null for email only. All recipients must also belong to `STAGING_TESTERS`. Never use a profile phone as verification.
- Email uses the existing `trades@swipemarketcu.com` Workspace sender and Gmail send-only scope. Configure a separate authorization for that mailbox with `STAGING_GMAIL_CLIENT_ID`, `STAGING_GMAIL_CLIENT_SECRET` and `STAGING_GMAIL_REFRESH_TOKEN` in the private service settings. Keep the live refresh token, credentials and mailbox password out of staging.
- SMS requires `STAGING_TWILIO_ACCOUNT_SID`, `STAGING_TWILIO_KEY_SID`, `STAGING_TWILIO_KEY_SECRET` and an approved `STAGING_SMS_FROM` number. Confirm sender registration, tester ownership and consent, opt-out handling and potential charges before enabling. Keep sender and recipient details out of Git.
- Each student must enable their own channels under **My meetups**. Both start off and reset on restart. Students can turn them off there or reply STOP to texts. A provider opt-out is independent of the in-app preference. Never re-enroll someone who withdrew consent.
- Explicit meetup actions and review decisions can trigger a private update after commit. Automatic withdrawals on listing changes are preview-only. Deadline notifications require the opted-in student to refresh or keep the inbox open within an hour after expiry. Delivery runs on a separate in-process queue, without retries or delivery guarantees. Restart can discard pending notices. Each channel is limited to 20 attempts per tester per hour while the process runs. The inbox remains the source of truth.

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
