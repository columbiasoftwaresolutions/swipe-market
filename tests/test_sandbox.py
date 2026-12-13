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
REVIEWER, OTHER = "carol@columbia.edu", "david@barnard.edu"
USERS = (ALICE, BOB, REVIEWER, OTHER)
AT = datetime(2030, 1, 2, 17)  # Noon ET


class SandboxTests(unittest.TestCase):
    def test_isolated_staging_flows(self):
        # staging refuses pre-imported app modules or inherited production credentials.
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(ROOT / "tests"),
                   STAGING_TESTERS=",".join(USERS), STAGING_GOOGLE_CLIENT_ID="test-only",
                   STAGING_MEETUPS="1", STAGING_REVIEWER=REVIEWER)
        result = subprocess.run([sys.executable, "-c", "from test_sandbox import exercise; exercise()"],
                                env=env, cwd=ROOT, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


def exercise():
    from staging import app, db, User, SellerListing, BuyerListing

    class HoldTests(unittest.TestCase):
        def setUp(self):
            self.enterContext(app.app_context())
            self.assertTrue(app.config["STAGING"])
            self.assertEqual(str(db.engine.url), "sqlite:///:memory:")
            self.addCleanup(db.engine.dispose)
            self.addCleanup(db.session.remove)
            db.create_all()
            self.now = self.enterContext(patch("meetups.utc_minute", return_value=AT))
            for name in ("app.get_gmail_service", "app.send_message_raw", "requests.sessions.Session.request"):
                mock = self.enterContext(patch(name, side_effect=AssertionError("External delivery attempted")))
                self.addCleanup(mock.assert_not_called)
            self.clients = {}
            for email in USERS:
                db.session.add(User(name="Test", email=email, phone="555-0101"))
                self.clients[email] = client = app.test_client()
                with client.session_transaction(base_url=BASE) as session:
                    session.update(user_id="test", user_email=email, verified_email=email)
            db.session.commit()

        def listing(self, cents=725, kind="seller", owner=ALICE):
            model = SellerListing if kind == "seller" else BuyerListing
            item = model(user=User.query.filter_by(email=owner).one(), date="2030-01-02",
                         start_time="11:00", end_time="14:00", dining_hall="Ferris",
                         payment_methods="Any" if cents else "None", price=cents / 100)
            db.session.add(item)
            db.session.commit()
            data = dict(listing_id=item.id, listing_type=kind, date=item.date, time="12:00",
                        price=item.price, hall="Ferris", payment="Test hold" if cents else "None")
            if kind == "seller" and cents:
                data["authorize_cents"] = cents
            return data

        def post(self, actor, path="", **data):
            return self.clients[actor].post(API + path, json=data, base_url=BASE)

        def act(self, actor, key, action, **data):
            return self.post(actor, f"/{key}/{action}", **data)

        def ok(self, result):
            self.assertEqual(result.status_code, 200, result.text)
            return result.json

        def denied(self, result):
            self.assertIn(result.status_code, (400, 403, 404, 409), result.text)

        def inbox(self, actor):
            return self.ok(self.clients[actor].get(API, base_url=BASE))

        def wallet(self, actor, available=2500, held=0, earned=0):
            self.assertEqual(self.inbox(actor)["wallet"],
                             dict(available_cents=available, held_cents=held, earned_cents=earned))

        def hold(self, key, state, reason=None, actor=BOB):
            row = next(m for m in self.inbox(actor)["meetups"] if m["id"] == key)
            self.assertEqual(row["hold"], dict(state=state, amount_cents=725, reason=reason))
            self.assertIsNone(row["contact_email"])

        def proposal(self, **options):
            return self.ok(self.post(BOB, **self.listing(**options)))["meetup"]["id"]

        def reserve(self, owner=ALICE):
            key = self.proposal(owner=owner)
            self.hold(key, "pending")
            self.ok(self.act(owner, key, "accept"))
            self.hold(key, "held")
            return key

        def test_buyer_consent_and_single_release(self):
            data = self.listing()
            del data["authorize_cents"]
            self.denied(self.post(BOB, **data))
            for bad in (True, 725.0, 724, 726, "725", None):
                self.denied(self.post(BOB, **data, authorize_cents=bad))
            self.denied(self.post(BOB, **{**data, "payment": "Cash"}, authorize_cents=725))
            self.assertFalse(self.inbox(ALICE)["meetups"])
            key = self.ok(self.post(BOB, **data, authorize_cents=725))["meetup"]["id"]
            self.wallet(BOB)
            self.ok(self.act(ALICE, key, "accept"))
            self.denied(self.act(ALICE, key, "accept"))
            self.wallet(BOB, 1775, 725)
            self.wallet(ALICE)
            self.denied(self.act(BOB, key, "complete"))
            for actor in (ALICE, BOB):
                self.ok(self.act(actor, key, "arrive"))
                self.hold(key, "held", actor=actor)
            self.denied(self.act(BOB, key, "cancel"))
            self.ok(self.act(ALICE, key, "complete"))
            self.denied(self.act(ALICE, key, "complete"))
            self.wallet(BOB, 1775, 725)
            self.wallet(ALICE)
            self.ok(self.act(BOB, key, "complete"))
            self.denied(self.act(BOB, key, "complete"))
            self.denied(self.act(REVIEWER, key, "review", decision="refund"))
            self.hold(key, "released")
            self.wallet(BOB, 1775)
            self.wallet(ALICE, 3225, earned=725)

        def test_buyer_listing_requires_owner_authorization_and_cancel_returns_funds(self):
            data = self.listing(kind="buyer")
            self.denied(self.post(BOB, **data, authorize_cents=725))
            key = self.ok(self.post(BOB, **data))["meetup"]["id"]
            self.denied(self.act(ALICE, key, "accept"))
            self.denied(self.act(ALICE, key, "accept", authorize_cents=726))
            self.wallet(ALICE)
            self.ok(self.act(ALICE, key, "accept", authorize_cents=725))
            self.wallet(ALICE, 1775, 725)
            self.wallet(BOB)
            self.ok(self.act(BOB, key, "cancel"))
            self.hold(key, "refunded", "canceled")
            self.denied(self.act(ALICE, key, "cancel"))
            self.wallet(ALICE)
            self.wallet(BOB)

        def test_competing_authorizations_cannot_overdraw(self):
            a, b = self.proposal(cents=2500), self.proposal(cents=1)
            self.ok(self.act(ALICE, a, "accept"))
            self.wallet(BOB, 0, 2500)
            self.denied(self.act(ALICE, b, "accept"))
            self.wallet(BOB, 0, 2500)
            self.ok(self.act(BOB, a, "cancel"))
            self.ok(self.act(ALICE, b, "accept"))
            self.wallet(BOB, 2499, 1)

        def test_unaccepted_and_free_meetups_never_move_funds(self):
            key = self.proposal()
            self.ok(self.act(ALICE, key, "pass"))
            self.hold(key, "void")
            key = self.proposal(cents=0)
            self.ok(self.act(ALICE, key, "accept"))
            for actor in (ALICE, BOB):
                self.ok(self.act(actor, key, "complete"))
            self.wallet(ALICE)
            self.wallet(BOB)

        def test_no_show_is_refunded_after_grace_period_only(self):
            key = self.reserve()
            self.ok(self.act(BOB, key, "arrive"))
            self.now.return_value = AT + timedelta(minutes=30)
            self.hold(key, "held")
            self.now.return_value += timedelta(minutes=1)
            self.hold(key, "refunded", "no_show")
            self.denied(self.act(ALICE, key, "report", reason="no_payment"))
            self.denied(self.act(ALICE, key, "arrive"))
            self.denied(self.act(REVIEWER, key, "review", decision="release"))
            self.wallet(ALICE)
            self.wallet(BOB)

        def test_block_after_arrival_hides_messages_without_releasing_a_disputed_hold(self):
            key = self.reserve()
            self.ok(self.act(ALICE, key, "arrive"))
            self.ok(self.clients[BOB].post("/api/block_user", json={"blocked_uni": "alice"}, base_url=BASE))
            for actor in (ALICE, BOB):
                self.assertFalse(self.inbox(actor)["messages"])
                self.assertTrue(self.inbox(actor)["meetups"][0]["report_only"])
                self.denied(self.act(actor, key, "cancel"))
            self.ok(self.act(ALICE, key, "report", reason="no_payment"))
            self.now.return_value += timedelta(days=2)
            self.assertFalse(self.inbox(BOB)["meetups"])
            self.wallet(BOB, 1775, 725)
            self.ok(self.act(REVIEWER, key, "review", decision="refund"))
            self.wallet(BOB)
            self.wallet(ALICE)

        def test_missing_confirmation_freezes_for_review(self):
            key = self.reserve()
            for actor in (ALICE, BOB):
                self.ok(self.act(actor, key, "arrive"))
            self.ok(self.act(ALICE, key, "complete"))
            self.now.return_value = AT + timedelta(minutes=31)
            self.hold(key, "disputed", "unconfirmed")
            self.denied(self.act(BOB, key, "complete"))
            self.wallet(BOB, 1775, 725)
            self.ok(self.act(REVIEWER, key, "review", decision="release"))
            self.hold(key, "released", "review")
            self.denied(self.act(REVIEWER, key, "review", decision="refund"))
            self.wallet(ALICE, 3225, earned=725)
            self.wallet(BOB, 1775)

        def test_reported_dispute_requires_independent_review(self):
            key = self.reserve()
            self.denied(self.act(REVIEWER, key, "review", decision="release"))
            self.ok(self.act(BOB, key, "report", reason="no_swipe"))
            self.now.return_value = AT + timedelta(minutes=31)
            self.hold(key, "disputed", "reported")
            self.assertNotIn("no_swipe", str(self.inbox(ALICE)))
            for actor in (ALICE, BOB, OTHER):
                self.denied(self.clients[actor].get(API + "/review", base_url=BASE))
                self.denied(self.act(actor, key, "review", decision="release"))
            for bad in (None, "paid", True, ["refund"]):
                self.denied(self.act(REVIEWER, key, "review", decision=bad))
            self.wallet(BOB, 1775, 725)
            cases = self.ok(self.clients[REVIEWER].get(API + "/review", base_url=BASE))["cases"]
            self.assertEqual(cases, [dict(id=key, amount_cents=725, reason="reported")])
            with patch.object(db.session, "commit", side_effect=SQLAlchemyError("synthetic failure")):
                self.assertEqual(self.act(REVIEWER, key, "review", decision="release").status_code, 503)
            self.hold(key, "disputed", "reported")
            self.wallet(BOB, 1775, 725)
            self.wallet(ALICE)
            self.ok(self.act(REVIEWER, key, "review", decision="refund"))
            self.denied(self.act(REVIEWER, key, "review", decision="release"))
            self.denied(self.act(ALICE, key, "report", reason="no_payment"))
            self.hold(key, "refunded", "review")
            self.wallet(BOB)
            self.wallet(ALICE)

        def test_reviewer_cannot_decide_own_dispute(self):
            key = self.reserve(owner=REVIEWER)
            self.ok(self.act(BOB, key, "report", reason="no_show"))
            self.denied(self.act(REVIEWER, key, "review", decision="release"))
            self.hold(key, "disputed", "reported")
            self.wallet(BOB, 1775, 725)
            self.wallet(REVIEWER)

        def test_message_previews_are_private_and_follow_saved_state(self):
            key = self.proposal()
            before = self.inbox(ALICE)["messages"]
            self.assertTrue(before)
            with patch.object(db.session, "commit", side_effect=SQLAlchemyError("synthetic failure")):
                self.assertEqual(self.act(ALICE, key, "accept").status_code, 503)
            self.assertEqual(self.inbox(ALICE)["messages"], before)
            self.hold(key, "pending")
            self.wallet(BOB)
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
            self.enterContext(patch.dict(app.extensions, test_delivery=Delivery(transport)))
            return transport.send

        def test_delivery_requires_opt_in_and_verifies_each_channel(self):
            self.assertNotIn("delivery", self.inbox(BOB))
            self.denied(self.post(BOB, "/delivery", sms=True, email=True))
            send = self.mock_delivery()
            self.assertEqual(self.inbox(BOB)["delivery"], dict(phone_suffix="2222", email=False, sms=False,
                                                                sms_available=True, email_available=True))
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
            self.ok(self.act(REVIEWER, key, "review", decision="refund"))
            self.assertIn("refunded", send.call_args.args[2]["sms"])
            self.assertEqual(send.call_count, 2)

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
            self.assertIn("refunded", send.call_args.args[2]["sms"])

        def test_provider_failure_does_not_roll_back_or_resend_and_attempts_are_capped(self):
            send = self.mock_delivery()
            self.ok(self.post(ALICE, "/delivery", sms=True, email=False))
            send.return_value = False
            service = app.extensions["test_delivery"]
            service.MAX_PER_HOUR = 2
            key = self.reserve()
            self.denied(self.act(ALICE, key, "accept"))
            self.ok(self.act(BOB, key, "cancel"))
            self.wallet(BOB)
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
            self.ok(self.act(REVIEWER, key, "review", decision="refund"))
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

        def test_archived_history_does_not_hide_frozen_credit(self):
            key = self.reserve()
            self.ok(self.act(BOB, key, "report", reason="no_swipe"))
            for _ in range(31):
                self.ok(self.act(ALICE, self.proposal(cents=0), "pass"))
            self.now.return_value += timedelta(days=2)
            self.hold(key, "disputed", "reported")
            self.wallet(BOB, 1775, 725)

    suite = unittest.defaultTestLoader.loadTestsFromTestCase(HoldTests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
