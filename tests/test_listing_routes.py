"""End-to-end listing tests using only an isolated database and simulated sessions."""
import os
import re
import unittest
from html import unescape
from unittest.mock import patch

from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError

os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import app, db, BuyerListing, SellerListing, User  # noqa: E402
from listing_forms import local_datetime  # noqa: E402


BASE = "https://localhost"
MODELS = (("buyer", BuyerListing), ("seller", SellerListing))
OFFER = {
    "listing_type": "seller", "price": "8.50", "dining_hall[]": ["John Jay", "JJ's"],
    "payment_methods[]": ["Venmo", "Cash"], "date": "2099-12-01",
    "start_time": "17:00", "end_time": "19:00",
}


class ListingRoutes(unittest.TestCase):
    def setUp(self):
        self.assertTrue(app.config["SQLALCHEMY_DATABASE_URI"] == "sqlite:///:memory:"
                        or app.config.get("ISOLATED_POSTGRES") is True)
        settings = patch.dict(app.config, TESTING=True, MEETUPS_ENABLED=True, ALERTS_ENABLED=False)
        settings.start()
        self.addCleanup(settings.stop)
        mail = patch("app.get_gmail_service", side_effect=AssertionError("Unexpected mail attempt"))
        self.mail = mail.start()
        self.addCleanup(mail.stop)
        ctx = app.app_context()
        ctx.push()
        self.addCleanup(ctx.pop)
        db.create_all()
        self.addCleanup(db.drop_all)
        self.addCleanup(db.session.remove)
        self.email = "sam@columbia.edu"
        db.session.add(User(name="Sam", email=self.email))
        db.session.commit()
        self.client = self.login(self.email)

    def tearDown(self):
        self.mail.assert_not_called()

    def login(self, email):
        client = app.test_client()
        with client.session_transaction(base_url=BASE) as session:
            session.update(user_email=email, verified_email=email, user_id="fixture")
        return client

    def post(self, data, code=302, path="/submit_listing"):
        response = self.client.post(path, data=data, base_url=BASE)
        self.assertEqual(response.status_code, code)
        db.session.remove()  # Check committed results in a fresh session.
        return response

    def test_preselected_type_and_account_controls(self):
        for kind, _ in MODELS:
            page = self.client.get("/post_listings?type=" + kind, base_url=BASE).get_data(as_text=True)
            self.assertIn(f'value="{kind}" required checked', page)
            self.assertIn('id="welcome-form"', page)
            self.assertIn('id="account-notice"', page)
            self.assertIn('<button type="button" id="profile-icon"', page)
            self.assertNotIn("jwt-decode", page)
            self.assertNotIn(self.email, page)

    def test_expired_session_keeps_draft_until_student_resubmits(self):
        draft = {**OFFER, "weeks": "2"}
        with self.client.session_transaction(base_url=BASE) as session:
            session.clear()

        statements = []

        def observe(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", observe)
        try:
            response = self.post(draft, 401)
        finally:
            event.remove(db.engine, "before_cursor_execute", observe)
        self.assertEqual(statements, [])
        self.assertIn("no-store", response.headers["Cache-Control"])
        page = " ".join(unescape(response.text).split())
        self.assertIn("Sign in again to post. Your choices are still here.", page)
        self.assertIn('id="expired-signin"', page)
        self.assertIn('data-postback="true"', page)
        self.assertIn('value="seller" required checked', page)
        for value in draft["dining_hall[]"] + draft["payment_methods[]"]:
            self.assertIn(f'value="{value}" checked', page)
        for key in ("date", "start_time", "end_time", "price"):
            self.assertRegex(page, fr'name="{key}"[^>]*value="{re.escape(draft[key])}"')
        self.assertIn('<details id="repeat-listing" open>', page)
        self.assertIn('value="2" selected', page)

        with self.client.session_transaction(base_url=BASE) as session:
            session.update(user_email=self.email, verified_email=self.email, user_id="fixture")
        self.assertEqual(SellerListing.query.count(), 0)
        self.assertEqual(BuyerListing.query.count(), 0)
        posted = self.post(draft)
        self.assertEqual(posted.location, "/?type=seller")
        self.assertIn("Posted 2 weekly listings.", self.client.get(posted.location, base_url=BASE).text)
        self.assertEqual(SellerListing.query.count(), 2)

    def test_post_confirmation_matches_role_price_and_hall_and_appears_once(self):
        for role, price, hall, message in (
            ("buyer", "0", "Any", "Your free request for any hall is live."),
            ("seller", "8.50", "Ferris", "Your $8.50 offer for Ferris is live."),
        ):
            with self.subTest(role=role):
                posted = self.post({**OFFER, "listing_type": role, "price": price, "dining_hall[]": hall})
                self.assertEqual(posted.location, f"/?type={role}")
                page = self.client.get(posted.location, base_url=BASE)
                self.assertIn(f'role="status">{message}</p>', page.text)
                self.assertNotIn(message, self.client.get(posted.location, base_url=BASE).text)

    def test_series_independent_edits_paid_to_free_and_back(self):
        for kind, model in MODELS:
            with self.subTest(kind=kind):
                data = {**OFFER, "listing_type": kind}
                self.post({**data, "weeks": "4"})
                rows = model.query.order_by(model.date).all()
                self.assertEqual([r.date for r in rows], [f"2099-12-{n}" for n in ("01", "08", "15", "22")])
                self.assertEqual([r.payment_methods for r in rows], ["Venmo, Cash"] * 4)
                edit = f"/edit_listing/{rows[0].id}"
                free = {**data, "price": "0"}
                del free["payment_methods[]"]
                self.post(free, path=edit)
                self.assertEqual([r.payment_methods for r in model.query.order_by(model.date)],
                                 ["None"] + ["Venmo, Cash"] * 3)
                page = self.client.get(edit + "?listing_type=" + kind, base_url=BASE).get_data(as_text=True)
                self.assertIn('id="price"', page)
                self.assertIn('value="0.0"', page)
                self.assertNotIn('name="weeks"', page)
                bad_edit = self.post({**free, "price": "10.25", "start_time": "16:00"}, 400, edit)
                self.assertIn("payment method", bad_edit.get_data(as_text=True))
                row = model.query.order_by(model.date).first()
                self.assertEqual((row.start_time, row.price, row.payment_methods), ("17:00", 0, "None"))
                self.post({**free, "price": "5.25", "payment_methods[]": "Zelle"}, path=edit)
                self.assertEqual([(r.payment_methods, r.price) for r in model.query.order_by(model.date)],
                                 [("Zelle", 5.25)] + [("Venmo, Cash", 8.50)] * 3)

    def test_no_paid_creation_or_price_switch_in_email_only_mode(self):
        app.config["MEETUPS_ENABLED"] = False
        for kind, model in MODELS:
            data = {**OFFER, "listing_type": kind}
            self.post({**data, "weeks": "3"}, 400)
            self.assertEqual(model.query.count(), 0)
            self.post({**data, "price": "0"})
            self.post(data, 400, f"/edit_listing/{model.query.one().id}")
            self.assertEqual(model.query.one().price, 0)

    def test_new_free_swipes_without_payment_fields(self):
        app.config["MEETUPS_ENABLED"] = False
        for kind, model in MODELS:
            page = self.client.get("/post_listings?type=" + kind, base_url=BASE).text
            self.assertIn('type="hidden" id="price" name="price" value="0"', page)
            self.assertNotIn('name="payment_methods[]"', page)
            self.assertNotIn('id="payment-terms"', page)
            self.assertNotIn('id="free-swipe"', page)
            data = {**OFFER, "price": "0", "listing_type": kind}
            del data["payment_methods[]"]
            self.post(data)
            row = model.query.one()
            self.assertEqual((row.price, row.payment_methods), (0, "None"))

    def test_invalid_week_count_or_later_date_saves_nothing(self):
        for weeks in ["0", "5", "-1", "2.0", "", ["1", "3"]]:
            with self.subTest(weeks=weeks):
                self.post({**OFFER, "weeks": weeks}, 400)
        self.post({**OFFER, "date": "9999-12-25", "weeks": "2"}, 400)
        with patch("app.datetime") as clock:
            clock.now.return_value = local_datetime("2027-03-01", "12:00")
            # March 7 is valid but the second occurrence would start in a DST gap.
            rejected = self.post({**OFFER, "date": "2027-03-07", "weeks": "2",
                                  "start_time": "02:00", "end_time": "03:00"}, 400)
            self.assertIn("daylight saving", rejected.get_data(as_text=True))
        self.assertEqual(SellerListing.query.count(), 0)

    def test_failed_commit_preserves_existing_rows(self):
        self.post(OFFER)
        key = SellerListing.query.one().id

        def fail_after_flush():
            db.session.flush()
            raise SQLAlchemyError("simulated commit error")

        with patch.object(db.session, "commit", side_effect=fail_after_flush):
            self.post({**OFFER, "weeks": "4"}, 503)
            self.post({**OFFER, "price": "1.50"}, 503, f"/edit_listing/{key}")
        remaining = SellerListing.query.one()
        self.assertEqual((remaining.id, remaining.price, remaining.is_active), (key, 8.50, True))

    def test_edits_require_ownership_and_active_row(self):
        self.post(OFFER)
        row = SellerListing.query.one()
        edit = f"/edit_listing/{row.id}"
        other = self.login("lee@barnard.edu")
        self.assertEqual(other.post(edit, data=OFFER, base_url=BASE).status_code, 403)
        self.assertEqual(other.get(edit + "?listing_type=seller", base_url=BASE).status_code, 403)
        row.is_active = False
        db.session.commit()
        self.post({**OFFER, "price": "0"}, 409, edit)
        row = SellerListing.query.one()
        self.assertEqual((row.price, row.is_active), (8.50, False))
