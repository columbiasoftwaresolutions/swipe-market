"""Exercise the actual staging entry point with a fresh, disposable SQLite database."""
import os
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from sqlalchemy.exc import SQLAlchemyError


ROOT = Path(__file__).resolve().parents[1]
BASE, API = "https://localhost", "/api/meetups"
ALICE, BOB = "alice@columbia.edu", "bob@barnard.edu"
OTHER = "carol@columbia.edu"
USERS = (ALICE, BOB, OTHER)
AT = datetime(2030, 1, 2, 17)  # Noon ET


class SandboxTests(unittest.TestCase):
    def test_isolated_staging_flows(self):
        # staging refuses pre-imported app modules or inherited production credentials.
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(ROOT / "tests"),
                   STAGING_TESTERS=",".join(USERS), STAGING_GOOGLE_CLIENT_ID="test-only",
                   STAGING_MEETUPS="1")
        result = subprocess.run([sys.executable, "-c", "from test_sandbox import exercise; exercise()"],
                                env=env, cwd=ROOT, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


def exercise():
    from staging import app, db, User, SellerListing, BuyerListing

    from staging_replies import Replies

    class MeetupTests(unittest.TestCase):
        def setUp(self):
            self.enterContext(app.app_context())
            self.assertTrue(app.config["STAGING"])
            self.assertEqual(str(db.engine.url), "sqlite:///:memory:")
            # Refresh consent and reply codes along with each disposable database.
            self.contact_model = app.extensions["staging_replies"].contact_model
            isolated = Replies(None, USERS, self.contact_model, {})
            self.enterContext(patch.dict(app.extensions, staging_replies=isolated))
            self.addCleanup(db.engine.dispose)
            self.addCleanup(db.session.remove)
            db.create_all()
            self.now = self.enterContext(patch("meetups.utc_minute", return_value=AT))
            for name in ("app.get_gmail_service", "app.send_message_raw", "staging_transport.get_gmail_service",
                         "staging_transport.send_message_raw", "requests.sessions.Session.request"):
                mock = self.enterContext(patch(name, side_effect=AssertionError("External delivery attempted")))
                self.addCleanup(mock.assert_not_called)
            self.clients = {}
            for email in USERS:
                db.session.add(User(name="Test", email=email, phone="555-0101"))
                self.clients[email] = client = app.test_client()
                with client.session_transaction(base_url=BASE) as session:
                    session.update(user_id="test", user_email=email, verified_email=email)
            db.session.commit()

        def listing(self, cents=725, kind="seller", method="Venmo"):
            model = SellerListing if kind == "seller" else BuyerListing
            item = model(user=User.query.filter_by(email=ALICE).one(), date="2030-01-02",
                         start_time="11:00", end_time="14:00", dining_hall="Ferris",
                         payment_methods=method if cents else "None", price=cents / 100)
            db.session.add(item)
            db.session.commit()
            data = dict(listing_id=item.id, listing_type=kind, date=item.date, time="12:00",
                        price=item.price, hall="Ferris", payment=method if cents else "None")
            return data

        def post(self, actor, path="", **data):
            return self.clients[actor].post(API + path, json=data, base_url=BASE)

        def act(self, actor, key, action, **data):
            return self.post(actor, f"/{key}/{action}", **data)

        def ok(self, result):
            self.assertEqual(result.status_code, 200, result.text)
            data = result.json
            self.assertNotIn("wallet", data)
            for m in data.get("meetups", [data.get("meetup", {})]):
                self.assertNotIn("hold", m)
                self.assertNotIn("authorize_cents", m)
            return data

        def denied(self, result):
            self.assertIn(result.status_code, (400, 403, 404, 409), result.text)

        def inbox(self, actor):
            return self.ok(self.clients[actor].get(API, base_url=BASE))

        def meeting(self, key, actor=BOB):
            return next(m for m in self.inbox(actor)["meetups"] if m["id"] == key)

        def proposal(self, **options):
            return self.ok(self.post(BOB, **self.listing(**options)))["meetup"]["id"]

        def reserve(self, **options):
            key = self.proposal(**options)
            self.assertEqual(self.meeting(key)["status"], "pending")
            self.ok(self.act(ALICE, key, "accept"))
            self.assertEqual(self.meeting(key)["status"], "accepted")
            return key

        def test_off_app_exchange_requires_both_arrivals_and_both_confirmations(self):
            for kind, method in (("seller", "Venmo"), ("buyer", "Cash")):
                with self.subTest(kind=kind):
                    key = self.reserve(kind=kind, method=method, cents=3200)
                    self.denied(self.act(ALICE, key, "accept"))
                    self.denied(self.act(OTHER, key, "arrive"))
                    self.ok(self.act(BOB, key, "arrive"))
                    self.denied(self.act(BOB, key, "complete"))
                    self.denied(self.act(ALICE, key, "cancel"))
                    self.ok(self.act(ALICE, key, "arrive"))
                    for actor in (ALICE, BOB):
                        meeting = self.meeting(key, actor)
                        self.assertEqual((meeting["price"], meeting["payment"]), (32, method))
                        self.assertIsNone(meeting["contact_email"])
                        self.assertIsNone(meeting.get("contact_phone"))
                    self.ok(self.act(ALICE, key, "complete"))
                    self.denied(self.act(ALICE, key, "complete"))
                    self.assertEqual(self.meeting(key)["status"], "accepted")
                    self.ok(self.act(BOB, key, "complete"))
                    self.denied(self.act(BOB, key, "complete"))
                    self.assertEqual(self.meeting(key)["status"], "completed")

        def test_mismatched_payment_terms_cannot_reserve_or_bypass_price(self):
            data = self.listing()
            for method in ("Cash", "Test hold", "Any", "None", "", None, 0):
                self.denied(self.post(BOB, **{**data, "payment": method}))
            self.denied(self.post(BOB, **{**data, "price": 0, "payment": "None"}))
            self.assertFalse(self.inbox(ALICE)["meetups"])
            key = self.ok(self.post(BOB, **data))["meetup"]["id"]
            item = db.session.get(SellerListing, data["listing_id"])
            item.payment_methods = "Zelle"
            db.session.commit()
            self.denied(self.act(ALICE, key, "accept"))
            self.assertTrue(item.is_active)

        def test_staging_create_and_edit_keep_the_selected_methods(self):
            fields = dict(listing_type="seller", date="2099-12-01", price="7.25",
                          start_time="11:00", end_time="13:00")
            fields.update({"payment_methods[]": ["Venmo", "Cash"], "dining_hall[]": "Ferris"})
            result = self.clients[ALICE].post("/submit_listing", base_url=BASE, data=fields)
            self.assertEqual(result.status_code, 302)
            listing = SellerListing.query.one()
            self.assertEqual(listing.payment_methods, "Venmo, Cash")
            fields["payment_methods[]"] = "Zelle"
            result = self.clients[ALICE].post(f"/edit_listing/{listing.id}", base_url=BASE, data=fields)
            self.assertEqual(result.status_code, 302)
            self.assertEqual(SellerListing.query.one().payment_methods, "Zelle")

        def test_multiple_direct_meetups_and_cancel_before_checkin(self):
            first = self.reserve(cents=2500)
            second = self.reserve(cents=1, method="Zelle")
            self.ok(self.act(BOB, first, "cancel"))
            self.assertEqual(self.meeting(first)["status"], "canceled")
            self.assertEqual(self.meeting(second)["status"], "accepted")
            self.denied(self.act(BOB, first, "cancel"))

        def test_free_no_contact_by_default_and_no_confirmation_prerequisite(self):
            key = self.proposal()
            self.ok(self.act(ALICE, key, "pass"))
            self.assertEqual(self.meeting(key)["status"], "declined")
            key = self.reserve(cents=0)
            self.assertEqual(self.meeting(key)["payment"], "None")
            self.assertIsNone(self.meeting(key)["contact_email"])
            for actor in (ALICE, BOB):
                self.ok(self.act(actor, key, "complete"))
            self.assertEqual(self.meeting(key)["status"], "completed")

        def test_no_show_expires_and_remains_reportable(self):
            key = self.reserve()
            self.ok(self.act(BOB, key, "arrive"))
            self.now.return_value = AT + timedelta(minutes=30)
            self.assertEqual(self.meeting(key)["status"], "accepted")
            self.now.return_value += timedelta(minutes=1)
            self.assertEqual(self.meeting(key)["status"], "expired")
            self.denied(self.act(ALICE, key, "arrive"))
            self.ok(self.act(BOB, key, "report", reason="no_show"))
            self.assertEqual(self.meeting(key)["my_issue"], "no_show")

        def test_block_after_arrival_hides_messages_and_preserves_reporting(self):
            key = self.reserve()
            self.ok(self.act(ALICE, key, "arrive"))
            self.ok(self.clients[BOB].post("/api/block_user", json={"blocked_uni": "alice"}, base_url=BASE))
            for actor in (ALICE, BOB):
                self.assertFalse(self.inbox(actor)["messages"])
                self.assertTrue(self.meeting(key, actor)["report_only"])
                self.denied(self.act(actor, key, "cancel"))
            self.ok(self.act(ALICE, key, "report", reason="no_payment"))
            self.now.return_value += timedelta(days=2)
            self.assertFalse(self.inbox(BOB)["meetups"])

        def test_report_pauses_contact_and_completion_without_a_payment_decision(self):
            key = self.reserve()
            self.ok(self.act(ALICE, key, "share", email=True, phone=False))
            self.assertEqual(self.meeting(key)["contact_email"], ALICE)
            for actor in (ALICE, BOB):
                self.ok(self.act(actor, key, "arrive"))
            self.ok(self.act(ALICE, key, "complete"))
            self.ok(self.act(BOB, key, "report", reason="no_swipe"))
            for actor in (ALICE, BOB):
                self.denied(self.act(actor, key, "complete"))
                self.denied(self.act(actor, key, "share", email=True, phone=True))
                record = self.meeting(key, actor)
                self.assertTrue(record["flagged"])
                self.assertIsNone(record["contact_email"])
            self.assertNotIn("no_swipe", str(self.inbox(ALICE)))
            self.assertNotIn(ALICE, str(self.inbox(BOB)["messages"]))
            self.assertFalse(any(rule.rule.endswith("/review") for rule in app.url_map.iter_rules()))
            self.assertEqual(self.clients[OTHER].get(API + "/review", base_url=BASE).status_code, 404)
            for decision in ("refund", "release"):
                self.denied(self.act(OTHER, key, "review", decision=decision))
                self.denied(self.act(ALICE, key, "review", decision=decision))

        def test_message_previews_are_private_and_follow_saved_state(self):
            key = self.proposal()
            before = self.inbox(ALICE)["messages"]
            self.assertTrue(before)
            with patch.object(db.session, "commit", side_effect=SQLAlchemyError("synthetic failure")):
                self.assertEqual(self.act(ALICE, key, "accept").status_code, 503)
            self.assertEqual(self.inbox(ALICE)["messages"], before)
            self.assertEqual(self.meeting(key)["status"], "pending")
            self.ok(self.act(ALICE, key, "accept"))
            self.assertNotEqual(self.inbox(ALICE)["messages"], before)
            for actor in (ALICE, BOB):
                messages = self.inbox(actor)["messages"]
                self.assertEqual(messages, self.inbox(actor)["messages"])
                self.assertEqual(len(messages), 1)
                for field in ("id", "subject", "sms", "email"):
                    self.assertTrue(messages[0][field])
                self.assertNotIn("@", str(messages))
                self.assertNotIn("555-0101", str(messages))
            self.assertEqual(self.inbox(OTHER)["messages"], [])
            self.assertEqual(self.inbox(OTHER)["meetups"], [])

        def mock_delivery(self):
            from staging_delivery import Delivery
            transport = Mock()
            transport.available.side_effect = lambda address: (
                dict(sms_available=True, email_available=True) if address in (ALICE, BOB) else None)
            transport.phone_suffix.side_effect = {ALICE: "1111", BOB: "2222"}.get
            self.enterContext(patch.dict(app.config, STAGING_DELIVERY=True))
            transport.phone_for.return_value = None
            delivery = Delivery(transport)
            replies = Replies(delivery, USERS, self.contact_model, {})
            self.enterContext(patch.dict(app.extensions, test_delivery=delivery, staging_replies=replies))
            return transport.send

        def test_delivery_requires_opt_in_and_verifies_each_channel(self):
            self.assertTrue(self.inbox(BOB)["delivery"]["simulated"])
            self.assertFalse(self.inbox(BOB)["delivery"]["email"])
            send = self.mock_delivery()
            preferences = self.inbox(BOB)["delivery"]
            self.assertEqual(preferences["phone_suffix"], "2222")
            self.assertTrue(preferences["sms_available"] and preferences["email_available"])
            self.assertFalse(preferences["sms"] or preferences["email"] or preferences["simulated"])
            self.assertNotIn("delivery", self.inbox(OTHER))
            self.denied(self.post(OTHER, "/delivery", sms=True, email=True))
            self.denied(self.post(ALICE, "/delivery", sms=1, email=False))
            self.denied(self.post(ALICE, "/delivery", sms=True, email=True, recipient=BOB))
            self.denied(self.post(ALICE, "/delivery", sms=True, email=True, phone="+15555550100"))
            self.ok(self.post(BOB, "/delivery", sms=False, email=True))
            key = self.proposal()
            self.assertEqual([c.args[:2] for c in send.call_args_list], [(BOB, "email")])
            self.ok(self.post(ALICE, "/delivery", sms=True, email=False))
            with patch.object(db.session, "commit", side_effect=SQLAlchemyError("test")):
                self.assertEqual(self.act(ALICE, key, "accept").status_code, 503)
            self.assertEqual(send.call_count, 1)
            self.ok(self.act(ALICE, key, "accept"))
            self.assertEqual([c.args[:2] for c in send.call_args_list[1:]], [(ALICE, "sms"), (BOB, "email")])
            self.ok(self.post(BOB, "/delivery", sms=False, email=False))
            send.reset_mock()
            self.ok(self.act(BOB, key, "report", reason="no_swipe"))
            self.ok(self.act(ALICE, key, "report", reason="no_payment"))
            send.assert_called_once()
            self.assertEqual(send.call_args.args[:2], (ALICE, "sms"))
            self.assertNotIn("no_swipe", str(send.call_args))
            self.assertNotIn("no_payment", str(send.call_args))

        def test_deadline_delivery_is_personal_once_only_and_never_on_read(self):
            send = self.mock_delivery()
            self.ok(self.post(BOB, "/delivery", sms=True, email=True))
            self.reserve()
            send.reset_mock()
            self.now.return_value = AT + timedelta(minutes=31)
            self.assertTrue(self.inbox(BOB)["delivery_due"])
            self.assertFalse(self.inbox(ALICE)["delivery_due"])
            self.ok(self.post(ALICE, "/delivery", sms=True, email=True))
            self.assertFalse(self.inbox(ALICE)["delivery_due"])
            self.denied(self.post(BOB, "/delivery/check", phone="0000"))
            self.ok(self.post(ALICE, "/delivery/check"))
            send.assert_not_called()
            self.ok(self.post(BOB, "/delivery/check"))
            self.assertFalse(self.inbox(BOB)["delivery_due"])
            self.ok(self.post(BOB, "/delivery/check"))
            self.assertEqual({c.args[:2] for c in send.call_args_list}, {(BOB, "sms"), (BOB, "email")})
            self.assertEqual(send.call_count, 2)
            self.assertNotIn("refund", send.call_args.args[2]["sms"].lower())

        def test_provider_failure_does_not_roll_back_or_resend_and_attempts_are_capped(self):
            send = self.mock_delivery()
            self.ok(self.post(ALICE, "/delivery", sms=True, email=False))
            send.return_value = False
            service = app.extensions["test_delivery"]
            service.MAX_PER_HOUR = 2
            key = self.reserve()
            self.denied(self.act(ALICE, key, "accept"))
            self.ok(self.act(BOB, key, "cancel"))
            self.assertEqual(self.meeting(key)["status"], "canceled")
            self.assertEqual(send.call_count, 2)

        def test_no_blocked_delivery_or_sensitive_previews(self):
            send = self.mock_delivery()
            self.ok(self.post(ALICE, "/delivery", sms=True, email=True))
            self.ok(self.post(BOB, "/delivery", sms=True, email=True))
            key = self.reserve()
            self.ok(self.act(ALICE, key, "arrive"))
            self.ok(self.clients[BOB].post("/api/block_user", json={"blocked_uni": "alice"}, base_url=BASE))
            send.reset_mock()
            self.ok(self.act(ALICE, key, "report", reason="no_payment"))
            send.assert_not_called()

        def test_queued_delivery_rechecks_consent_and_skips_superseded_requests(self):
            send = self.mock_delivery()
            queue = Mock()
            app.extensions["test_delivery"].executor = queue
            self.ok(self.post(BOB, "/delivery", sms=True, email=False))
            self.reserve()
            send.assert_not_called()
            first, second = queue.submit.call_args_list
            first.args[0](*first.args[1:])
            send.assert_not_called()
            self.ok(self.post(BOB, "/delivery", sms=False, email=False))
            second.args[0](*second.args[1:])
            send.assert_not_called()

        def test_archived_history_does_not_hide_an_unresolved_report(self):
            key = self.reserve()
            self.ok(self.act(BOB, key, "report", reason="no_swipe"))
            for _ in range(31):
                self.ok(self.act(ALICE, self.proposal(cents=0), "pass"))
            self.now.return_value += timedelta(days=2)
            self.assertTrue(self.meeting(key)["flagged"])
            self.assertEqual(self.meeting(key)["my_issue"], "no_swipe")

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MeetupTests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
