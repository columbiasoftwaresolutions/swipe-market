"""Single-worker staging site. Test records never leave an in-memory database."""
import os
import secrets
import sys

# Importing the real app first would bind SQLAlchemy to the wrong database.
if "app" in sys.modules or "gmail" in sys.modules or any(os.environ.get(k) for k in (
    "DATABASE_URL", "GMAIL_REFRESH_TOKEN", "GOOGLE_CLIENT_SECRET", "SECRET_KEY",
)):
    raise RuntimeError("Use a clean staging process without database, mail or production secrets.")
testers = frozenset(x.strip().lower() for x in os.getenv("STAGING_TESTERS", "").split(",") if x.strip())
client_id = os.getenv("STAGING_GOOGLE_CLIENT_ID", "").strip()
if not testers or not client_id:
    raise RuntimeError("Set STAGING_TESTERS and STAGING_GOOGLE_CLIENT_ID for the test site.")

os.environ.update(
    DATABASE_URL="sqlite:///:memory:", SECRET_KEY=secrets.token_urlsafe(48),
    GOOGLE_CLIENT_ID=client_id, GOOGLE_CLIENT_SECRET="disabled", GMAIL_REFRESH_TOKEN="disabled",
    MEETUPS_ENABLED="1" if os.getenv("STAGING_MEETUPS") == "1" else "0",
    ALERTS_ENABLED="1" if os.getenv("STAGING_ALERTS") == "1" else "0",
)

from app import (app, db, validate_email_domain, check_tables, User, SellerListing,
                 BuyerListing, ContactRecord, BlockedUser, Meetup, ListingAlert)

if not all(validate_email_domain(address) for address in testers):
    raise RuntimeError("Staging testers must have university email addresses.")
app.config.update(STAGING=True, STAGING_TESTERS=testers, SESSION_COOKIE_NAME="swipe_test_session")

with app.app_context():
    if str(db.engine.url) != "sqlite:///:memory:":
        raise RuntimeError("Refusing to initialize a persistent database.")
    models = [User, SellerListing, BuyerListing, ContactRecord, BlockedUser]
    if app.config["MEETUPS_ENABLED"]:
        models.append(Meetup)
    if app.config["ALERTS_ENABLED"]:
        models.append(ListingAlert)
    db.metadata.create_all(db.engine, tables=[model.__table__ for model in models])
    check_tables()
