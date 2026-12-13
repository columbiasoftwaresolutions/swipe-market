"""Synthetic inbox checks. No credentials, transport or application context."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from demo_messages import messages_for
from listing_forms import NEW_YORK


AT = datetime(2030, 7, 2, 4, 3)


def meetup(key=1, **changes):
    values = dict(id=key, owner_id=1, requester_id=2, listing_type="seller",
                  at_utc=AT, hall="Ferris", status="accepted", owner_arrived=False,
                  requester_arrived=False, owner_completed=False, requester_completed=False,
                  local=lambda: AT.replace(tzinfo=timezone.utc).astimezone(NEW_YORK))
    return SimpleNamespace(**{**values, **changes})


def preview(user=1, state="held", reason=None, minutes=0, **changes):
    hold = dict(state=state, reason=reason, amount_cents=705) if state else None
    return messages_for([meetup(**changes)], user, AT + timedelta(minutes=minutes),
                        lambda row, now: hold)[0]


class DemoMessageTests(unittest.TestCase):
    def test_participants_only_and_newest_30_unique(self):
        hold = Mock(return_value=None)
        for user in (None, True, 0, "1", 3):
            self.assertEqual(messages_for([meetup()], user, AT, hold), [])
        hold.assert_not_called()
        rows = [meetup(key) for key in range(1, 40)]
        out = messages_for(rows + rows, 1, AT, hold)
        self.assertEqual(hold.call_count, 30)
        self.assertEqual([int(m["id"].split("-")[0]) for m in out], list(range(39, 9, -1)))
        self.assertEqual(out, messages_for(reversed(rows), 1, AT, hold))

    def test_request_and_expiry_without_stale_prompts(self):
        owner = preview(status="pending", state="pending")
        self.assertEqual(set(owner), {"id", "subject", "sms", "email"})
        for field in ("subject", "email", "sms"):
            self.assertTrue(owner[field].startswith("[Test]"))
        for field in ("email", "sms"):
            self.assertIn("Ferris", owner[field])
            self.assertIn("Jul 2 at 12:03 AM ET", owner[field])
            self.assertIn("$7.05 test credit", owner[field])
            self.assertIn("Accept or pass", owner[field])
        self.assertIn("Waiting for a reply", preview(user=2, status="pending", state="pending")["sms"])
        for status in ("pending", "declined", "canceled", "expired"):
            with self.subTest(status=status):
                result = preview(status=status, state="void", minutes=1)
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
        both["owner_completed"] = True
        self.assertIn("Waiting for the other confirmation", preview(**both)["sms"])
        response = preview(user=2, minutes=30, **both)
        self.assertIn("Confirm only if you got in", response["sms"])
        self.assertIn("$7.05 test credit held", response["email"])
        self.assertIn("Confirm only if they got in", preview(user=2, listing_type="buyer", **both)["sms"])
        self.assertIn("frozen", preview(minutes=31, state="disputed", reason="unconfirmed", **both)["sms"])

    def test_role_specific_refunds_and_release(self):
        for listing_type, buyer, seller in (("seller", 2, 1), ("buyer", 1, 2)):
            for reason, title in (("no_show", "window closed"), ("canceled", "canceled"),
                                  ("review", "Review complete")):
                args = dict(state="refunded", reason=reason, listing_type=listing_type)
                self.assertIn(title, preview(buyer, **args)["subject"])
                self.assertIn("refunded to you", preview(buyer, **args)["email"])
                self.assertIn("refunded to the buyer", preview(seller, **args)["sms"])
            for reason, title in ((None, "Swipe complete"), ("review", "Review complete")):
                args = dict(state="released", reason=reason, listing_type=listing_type)
                self.assertIn(title, preview(seller, **args)["subject"])
                self.assertIn("released to you", preview(seller, **args)["sms"])
                self.assertIn("released to the seller", preview(buyer, **args)["email"])

    def test_disputes_hide_private_details_and_replace_prior_reminders(self):
        private = dict(owner_issue="no_payment", requester_issue="no_swipe",
                       hall="private@invalid.test", payment="555-1111", owner_arrived=True)
        for user in (1, 2):
            msg = preview(user, "disputed", "reported", **private)
            self.assertIn("frozen for review", msg["sms"])
            self.assertEqual(msg, preview(user, "disputed", "unconfirmed", **private))
            for value in ("no_payment", "no_swipe", "private@", "555-1111", "checked in",
                          "Confirm", "Check in", "reported"):
                self.assertNotIn(value, str(msg))

    def test_free_meetup_needs_no_payment_or_checkin(self):
        self.assertIn("expired", preview(state=None, minutes=31)["sms"])
        self.assertIn("Confirm only if you got in", preview(2, None, owner_completed=True)["sms"])
        done = preview(state=None, status="completed")
        self.assertIn("Both students confirmed", done["email"])
        self.assertNotIn("$", str(done))
