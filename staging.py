"""Single-worker staging site. Test records reset when the process stops."""
import os
import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from flask import abort, render_template, session
from sqlalchemy import or_
from sqlalchemy.orm import selectinload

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
                 BuyerListing, ContactRecord, BlockedUser, Meetup, ListingAlert, is_uni_banned,
                 is_authenticated_session)
from staging_clock import install_clock
from staging_replies import Replies, install_contacts
from reply_hooks import register_hooks
from staging_delivery import Delivery
from staging_transport import configured_transport
from staging_venmo import install_preferences

if not all(validate_email_domain(address) for address in testers):
    raise RuntimeError("Staging testers must have university email addresses.")
app.config.update(STAGING=True, STAGING_TESTERS=testers, SESSION_COOKIE_NAME="swipe_test_session")
reviewer = os.getenv("STAGING_REPORT_REVIEWER", "").strip().lower()
if reviewer:
    if reviewer not in testers or not app.config["MEETUPS_ENABLED"]:
        raise RuntimeError("A report reviewer must be an invited meetup tester.")
    app.config["STAGING_REPORT_REVIEWER"] = reviewer

with app.app_context():
    if str(db.engine.url) != "sqlite:///:memory:":
        raise RuntimeError("Refusing to initialize a persistent database.")
    models = [User, SellerListing, BuyerListing, ContactRecord, BlockedUser]
    if app.config["MEETUPS_ENABLED"]:
        contact = install_contacts(db, Meetup)
        profile = app.extensions["venmo_profile"] = install_preferences(db, User)
        models.extend([Meetup, contact, profile])
        destinations = {}
        transport = configured_transport(os.environ, testers)
        if transport:
            app.extensions["test_delivery"] = Delivery(transport, ThreadPoolExecutor(max_workers=2))
            app.config["STAGING_DELIVERY"] = True
            channels = register_hooks(app, os.environ, transport, app.extensions["meetup_receiver"])
            if "email" in channels:
                transport.reply_to = destinations["email"] = os.environ["STAGING_REPLY_EMAIL"].lower()
            if "sms" in channels:
                destinations["sms"] = os.environ["STAGING_SMS_FROM"]
        app.extensions["staging_replies"] = Replies(app.extensions.get("test_delivery"), testers, contact, destinations)
    if app.config["ALERTS_ENABLED"]:
        models.append(ListingAlert)
    db.metadata.create_all(db.engine, tables=[model.__table__ for model in models])
    check_tables()

if app.config.get("STAGING_DELIVERY"):
    install_clock(app, db, Meetup, BlockedUser, is_uni_banned, app.extensions["test_delivery"])


@app.get("/staging/reports")
def reports():
    """Read-only, role-labelled rehearsal for flagged paid exchanges only."""
    if (app.config.get("STAGING") is not True or not app.config.get("MEETUPS_ENABLED")
            or not is_authenticated_session() or not app.config.get("STAGING_REPORT_REVIEWER")
            or session["user_email"].lower() != app.config["STAGING_REPORT_REVIEWER"]
            or str(db.engine.url) != "sqlite:///:memory:"):
        abort(404)
    me = User.query.filter(db.func.lower(User.email) == session["user_email"].lower()).one_or_none()
    if not me:
        abort(404)
    # A reviewer cannot see the other student's report about their own exchange.
    rows = (Meetup.query.options(selectinload(Meetup.contact_choice))
            .filter(Meetup.price > 0, Meetup.owner_id != me.id, Meetup.requester_id != me.id,
                    or_(Meetup.owner_issue.isnot(None), Meetup.requester_issue.isnot(None)))
            .order_by(Meetup.at_utc.desc(), Meetup.id.desc()))
    reasons = {"no_show": "No-show", "no_swipe": "Paid without entry",
               "no_payment": "Entry without payment", "advance_payment": "Asked to pay in advance",
               "no_exchange": "Exchange could not be completed"}
    cases = []
    for row in rows:
        sides = []
        for label, owner in (("Buyer", row.listing_type == "buyer"), ("Seller", row.listing_type == "seller")):
            sides.append(dict(role=label, issue=reasons.get(row.owner_issue if owner else row.requester_issue),
                              arrived=row.owner_arrived if owner else row.requester_arrived,
                              confirmed=row.owner_completed if owner else row.requester_completed))
        cases.append(dict(id=row.id, time=row.local().strftime("%b %d, %Y at %I:%M %p ET"),
                          amount=f"${row.price:.2f}", method=row.payment, sides=sides,
                          received=app.extensions["venmo_profile"].receipt(row)))
    return render_template("staging-reports.html", cases=cases)
