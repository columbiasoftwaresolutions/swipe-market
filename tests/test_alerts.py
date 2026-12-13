"""Isolated one-shot alert tests. No real notifications are sent."""
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import (app, db, ListingAlert, User, SellerListing, BuyerListing,
                 BlockedUser, Meetup)  # noqa: E402

URL = "/api/alerts"
BASE = "https://localhost"
NOON = datetime(2030, 1, 2, 17)  # noon in New York
FILTERS = dict(type="seller", hall="John Jay", date="now", payment="Venmo")


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
                        or app.config.get("ISOLATED_POSTGRES") is True)
        self.mail = Mock()
        config = patch.dict(app.config, TESTING=True, ALERTS_ENABLED=True,
                            MEETUPS_ENABLED=True, ALERT_NOTIFY=self.mail)
        config.start()
        self.addCleanup(config.stop)
        clock = patch("alerts.utc_now", return_value=NOON)
        self.now = clock.start()
        self.addCleanup(clock.stop)
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        db.create_all()
        self.addCleanup(db.drop_all)
        self.addCleanup(db.session.remove)
        users = [User(name=n, email=n + "@columbia.edu", phone="555-5555")
                 for n in ("amy", "ben", "cam")]
        db.session.add_all(users)
        db.session.commit()
        self.ids = [u.id for u in users]
        self.client = self.sign_in("amy")

    def sign_in(self, uni):
        client = app.test_client()
        with client.session_transaction(base_url=BASE) as s:
            s.update(user_id="fake", user_email=uni + "@columbia.edu",
                     verified_email=uni + "@columbia.edu")
        return client

    def watch(self, **changes):
        result = self.client.put(URL, base_url=BASE, json={**FILTERS, **changes})
        self.assertEqual(result.status_code, 200)
        return result.json["alert"]

    def add(self, model=SellerListing, **changes):
        default = dict(user_id=self.ids[1], date="2030-01-02", start_time="12:00",
                       end_time="13:00", dining_hall="John Jay, JJ's",
                       price=8, payment_methods="Venmo, Cash")
        row = model(**{**default, **changes})
        db.session.add(row)
        db.session.commit()
        return row

    def run_worker(self, succeeds=True):
        report = app.test_cli_runner().invoke(args=["send-alerts"])
        self.assertEqual(report.exit_code, 0 if succeeds else 1, str(report.exception))
        return report.output

    def test_disabled_no_auth_and_missing_account(self):
        self.assertEqual(app.test_client().get(URL, base_url=BASE).status_code, 401)
        self.assertEqual(self.sign_in("unknown").get(URL, base_url=BASE).status_code, 403)
        app.config["ALERTS_ENABLED"] = False
        self.assertEqual(self.client.put(URL, base_url=BASE, json=FILTERS).status_code, 404)
        self.assertIn("disabled", self.run_worker(False))
        self.assertEqual(ListingAlert.query.count(), 0)
        self.mail.assert_not_called()

    def test_invalid_payload_does_not_replace_existing_alert(self):
        saved = self.watch(date="today")
        for invalid in [[], {}, {**FILTERS, "type": []}, {**FILTERS, "date": "later"},
                        {**FILTERS, "payment": {}}, {**FILTERS, "hall": "Unknown"}]:
            self.assertEqual(self.client.put(URL, base_url=BASE, json=invalid).status_code, 400)
        self.assertEqual(self.client.put(URL, base_url=BASE, data=FILTERS).status_code, 400)
        # Cross-site writes are rejected before entering the alert handler.
        for method in ("PUT", "DELETE"):
            self.assertEqual(self.client.open(URL, method=method, base_url=BASE, json=FILTERS,
                             headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.client.get(URL, base_url=BASE).json["alert"], saved)

    def test_cancel_replacement_and_account_isolation(self):
        self.watch()
        other = self.sign_in("ben")
        self.assertIsNone(other.get(URL, base_url=BASE).json["alert"])
        other.delete(URL, base_url=BASE, json={})
        self.watch(type="buyer", hall="Any")
        self.assertEqual(ListingAlert.query.count(), 1)
        self.assertEqual(self.client.get(URL, base_url=BASE).json["alert"]["type"], "buyer")
        for _ in range(2):
            self.assertIsNone(self.client.delete(URL, base_url=BASE, json={}).json["alert"])
        self.add(BuyerListing)
        self.run_worker()
        self.mail.assert_not_called()

    def test_only_new_visible_matches_and_one_delivery(self):
        self.add()
        self.watch()
        self.add(BuyerListing)
        self.add(user_id=self.ids[0])
        self.add(is_active=False)
        self.add(dining_hall="Ferris")
        self.add(payment_methods="Cash")
        self.add(start_time="09:00", end_time="12:00")
        self.add(start_time="12:01")
        self.add(date="2030-01-03")
        self.add(date="2030-02-30")
        self.run_worker()
        self.mail.assert_not_called()
        self.add(dining_hall="Any", payment_methods="Any")
        self.add()
        self.run_worker()
        self.run_worker()
        self.mail.assert_called_once()
        to, subject, text = self.mail.call_args.args
        self.assertEqual(to, "amy@columbia.edu")
        self.assertIn("$8.00", text)
        self.assertNotIn("ben", text + subject)
        self.assertNotIn("555", text + subject)
        self.assertEqual(ListingAlert.query.count(), 0)

    def test_email_only_mode_skips_paid_matches_and_keeps_watch_for_free(self):
        app.config["MEETUPS_ENABLED"] = False
        self.watch()
        self.add()
        self.run_worker()
        self.mail.assert_not_called()
        self.assertEqual(ListingAlert.query.count(), 1)
        self.add(price=0, payment_methods="None")
        self.run_worker()
        self.mail.assert_called_once()
        self.assertIn("Free", self.mail.call_args.args[-1])

    def test_available_now_window_starts_later(self):
        self.watch()
        self.add(start_time="12:10")
        self.run_worker()
        self.mail.assert_not_called()
        self.now.return_value += timedelta(minutes=10)
        self.run_worker()
        self.mail.assert_called_once()

    def test_free_tomorrow_and_typed_listing_ids(self):
        self.add()
        self.watch(payment="Free", date="tomorrow", type="buyer")
        self.add(BuyerListing, price=0, payment_methods="None")
        self.add(BuyerListing, date="2030-01-03")
        self.add(date="2030-01-03", price=0, payment_methods="None")
        self.run_worker()
        self.mail.assert_not_called()
        self.add(BuyerListing, date="2030-01-03", price=0, payment_methods="None")
        self.run_worker()
        self.mail.assert_called_once()
        self.assertIn("Free", self.mail.call_args.args[-1])
        self.assertIn("type=buyer", self.mail.call_args.args[-1])

    def test_reserved_and_two_way_blocks_and_bans(self):
        self.watch()
        self.add()
        db.session.add_all([BlockedUser(blocker_uni="ben", blocked_uni="amy"),
                            BlockedUser(blocker_uni="amy", blocked_uni="cam")])
        db.session.commit()
        self.add(user_id=self.ids[2])
        self.run_worker()
        self.mail.assert_not_called()
        BlockedUser.query.delete()
        db.session.commit()
        with patch.dict(os.environ, BANNED_UNIS="ben,cam"):
            self.run_worker()
        self.mail.assert_not_called()
        app.config["MEETUPS_ENABLED"] = True
        with patch.object(Meetup, "is_reserved", return_value=True):
            self.run_worker()
        self.mail.assert_not_called()
        with patch.dict(os.environ, BANNED_UNIS="amy"):
            self.run_worker()
        self.mail.assert_not_called()
        self.assertEqual(ListingAlert.query.count(), 0)

    def test_expiry_at_ny_midnight_and_24_hour_limit(self):
        self.now.return_value = datetime(2030, 1, 3, 2, 15)  # 9:15 PM NY
        saved = self.watch(date="today")
        self.assertEqual(saved["day"], "2030-01-02")
        self.assertEqual(saved["expires_at"], "2030-01-03T05:00:00Z")
        self.now.return_value = datetime(2030, 1, 3, 5)
        self.assertIsNone(self.client.get(URL, base_url=BASE).json["alert"])
        self.run_worker()
        self.assertEqual(ListingAlert.query.count(), 0)
        self.watch(date="all")
        self.add(date="2030-01-20")
        self.now.return_value += timedelta(hours=24)
        self.run_worker()
        self.mail.assert_not_called()
        self.assertEqual(ListingAlert.query.count(), 0)

    def test_uncertain_delivery_is_not_retried(self):
        self.watch()
        self.add()
        self.mail.side_effect = TimeoutError("private provider error")
        report = self.run_worker(False)
        self.assertIn("No automatic retries", report)
        self.assertNotIn("private provider error", report)
        self.run_worker()
        self.mail.assert_called_once()

    def test_postgres_worker_skips_locked_alert(self):
        if db.engine.dialect.name != "postgresql":
            self.skipTest("Requires an isolated PostgreSQL database with row locks")
        self.watch()
        row = self.add()
        link = f"?type=seller#listing-seller-{row.id}"
        db.session.remove()
        with db.engine.connect() as conn:
            conn.execute(db.select(ListingAlert.user_id).with_for_update()).all()
            db.session.execute(db.text("SET LOCAL lock_timeout = '1s'"))
            self.run_worker()
            self.mail.assert_not_called()
        self.run_worker()
        self.mail.assert_called_once()
        self.assertIn(link, self.mail.call_args.args[-1])
