"""Cross-feature regressions on synthetic fixtures only. Never call Google or Gmail."""
import base64
from datetime import datetime
from email import message_from_bytes
from email.policy import default
import os
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError

os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import (app, db, BlockedUser, BuyerListing, ContactRecord, ListingAlert,
                 Meetup, SellerListing, User, notify)


BASE = "https://localhost"
ALICE = "alice@columbia.edu"
BOB = "bob@barnard.edu"
ROW = dict(date="2099-01-05", start_time="12:00", end_time="14:00", price=6.50,
           dining_hall="John Jay", payment_methods="Cash")


class Marketplace(unittest.TestCase):
    def setUp(self):
        self.assertTrue(app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
                        or app.config.get("ISOLATED_POSTGRES") is True)
        self.mail = Mock()
        for context in [patch.dict(app.config, TESTING=True, MEETUPS_ENABLED=False,
                                   ALERTS_ENABLED=False, MEETUP_NOTIFY=self.mail, ALERT_NOTIFY=self.mail),
                        patch("app.get_gmail_service", return_value=object()),
                        patch("app.send_message_raw", self.mail), app.app_context()]:
            self.enterContext(context)
        db.create_all()
        self.addCleanup(db.drop_all)
        self.addCleanup(db.session.remove)
        alice = User(name="Alice & Co", email=ALICE, phone="5551111")
        bob = User(name="Bob", email=BOB, phone="5552222")
        sale = SellerListing(user=alice, **ROW)
        request = BuyerListing(user=alice, **ROW)
        db.session.add_all([alice, bob, sale, request])
        db.session.commit()
        self.alice, self.bob, self.key = alice.id, bob.id, sale.id
        self.assertEqual(sale.id, request.id)
        self.contact = dict(listing_type="seller", listing_id=self.key)
        self.client = self.login(BOB)
        self.owner = self.login(ALICE)
        db.session.remove()

    def login(self, who):
        client = app.test_client()
        with client.session_transaction(base_url=BASE) as s:
            s.update(user_id="fixture", user_email=who, verified_email=who)
        return client

    def send(self, **overrides):
        return self.client.post("/send_connection_email", data={**self.contact, **overrides}, base_url=BASE)

    def make_free(self):
        for model in (SellerListing, BuyerListing):
            listing = db.session.get(model, self.key)
            listing.price, listing.payment_methods = 0, "None"
        db.session.commit()

    def propose(self):
        response = self.client.post("/api/meetups", base_url=BASE, json={
            **self.contact, "hall": "John Jay", "payment": "Cash", "date": ROW["date"],
            "time": "13:00", "price": ROW["price"]})
        self.assertEqual(response.status_code, 200)
        return response.json["meetup"]["id"]

    def test_homepage_and_profile_reads_never_write(self):
        rows = [SellerListing(user_id=self.alice, **{**ROW, "date": day})
                for day in ("2001-01-01", "2099-02-30", "not-a-date")]
        db.session.add_all(rows)
        db.session.commit()
        db.session.remove()
        statements = []
        def observe(conn, cursor, statement, *args):
            statements.append(statement.strip().split()[0].upper())
        event.listen(db.engine, "before_cursor_execute", observe)
        self.addCleanup(event.remove, db.engine, "before_cursor_execute", observe)
        with patch.dict(app.config, MEETUPS_ENABLED=True, ALERTS_ENABLED=True):
            for path in ("/", "/profile", "/post_listings", "/api/auth/status",
                         "/api/get_profile", "/api/meetups", "/api/alerts"):
                page = self.client.get(path, base_url=BASE)
                self.assertEqual(page.status_code, 200, path)
                self.assertIn("no-store", page.headers["Cache-Control"])
                if path == "/":
                    self.assertEqual(page.text.count('class="market-card"'), 2)
                    self.assertNotIn(ALICE, page.text)
                    self.assertNotIn("5551111", page.text)
        self.assertEqual(set(statements), {"SELECT"})
        self.assertEqual(SellerListing.query.filter_by(is_active=True).count(), 4)
        self.assertFalse(db.session.dirty)

    def test_default_feed_works_without_optional_tables(self):
        # Model registration is not a migration. Exercise the old database shape.
        self.make_free()
        db.session.remove()
        ListingAlert.__table__.drop(db.engine)
        Meetup.__table__.drop(db.engine)
        page = self.client.get("/", base_url=BASE)
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('id="my-meetups"', page.text)
        self.assertEqual(self.client.get("/api/alerts", base_url=BASE).status_code, 404)
        self.assertEqual(self.send().status_code, 302)

    def test_email_mode_never_introduces_paid_listings_even_if_claimed_free(self):
        for kind in ("buyer", "seller"):
            for overrides in ({}, {"price": "0", "payment_methods": "None"}):
                with self.subTest(kind=kind, overrides=overrides):
                    self.assertEqual(self.send(listing_type=kind, **overrides).status_code, 409)
        self.mail.assert_not_called()
        self.assertEqual(ContactRecord.query.count(), 0)

    def test_contact_keys_and_message_privacy(self):
        self.make_free()
        for kind in ("buyer", "seller"):
            for _ in range(2):
                self.assertEqual(self.send(listing_type=kind).status_code, 302)
        self.assertEqual(self.mail.call_count, 2)
        self.assertEqual(ContactRecord.query.count(), 2)
        payload = self.client.post("/api/get_contacted_listings", base_url=BASE).json
        self.assertCountEqual(payload["contacted_listings"], [
            {"id": self.key, "type": kind} for kind in ("buyer", "seller")])
        for call in self.mail.call_args_list:
            raw = base64.urlsafe_b64decode(call.args[1]["raw"])
            message = message_from_bytes(raw, policy=default)
            self.assertEqual({a.addr_spec for a in message["Reply-To"].addresses}, {ALICE, BOB})
            body = message.get_content()
            self.assertNotIn("5551111", body)
            self.assertNotIn("5552222", body)
            self.assertIn("Alice &amp; Co", body)

    def test_broken_email_does_not_mark_contacted(self):
        self.make_free()
        self.mail.side_effect = TimeoutError()
        self.assertEqual(self.send().status_code, 302)
        self.assertEqual(ContactRecord.query.count(), 0)
        self.mail.side_effect = None
        self.send()
        self.assertEqual(ContactRecord.query.count(), 1)

    def test_contact_rollback_on_failed_commit_after_delivery(self):
        self.make_free()
        with patch.object(db.session, "commit", side_effect=SQLAlchemyError("interrupted")):
            response = self.send()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(ContactRecord.query.count(), 0)
        self.assertIn("Email sent, but", self.client.get("/", base_url=BASE).text)
        self.mail.assert_called_once()

    def test_invalid_inactive_expired_or_self_contacts_never_send(self):
        self.make_free()
        for changes in ({"listing_type": "other"}, {"listing_id": "abc"}, {"listing_id": 0},
                        {"listing_id": -1}, {"listing_id": 2147483648}):
            self.assertEqual(self.send(**changes).status_code, 400)
        self.assertEqual(self.send(listing_id=9000).status_code, 409)
        self.assertEqual(self.owner.post("/send_connection_email", data=self.contact,
                                         base_url=BASE).status_code, 403)
        sale = db.session.get(SellerListing, self.key)
        sale.is_active = False
        db.session.commit()
        self.assertEqual(self.send().status_code, 409)
        sale.is_active, sale.date = True, "2020-10-20"
        db.session.commit()
        self.assertEqual(self.send().status_code, 409)
        self.mail.assert_not_called()

    def test_block_in_either_direction_hides_listings_and_prevents_mail(self):
        self.make_free()
        for a, b in (("alice", "bob"), ("bob", "alice")):
            block = BlockedUser(blocker_uni=a, blocked_uni=b)
            db.session.add(block)
            db.session.commit()
            self.assertNotIn('class="market-card"', self.client.get("/", base_url=BASE).text)
            self.assertEqual(self.send().status_code, 403)
            db.session.delete(block)
            db.session.commit()
        self.mail.assert_not_called()

    def test_welcome_is_idempotent_and_profile_updates_are_scoped(self):
        result = self.client.post("/api/save_user", base_url=BASE, json={"email": BOB, "name": "Late"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual((result.json["name"], result.json["phone"]), ("Bob", "5552222"))
        for data in [{"email": ALICE, "name": "Wrong"}, {"email": BOB, "name": " "},
                     {"email": BOB, "name": "x"*101}, {"email": BOB, "name": "N", "phone": "1"*51}]:
            response = self.client.post("/api/update_profile", json=data, base_url=BASE)
            self.assertIn(response.status_code, [400, 403])
        self.assertEqual(db.session.get(User, self.bob).name, "Bob")
        saved = self.client.post("/api/update_profile", json={"email": BOB, "name": "New"}, base_url=BASE)
        self.assertEqual((saved.json["name"], saved.json["phone"]), ("New", "5552222"))
        self.assertEqual(db.session.get(User, self.alice).name, "Alice & Co")

    def test_login_and_first_time_profile(self):
        client = app.test_client()
        email = "student@columbia.edu"
        with patch("app.id_token.verify_oauth2_token", return_value={
            "email": email, "sub": "local", "given_name": "Jo", "email_verified": True}):
            data = client.post("/api/auth/google", json={"id_token": "fixture"}, base_url=BASE).json
        self.assertFalse(data["has_profile"])
        self.assertEqual(data["name"], "Jo")
        profile = client.post("/api/save_user", json={"name": "Jo", "email": email}, base_url=BASE)
        self.assertEqual(profile.status_code, 200)
        self.assertTrue(client.get("/api/auth/status", base_url=BASE).json["has_profile"])
        self.assertEqual(User.query.filter_by(email=email).count(), 1)

    def test_edit_cancels_pending_request_without_rewriting_other_type(self):
        app.config["MEETUPS_ENABLED"] = True
        key = self.propose()
        data = dict(listing_type="seller", price="9", date=ROW["date"], start_time="12:00", end_time="14:00")
        data.update({"dining_hall[]": "John Jay", "payment_methods[]": "Cash"})
        self.assertEqual(self.owner.post(f"/edit_listing/{self.key}", data=data, base_url=BASE).status_code, 302)
        db.session.remove()
        self.assertEqual(db.session.get(Meetup, key).status, "canceled")
        self.assertEqual(db.session.get(BuyerListing, self.key).price, ROW["price"])
        self.assertEqual(self.owner.post(f"/api/meetups/{key}/accept", json={}, base_url=BASE).status_code, 409)

    def test_sold_or_reserved_stays_hidden_if_meetups_disabled(self):
        app.config["MEETUPS_ENABLED"] = True
        self.assertEqual(self.send().status_code, 409)
        key = self.propose()
        with patch("meetups.utc_minute", return_value=datetime(2099, 1, 5, 18)):
            for actor, action in [(self.owner, "accept"), (self.client, "arrive"), (self.owner, "arrive"),
                                  (self.client, "complete"), (self.owner, "complete")]:
                result = actor.post(f"/api/meetups/{key}/{action}", json={}, base_url=BASE)
                self.assertEqual(result.status_code, 200)
                db.session.remove()
                with patch.dict(app.config, MEETUPS_ENABLED=False):
                    self.assertNotIn(f'id="listing-seller-{self.key}"', self.client.get("/", base_url=BASE).text)
                    self.assertEqual(self.send().status_code, 409)
        self.assertEqual(Meetup.completed_counts(), {self.alice: 1, self.bob: 1})
        self.assertIn("1 confirmed exchange", self.client.get("/", base_url=BASE).text)

    def test_soft_delete_only_changes_owned_listing(self):
        path = f"/delete_listing/{self.key}"
        self.assertEqual(self.owner.post(path, data=self.contact, base_url=BASE).status_code, 302)
        db.session.remove()
        self.assertFalse(db.session.get(SellerListing, self.key).is_active)
        self.assertTrue(db.session.get(BuyerListing, self.key).is_active)
        self.assertEqual(self.owner.post(path, data=self.contact, base_url=BASE).status_code, 409)

    def test_notifications_are_single_recipient_and_escape_html(self):
        notify(BOB, "Test", "Hello <student>")
        message = message_from_bytes(base64.urlsafe_b64decode(self.mail.call_args.args[1]["raw"]), policy=default)
        self.assertEqual(str(message["To"]), BOB)
        self.assertIn("&lt;student&gt;", message.get_content())

    def test_alert_link_stays_on_the_selected_listing(self):
        url = "https://swipemarketcu.com/?type=seller#listing-seller-123"
        notify(BOB, "New Swipe Market match", "New offer" + chr(10) + url)
        raw = base64.urlsafe_b64decode(self.mail.call_args.args[1]["raw"])
        self.assertIn('href="' + url + '"', message_from_bytes(raw, policy=default).get_content())
