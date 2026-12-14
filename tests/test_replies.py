"""Run both sides of the reply flow against disposable staging. No live callbacks."""
from datetime import datetime, timedelta
from pathlib import Path
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from sqlalchemy.exc import SQLAlchemyError


ROOT = Path(__file__).resolve().parents[1]
BASE, API = "https://localhost", "/api/meetups"
AT = datetime(2030, 1, 2, 17)  # Noon ET.
PROFILE_PHONE = "+12025550198"


class StagingReplyTests(unittest.TestCase):
    def test_worker_discards_late_invitations_and_expired_free_contacts(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from staging_delivery import Delivery
        transport, queue = Mock(), Mock()
        service = Delivery(transport, queue)
        who = "tester@columbia.edu"
        row = SimpleNamespace(id=5, status="accepted", price=0, at_utc=AT)
        service.subscriptions[who] = {"email": AT}
        now = AT + timedelta(minutes=30)
        service.respond(who, "email", "Shared contact", now, row)
        service.respond(who, "sms", "New invitation", now, enrollment=True)
        assert queue.submit.call_count == 2
        for delta, task in zip((1, 5), queue.submit.call_args_list):
            with patch("meetups.utc_minute", return_value=now + timedelta(minutes=delta)):
                task.args[0](*task.args[1:])
        transport.send.assert_not_called()

    def exercise(self, suite):
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(ROOT / "tests"),
                   STAGING_GOOGLE_CLIENT_ID="test-only", STAGING_MEETUPS="1")
        run = subprocess.run([sys.executable, "-c", f"from test_replies import {suite}; {suite}()"],
                             env=env, cwd=ROOT, text=True, capture_output=True, timeout=40)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_message_consent_and_meetups(self):
        self.exercise("exercise")

    def test_signed_callbacks_with_fake_providers(self):
        self.exercise("callbacks")


