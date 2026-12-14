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

    def action(self, actor, key, verb, **payload):
        return self.client(actor).post(f"{URL}/{key}/{verb}", json=payload, base_url=BASE)

    def report(self, actor, key, reason):
        return self.action(actor, key, "report", reason=reason)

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
        result = self.action(ALICE, data["id"], "accept").json["meetup"]
        self.assertEqual(result["contact_email"], BOB)
        self.assertFalse(result["can_report"])
        self.assertEqual(Meetup.reserved_keys(), {("seller", self.data["listing_id"])})
        self.assertEqual(self.create(listing_type="buyer").status_code, 200)
        self.assertEqual(self.create(CAROL, price=0, payment="None").status_code, 409)
        self.assertEqual(self.report(BOB, data["id"], "advance_payment").status_code, 409)
        # Free swipes still work with no arrival step.
        self.assertEqual(self.action(BOB, data["id"], "complete").status_code, 200)
        self.assertEqual(self.action(ALICE, data["id"], "complete").json["meetup"]["status"], "completed")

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
        self.assertIsNone(self.action(ALICE, second, "accept").json["meetup"]["contact_email"])
        self.assertEqual(self.action(ALICE, first, "accept").status_code, 409)
        self.assertEqual(self.inbox(BOB)[0]["status"], "canceled")
        self.assertIsNone(self.inbox(CAROL)[0]["contact_email"])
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
        self.assertEqual(self.action(BOB, key, "complete", arrived=True, price=0).status_code, 409)
        self.assertTrue(self.action(ALICE, key, "arrive").json["meetup"]["arrived"])
        self.assertTrue(self.inbox(BOB)[0]["other_arrived"])
        self.assertIsNone(self.inbox(BOB)[0]["contact_email"])
        self.assertIsNone(self.inbox(ALICE)[0]["contact_email"])
        for actor in (ALICE, BOB):
            self.assertEqual(self.action(actor, key, "complete").status_code, 409)
        self.assertEqual(self.action(ALICE, key, "arrive").status_code, 409)
        self.assertEqual(self.action(BOB, key, "arrive").json["meetup"]["contact_email"], ALICE)
        self.assertEqual(self.inbox(ALICE)[0]["contact_email"], BOB)
        self.assertEqual(self.action(BOB, key, "complete").json["meetup"]["status"], "accepted")
        self.assertEqual(self.action(BOB, key, "complete").status_code, 409)
        self.assertEqual(Meetup.completed_counts(), {})
        result = self.action(ALICE, key, "complete").json["meetup"]
        self.assertEqual(result["status"], "completed")
        self.assertIsNone(result["contact_email"])
        self.assertEqual(self.action(ALICE, key, "cancel").status_code, 409)
        self.assertEqual(self.report(ALICE, key, "no_payment").status_code, 409)
        self.assertTrue(Meetup.is_reserved("seller", self.data["listing_id"]))
        self.assertEqual(Meetup.completed_counts(), {self.people[0]: 1, self.people[1]: 1})
        self.assertFalse(self.listing().is_active)

    def test_meetup_block_never_identifies_match_and_only_blocker_can_undo(self):
        key = self.reserve()
        self.assertEqual(self.action(CAROL, key, "block").status_code, 404)
        self.assertEqual(self.action(BOB, key, "block", uni="carol").status_code, 400)
        self.assertFalse(self.listing().is_active)
        self.mail.reset_mock()
        self.assertEqual(self.action(BOB, key, "block").json, {"success": True})
        self.assertTrue(self.listing().is_active)
        self.assertEqual(self.inbox(ALICE), [])
        self.assertEqual(self.inbox(BOB), [])
        self.mail.assert_not_called()

        def profile():
            result = self.client(BOB).get("/api/get_blocked_users", base_url=BASE)
            self.assertEqual(result.status_code, 200)
            self.assertNotIn("alice", result.get_data(as_text=True).lower())
            return result.json["blocked_users"]

        block, = profile()
        self.assertEqual(block["label"], f"Match from meetup #{key}")
        with patch.dict(app.config, MEETUPS_ENABLED=False):
            self.assertEqual(profile()[0]["id"], block["id"])
        payload = {"block_id": block["id"]}
        self.client(CAROL).post("/api/unblock_user", json=payload, base_url=BASE)
        self.assertEqual(profile(), [block])
        self.assertEqual(self.create().status_code, 409)
        self.client(BOB).post("/api/unblock_user", json=payload, base_url=BASE)
        self.assertEqual(profile(), [])
        self.assertEqual(self.create().status_code, 200)

    def test_inline_block_does_not_erase_an_arrival_or_a_report(self):
        key = self.reserve()
        self.assertEqual(self.action(BOB, key, "arrive").status_code, 200)
        self.assertEqual(self.action(ALICE, key, "block").status_code, 200)
        self.assertTrue(self.inbox(BOB)[0]["report_only"])
        self.assertFalse(self.listing().is_active)
        self.assertEqual(self.report(BOB, key, "no_exchange").status_code, 200)
        self.assertEqual(self.inbox(BOB)[0]["my_issue"], "no_exchange")
        self.assertNotIn("no_exchange", str(self.inbox(ALICE)))
        self.assertEqual(self.action(BOB, key, "availability").status_code, 404)

    def test_change_time_uses_current_terms_without_sending_a_request(self):
        key = self.reserve()
        details, = self.inbox(BOB)
        self.assertTrue(details["was_accepted"])
        self.assertEqual(details["at_utc"], "2030-01-02T17:10:00Z")
        self.assertEqual(self.action(BOB, key, "availability").status_code, 404)
        self.assertEqual(self.action(BOB, key, "cancel").status_code, 200)
        self.mail.reset_mock()
        for who in (ALICE, CAROL):
            self.assertEqual(self.action(who, key, "availability").status_code, 404)
        self.assertEqual(self.action(BOB, key, "availability", price=1).status_code, 400)
        self.listing().price = 9
        db.session.commit()
        current = self.action(BOB, key, "availability").json["listing"]
        self.assertEqual(current, dict(type="seller", id=self.data["listing_id"], price=9,
                                       date="2030-01-02", start="11:30", end="13:00",
                                       halls="John Jay, JJ's", payment="Venmo, Cash"))
        self.assertTrue(self.listing().is_active)
        self.assertEqual(Meetup.query.count(), 1)
        self.mail.assert_not_called()
        self.assertEqual(self.create().status_code, 400)
        self.assertEqual(self.create(price=9, time="12:30").status_code, 200)
        self.assertEqual(self.action(BOB, key, "availability").status_code, 409)

    def test_change_time_rejects_expiry_competing_booking_and_block(self):
        key = self.reserve()
        self.action(ALICE, key, "cancel")
        self.now.return_value = NOON + timedelta(hours=1)
        self.assertEqual(self.action(BOB, key, "availability").status_code, 409)
        self.now.return_value = NOON
        second = self.create(CAROL).json["meetup"]["id"]
        self.action(ALICE, second, "accept")
        self.assertEqual(self.action(BOB, key, "availability").status_code, 409)
        self.action(ALICE, second, "cancel")
        self.assertEqual(self.action(BOB, key, "availability").status_code, 200)
        self.client(ALICE).post("/api/block_user", json={"blocked_uni": "bob"}, base_url=BASE)
        self.assertEqual(self.action(BOB, key, "availability").status_code, 404)

    def test_blocking_accepted_releases_and_hides(self):
        key = self.reserve()
        response = self.client(BOB).post("/api/block_user", json={"blocked_uni": "alice"}, base_url=BASE)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.inbox(ALICE))
        self.assertFalse(self.inbox(BOB))
        self.assertEqual(self.create().status_code, 409)
        self.assertEqual(self.action(ALICE, key, "arrive").status_code, 409)
        self.assertTrue(self.listing().is_active)

    def test_paid_both_checked_in_cannot_cancel_even_before_completion(self):
        key = self.reserve()
        for actor in (BOB, ALICE):
            self.assertEqual(self.action(actor, key, "arrive").status_code, 200)
        self.assertEqual(self.action(BOB, key, "cancel").status_code, 409)
        self.assertEqual(self.action(BOB, key, "complete").status_code, 200)
        self.assertEqual(self.action(ALICE, key, "cancel").status_code, 409)
        self.assertEqual(self.report(ALICE, key, "no_payment").status_code, 200)
        self.assertEqual(self.action(ALICE, key, "complete").status_code, 409)
        self.assertEqual(Meetup.completed_counts(), {})
        self.assertFalse(self.listing().is_active)

    def test_reports_reject_nonparticipants_bad_requests_and_ineligible_meetups(self):
        key = self.create().json["meetup"]["id"]
        self.assertEqual(self.report(BOB, key, "advance_payment").status_code, 409)
        self.assertEqual(self.action(ALICE, key, "accept").status_code, 200)
        self.mail.reset_mock()
        self.assertEqual(self.report(CAROL, key, "no_payment").status_code, 404)
        self.assertEqual(app.test_client().post(f"{URL}/{key}/report", json={"reason": "no_payment"},
                                                base_url=BASE).status_code, 401)
        for reason in (None, True, [], {}, "", "no_payment", "something else"):
            self.assertEqual(self.report(BOB, key, reason).status_code, 400)
        self.assertEqual(self.action(BOB, key, "report", reason="no_swipe", owner_issue="no_payment").status_code, 400)
        self.assertFalse(self.inbox(BOB)[0]["flagged"])
        self.mail.assert_not_called()
        self.assertEqual(self.action(ALICE, key, "cancel").status_code, 200)
        self.assertEqual(self.report(BOB, key, "no_swipe").status_code, 409)
        pending = self.create().json["meetup"]["id"]
        self.now.return_value = NOON + timedelta(minutes=11)
        self.assertFalse(self.inbox(BOB)[0]["can_report"])
        self.assertEqual(self.report(BOB, pending, "no_show").status_code, 409)

    def test_buyer_listing_roles_come_from_listing_and_both_reports_stay_private(self):
        key = self.create(listing_type="buyer").json["meetup"]["id"]
        self.action(ALICE, key, "accept")
        self.mail.reset_mock()
        self.assertEqual(self.report(ALICE, key, "no_payment").status_code, 400)
        for reason in ("no_swipe", "advance_payment"):
            self.assertEqual(self.report(BOB, key, reason).status_code, 400)
        result = self.report(ALICE, key, "no_swipe").json["meetup"]
        self.assertTrue(result["flagged"])
        self.assertEqual(result["my_issue"], "no_swipe")
        self.assertFalse(result["can_report"])
        self.assertEqual(self.report(ALICE, key, "advance_payment").status_code, 409)
        other = self.inbox(BOB)[0]
        self.assertTrue(other["can_report"])
        self.assertIsNone(other["my_issue"])
        self.assertNotIn("no_swipe", str(other))
        second = self.report(BOB, key, "no_payment")
        self.assertEqual(second.json["meetup"]["my_issue"], "no_payment")
        self.assertNotIn("no_swipe", second.text)
        self.assertNotIn("no_payment", str(self.inbox(ALICE)))
        self.assertEqual(self.inbox(ALICE)[0]["my_issue"], "no_swipe")
        self.mail.assert_not_called()

    def test_report_locks_exchange_and_survives_blocking(self):
        key = self.reserve()
        self.mail.reset_mock()
        result = self.report(BOB, key, "advance_payment").json
        self.assertTrue(result["success"])
        self.assertNotIn("notification_sent", result)
        for actor in (ALICE, BOB):
            data = self.inbox(actor)[0]
            self.assertFalse(data["can_check_in"])
            self.assertIsNone(data["contact_email"])
            self.assertTrue(data["flagged"])
            for action in ("cancel", "arrive", "complete", "accept"):
                self.assertEqual(self.action(actor, key, action).status_code, 409)
        self.assertEqual(self.client(ALICE).post("/api/block_user", json={"blocked_uni": "bob"},
                                                base_url=BASE).status_code, 200)
        db.session.remove()
        stored = db.session.get(Meetup, key)
        self.assertEqual(stored.requester_issue, "advance_payment")
        self.assertEqual(stored.status, "accepted")
        self.assertFalse(self.listing().is_active)
        self.assertEqual(self.create(CAROL).status_code, 409)
        self.assertEqual(Meetup.completed_counts(), {})
        self.mail.assert_not_called()

    def test_no_exchange_is_available_to_both_after_arrival_and_hides_contact(self):
        key = self.reserve()
        self.action(ALICE, key, "arrive")
        self.action(BOB, key, "arrive")
        self.mail.reset_mock()
        for actor in (BOB, ALICE):
            response = self.report(actor, key, "no_exchange").json["meetup"]
            self.assertEqual(response["my_issue"], "no_exchange")
            self.assertIsNone(response["contact_email"])
            self.assertFalse(response["can_check_in"])
        self.assertFalse(self.listing().is_active)
        self.mail.assert_not_called()

    def test_no_exchange_before_check_in_is_allowed(self):
        key = self.reserve()
        self.assertEqual(self.report(ALICE, key, "no_exchange").status_code, 200)
        self.assertEqual(self.action(BOB, key, "arrive").status_code, 409)
        self.assertFalse(self.listing().is_active)

    def test_one_check_in_preserves_reporting_window_despite_cancel_or_block(self):
        key = self.reserve()
        self.action(BOB, key, "arrive")
        self.mail.reset_mock()
        for actor in (ALICE, BOB):
            self.assertEqual(self.action(actor, key, "cancel").status_code, 409)
        self.assertEqual(self.client(ALICE).post("/api/block_user", json={"blocked_uni": "bob"},
                                                base_url=BASE).status_code, 200)
        for actor in (ALICE, BOB):
            data = self.inbox(actor)[0]
            self.assertTrue(data["report_only"])
            self.assertTrue(data["can_report"])
            self.assertFalse(data["can_check_in"])
            self.assertIsNone(data["contact_email"])
            self.assertNotIn("other_arrived", data)
            self.assertNotIn("other_completed", data)
            self.assertEqual(self.action(actor, key, "arrive").status_code, 409)
        self.now.return_value = NOON + timedelta(minutes=10)
        reported = self.report(BOB, key, "no_show").json["meetup"]
        self.assertTrue(reported["report_only"])
        self.assertEqual(reported["my_issue"], "no_show")
        self.assertIsNone(reported["contact_email"])
        self.assertNotIn("no_show", str(self.inbox(ALICE)[0].values()))
        self.assertEqual(self.report(ALICE, key, "no_exchange").status_code, 200)
        self.mail.assert_not_called()
        self.assertFalse(self.listing().is_active)
        self.now.return_value = NOON + timedelta(days=1, minutes=11)
        self.assertEqual(self.inbox(ALICE), [])
        self.assertEqual(self.inbox(BOB), [])

    def test_block_after_both_arrivals_does_not_reopen(self):
        key = self.reserve()
        for actor in (ALICE, BOB):
            self.action(actor, key, "arrive")
        self.assertEqual(self.client(BOB).post("/api/block_user", json={"blocked_uni": "alice"},
                                              base_url=BASE).status_code, 200)
        self.assertFalse(self.listing().is_active)
        self.assertEqual(self.create(CAROL).status_code, 409)

    def test_inline_block_rechecks_arrival_under_lock(self):
        key = self.reserve()
        cached = db.session.get(Meetup, key)
        # Model another transaction checking in while the inline block is
        # waiting for the listing. The block's identity map still has old data.
        Meetup.query.filter_by(id=key).update({"owner_arrived": True}, synchronize_session=False)
        self.assertFalse(cached.owner_arrived)
        self.assertEqual(self.action(BOB, key, "block").status_code, 200)
        self.assertFalse(self.listing().is_active)
        self.assertTrue(self.inbox(ALICE)[0]["report_only"])
        self.assertEqual(self.report(ALICE, key, "no_exchange").status_code, 200)

    def test_profile_block_at_appointment_preserves_no_show_without_check_in(self):
        key = self.reserve()
        self.now.return_value = NOON + timedelta(minutes=10)
        response = self.client(ALICE).post("/api/block_user", json={"blocked_uni": "bob"}, base_url=BASE)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.listing().is_active)
        self.assertTrue(self.inbox(BOB)[0]["report_only"])
        for verb in ("cancel", "arrive", "complete"):
            self.assertEqual(self.action(BOB, key, verb).status_code, 409)
        self.assertEqual(self.report(BOB, key, "no_show").status_code, 200)

    def test_block_after_expiry_keeps_original_no_show_deadline(self):
        key = self.reserve()
        at = NOON + timedelta(minutes=10)
        self.now.return_value = at + timedelta(minutes=31)
        self.mail.reset_mock()
        self.assertEqual(self.action(ALICE, key, "block").status_code, 200)
        self.assertFalse(self.listing().is_active)
        self.now.return_value = at + timedelta(hours=24)
        data, = self.inbox(BOB)
        self.assertEqual(data["status"], "expired")
        self.assertTrue(data["can_report_no_show"])
        self.assertTrue(data["report_only"])
        self.assertIsNone(data["contact_email"])
        self.assertEqual(self.report(BOB, key, "no_show").status_code, 200)
        self.assertIsNone(self.inbox(ALICE)[0]["my_issue"])
        self.now.return_value += timedelta(minutes=1)
        self.assertEqual(self.inbox(ALICE), [])
        self.assertEqual(self.report(ALICE, key, "no_show").status_code, 409)
        self.mail.assert_not_called()

    def test_no_show_only_from_appointment_until_24_hours_after_it(self):
        key = self.reserve()
        self.mail.reset_mock()
        at = NOON + timedelta(minutes=10)
        self.now.return_value = at - timedelta(minutes=1)
        self.assertFalse(self.inbox(BOB)[0]["can_report_no_show"])
        self.assertEqual(self.report(BOB, key, "no_show").status_code, 409)
        self.now.return_value = at
        self.assertTrue(self.inbox(BOB)[0]["can_report_no_show"])
        self.assertEqual(self.report(BOB, key, "no_show").status_code, 200)
        self.now.return_value = at + timedelta(hours=24)
        data = self.inbox(ALICE)[0]
        self.assertEqual(data["status"], "expired")
        self.assertTrue(data["can_report_no_show"])
        self.assertEqual(self.report(ALICE, key, "no_show").status_code, 200)
        self.assertTrue(Meetup.is_reserved("seller", self.data["listing_id"]))
        self.mail.assert_not_called()

    def test_no_report_more_than_24_hours_after_meetup(self):
        key = self.reserve()
        self.now.return_value = NOON + timedelta(days=1, minutes=11)
        self.assertFalse(self.inbox(BOB)[0]["can_report"])
        self.assertEqual(self.report(BOB, key, "no_show").status_code, 409)
        self.assertFalse(self.inbox(BOB)[0]["flagged"])

    def test_failed_report_rolls_back_without_leaking_reason(self):
        key = self.reserve()
        self.mail.reset_mock()
        with patch.object(db.session, "commit", side_effect=SQLAlchemyError("failure")):
            result = self.report(BOB, key, "advance_payment")
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("advance_payment", result.text)
        self.assertFalse(self.inbox(BOB)[0]["flagged"])
        self.assertFalse(self.inbox(ALICE)[0]["flagged"])
        self.mail.assert_not_called()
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
