# Swipe Market

[Swipe Market](https://swipemarketcu.com/) lets Columbia and Barnard students offer, request or donate a meal swipe. Students can browse without signing in. A verified university account is required to post and contact another student.

## Default behavior

The homepage shows current and upcoming offers or requests, sorted by New York date, availability and price. Filters can be remembered on this device. A free swipe has no payment method. A weekly series creates up to four individual listings in one transaction. Each occurrence is independent.

In email mode, confirming an introduction shares both students’ names and university email addresses. Phone numbers stay private. The introduction does not reserve a swipe. Owners should remove filled listings. Expired listings are filtered on read, so visiting the homepage does not write to the database. Reports must consider the end time as well as the active flag.

## Setup

The Flask application uses PostgreSQL, Google sign-in and Gmail. Set a stable private `SECRET_KEY`, `DATABASE_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GMAIL_REFRESH_TOKEN` in the host's secret manager. Use a randomly generated session key with at least 32 bytes of entropy. The web pages and server use the same configured Google client ID. The browser-based token setup routes have been retired. Provision or renew the sender's credentials privately. Keep credentials and database exports outside Git.

The production entry point is `app:app`. Use `/readyz` to check database availability and the columns required by the enabled features. It requests zero rows and returns a generic HTTP 503 if a check fails. The lighter `/healthz` checks only whether the application process is responding.

## Isolated staging

For a separate HTTPS service, select `staging.render.yaml` in a new Render Blueprint and verify the reviewed branch and commit. The template defines one free web service with automated deploys off and no database or mail credentials. Do not attach it to the live service. Configure a separate Google client for that origin and supply only `STAGING_GOOGLE_CLIENT_ID` and `STAGING_TESTERS` (comma-separated consenting university accounts). Keep production credentials and shared environment groups off this service. Start it with one synchronous worker.

```sh
gunicorn --workers 1 --threads 1 --bind "0.0.0.0:$PORT" staging:app
```

Staging uses an empty in-memory database, a separate session cookie and a random session key. Restarting clears all records. Unlisted accounts cannot sign in. Guests cannot see test listings. Analytics and outbound mail are disabled. Staging refuses to start with inherited database, session or mail secrets. Test sign-in and a contact introduction first. Set `STAGING_MEETUPS=1` or `STAGING_ALERTS=1` to rehearse optional flows. Use synthetic listings and no real phone numbers. A real mail delivery check requires a separately authorized sender and recipients.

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
4. Set `MEETUPS_ENABLED=1` only after `scripts/meetups.sql` is present in the database. A listing represents one swipe. Proposing does not reserve it. Acceptance closes it and reveals email addresses to the two participants. Check-in opens 15 minutes before the appointment and closes 30 minutes afterward. Completion requires both participants. A timely cancellation can reopen an unconsumed, unexpired listing. A no-show leaves the listing closed. Review open introductions before changing modes.
5. Set `ALERTS_ENABLED=1` only after `scripts/alerts.sql` is present and the same release is ready to run `flask --app app send-alerts` every minute. Each account can watch for one new matching listing for up to 24 hours. It replaces the previous watch. The worker consumes a match before sending to avoid repeated emails after uncertain delivery. Monitor failures, since an interrupted send can lose an alert.
6. Confirm sign-in and mail in a designated test environment with consenting test accounts. Monitor failures and duplicate reservations before wider rollout. No payment processing is included.

## Rollback

Stop the alert schedule. Turn off the corresponding flags or restore the previous release. Preserve the additive tables and all student data. An accepted or completed listing stays inactive when the feature is disabled. Reconcile open meetups and expired alerts before reenabling. Do not restore over newer student activity. If data recovery is necessary, restore to a separate instance first and reconcile only the affected records.
