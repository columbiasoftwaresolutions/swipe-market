"""Meetup API tests. All mail is mocked and production URLs are never used."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import app, db, Meetup, User, BuyerListing, SellerListing  # noqa: E402


BASE = "https://localhost"
URL = "/api/meetups"
ALICE, BOB, CAROL = "alice@columbia.edu", "bob@barnard.edu", "carol@columbia.edu"
NOON = datetime(2030, 1, 2, 17)  # Noon in New York.


class MeetupTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
                        or app.config.get("ISOLATED_POSTGRES") is True)
        self.mail = Mock(return_value=True)
        settings = patch.dict(app.config, TESTING=True, MEETUPS_ENABLED=True, MEETUP_NOTIFY=self.mail)
        settings.start()
        self.addCleanup(settings.stop)
        now = patch("meetups.utc_minute", return_value=NOON)
        self.now = now.start()
        self.addCleanup(now.stop)
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        db.create_all()
        self.addCleanup(db.drop_all)
        self.addCleanup(db.session.remove)
        people = [User(email=e, name=e.split("@")[0], phone="555-1111") for e in (ALICE, BOB, CAROL)]
        db.session.add_all(people)
        db.session.flush()
        self.people = [u.id for u in people]
        opts = dict(user_id=people[0].id, date="2030-01-02", start_time="11:30", end_time="13:00",
                    dining_hall="John Jay, JJ's", payment_methods="Venmo, Cash", price=8)
        self.sale = SellerListing(**opts)
        self.buy = BuyerListing(**opts)
        db.session.add_all([self.sale, self.buy])
        db.session.commit()
        self.data = dict(listing_type="seller", listing_id=self.sale.id, hall="John Jay",
                         time="12:10", date=self.sale.date, payment="Cash", price=8)
        db.session.remove()

    def client(self, who):
        client = app.test_client()
        with client.session_transaction(base_url=BASE) as s:
            s.update(user_id="fake", user_email=who, verified_email=who)
        return client

    def create(self, who=BOB, **overrides):
        return self.client(who).post(URL, json={**self.data, **overrides}, base_url=BASE)

    def action(self, actor, key, verb):
        return self.client(actor).post(f"{URL}/{key}/{verb}", json={}, base_url=BASE)

    def inbox(self, actor):
        return self.client(actor).get(URL, base_url=BASE).json["meetups"]

    def listing(self):
        return db.session.get(SellerListing, self.data["listing_id"], populate_existing=True)

    def reserve(self):
        key = self.create().json["meetup"]["id"]
        response = self.action(ALICE, key, "accept")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.listing().is_active)
        return key

    def test_feature_disabled_and_auth(self):
        app.config["MEETUPS_ENABLED"] = False
        self.assertEqual(self.create().status_code, 404)
        app.config["MEETUPS_ENABLED"] = True
        self.assertEqual(app.test_client().get(URL, base_url=BASE).status_code, 401)
        self.assertEqual(self.create("missing@columbia.edu").status_code, 403)
        self.assertEqual(self.create(ALICE).status_code, 409)
        with patch.dict(os.environ, BANNED_UNIS="alice"):
            self.assertEqual(self.create().status_code, 409)
        with patch.dict(os.environ, BANNED_UNIS="bob"):
            self.assertEqual(self.create().status_code, 401)
        self.assertEqual(Meetup.query.count(), 0)
        self.mail.assert_not_called()

    def test_invalid_details_never_write(self):
        for field, invalid in {
            "listing_type": ["invalid", None, []], "listing_id": [0, True, -1, "1", 2**32, 987654],
            "price": [True, -1, 8.01, "8", None], "date": ["2030-02-30", "2030-01-03", {}],
            "hall": ["Any", "Ferris", {}], "payment": ["None", "Any", "Zelle", []],
            "time": ["11:59", "13:00", "13:01", "12:3", "12:01:00", "24:00", None],
        }.items():
            for value in invalid:
                with self.subTest(field=field, value=value):
                    self.assertIn(self.create(**{field: value}).status_code, [400, 409])
        client = self.client(BOB)
        for payload in [dict(data=self.data), dict(json=[])]:
            self.assertEqual(client.post(URL, base_url=BASE, **payload).status_code, 400)
        self.assertEqual(client.post(URL, json=self.data, base_url=BASE,
                                     headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(Meetup.query.count(), 0)
        self.mail.assert_not_called()

    def test_free_any_and_typed_listing_ids(self):
        obj = self.listing()
        obj.price, obj.payment_methods, obj.dining_hall = 0, "None", "Any"
        db.session.commit()
        self.assertEqual(self.create(price=0).status_code, 400)
        data = self.create(price=0, payment="None", hall="Hewitt").json["meetup"]
        self.assertEqual(self.action(ALICE, data["id"], "accept").status_code, 200)
        self.assertEqual(Meetup.reserved_keys(), {("seller", self.data["listing_id"])})
        self.assertEqual(self.create(listing_type="buyer").status_code, 200)
        self.assertEqual(self.create(CAROL, price=0, payment="None").status_code, 409)

    def test_privacy_owner_only_and_decline(self):
        data = self.create().json["meetup"]
        self.assertIsNone(data["contact_email"])
        key = data["id"]
        self.assertEqual(self.mail.call_args.args[0], ALICE)
        self.assertNotIn(BOB, self.mail.call_args.args[2])
        self.assertNotIn("555-1111", str(self.inbox(ALICE)))
        self.assertIsNone(self.inbox(ALICE)[0]["contact_email"])
        self.assertFalse(self.inbox(CAROL))
        self.assertEqual(self.action(CAROL, key, "accept").status_code, 404)
        for verb in ("accept", "pass", "arrive", "complete"):
            self.assertEqual(self.action(BOB, key, verb).status_code, 409)
        self.assertEqual(self.action(ALICE, key, "pass").json["meetup"]["status"], "declined")
        self.assertEqual(self.action(ALICE, key, "accept").status_code, 409)
        withdraw = self.create().json["meetup"]["id"]
        self.assertEqual(self.action(BOB, withdraw, "cancel").status_code, 200)
        self.assertTrue(self.listing().is_active)

    def test_one_reservation_cancel_and_rebook(self):
        first = self.create().json["meetup"]["id"]
        self.assertEqual(self.create().status_code, 409)
        second = self.create(CAROL).json["meetup"]["id"]
        self.assertEqual(self.action(ALICE, second, "accept").json["meetup"]["contact_email"], CAROL)
        self.assertEqual(self.action(ALICE, first, "accept").status_code, 409)
        self.assertEqual(self.inbox(BOB)[0]["status"], "canceled")
        self.assertEqual(self.inbox(CAROL)[0]["contact_email"], ALICE)
        self.assertEqual(self.action(CAROL, second, "cancel").status_code, 200)
        self.assertTrue(self.listing().is_active)
        self.assertIsNone(self.inbox(CAROL)[0]["contact_email"])
        self.reserve()

    def test_reserved_listing_stays_closed_on_feature_rollback(self):
        self.reserve()
        key = self.data["listing_id"]
        owner = self.client(ALICE)
        for enabled in (True, False):
            app.config["MEETUPS_ENABLED"] = enabled
            result = owner.get("/", base_url=BASE)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn(f'id="listing-seller-{key}"', result.get_data(as_text=True))
            for route in ("edit_listing", "delete_listing"):
                response = owner.post(f"/{route}/{key}", data={"listing_type": "seller"}, base_url=BASE)
                self.assertEqual(response.status_code, 409)
            self.assertFalse(self.listing().is_active)

    def test_edit_withdraws_pending_and_preserves_other_listing(self):
        seller = self.create().json["meetup"]["id"]
        buyer = self.create(listing_type="buyer").json["meetup"]["id"]
        changes = dict(listing_type="seller", date=self.data["date"], start_time="12:00",
                       end_time="13:00", price="7")
        changes.update({"dining_hall[]": "John Jay", "payment_methods[]": "Cash"})
        result = self.client(ALICE).post(f"/edit_listing/{self.data['listing_id']}",
                                         data=changes, base_url=BASE)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(self.action(ALICE, seller, "accept").status_code, 409)
        self.assertEqual(self.action(ALICE, buyer, "accept").status_code, 200)
        self.assertTrue(self.listing().is_active)

    def test_arrival_confirmations_and_counts(self):
        key = self.reserve()
        self.assertTrue(self.action(ALICE, key, "arrive").json["meetup"]["arrived"])
        self.assertTrue(self.inbox(BOB)[0]["other_arrived"])
        self.assertEqual(self.action(ALICE, key, "arrive").status_code, 409)
        self.assertEqual(self.action(BOB, key, "complete").json["meetup"]["status"], "accepted")
        self.assertEqual(self.action(BOB, key, "complete").status_code, 409)
        self.assertEqual(Meetup.completed_counts(), {})
        result = self.action(ALICE, key, "complete").json["meetup"]
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(result["contact_email"])
        self.assertEqual(self.action(ALICE, key, "cancel").status_code, 409)
        self.assertTrue(Meetup.is_reserved("seller", self.data["listing_id"]))
        self.assertEqual(Meetup.completed_counts(), {self.people[0]: 1, self.people[1]: 1})
        self.assertFalse(self.listing().is_active)

    def test_blocking_accepted_releases_and_hides(self):
        key = self.reserve()
        response = self.client(BOB).post("/api/block_user", json={"blocked_uni": "alice"}, base_url=BASE)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.inbox(ALICE))
        self.assertFalse(self.inbox(BOB))
        self.assertEqual(self.create().status_code, 409)
        self.assertEqual(self.action(ALICE, key, "arrive").status_code, 409)
        self.assertTrue(self.listing().is_active)

    def test_cancel_does_not_revive_when_partly_completed(self):
        key = self.reserve()
        self.action(BOB, key, "complete")
        self.assertEqual(self.action(ALICE, key, "cancel").status_code, 200)
        self.assertFalse(self.listing().is_active)

    def test_late_cancel_keeps_listing_closed(self):
        self.listing().end_time = "12:15"
        db.session.commit()
        key = self.reserve()
        self.now.return_value = NOON + timedelta(minutes=16)
        self.assertEqual(self.action(BOB, key, "cancel").status_code, 200)
        self.assertFalse(self.listing().is_active)

    def test_accept_rechecks_listing(self):
        key = self.create().json["meetup"]["id"]
        self.listing().price = 10
        db.session.commit()
        self.assertEqual(self.action(ALICE, key, "accept").status_code, 409)
        self.listing().price = 8
        self.listing().is_active = False
        db.session.commit()
        self.assertEqual(self.action(ALICE, key, "accept").status_code, 409)

    def test_expiry_and_checkin_bounds(self):
        key = self.create().json["meetup"]["id"]
        self.now.return_value = NOON + timedelta(minutes=11)
        self.assertEqual(self.action(ALICE, key, "accept").status_code, 409)
        self.assertEqual(self.inbox(BOB)[0]["status"], "expired")
        fresh = self.create(time="12:30").json["meetup"]["id"]
        self.assertEqual(self.action(ALICE, fresh, "accept").status_code, 200)
        self.assertEqual(self.action(BOB, fresh, "arrive").status_code, 409)
        self.now.return_value = NOON + timedelta(minutes=15)
        self.assertEqual(self.action(BOB, fresh, "arrive").status_code, 200)
        self.now.return_value = NOON + timedelta(minutes=61)
        self.assertEqual(self.inbox(ALICE)[0]["status"], "expired")
        self.assertEqual(self.action(ALICE, fresh, "complete").status_code, 409)
        self.assertIsNone(self.inbox(BOB)[0]["contact_email"])
        self.assertFalse(self.listing().is_active)

    def test_notification_failure_does_not_undo_reservation(self):
        self.mail.side_effect = RuntimeError("mail unavailable")
        result = self.create().json
        self.assertFalse(result["notification_sent"])
        key = result["meetup"]["id"]
        self.assertFalse(self.action(ALICE, key, "accept").json["notification_sent"])
        self.assertFalse(self.listing().is_active)
        self.assertEqual(self.action(ALICE, key, "accept").status_code, 409)
        self.assertEqual(self.mail.call_count, 2)

    def test_failed_transaction_never_hides_listing_or_notifies(self):
        key = self.create().json["meetup"]["id"]
        self.mail.reset_mock()
        with patch.object(db.session, "commit", side_effect=SQLAlchemyError("failure")):
            self.assertEqual(self.action(ALICE, key, "accept").status_code, 503)
        self.assertTrue(self.listing().is_active)
        self.assertEqual(self.inbox(BOB)[0]["status"], "pending")
        self.mail.assert_not_called()

    def test_concurrent_reservation_unique_index(self):
        # Exercise the last line of defense even when the test environment
        # cannot run PostgreSQL. Use independent connections to disposable data.
        with TemporaryDirectory() as tmp:
            engine = create_engine("sqlite:///" + str(Path(tmp) / "race.sqlite"))
            try:
                db.metadata.create_all(engine, tables=[User.__table__, Meetup.__table__])
                with engine.begin() as conn:
                    conn.execute(User.__table__.insert(), [
                        dict(id=i, name="Test", email=e) for i, e in enumerate((ALICE, BOB, CAROL), 1)
                    ])
                barrier = Barrier(2, timeout=10)

                def insert(who):
                    with engine.connect() as conn:
                        barrier.wait()
                        try:
                            with conn.begin():
                                conn.execute(Meetup.__table__.insert().values(
                                    listing_id=1, listing_type="seller", owner_id=1, requester_id=who,
                                    at_utc=NOON, hall="John Jay", payment="Cash", price=8, status="accepted"))
                            return "reserved"
                        except IntegrityError:
                            return "conflict"

                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertEqual(sorted(pool.map(insert, [2, 3])), ["conflict", "reserved"])
            finally:
                engine.dispose()

    def test_concurrent_owner_accepts_serialize_on_postgres(self):
        if db.engine.dialect.name != "postgresql":
            self.skipTest("Requires an isolated PostgreSQL database with row locks")
        keys = [self.create(who).json["meetup"]["id"] for who in (BOB, CAROL)]
        db.session.remove()
        barrier = Barrier(2, timeout=10)

        def accept(key):
            barrier.wait()
            return self.action(ALICE, key, "accept").status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(accept, keys)), [200, 409])
        self.assertEqual(Meetup.query.filter_by(status="accepted").count(), 1)
        self.assertEqual(Meetup.query.filter_by(status="canceled").count(), 1)
        self.assertFalse(self.listing().is_active)
