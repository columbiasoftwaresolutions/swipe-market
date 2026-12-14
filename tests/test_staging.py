"""Import the separate staging entry point only in short-lived clean processes."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class StagingTests(unittest.TestCase):
    def launch(self, *args, **settings):
        env = dict(PATH=os.environ["PATH"], STAGING_TESTERS="tester@columbia.edu",
                   STAGING_GOOGLE_CLIENT_ID="test-id")
        env.update(settings)
        return subprocess.run([sys.executable, *args], cwd=ROOT, env=env, text=True,
                              capture_output=True, timeout=30)

    def test_refuses_inherited_secrets_and_unrestricted_access(self):
        for key in ("DATABASE_URL", "GMAIL_REFRESH_TOKEN", "GOOGLE_CLIENT_SECRET", "SECRET_KEY"):
            result = self.launch("-c", "import staging", **{key: "should-never-be-used"})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("clean staging process", result.stderr)
            self.assertNotIn("should-never-be-used", result.stderr)
        for key in ("STAGING_TESTERS", "STAGING_GOOGLE_CLIENT_ID"):
            result = self.launch("-c", "import staging", **{key: ""})
            self.assertIn("Set STAGING_TESTERS", result.stderr)
        result = self.launch("-c", "import staging", STAGING_TESTERS="outside@example.org")
        self.assertIn("must have university email addresses", result.stderr)

    def test_isolation_under_each_flag_combination(self):
        for meetups in ("0", "1"):
            for alerts in ("0", "1"):
                result = self.launch("-c", "from test_staging import rehearse; rehearse()",
                                     PYTHONPATH=str(ROOT / "tests"), STAGING_MEETUPS=meetups,
                                     STAGING_ALERTS=alerts, MEETUPS_ENABLED="1", ALERTS_ENABLED="1")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_email_settings_do_not_enable_texting_or_imply_opt_in(self):
        settings = dict(STAGING_MEETUPS="1", STAGING_DELIVERY="email",
                        STAGING_DELIVERY_RECIPIENTS='{"tester@columbia.edu":null}',
                        STAGING_GMAIL_CLIENT_ID="test.apps.googleusercontent.com",
                        STAGING_GMAIL_CLIENT_SECRET="fixture-only-secret")
        failed = self.launch("-c", "import staging", **settings)
        self.assertNotEqual(failed.returncode, 0)
        self.assertNotIn("fixture-only-secret", failed.stderr)
        result = self.launch("-c", """
from unittest.mock import patch
with patch("requests.Session.request", side_effect=AssertionError("Unexpected HTTP")):
    from staging import app
    d = app.extensions['test_delivery']
    email = 'tester@columbia.edu'
    assert d.preferences(email) == dict(sms=False, email=False, sms_available=False,
                                        email_available=True, phone_suffix=None)
    assert d.update(email, {"sms": True, "email": True}, None) is None
    assert not d.subscriptions
""", STAGING_GMAIL_REFRESH_TOKEN="fixture-only-token", **settings)
        self.assertEqual(result.returncode, 0, result.stderr)


def rehearse():
    from unittest.mock import patch
    from sqlalchemy import inspect
    from staging import app, db, User, SellerListing
    from app import notify

    base = "https://localhost"
    meetups, alerts = (os.environ[k] == "1" for k in ("STAGING_MEETUPS", "STAGING_ALERTS"))
    assert app.config["MEETUPS_ENABLED"] == meetups and app.config["ALERTS_ENABLED"] == alerts
    with app.app_context():
        assert str(db.engine.url) == "sqlite:///:memory:"
        tables = set(inspect(db.engine).get_table_names())
        assert ("swipe_meetup" in tables) == meetups and ("swipe_alert" in tables) == alerts
        assert "demo_hold" not in tables and "demo_hold" not in app.extensions
        assert "STAGING_REVIEWER" not in app.config
        assert ("staging_replies" in app.extensions) == meetups
        assert ("demo_contact_choice" in tables) == meetups
        assert ("demo_venmo_profile" in tables) == meetups
        assert len(tables) == 5 + 3 * meetups + alerts
        user = User(name="Test", email="one@barnard.edu")
        db.session.add(SellerListing(user=user, dining_hall="Any", date="2099-01-02",
            start_time="12:00", end_time="14:00", price=5 if meetups else 0, payment_methods="Cash" if meetups else "None"))
        db.session.commit()
    c = app.test_client()
    assert c.get("/readyz").status_code == 200
    page = c.get("/", base_url=base)
    assert page.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert "Private test site" in page.text and "googletagmanager" not in page.text
    assert 'data-client_id="test-id"' in page.text and 'class="market-card"' not in page.text
    for email, status in [("other@columbia.edu", 403), ("tester@columbia.edu", 200)]:
        with patch("app.id_token.verify_oauth2_token", return_value=dict(email=email, email_verified=True, sub="id")):
            assert c.post("/api/auth/google", base_url=base, json={"id_token": "fixture"}).status_code == status
    assert 'class="market-card"' in c.get("/", base_url=base).text
    assert c.post("/api/save_user", base_url=base, json={"email":email,"name":"Test"}).status_code == 200
    for path in ("/", "/profile", "/post_listings"):
        assert "googletagmanager" not in c.get(path, base_url=base).text
    with patch("app.get_gmail_service") as gmail, patch("app.send_message_raw") as send:
        notify(email, "Test", "Dry run")
        if not meetups:
            response = c.post("/send_connection_email", base_url=base, follow_redirects=True,
                              data={"listing_type":"seller","listing_id":"1"})
            assert "No email was sent." in response.text
        else:
            data = c.get("/api/meetups", base_url=base).json
            assert "wallet" not in data and data["messages"] == []
            assert data["delivery"]["simulated"] and not data["delivery"]["email"] and not data["delivery"]["sms"]
            response = c.post("/api/meetups", base_url=base, json=dict(listing_type="seller",
                listing_id=1, date="2099-01-02", time="12:20", price=5, hall="Ferris",
                payment="Cash"))
            assert response.status_code == 200
            assert response.json["meetup"]["payment"] == "Cash" and "hold" not in response.json["meetup"]
        if alerts:
            assert c.put("/api/alerts", base_url=base, json=dict(type="seller", hall="Any",
                         date="all", payment="Any")).status_code == 200
        gmail.assert_not_called()
        send.assert_not_called()
    with patch.dict(app.config, STAGING_TESTERS=frozenset()):
        assert not c.get("/api/auth/status", base_url=base).json["authenticated"]
        assert 'class="market-card"' not in c.get("/", base_url=base).text
