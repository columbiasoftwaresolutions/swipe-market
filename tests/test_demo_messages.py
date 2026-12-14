"""Synthetic inbox checks. No credentials, transport or application context."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from demo_messages import messages_for
from listing_forms import NEW_YORK


AT = datetime(2030, 7, 2, 4, 3)


def meetup(key=1, **changes):
    values = dict(id=key, owner_id=1, requester_id=2, listing_type="seller",
                  at_utc=AT, hall="Ferris", status="accepted", price=7.05, payment="Venmo",
                  flagged=False, owner_arrived=False, contact_choice=None,
                  requester_arrived=False, owner_completed=False, requester_completed=False,
                  local=lambda: AT.replace(tzinfo=timezone.utc).astimezone(NEW_YORK))
    return SimpleNamespace(**{**values, **changes})


def preview(user=1, minutes=0, **changes):
    return messages_for([meetup(**changes)], user, AT + timedelta(minutes=minutes))[0]


class DemoMessageTests(unittest.TestCase):
    def test_participants_only_and_newest_30_unique(self):
        for user in (None, True, 0, "1", 3):
            self.assertEqual(messages_for([meetup()], user, AT), [])
        rows = [meetup(key) for key in range(1, 40)]
        out = messages_for(rows + rows, 1, AT)
        self.assertEqual([int(m["id"].split("-")[0]) for m in out], list(range(39, 9, -1)))
        self.assertEqual(out, messages_for(reversed(rows), 1, AT))

    def test_request_and_expiry_without_stale_prompts(self):
        owner = preview(status="pending")
        self.assertEqual(set(owner), {"id", "subject", "sms", "email"})
        for field in ("subject", "email", "sms"):
            self.assertTrue(owner[field].startswith("[Test]"))
        for field in ("email", "sms"):
            self.assertIn("Ferris", owner[field])
            self.assertIn("Jul 2 at 12:03 AM ET", owner[field])
            self.assertIn("$7.05 via Venmo at the door", owner[field])
            self.assertIn("Accept or pass", owner[field])
        self.assertIn("Waiting for a reply", preview(user=2, status="pending")["sms"])
        for status in ("pending", "declined", "canceled", "expired"):
            with self.subTest(status=status):
                result = preview(status=status, minutes=1)
                self.assertIn(status if status != "pending" else "expired", result["sms"])
                self.assertNotIn("Accept or pass", result["email"])
                self.assertNotIn("refunded", result["sms"])

    def test_checkin_window_and_both_confirmations(self):
        self.assertIn("15 minutes", preview(minutes=-16)["sms"])
        self.assertIn("Check in when you meet", preview(minutes=-15)["sms"])
        self.assertIn("You checked in", preview(owner_arrived=True)["sms"])
        self.assertIn("Your match checked in", preview(user=2, owner_arrived=True)["sms"])
        both = dict(owner_arrived=True, requester_arrived=True)
        self.assertIn("Both checked in", preview(**both)["sms"])
        both["contact_choice"] = SimpleNamespace(received_at=AT)
        both["owner_completed"] = True
        self.assertIn("Waiting for the other confirmation", preview(**both)["sms"])
        response = preview(user=2, minutes=30, **both)
        self.assertIn("Confirm only if you got in", response["sms"])
        self.assertIn("$7.05 via Venmo at the door", response["email"])
        self.assertIn("Confirm only if they got in", preview(user=2, listing_type="buyer", **both)["sms"])
        self.assertIn("Missing confirmation", preview(minutes=31, **both)["sms"])
        self.assertIn("Check-in window closed", preview(minutes=31)["sms"])

    def test_exact_opening_and_reporting_times_include_the_day_across_midnight(self):
        early = preview(minutes=-16)
        for field in ("sms", "email"):
            self.assertIn("Check-in opens Jul 1 at 11:48 PM ET", early[field])
            self.assertIn("You give a swipe", early[field])
            self.assertIn("You get a swipe", preview(user=2, minutes=-16)[field])
            self.assertIn("first check-in locks cancellation", preview(minutes=-15)[field])
            self.assertIn("Report a problem by Jul 3 at 12:03 AM ET", preview(minutes=31)[field])
            self.assertNotIn("Report a problem", preview(minutes=1441)[field])

    def test_direct_payment_confirmation_is_role_specific(self):
        for listing_type, buyer, seller in (("seller", 2, 1), ("buyer", 1, 2)):
            args = dict(owner_arrived=True, requester_arrived=True, listing_type=listing_type)
            before = preview(seller, **args)
            self.assertIn("check your own Venmo activity", before["sms"])
            self.assertIn("pending payment", before["email"])
            self.assertIn("screenshot", before["email"])
            self.assertIn("QR code in person", preview(buyer, **args)["sms"])
            self.assertIn("Never pay twice", preview(buyer, **args)["email"])
            self.assertIn("Tag as a purchase", preview(buyer, **args)["email"])
            for user in (seller, buyer):
                self.assertNotIn("Confirm only if", preview(user, **args)["sms"])
                cash = preview(user, payment="Cash", **args)["sms"]
                self.assertIn("Confirm only if", cash)
                self.assertNotIn("Venmo", cash)
            args["contact_choice"] = SimpleNamespace(received_at=AT)
            after = preview(seller, **args)
            self.assertNotEqual(before["id"], after["id"])
            self.assertIn("Seller reported payment", after["sms"])
            self.assertIn("Self-reported only", preview(buyer, **args)["email"])
            self.assertIn("Do not pay again", preview(buyer, **args)["sms"])
            self.assertIn("got in and paid", preview(buyer, **args)["sms"])
            self.assertIn("received payment", preview(seller, **args)["sms"])
            for user in (buyer, seller):
                self.assertIn("never send money", preview(user, **args)["email"])
                done = preview(user, status="completed", **args)
                self.assertIn("Both students confirmed", done["sms"])
                self.assertNotRegex(str(done), r"(?i)refund|release|held|wallet|credit")

    def test_disputes_hide_private_details_and_replace_prior_reminders(self):
        private = dict(owner_issue="no_payment", requester_issue="no_swipe",
                       hall="private@invalid.test", payment="555-1111", owner_arrived=True)
        for user in (1, 2):
            msg = preview(user, flagged=True, **private)
            self.assertIn("paused for review", msg["sms"])
            self.assertEqual(msg, preview(user, flagged=True, minutes=40, **private))
            for value in ("no_payment", "no_swipe", "private@", "555-1111", "checked in",
                          "Confirm", "Check in", "reported"):
                self.assertNotIn(value, str(msg))

    def test_free_meetup_needs_no_payment_or_checkin(self):
        self.assertIn("expired", preview(price=0, minutes=31)["sms"])
        self.assertIn("Confirm only if you got in", preview(2, price=0, owner_completed=True)["sms"])
        done = preview(price=0, status="completed")
        self.assertIn("Both students confirmed", done["email"])
        self.assertNotIn("$", str(done))
