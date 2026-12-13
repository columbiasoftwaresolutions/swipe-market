"""Release checks against an isolated legacy schema, without network access."""
import os
import unittest
from contextlib import contextmanager
from unittest.mock import ANY, patch

from sqlalchemy import event, inspect
from sqlalchemy.exc import SQLAlchemyError

os.environ.update(DATABASE_URL="sqlite:///:memory:", SECRET_KEY="test-only",
                  GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test",
                  GMAIL_REFRESH_TOKEN="test", BANNED_UNIS="")

from app import (app, db, BlockedUser, BuyerListing, ContactRecord, ListingAlert,
                 Meetup, SellerListing, User)


BASE = "https://localhost"
CLIENT_ID = "release-fixture.apps.googleusercontent.com"
CLAIMS = {"email": "student@columbia.edu", "email_verified": True, "sub": "local-fixture"}
LEGACY = (User, SellerListing, BuyerListing, ContactRecord, BlockedUser)


@contextmanager
def capture_sql():
    statements = []

    def collect(conn, cursor, statement, parameters, context, many):
        statements.append((" ".join(statement.replace('"', '').split()), tuple(parameters)))

    engine = db.engine
    event.listen(engine, "before_cursor_execute", collect)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", collect)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(app.config["SQLALCHEMY_DATABASE_URI"], "sqlite:///:memory:")
        self.enterContext(patch.dict(app.config, TESTING=True, STAGING=False, GOOGLE_CLIENT_ID=CLIENT_ID,
                                     MEETUPS_ENABLED=False, ALERTS_ENABLED=False))
        self.enterContext(patch("app.get_gmail_service", side_effect=AssertionError("Unexpected mail")))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Unexpected HTTP")))
        self.enterContext(app.app_context())
        self.assertEqual(str(db.engine.url), "sqlite:///:memory:")
        db.metadata.create_all(db.engine, tables=[model.__table__ for model in LEGACY])
        self.addCleanup(db.drop_all)
        self.addCleanup(db.session.remove)
        self.client = app.test_client()

    def ready(self, code):
        result = self.client.get("/readyz", base_url=BASE)
        self.assertEqual(result.status_code, code)
        self.assertEqual(result.text, "ok" if code == 200 else "unavailable")
        self.assertIn("no-store", result.headers["Cache-Control"])

    def test_ready_only_probes_enabled_columns_with_zero_rows(self):
        # Include actual data and all tables even when flags are off. Check the SQL
        # sent to SQLite, including its bound LIMIT, rather than just HTTP status.
        db.create_all()
        db.session.add(User(email=CLAIMS["email"], name="Private fixture"))
        db.session.commit()
        db.session.remove()
        for meetups, alerts in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(meetups=meetups, alerts=alerts):
                app.config.update(MEETUPS_ENABLED=meetups, ALERTS_ENABLED=alerts)
                expected = list(LEGACY)
                if meetups:
                    expected.append(Meetup)
                if alerts:
                    expected.append(ListingAlert)
                with capture_sql() as calls:
                    self.ready(200)
                queries = []
                for model in expected:
                    table = model.__table__
                    columns = ", ".join(f"{table.name}.{c.name}" for c in table.columns)
                    queries.append((f"SELECT {columns} FROM {table.name} LIMIT ? OFFSET ?", (0, 0)))
                self.assertCountEqual(calls, queries)

    def test_absent_optional_tables_and_feature_switches(self):
        original = {model.__table__.name for model in LEGACY}
        self.ready(200)
        for flag in ("MEETUPS_ENABLED", "ALERTS_ENABLED"):
            with self.subTest(flag=flag), patch.dict(app.config, {flag: True}):
                self.ready(503)
                self.assertEqual(set(inspect(db.engine).get_table_names()), original)
        Meetup.__table__.create(db.engine)
        app.config.update(MEETUPS_ENABLED=True)
        self.ready(200)
        app.config.update(ALERTS_ENABLED=True)
        self.ready(503)
        ListingAlert.__table__.create(db.engine)
        self.ready(200)

    def test_missing_required_column_fails_readiness_not_liveness(self):
        # Change only a disposable test column. Checking just table names would pass.
        with db.engine.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE contact_record RENAME COLUMN listing_type TO old_type")
        self.ready(503)
        with capture_sql() as calls:
            self.assertEqual(self.client.get("/healthz", base_url=BASE).status_code, 200)
        self.assertEqual(calls, [])

    def test_unavailable_database_does_not_expose_connection_details(self):
        with patch.object(db.engine, "connect", side_effect=SQLAlchemyError("private connection details")):
            self.ready(503)

    def test_cross_site_mutations_stop_before_session_changes_or_sql(self):
        with self.client.session_transaction(base_url=BASE) as session:
            session.update(user_id=CLAIMS["sub"], user_email=CLAIMS["email"], verified_email=CLAIMS["email"])
        with capture_sql() as calls:
            for method, path in (("POST", "/api/auth/logout"), ("POST", "/submit_listing"),
                                 ("PUT", "/api/alerts"), ("DELETE", "/api/alerts")):
                with self.subTest(method=method, path=path):
                    result = self.client.open(path, method=method, base_url=BASE,
                                              headers={"Sec-Fetch-Site": "cross-site"})
                    self.assertEqual(result.status_code, 403)
        self.assertEqual(calls, [])
        self.assertTrue(self.client.get("/api/auth/status", base_url=BASE).json["authenticated"])
        result = self.client.post("/api/auth/logout", base_url=BASE, headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(result.status_code, 200)
        self.assertFalse(self.client.get("/api/auth/status", base_url=BASE).json["authenticated"])

    def test_templates_and_token_verification_share_configured_audience(self):
        owner = User(email=CLAIMS["email"], name="Student")
        listing = SellerListing(user=owner, dining_hall="Any", date="2099-01-01",
                                start_time="12:00", end_time="13:00", price=8, payment_methods="Cash")
        db.session.add_all([owner, listing])
        db.session.commit()
        with patch("app.id_token.verify_oauth2_token", return_value=CLAIMS) as verify:
            result = self.client.post("/api/auth/google", base_url=BASE, json={"id_token": "fixture"})
        verify.assert_called_once_with("fixture", ANY, CLIENT_ID)
        self.assertTrue(result.json["authenticated"])
        for path in ("/", "/profile", "/post_listings", f"/edit_listing/{listing.id}?listing_type=seller"):
            with self.subTest(path=path):
                page = self.client.get(path, base_url=BASE)
                self.assertEqual(page.status_code, 200)
                self.assertEqual(page.text.count('data-client_id='), 1)
                self.assertIn(f'data-client_id="{CLIENT_ID}"', page.text)
                self.assertIn('data-callback="handleCredentialResponse"', page.text)

    def test_sign_in_requires_verified_email_and_nonempty_subject(self):
        for field, values in (("email_verified", [None, False, "true", 1]),
                              ("sub", [None, "", "  ", 1, True])):
            for value in values + ["missing"]:
                with self.subTest(field=field, value=value):
                    claims = dict(CLAIMS)
                    if value == "missing":
                        del claims[field]
                    else:
                        claims[field] = value
                    with patch("app.id_token.verify_oauth2_token", return_value=claims):
                        result = self.client.post("/api/auth/google", base_url=BASE, json={"id_token": "fixture"})
                    self.assertEqual(result.status_code, 401)
                    self.assertFalse(self.client.get("/api/auth/status", base_url=BASE).json["authenticated"])

    def test_retired_admin_and_ban_lookup_routes_are_absent(self):
        routes = {rule.rule for rule in app.url_map.iter_rules()}
        for path in ("/admin/authorize", "/admin/oauth2callback", "/api/check_banned_uni"):
            with self.subTest(path=path):
                self.assertNotIn(path, routes)
                for method in ("GET", "POST"):
                    self.assertEqual(self.client.open(path, method=method, base_url=BASE).status_code, 404)
