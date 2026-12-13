"""NYC calendar, parser and template tests. No app DB or credentials required."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest

from flask import Flask, flash, render_template
from werkzeug.datastructures import MultiDict

from listing_forms import (
    DINING_HALLS, PAYMENT_METHODS, listing_defaults, local_datetime, parse_listing,
    validate_window,
)


class ListingFormTests(unittest.TestCase):
    now = local_datetime("2026-12-13", "20:27")

    def fields(self, **updates):
        data = {
            "date": "2026-12-13", "start_time": "18:00", "end_time": "21:00",
            "price": "7.50", "dining_hall[]": ["John Jay", "JJ's"],
            "payment_methods[]": ["Venmo", "Cash"], "listing_type": "seller",
        }
        data.update(updates)
        return MultiDict(data)

    def test_schema_and_multiple_choices(self):
        form = self.fields(poster_email="someone@columbia.edu", user_id="9", weeks="2")
        self.assertEqual(parse_listing(form, self.now, "seller"), {
            "date": "2026-12-13", "start_time": "18:00", "end_time": "21:00",
            "price": 7.5, "dining_hall": "John Jay, JJ's", "payment_methods": "Venmo, Cash",
        })

    def test_free_offers_and_requests_need_no_payment(self):
        for kind in ("buyer", "seller"):
            for amount in ("0", "0.00", ".00"):
                for methods in ([], ["Any"], ["Cash"]):
                    with self.subTest(kind=kind, amount=amount, methods=methods):
                        form = self.fields(listing_type=kind, price=amount, **{"payment_methods[]": methods})
                        result = parse_listing(form, self.now, kind)
                        self.assertEqual(result["payment_methods"], "None")
                        self.assertEqual(result["price"], 0)

    def test_any_and_duplicates(self):
        form = self.fields(**{"dining_hall[]": ["Any"], "payment_methods[]": ["Cash", "Cash"]})
        result = parse_listing(form, self.now, "seller")
        self.assertEqual(result["dining_hall"], "Any")
        self.assertEqual(result["payment_methods"], "Cash")

    def test_unknown_or_inconsistent_options_rejected(self):
        for field, values in {
            "dining_hall[]": [[], ["Any", "John Jay"], ["<script>"], [""]],
            "payment_methods[]": [[], ["Venmo", "Any"], ["None"], ["PayPal, Cash"]],
            "price": [[], ["0", "7.50"]],
            "listing_type": ["buyer", ["seller", "buyer"]],
            "start_time": [[], ["18:00", "19:00"]],
        }.items():
            for value in values:
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    parse_listing(self.fields(**{field: value}), self.now, "seller")
        for kind in ("", "Seller", "other", None):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                parse_listing(self.fields(), self.now, kind)

    def test_price_has_finite_cent_precision(self):
        for price in ("", "-5", "-0.01", "0.001", "nan", "inf", "1e8", "$4", "9" * 1000, "6,00"):
            with self.subTest(price=price), self.assertRaises(ValueError):
                parse_listing(self.fields(price=price), self.now, "seller")
        self.assertEqual(parse_listing(self.fields(price=".01"), self.now, "seller")["price"], 0.01)

    def test_past_invalid_and_reversed_windows(self):
        for date, start, end in (
            ("2026-12-12", "18:00", "23:00"), ("2026-12-13", "18:00", "20:27"),
            ("2026-12-13", "18:00", "20:26"), ("2026-12-14", "20:00", "20:00"),
            ("2026-12-14", "20:00", "00:05"), ("2026-12-14", "17:00", "24:00"),
            ("2026-12-14", "9:00", "15:00"), ("2026-12-14", "12:30:45", "15:00"),
            ("2026-12-14", "10:00", "23:60"), ("2027-02-29", "09:30", "11:00"),
            ("9999-12-31", "09:30", "11:00"), ("0001-01-01", "09:30", "11:00"),
            ("2027-03-14", "02:30", "03:30"), ("2027-11-07", "00:30", "01:15"),
        ):
            with self.subTest(date=date, start=start, end=end), self.assertRaises(ValueError):
                validate_window(date, start, end, self.now)
        validate_window("2028-02-29", "08:30", "10:00", self.now)

    def test_evening_uses_ny_date_even_when_utc_day_changed(self):
        for month in (6, 12):
            instant = datetime(2026, month, 14, 1, 10, tzinfo=timezone.utc)
            defaults = listing_defaults(instant)
            self.assertEqual(defaults["date"], f"2026-{month:02d}-13")
            self.assertEqual(defaults["today"], defaults["date"])
            self.assertEqual(defaults["start_time"], "21:15" if month == 6 else "20:15")

    def test_defaults_stay_valid_across_dst_and_midnight(self):
        # Walk every physical minute of both NY clock changes and New Year's Eve.
        for month, day in ((3, 8), (11, 1), (12, 31)):
            base = datetime(2026, month, day, tzinfo=timezone.utc)
            for i in range(30 * 60):
                instant = base + timedelta(minutes=i, seconds=59)
                defaults = listing_defaults(instant)
                validate_window(defaults["date"], defaults["start_time"], defaults["end_time"], instant)
                self.assertGreaterEqual(defaults["date"], defaults["today"])

    def test_before_and_after_last_usable_minute(self):
        late = listing_defaults(local_datetime("2026-12-31", "23:58"))
        self.assertEqual((late["date"], late["start_time"], late["end_time"]),
                         ("2026-12-31", "23:58", "23:59"))
        rollover = listing_defaults(local_datetime("2026-12-31", "23:59"))
        self.assertEqual((rollover["date"], rollover["start_time"], rollover["today"]),
                         ("2027-01-01", "00:00", "2026-12-31"))

    def test_forms_keep_values_and_escape_bad_input(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates"))
        app.secret_key = "test-only"
        app.jinja_env.globals.update(
            DINING_HALLS=DINING_HALLS, PAYMENT_METHODS=PAYMENT_METHODS,
            listing_defaults=lambda: listing_defaults(self.now),
        )
        app.add_url_rule("/submit_listing", endpoint="submit_listing")
        app.add_url_rule("/edit_listing/<int:listing_id>", endpoint="edit_listing")
        with app.test_request_context("/post_listings?type=buyer"):
            page = render_template("post-listings.html")
            self.assertIn('value="buyer" required checked', page)
            self.assertIn('min="2026-12-13"', page)
            self.assertIn('value="20:30"', page)
        with app.test_request_context("/submit_listing", method="POST",
                                      data=self.fields(price='"><script>alert(1)</script>', weeks="3")):
            flash("Invalid amount.", "error")
            page = render_template("post-listings.html")
            self.assertIn("Invalid amount.", page)
            self.assertNotIn("<script>alert(1)", page)
            self.assertIn('value="3" selected', page)
            self.assertIn('value="seller" required checked', page)
        with app.test_request_context("/edit_listing/8"):
            listing = SimpleNamespace(id=8, **parse_listing(self.fields(), self.now, "seller"))
            page = render_template("edit_listing.html", listing=listing, listing_type="seller")
            self.assertIn('action="/edit_listing/8"', page)
            self.assertIn('value="7.5"', page)
            self.assertIn('value="18:00"', page)
            self.assertNotIn('name="weeks"', page)
            self.assertEqual(page.count('checked'), 4)


if __name__ == "__main__":
    unittest.main()