def exercise():
    class ReplyTests(unittest.TestCase):
        def setUp(self):
            self.enterContext(app.app_context())
            self.assertTrue(app.config["STAGING"])
            self.assertEqual(str(db.engine.url), "sqlite:///:memory:")
            self.now = self.enterContext(patch("meetups.utc_minute", return_value=AT))
            for name in ("app.get_gmail_service", "app.send_message_raw", "staging_transport.get_gmail_service",
                         "staging_transport.send_message_raw", "requests.sessions.Session.request"):
                mocked = self.enterContext(patch(name, side_effect=AssertionError("External delivery attempted")))
                self.addCleanup(mocked.assert_not_called)
            self.owner, self.guest, self.other = accounts[self._testMethodName]
            self.clients = {}
            for email in accounts[self._testMethodName]:
                db.session.add(User(name="Student", email=email, phone=PROFILE_PHONE))
                self.clients[email] = client = app.test_client()
                with client.session_transaction(base_url=BASE) as session:
                    session.update(user_id="test", user_email=email, verified_email=email)
            db.session.commit()

        def post(self, who, route, **body):
            return self.clients[who].post(API + route, json=body, base_url=BASE)

        def ok(self, result):
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIn("no-store", result.headers["Cache-Control"])
            return result.json

        def inbox(self, who):
            data = self.ok(self.clients[who].get(API, base_url=BASE))
            self.assertNotIn("wallet", data)
            self.assertFalse(any("hold" in row for row in data["meetups"]))
            return data

        def meeting(self, who, key):
            return next(m for m in self.inbox(who)["meetups"] if m["id"] == key)

        def propose(self, kind="seller", cents=700, hour="12:00"):
            listing = (SellerListing if kind == "seller" else BuyerListing)(
                user=User.query.filter_by(email=self.owner).one(), date="2030-01-02", start_time="11:00",
                end_time="14:00", dining_hall="Ferris", payment_methods="Any" if cents else "None",
                price=cents / 100)
            db.session.add(listing)
            db.session.commit()
            data = dict(listing_type=kind, listing_id=listing.id, date=listing.date, time=hour,
                        hall="Ferris", payment="Venmo" if cents else "None", price=listing.price)
            return self.ok(self.post(self.guest, "", **data))["meetup"]["id"]

        def accept(self, **options):
            key = self.propose(**options)
            self.ok(self.post(self.owner, f"/{key}/accept"))
            return key

        def enable(self, *students):
            for who in students:
                revision = self.inbox(who)["delivery"]["revision"]
                self.ok(self.post(who, "/delivery", sms=True, email=True, revision=revision))

        def reply(self, who, command, channel="sms"):
            return self.ok(self.post(who, "/reply", channel=channel, command=command))

        def command(self, who, key, verb, channel="sms"):
            msg = next(m for m in self.inbox(who)["messages"] if m["meeting_id"] == key)
            command = f"{verb} {msg['codes'][channel]}"
            self.assertIn(command, msg["commands"][channel])
            return command

        def send(self, who, key, verb, channel="sms"):
            return self.reply(who, self.command(who, key, verb, channel), channel)

        def challenge(self, result, verb="CONFIRM"):
            choices = [cmd for cmd in result["commands"] if cmd.startswith(verb + " ")]
            self.assertEqual(len(choices), 1, result)
            return choices[0]

        def receipt(self, seller, key, channel="sms"):
            prompt = self.send(seller, key, "RECEIVED", channel)
            self.assertIn("Check your own Venmo activity", prompt["reply"])
            self.assertIn("Ignore screenshots, requests and pending payments", prompt["reply"])
            self.assertFalse(self.meeting(seller, key)["venmo"]["received"])
            result = self.reply(seller, self.challenge(prompt), channel)
            self.assertIn("reported receiving payment", result["acknowledgment"])
            self.assertTrue(self.meeting(seller, key)["venmo"]["received"])
            self.assertFalse(self.meeting(seller, key)["completed"])
            self.assertIn(self.command(seller, key, "DONE", channel), result["commands"])
            return result

        def private(self, who, key):
            row = self.meeting(who, key)
            self.assertIsNone(row.get("contact_email"))
            self.assertIsNone(row.get("contact_phone"))

        def share(self, who, key, *, email=False, phone=False):
            revision = self.meeting(who, key)["sharing"]["revision"]
            return self.ok(self.post(who, f"/{key}/share", email=email, phone=phone, revision=revision))

        def test_enroll_by_reply_channel_bound_and_stop_cannot_be_replayed(self):
            for actor in (self.owner, self.other):
                prefs = self.inbox(actor)["delivery"]
                self.assertTrue(prefs["simulated"])
                self.assertFalse(prefs["email"] or prefs["sms"])
            yes = self.challenge(self.reply(self.owner, "START"), "YES")
            self.reply(self.other, yes)
            self.reply(self.owner, yes, "email")
            self.assertFalse(self.inbox(self.other)["delivery"]["sms"])
            self.assertFalse(self.inbox(self.owner)["delivery"]["email"])
            self.reply(self.owner, yes)
            self.assertTrue(self.inbox(self.owner)["delivery"]["sms"])
            self.reply(self.owner, self.challenge(self.reply(self.owner, "START", "email"), "YES"), "email")
            self.reply(self.owner, "STOP")
            self.reply(self.owner, yes)
            state = self.inbox(self.owner)["delivery"]
            self.assertTrue(state["email"])
            self.assertFalse(state["sms"])

        def test_phone_added_period_opts_out_without_relaxing_other_commands(self):
            self.enable(self.owner)
            key = self.propose()
            accept = self.command(self.owner, key, "ACCEPT")
            self.reply(self.owner, accept + ".")
            self.reply(self.owner, "STOP. START")
            self.assertTrue(self.inbox(self.owner)["delivery"]["sms"])
            self.assertEqual(self.meeting(self.owner, key)["status"], "pending")
            self.reply(self.owner, " Stop. ")
            state = self.inbox(self.owner)["delivery"]
            self.assertFalse(state["sms"])
            self.assertTrue(state["email"])
            self.reply(self.owner, "unsubscribe.", "email")
            self.assertFalse(self.inbox(self.owner)["delivery"]["email"])
            self.reply(self.owner, accept)
            self.assertEqual(self.meeting(self.owner, key)["status"], "pending")

        def test_start_expiry_and_stop_during_challenge(self):
            yes = self.challenge(self.reply(self.owner, "START"), "YES")
            self.now.return_value += timedelta(minutes=6)
            self.reply(self.owner, yes)
            self.assertFalse(self.inbox(self.owner)["delivery"]["sms"])
            yes = self.challenge(self.reply(self.owner, "START", "email"), "YES")
            self.reply(self.owner, "STOP", "email")
            self.reply(self.owner, yes, "email")
            self.assertFalse(self.inbox(self.owner)["delivery"]["email"])

        def test_yes_returns_current_actions_and_distinguishes_two_at_the_same_time(self):
            pending = self.propose()
            yes = self.challenge(self.reply(self.owner, "START"), "YES")
            result = self.reply(self.owner, yes)
            self.assertIn("Updates enabled", result["acknowledgment"])
            self.assertIn(self.command(self.owner, pending, "ACCEPT"), result["commands"])
            self.assertEqual(result["meeting_id"], pending)
            accepted = self.accept(kind="buyer", cents=825)
            yes = self.challenge(self.reply(self.owner, "START", "email"), "YES")
            result = self.reply(self.owner, yes, "email")
            self.assertIn(f"#{pending} Ferris", result["reply"])
            self.assertIn("Seller $7.00 - Needs reply", result["reply"])
            self.assertIn(f"#{accepted} Ferris", result["reply"])
            self.assertIn("Buyer $8.25 - Check in", result["reply"])
            self.assertEqual(len(result["commands"]), 2)
            for command in result["commands"]:
                target = self.reply(self.owner, command, "email")
                self.assertIn(target["meeting_id"], (pending, accepted))
                self.assertNotIn(self.guest, target["reply"])

        def test_receipts_are_private_and_cancel_means_opt_out(self):
            self.enable(self.owner, self.guest)
            key = self.accept(hour="13:00")
            waiting = self.reply(self.owner, "STATUS")
            self.assertIn("12:45 PM ET", waiting["reply"])
            self.assertIn("No reply needed", waiting["reply"])
            self.assertIn("LEAVE cancels the meetup", waiting["reply"])
            self.assertNotIn("Reply LEAVE", waiting["reply"])
            confirm = self.challenge(self.send(self.owner, key, "SHARE EMAIL", "email"))
            shared = self.reply(self.owner, confirm, "email")
            self.assertIn("shared your email", shared["acknowledgment"])
            self.assertNotIn("@", shared["acknowledgment"])
            self.assertIn(self.owner, self.reply(self.guest, "STATUS")["reply"])
            hidden = self.send(self.owner, key, "HIDE")
            self.assertIn("Sharing stopped", hidden["reply"])
            self.assertNotIn(self.owner, self.reply(self.guest, "STATUS")["reply"])
            self.assertIn("immediately pauses", self.reply(self.owner, "HELP")["reply"])
            self.reply(self.owner, "CANCEL")
            self.assertFalse(self.inbox(self.owner)["delivery"]["sms"])
            self.assertEqual(self.meeting(self.owner, key)["status"], "accepted")
            self.send(self.owner, key, "LEAVE", "email")
            self.assertEqual(self.meeting(self.owner, key)["status"], "canceled")

        def test_channel_enrollment_challenges_are_independent(self):
            sms = self.challenge(self.reply(self.owner, "START"), "YES")
            email = self.challenge(self.reply(self.owner, "START", "email"), "YES")
            self.reply(self.owner, sms)
            self.reply(self.owner, email, "email")
            prefs = self.inbox(self.owner)["delivery"]
            self.assertTrue(prefs["sms"] and prefs["email"])

        def test_stale_preferences_cannot_reverse_stop(self):
            self.enable(self.owner)
            old = self.inbox(self.owner)["delivery"]["revision"]
            self.reply(self.owner, "STOP")
            for fields in (dict(revision=old), {}, dict(revision=True)):
                result = self.post(self.owner, "/delivery", sms=True, email=False, **fields)
                self.assertEqual(result.status_code, 400)
                self.assertFalse(self.inbox(self.owner)["delivery"]["sms"])
            self.ok(self.post(self.owner, "/delivery", sms=False, email=False, revision=old))
            self.enable(self.owner)
            self.assertTrue(self.inbox(self.owner)["delivery"]["sms"])

        def test_malformed_commands_cannot_select_other_students_or_destinations(self):
            self.enable(self.owner)
            key = self.propose()
            command = self.command(self.owner, key, "ACCEPT")
            raw = {"command": command, "channel": "sms"}
            out = app.test_client().post(API + "/reply", json=raw, base_url=BASE)
            self.assertEqual(out.status_code, 401)
            for overrides in (dict(channel="unknown"), dict(channel=[]), dict(command=None), dict(command=[]),
                              dict(command=command + "\nSTOP"), dict(command="> " + command), dict(email=self.other),
                              dict(phone=PROFILE_PHONE), dict(command="Re: " + command), dict(command="x" * 1024)):
                result = self.post(self.owner, "/reply", **{**raw, **overrides})
                self.assertIn(result.status_code, (200, 400, 403, 409, 413))
                self.assertEqual(self.meeting(self.owner, key)["status"], "pending")
            self.assertTrue(self.inbox(self.owner)["delivery"]["sms"])

        def test_codes_are_participant_channel_and_meetup_specific(self):
            self.enable(self.owner, self.guest, self.other)
            key, second = self.propose(), self.propose()
            accept = self.command(self.owner, key, "ACCEPT")
            self.assertNotEqual(accept, self.command(self.owner, second, "ACCEPT"))
            self.assertNotEqual(accept, self.command(self.owner, key, "ACCEPT", "email"))
            self.reply(self.other, accept)
            self.reply(self.guest, accept)
            self.reply(self.owner, accept, "email")
            self.assertEqual(self.meeting(self.owner, key)["status"], "pending")
            self.reply(self.owner, accept)
            self.reply(self.owner, accept)
            self.assertEqual(self.meeting(self.owner, key)["status"], "accepted")
            self.assertEqual(self.meeting(self.owner, second)["status"], "pending")
            self.assertEqual(self.meeting(self.guest, key)["payment"], "Venmo")
            self.assertEqual(self.inbox(self.other)["messages"], [])

        def test_expired_or_stopped_channel_code_cannot_accept_a_future_request(self):
            self.enable(self.owner)
            key = self.propose(hour="13:00")
            accept = self.command(self.owner, key, "ACCEPT")
            self.now.return_value += timedelta(minutes=31)
            self.reply(self.owner, accept)
            self.assertEqual(self.meeting(self.owner, key)["status"], "pending")
            renewed = self.command(self.owner, key, "ACCEPT")
            self.assertNotEqual(accept, renewed)
            self.reply(self.owner, "STOP")
            self.reply(self.owner, renewed)
            self.enable(self.owner)
            self.reply(self.owner, renewed)
            self.assertEqual(self.meeting(self.owner, key)["status"], "pending")
            self.send(self.owner, key, "PASS", "email")
            self.assertEqual(self.meeting(self.owner, key)["status"], "declined")

        def test_buyer_accepts_without_amount_and_can_cancel_before_checkin(self):
            self.enable(self.owner, self.guest)
            key = self.propose(kind="buyer")
            accept = self.command(self.owner, key, "ACCEPT", "email")
            for channel in ("email", "sms"):
                text = self.reply(self.owner, "STATUS", channel)["reply"]
                self.assertIn("$7.00", text)
                self.assertIn("Venmo", text)
                self.assertNotRegex(text.lower(), r"\b(?:hold|wallet|credit|escrow)\b")
            for bad in ("7.00", "0.00", "7.01", "-7.00"):
                self.reply(self.owner, accept.replace("ACCEPT", "ACCEPT " + bad), "email")
                self.assertEqual(self.meeting(self.owner, key)["status"], "pending")
            self.reply(self.owner, accept, "email")
            row = self.meeting(self.owner, key)
            self.assertEqual((row["status"], row["price"], row["payment"]), ("accepted", 7, "Venmo"))
            self.send(self.guest, key, "LEAVE")
            for who in (self.guest, self.owner):
                self.assertEqual(self.meeting(who, key)["status"], "canceled")
                self.private(who, key)
            self.assertFalse(any(rule.rule.startswith(API) and rule.rule.endswith("/review")
                                 for rule in app.url_map.iter_rules()))

        def test_paid_meetup_requires_two_checkins_and_two_separate_confirmations(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.send(self.owner, key, "HERE")
            for who in (self.guest, self.owner):
                menu = self.inbox(who)["messages"][0]
                code = menu["codes"]["sms"]
                self.assertNotIn("DONE " + code, menu["commands"]["sms"])
                response = self.reply(who, "DONE " + code)
                self.assertFalse(any(cmd.startswith("CONFIRM ") for cmd in response["commands"]))
                self.assertEqual(self.post(who, f"/{key}/complete").status_code, 409)
                self.assertEqual(self.post(who, f"/{key}/cancel").status_code, 409)
                self.private(who, key)
            self.send(self.guest, key, "HERE", "email")
            self.private(self.owner, key)
            self.private(self.guest, key)
            for who in (self.owner, self.guest):
                menu = self.inbox(who)["messages"][0]
                code = menu["codes"]["sms"]
                self.assertNotIn("DONE " + code, menu["commands"]["sms"])
                self.assertEqual(self.reply(who, "DONE " + code)["commands"], [])
                self.assertEqual(self.post(who, f"/{key}/complete").status_code, 409)
            self.receipt(self.owner, key)
            seller_prompt = self.send(self.owner, key, "DONE")
            self.assertIn("received payment", seller_prompt["reply"])
            first = self.challenge(seller_prompt)
            self.reply(self.guest, first)
            self.reply(self.owner, first, "email")
            self.assertFalse(self.meeting(self.owner, key)["completed"])
            self.reply(self.owner, first)
            self.assertTrue(self.meeting(self.owner, key)["completed"])
            self.reply(self.owner, first)
            self.assertEqual(self.meeting(self.owner, key)["status"], "accepted")
            self.assertTrue(self.meeting(self.guest, key)["other_completed"])
            buyer_prompt = self.send(self.guest, key, "DONE", "email")
            self.assertIn("got in and paid", buyer_prompt["reply"])
            second = self.challenge(buyer_prompt)
            self.reply(self.guest, second, "email")
            self.reply(self.guest, second, "email")
            for who in (self.guest, self.owner):
                self.assertEqual(self.meeting(who, key)["status"], "completed")
                self.assertEqual(self.post(who, f"/{key}/complete").status_code, 409)

        def test_receipt_belongs_to_the_seller_and_never_confirms_a_swipe(self):
            self.enable(self.owner, self.guest, self.other)
            key = self.accept(kind="buyer", cents=725)
            seller, buyer = self.guest, self.owner
            early = self.command(seller, key, "HERE").replace("HERE", "RECEIVED")
            self.assertFalse(self.reply(seller, early)["commands"])
            self.send(seller, key, "HERE")
            self.send(buyer, key, "HERE")
            buyer_code = self.inbox(buyer)["messages"][0]["codes"]["email"]
            for action in ("RECEIVED", "DONE"):
                self.assertFalse(self.reply(buyer, action + " " + buyer_code, "email")["commands"])
            issued = self.command(seller, key, "RECEIVED", "email")
            self.assertFalse(self.reply(seller, issued.replace("RECEIVED", "RECEIVED 7.24"), "email")["commands"])
            prompt = self.reply(seller, issued, "email")
            self.assertIn("receive $7.25 from this buyer", prompt["reply"])
            confirm = self.challenge(prompt)
            self.assertFalse(self.reply(seller, issued, "email")["commands"])
            for user, channel in ((self.other, "email"), (buyer, "email"), (seller, "sms")):
                self.assertFalse(self.reply(user, confirm, channel)["commands"])
            self.assertFalse(self.meeting(buyer, key)["venmo"]["received"])
            second = self.challenge(self.send(seller, key, "RECEIVED"))
            self.reply(seller, confirm, "email")
            self.assertFalse(self.reply(seller, confirm, "email")["commands"])
            self.assertFalse(self.reply(seller, second)["commands"])
            self.assertFalse(self.reply(buyer, "DONE " + buyer_code, "email")["commands"])
            for user in (buyer, seller):
                row = self.meeting(user, key)
                self.assertTrue(row["venmo"]["received"])
                self.assertFalse(row["completed"] or row["other_completed"])
                self.assertEqual(row["status"], "accepted")
                self.assertIn("Self-reported only", self.reply(user, "STATUS")["reply"])

        def test_expiry_opt_out_and_dispute_each_stop_pending_receipts(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.send(self.owner, key, "HERE")
            self.send(self.guest, key, "HERE")
            expired = self.challenge(self.send(self.owner, key, "RECEIVED"))
            self.now.return_value += timedelta(minutes=5)
            self.assertFalse(self.reply(self.owner, expired)["commands"])
            canceled = self.challenge(self.send(self.owner, key, "RECEIVED"))
            self.reply(self.owner, "STOP")
            self.enable(self.owner)
            self.assertFalse(self.reply(self.owner, canceled)["commands"])
            self.assertFalse(self.meeting(self.guest, key)["venmo"]["received"])
            paused = self.challenge(self.send(self.owner, key, "RECEIVED"))
            self.send(self.guest, key, "PROBLEM")
            self.assertFalse(self.reply(self.owner, paused)["commands"])
            from staging import Meetup
            row = db.session.get(Meetup, key)
            self.assertTrue(row.flagged)
            self.assertFalse(row.contact_choice and row.contact_choice.received_at)
            self.assertNotIn("RECEIVED", self.reply(self.owner, "STATUS")["reply"])

        def test_username_stays_out_of_all_messages_and_hide_revokes_only_this_match(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            username = "demo_profile_only"
            self.ok(self.post(self.owner, f"/{key}/venmo", username=username, revision=0, share_revision=0))
            second = self.accept()
            self.send(self.owner, key, "HERE")
            self.send(self.guest, key, "HERE")
            self.assertEqual(self.meeting(self.guest, key)["venmo"]["username"], username)
            for student in (self.owner, self.guest):
                self.assertNotIn(username, str(self.inbox(student)["messages"]))
                for channel in ("sms", "email"):
                    menu = self.reply(student, "STATUS", channel)
                    self.assertIn("Check Venmo receipt" if student == self.owner else "Awaiting seller check",
                                  menu["reply"])
                    self.assertNotIn(username, str(menu))
                    self.assertNotIn(username, str(self.reply(student, menu["commands"][0], channel)))
            prompt = self.send(self.owner, key, "RECEIVED", "email")
            self.assertNotIn(username, str(prompt))
            self.send(self.owner, key, "HIDE")
            self.assertFalse(self.reply(self.owner, self.challenge(prompt), "email")["commands"])
            self.assertNotIn("username", self.meeting(self.guest, key)["venmo"])
            self.assertFalse(self.meeting(self.owner, key)["venmo"]["sharing"])
            self.assertTrue(self.meeting(self.owner, second)["venmo"]["sharing"])
            hidden = self.reply(self.owner, "HIDE ALL", "email")
            self.assertNotIn(username, str(hidden))
            self.assertIn("Saved Venmo username removed", hidden["reply"])
            self.assertFalse(self.meeting(self.owner, second)["venmo"]["sharing"])
            self.assertIsNone(self.inbox(self.owner)["venmo_profile"]["username"])

        def test_removing_saved_username_cancels_an_existing_receipt_prompt(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.ok(self.post(self.owner, f"/{key}/venmo", username="sample_seller", revision=0, share_revision=0))
            self.send(self.owner, key, "HERE")
            self.send(self.guest, key, "HERE")
            prompt = self.challenge(self.send(self.owner, key, "RECEIVED"))
            self.ok(self.post(self.owner, "/venmo", username="", revision=1))
            self.assertFalse(self.reply(self.owner, prompt)["commands"])
            self.assertFalse(self.meeting(self.owner, key)["venmo"]["received"])
            self.assertNotIn("username", self.meeting(self.guest, key)["venmo"])
            choices = self.reply(self.owner, "STATUS")["commands"]
            self.assertFalse(any(cmd.startswith("HIDE ") for cmd in choices))
            self.receipt(self.owner, key)

        def test_concurrent_checkins_and_confirmations_survive_refresh_on_both_channels(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            first = self.command(self.owner, key, "HERE")
            second = self.command(self.guest, key, "HERE", "email")
            alt = self.command(self.owner, key, "HERE", "email")
            waiting = self.reply(self.owner, first)
            self.assertIn("No reply needed", waiting["reply"])
            self.assertNotIn("Reply PROBLEM", waiting["reply"])
            old_wait_code = waiting["commands"][0].split()[-1]
            self.assertEqual(self.command(self.guest, key, "HERE", "email"), second)
            self.assertFalse(self.reply(self.owner, alt, "email")["commands"])
            self.assertFalse(self.reply(self.guest, second)["commands"])
            self.assertFalse(self.reply(self.owner, second, "email")["commands"])
            self.reply(self.guest, second, "email")
            self.assertFalse(self.reply(self.guest, second, "email")["commands"])
            self.assertFalse(self.reply(self.owner, "DONE " + old_wait_code)["commands"])

            self.receipt(self.owner, key)
            seller = self.challenge(self.send(self.owner, key, "DONE"))
            buyer = self.challenge(self.send(self.guest, key, "DONE", "email"))
            self.assertFalse(self.reply(self.owner, seller, "email")["commands"])
            self.assertFalse(self.reply(self.owner, buyer, "email")["commands"])
            self.assertFalse(self.meeting(self.owner, key)["completed"])
            self.assertIn("You confirmed", self.reply(self.owner, seller)["reply"])
            self.assertFalse(self.reply(self.owner, seller)["commands"])
            self.assertEqual(self.meeting(self.guest, key)["status"], "accepted")
            self.reply(self.guest, "STATUS", "email")
            self.reply(self.guest, "STATUS")
            self.assertIn("Both students confirmed", self.reply(self.guest, buyer, "email")["reply"])
            self.assertFalse(self.reply(self.guest, buyer, "email")["commands"])
            self.assertEqual(self.meeting(self.guest, key)["status"], "completed")

        def test_done_issued_before_match_confirmed_stays_valid_but_cannot_repeat(self):
            self.enable(self.owner, self.guest)
            key = self.accept(kind="buyer")
            self.send(self.owner, key, "HERE", "email")
            self.send(self.guest, key, "HERE")
            self.receipt(self.guest, key, "email")
            early = self.command(self.owner, key, "DONE", "email")
            other = self.challenge(self.send(self.guest, key, "DONE"))
            self.reply(self.guest, other)
            self.assertEqual(self.command(self.owner, key, "DONE", "email"), early)
            prompt = self.challenge(self.reply(self.owner, early, "email"))
            self.assertFalse(self.reply(self.owner, early, "email")["commands"])
            other_channel = self.challenge(self.send(self.owner, key, "DONE"))
            self.reply(self.owner, prompt, "email")
            self.assertEqual(self.meeting(self.guest, key)["status"], "completed")
            self.assertFalse(self.reply(self.owner, other_channel)["commands"])

        def test_changed_terms_and_expired_confirmations_stay_invalid(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.send(self.owner, key, "HERE")
            self.send(self.guest, key, "HERE", "email")
            self.receipt(self.owner, key)
            old = self.challenge(self.send(self.owner, key, "DONE"))
            from staging import Meetup
            db.session.get(Meetup, key).payment = "Cash"
            db.session.commit()
            self.assertFalse(self.reply(self.owner, old)["commands"])
            fresh = self.challenge(self.send(self.owner, key, "DONE"))
            self.now.return_value += timedelta(minutes=5)
            self.assertFalse(self.reply(self.owner, fresh)["commands"])
            self.assertFalse(self.meeting(self.owner, key)["completed"])

        def test_opening_refreshes_early_code_without_extending_the_new_deadline(self):
            self.enable(self.owner)
            key = self.accept(hour="12:40")
            old = self.command(self.owner, key, "LEAVE").split()[1]
            self.now.return_value += timedelta(minutes=25)
            here = self.command(self.owner, key, "HERE")
            self.assertNotEqual(here, "HERE " + old)
            self.assertFalse(self.reply(self.owner, "HERE " + old)["commands"])
            self.now.return_value += timedelta(minutes=29)
            self.assertEqual(self.command(self.owner, key, "HERE"), here)
            self.now.return_value += timedelta(minutes=1)
            self.assertFalse(self.reply(self.owner, here)["commands"])
            self.assertFalse(self.meeting(self.owner, key)["arrived"])
            self.send(self.owner, key, "HERE")
            self.assertTrue(self.meeting(self.owner, key)["arrived"])

        def test_problem_freezes_pending_confirmation_and_hides_shared_contact(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.ok(self.post(self.owner, f"/{key}/share", email=True, phone=False))
            for channel in ("email", "sms"):
                self.assertIn(self.owner, self.reply(self.guest, "STATUS", channel)["reply"])
            self.send(self.owner, key, "HERE")
            self.send(self.guest, key, "HERE")
            self.receipt(self.owner, key)
            confirm = self.challenge(self.send(self.owner, key, "DONE"))
            report = self.send(self.guest, key, "PROBLEM", "email")
            self.assertNotIn(self.owner, report["reply"])
            self.reply(self.owner, confirm)
            self.assertEqual(self.meeting(self.guest, key)["my_issue"], "no_exchange")
            self.assertTrue(self.meeting(self.owner, key)["flagged"])
            self.assertIsNone(self.meeting(self.owner, key)["my_issue"])
            self.assertFalse(self.meeting(self.owner, key)["completed"])
            self.private(self.guest, key)
            self.assertNotIn(self.owner, str(self.inbox(self.guest)["messages"]))
            for channel in ("email", "sms"):
                self.assertNotIn(self.owner, self.reply(self.guest, "STATUS", channel)["reply"])

        def test_no_show_only_at_appointment(self):
            self.enable(self.guest)
            key = self.accept(hour="12:10")
            msg = self.inbox(self.guest)["messages"][0]
            self.reply(self.guest, "NOSHOW " + msg["codes"]["sms"])
            self.assertFalse(self.meeting(self.guest, key)["flagged"])
            self.now.return_value += timedelta(minutes=10)
            self.send(self.guest, key, "NOSHOW")
            self.assertEqual(self.meeting(self.guest, key)["my_issue"], "no_show")

        def test_confirmation_cannot_outlive_meetup_but_a_late_report_survives(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.share(self.owner, key, email=True)
            self.send(self.owner, key, "HERE")
            self.send(self.guest, key, "HERE")
            self.receipt(self.owner, key)
            self.now.return_value += timedelta(minutes=30)
            pending = self.challenge(self.send(self.guest, key, "DONE", "email"))
            self.now.return_value += timedelta(minutes=1)
            self.reply(self.guest, pending, "email")
            row = self.meeting(self.guest, key)
            self.assertEqual(row["status"], "expired")
            self.assertFalse(row["completed"])
            self.assertTrue(row["can_report"])
            self.private(self.guest, key)
            self.ok(self.post(self.guest, f"/{key}/report", reason="no_swipe"))
            self.assertEqual(self.meeting(self.guest, key)["my_issue"], "no_swipe")
            self.assertTrue(self.meeting(self.owner, key)["flagged"])
            self.assertNotIn("no_swipe", str(self.inbox(self.owner)))

        def test_late_reports_by_reply_never_reveal_contacts_or_reopen_the_meetup(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            self.share(self.owner, key, email=True, phone=True)
            self.share(self.guest, key, email=True, phone=True)
            phones = {who: self.meeting(who, key)["contact_phone"] for who in (self.owner, self.guest)}
            self.now.return_value += timedelta(hours=24)
            for who, other, verb, channel, issue in (
                (self.guest, self.owner, "NOSHOW", "email", "no_show"),
                (self.owner, self.guest, "PROBLEM", "sms", "no_exchange"),
            ):
                self.private(who, key)
                options = self.reply(who, "STATUS", channel)
                self.assertNotIn(other, options["reply"])
                self.assertNotIn(phones[who], options["reply"])
                self.assertIn(self.command(who, key, verb, channel), options["commands"])
                self.assertFalse(any(cmd.startswith(("HERE ", "RECEIVED ", "DONE ", "SHARE ", "LEAVE "))
                                     for cmd in options["commands"]))
                result = self.send(who, key, verb, channel)
                self.assertNotIn(other, result["reply"])
                self.assertNotIn(phones[who], result["reply"])
                row = self.meeting(who, key)
                self.assertEqual((row["status"], row["my_issue"]), ("expired", issue))
                self.assertFalse(row["can_report"])

        def test_fresh_code_does_not_extend_the_report_deadline(self):
            self.enable(self.guest)
            key = self.accept()
            self.now.return_value += timedelta(hours=24)
            command = self.command(self.guest, key, "PROBLEM")
            self.now.return_value += timedelta(minutes=1)
            self.reply(self.guest, command)
            row = self.meeting(self.guest, key)
            self.assertFalse(row["can_report"] or row["flagged"])
            self.assertIsNone(row["my_issue"])

        def test_free_contact_is_optional_and_scoped_to_one_accepted_meetup(self):
            self.enable(self.owner, self.guest)
            key, second = self.accept(cents=0), self.accept(cents=0)
            options = self.reply(self.owner, "STATUS")["reply"]
            for number in (key, second):
                self.assertIn(f"#{number} Ferris", options)
            self.private(self.owner, key)
            self.private(self.guest, key)
            prompt = self.send(self.owner, key, "SHARE EMAIL")
            self.assertIn(f"#{key} Ferris, 01/02 12:00 PM ET", prompt["reply"])
            confirm = self.challenge(prompt)
            self.private(self.guest, key)
            self.reply(self.owner, confirm)
            self.assertEqual(self.meeting(self.guest, key)["contact_email"], self.owner)
            self.assertIsNone(self.meeting(self.guest, key)["contact_phone"])
            self.private(self.owner, key)
            self.private(self.guest, second)
            self.send(self.owner, key, "HIDE", "email")
            self.reply(self.owner, confirm)
            self.private(self.guest, key)
            self.assertNotIn(self.owner, str(self.inbox(self.guest)["messages"]))

        def test_phone_sharing_requires_fresh_confirmation_and_never_uses_profile(self):
            self.enable(self.guest)
            key = self.accept()
            expired = self.challenge(self.send(self.guest, key, "SHARE PHONE", "email"))
            self.now.return_value += timedelta(minutes=6)
            self.reply(self.guest, expired, "email")
            self.private(self.owner, key)
            fresh = self.challenge(self.send(self.guest, key, "SHARE PHONE", "email"))
            self.reply(self.guest, fresh, "email")
            phone = self.meeting(self.owner, key)["contact_phone"]
            self.assertTrue(phone)
            self.assertNotEqual(phone, PROFILE_PHONE)
            self.assertIsNone(self.meeting(self.owner, key)["contact_email"])
            self.now.return_value += timedelta(minutes=31)
            self.private(self.owner, key)

        def test_delayed_site_grant_or_text_confirm_cannot_undo_hide(self):
            self.enable(self.owner, self.guest)
            key = self.accept()
            path = f"/{key}/share"
            initial = self.meeting(self.owner, key)["sharing"]["revision"]
            grant = dict(email=True, phone=False, revision=initial)
            self.ok(self.post(self.owner, path, **grant))
            self.assertIn(self.owner, self.reply(self.guest, "STATUS")["reply"])
            granted = self.meeting(self.owner, key)["sharing"]["revision"]
            self.assertGreater(granted, initial)
            pending = self.challenge(self.send(self.owner, key, "SHARE PHONE"))
            self.send(self.owner, key, "HIDE", "email")
            self.reply(self.owner, pending)
            self.private(self.guest, key)
            current = self.meeting(self.owner, key)["sharing"]["revision"]
            self.assertGreater(current, granted)
            for stale in (grant, dict(email=True, phone=False), dict(grant, revision=granted)):
                rejected = self.post(self.owner, path, **stale)
                self.assertIn(rejected.status_code, (400, 409))
                self.private(self.guest, key)
                self.assertNotIn(self.owner, str(self.inbox(self.guest)["messages"]))
            self.ok(self.post(self.owner, path, **dict(grant, revision=current)))
            self.assertEqual(self.meeting(self.guest, key)["contact_email"], self.owner)

        def test_hide_all_after_stop_is_one_way_and_invalidates_pending_grants(self):
            self.enable(self.owner, self.guest)
            paid, free, unshared = self.accept(), self.accept(cents=0), self.accept()
            self.share(self.owner, paid, email=True, phone=True)
            self.share(self.owner, free, email=True)
            self.share(self.guest, paid, email=True, phone=True)
            kept = self.meeting(self.owner, paid)
            self.assertEqual(kept["contact_email"], self.guest)
            self.assertTrue(kept["contact_phone"])
            self.assertEqual(self.meeting(self.guest, free)["contact_email"], self.owner)
            pending = self.challenge(self.send(self.owner, unshared, "SHARE PHONE", "email"))
            old = self.command(self.owner, free, "SHARE PHONE", "email")
            self.reply(self.owner, "STOP")
            self.reply(self.other, "HIDE ALL")
            self.assertTrue(self.meeting(self.guest, paid)["contact_phone"])
            self.assertEqual(self.meeting(self.guest, free)["contact_email"], self.owner)

            self.reply(self.owner, "HIDE ALL")
            self.assertFalse(self.inbox(self.owner)["delivery"]["sms"])
            self.assertTrue(self.inbox(self.owner)["delivery"]["email"])
            self.reply(self.owner, pending, "email")
            stale = self.reply(self.owner, old, "email")
            self.assertFalse(any(cmd.startswith("CONFIRM ") for cmd in stale["commands"]))
            delayed = self.post(self.owner, f"/{unshared}/share", revision=0, email=True, phone=False)
            self.assertIn(delayed.status_code, (400, 409))
            for key in (paid, free, unshared):
                self.private(self.guest, key)
                self.assertEqual(self.meeting(self.owner, key)["status"], "accepted")
            self.assertNotIn(self.owner, str(self.inbox(self.guest)["messages"]))
            for field in ("contact_email", "contact_phone"):
                self.assertEqual(self.meeting(self.owner, paid)[field], kept[field])

            # The other student can also revoke by email after turning both channels off.
            for channel in ("sms", "email"):
                self.reply(self.guest, "STOP", channel)
            self.reply(self.guest, "HIDE ALL", "email")
            self.reply(self.guest, "HIDE ALL", "email")
            self.private(self.owner, paid)
            prefs = self.inbox(self.guest)["delivery"]
            self.assertFalse(prefs["sms"] or prefs["email"])

        def test_site_contact_rejects_spoofing_and_removes_access_after_block(self):
            key = self.propose()
            path = f"/{key}/share"
            site = dict(email=True, phone=True)
            self.assertIn(self.post(self.owner, path, **site).status_code, (400, 403, 409))
            self.ok(self.post(self.owner, f"/{key}/accept"))
            self.assertIn(self.post(self.other, path, **site).status_code, (403, 404, 409))
            for invalid in (dict(email=1), dict(phone=PROFILE_PHONE), dict(other=True), dict(to=self.other)):
                self.assertIn(self.post(self.owner, path, **{**site, **invalid}).status_code, (400, 403, 409))
                self.private(self.guest, key)
            self.ok(self.post(self.owner, path, **site))
            self.assertEqual(self.meeting(self.guest, key)["contact_email"], self.owner)
            self.assertTrue(self.meeting(self.guest, key)["contact_phone"])
            self.ok(self.post(self.guest, f"/{key}/arrive"))
            for action in ("block", "unblock"):
                self.ok(self.clients[self.guest].post(f"/api/{action}_user", base_url=BASE,
                                                      json={"blocked_uni": self.owner.split("@")[0]}))
                self.private(self.guest, key)

        def test_failed_accept_commit_leaves_reservation_pending_and_listing_available(self):
            self.enable(self.owner)
            key = self.propose()
            accept = self.command(self.owner, key, "ACCEPT")
            with patch.object(db.session, "commit", side_effect=SQLAlchemyError("test")):
                response = self.post(self.owner, "/reply", channel="sms", command=accept)
            self.assertIn(response.status_code, (200, 409, 503))
            row = self.meeting(self.owner, key)
            self.assertEqual(row["status"], "pending")
            self.assertTrue(db.session.get(SellerListing, row["listing_id"]).is_active)
            self.private(self.guest, key)

    # Use disjoint accounts and IDs so that no test can inherit a subscription,
    # outstanding challenge, or contact permission from an earlier case.
    names = unittest.defaultTestLoader.getTestCaseNames(ReplyTests)
    accounts = {name: (f"seller{n}@columbia.edu", f"buyer{n}@barnard.edu", f"other{n}@columbia.edu")
                for n, name in enumerate(names)}
    os.environ["STAGING_TESTERS"] = ",".join(address for group in accounts.values() for address in group)
    from staging import app, db, User, SellerListing, BuyerListing
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ReplyTests)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)


def callbacks():
    """Pass signed messages through Flask, with all outbound provider I/O stubbed."""
    import base64
    import hmac
    import json
    import re
    import time
    from itertools import count

    seller, buyer = "seller@columbia.edu", "buyer@barnard.edu"
    number = "+12025550111"
    origin = "https://staging.example.org"
    os.environ.update(
        STAGING_TESTERS=",".join((seller, buyer)), STAGING_DELIVERY="both",
        STAGING_DELIVERY_RECIPIENTS=json.dumps({seller: number, buyer: None}),
        STAGING_REPLY_ORIGIN=origin, STAGING_SMS_REPLIES="1", STAGING_EMAIL_REPLIES="1",
        STAGING_TWILIO_ACCOUNT_SID="AC" + "1" * 32, STAGING_TWILIO_AUTH_TOKEN="2" * 32,
        STAGING_TWILIO_KEY_SID="SK" + "3" * 32, STAGING_TWILIO_KEY_SECRET="4" * 32,
        STAGING_SMS_FROM="+12025550110", STAGING_GMAIL_CLIENT_ID="test.apps.googleusercontent.com",
        STAGING_GMAIL_CLIENT_SECRET="fixture-only-secret", STAGING_GMAIL_REFRESH_TOKEN="fixture-only-token",
        STAGING_REPLY_EMAIL="test-replies@example.org", STAGING_REPLY_SECRET="5" * 48)

    class Immediate:
        def submit(self, callback, *args):
            return callback(*args)

    with (patch("concurrent.futures.ThreadPoolExecutor", return_value=Immediate()),
          patch("staging_clock.install_clock"), patch("meetups.utc_minute", return_value=AT),
          patch("requests.sessions.Session.request", side_effect=AssertionError("External HTTP")) as network):
        from staging import app, db, User, SellerListing
        app.testing = True
        with app.app_context():
            assert str(db.engine.url) == "sqlite:///:memory:"
            owner = User(name="Seller", email=seller, phone=PROFILE_PHONE)
            db.session.add_all([owner, User(name="Buyer", email=buyer), SellerListing(
                user=owner, date="2030-01-02", start_time="11:00", end_time="13:00",
                dining_hall="Ferris", price=7, payment_methods="Any")])
            db.session.commit()

        browser = app.test_client()
        with browser.session_transaction(base_url=BASE) as session:
            session.update(user_id="buyer", user_email=buyer, verified_email=buyer)
        client = app.test_client()  # Webhooks must work without a browser session.
        events = count(1)

        def hook(channel, command, event=None):
            event = event or next(events)
            path = "/hooks/meetups/" + channel
            if channel == "sms":
                fields = dict(From=number, To=os.environ["STAGING_SMS_FROM"], Body=command,
                              MessageSid=f"SM{event:032x}", AccountSid=os.environ["STAGING_TWILIO_ACCOUNT_SID"])
                data = (origin + path + "".join(k + fields[k] for k in sorted(fields))).encode()
                key = os.environ["STAGING_TWILIO_AUTH_TOKEN"].encode()
                signature = base64.b64encode(hmac.digest(key, data, "sha1")).decode()
                result = client.post(path, data=fields, headers={"X-Twilio-Signature": signature}, base_url=origin)
            else:
                body = json.dumps(dict(id=f"{event:016x}", sender=buyer, to=os.environ["STAGING_REPLY_EMAIL"],
                                       received=int(time.time()), command=command)).encode()
                data = (origin + path + "\n").encode() + body
                key = os.environ["STAGING_REPLY_SECRET"].encode()
                signature = base64.b64encode(hmac.digest(key, data, "sha256")).decode()
                result = client.post(path, data=body, content_type="application/json",
                                     headers={"X-Swipe-Signature": signature}, base_url=origin)
            assert result.status_code in (200, 204), result.status_code
            assert command not in result.text

        def latest(address, channel):
            messages = [call.args[2][channel] for call in send.call_args_list if call.args[:2] == (address, channel)]
            assert messages, f"Missing {channel} reply"
            return messages[-1]

        def read():
            return browser.get(API, base_url=BASE).json

        def drain(queued):
            for call in queued.submit.call_args_list:
                call.args[0](*call.args[1:])

        with patch("staging_transport._Transport.send", return_value=True) as send:
            service = app.extensions["test_delivery"]
            with patch.object(service, "executor") as queued:
                hook("sms", "START")
                assert queued.submit.called
                hook("sms", "STOP")
                drain(queued)
                send.assert_not_called()
            for address, channel in ((seller, "sms"), (buyer, "email")):
                hook(channel, "START")
                yes = re.search(r"YES [A-Z0-9]{8}", latest(address, channel)).group()
                hook(channel, yes)
            assert read()["delivery"]["email"] is True
            assert not read()["delivery"]["simulated"]
            # Even a signed-in user can't synthesize a provider event in configured mode.
            response = browser.post(API + "/reply", json={"channel": "email", "command": "STOP"}, base_url=BASE)
            assert response.status_code in (400, 403, 404, 409)
            assert read()["delivery"]["email"] is True
            proposal = browser.post(API, base_url=BASE, json=dict(listing_id=1, listing_type="seller",
                date="2030-01-02", time="12:00", hall="Ferris", price=7, payment="Venmo"))
            assert proposal.status_code == 200
            message = latest(seller, "sms")
            assert "ACCEPT" in message and buyer not in message and PROFILE_PHONE not in message
            accept = re.search(r"\bACCEPT [A-Z2-9]{8}\b", message).group()
            event = next(events)
            hook("sms", accept, event)
            result = read()
            row = result["meetups"][0]
            assert "wallet" not in result and "hold" not in row
            assert row["status"] == "accepted" and row["payment"] == "Venmo"
            sent = send.call_count
            hook("sms", accept, event)
            assert send.call_count == sent
            hook("email", "STATUS")
            assert "HERE" in latest(buyer, "email")
            # Queue a message containing the buyer's newly shared email at
            # the SMS cap, then revoke before that message leaves the worker.
            cap = len(service.recent[seller, "sms"]) + 1
            share = API + f"/{row['id']}/share"
            with patch.object(service, "executor") as queued, patch.object(service, "MAX_PER_HOUR", cap):
                for choice in (True, False):
                    result = browser.post(share, base_url=BASE, json=dict(email=choice, phone=False))
                    assert result.status_code == 200
                assert any(c.args[2][:2] == (seller, "sms") and buyer in c.args[3]["sms"]
                           for c in queued.submit.call_args_list), "Missing queued contact"
                before_dispatch = send.call_count
                drain(queued)
                assert not any(c.args[:2] == (seller, "sms") and buyer in c.args[2]["sms"]
                               for c in send.call_args_list[before_dispatch:]), "A revoked contact was delivered"
            grant = dict(email=True, phone=False, revision=read()["meetups"][0]["sharing"]["revision"])
            assert browser.post(share, base_url=BASE, json=grant).status_code == 200
            assert buyer in latest(seller, "sms")
            before_stop = send.call_count
            hook("email", "Stop.")
            assert not read()["delivery"]["email"]
            assert send.call_count == before_stop
            after_stop = send.call_count
            hook("email", "HIDE ALL")
            assert not read()["meetups"][0]["sharing"]["email"]
            assert not read()["delivery"]["email"]
            assert not any(c.args[:2] == (buyer, "email") for c in send.call_args_list[after_stop:])

            # Capture both sides before either acts. Every change also renders
            # an outbound update to the match through the real staging queue.
            def current(address, channel, verb):
                return re.search(rf"\b{verb} [A-Z2-9]{{8}}\b", latest(address, channel)).group()

            hook("email", "START")
            hook("email", current(buyer, "email", "YES"))
            buyer_here = current(buyer, "email", "HERE")
            hook("sms", "STATUS")
            seller_here = current(seller, "sms", "HERE")
            hook("sms", seller_here)
            hook("email", buyer_here)
            assert "Never pay twice" in latest(buyer, "email")
            assert "RECEIVED" not in latest(buyer, "email") and "DONE" not in latest(buyer, "email")
            hook("sms", current(seller, "sms", "RECEIVED"))
            assert "Check your own Venmo activity" in latest(seller, "sms")
            assert read()["meetups"][0]["venmo"]["received"] is False
            hook("sms", current(seller, "sms", "CONFIRM"))
            assert "Do not pay again" in latest(buyer, "email")
            assert read()["meetups"][0]["venmo"]["received"] is True
            seller_done = current(seller, "sms", "DONE")
            buyer_done = current(buyer, "email", "DONE")
            hook("sms", seller_done)
            hook("email", buyer_done)
            seller_confirm = current(seller, "sms", "CONFIRM")
            buyer_confirm = current(buyer, "email", "CONFIRM")
            hook("email", buyer_confirm)
            assert read()["meetups"][0]["status"] == "accepted"
            hook("sms", seller_confirm)
            assert read()["meetups"][0]["status"] == "completed"
            for address, channel in ((seller, "sms"), (buyer, "email")):
                assert "Both students confirmed" in latest(address, channel)
                assert buyer not in latest(address, channel)
            assert all(c.args[:2] in ((seller, "sms"), (buyer, "email")) for c in send.call_args_list)
        network.assert_not_called()
