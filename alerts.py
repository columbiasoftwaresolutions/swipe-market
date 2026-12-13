"""One-shot email watches. Registration never creates tables or dispatches mail."""
from datetime import datetime, timedelta, timezone
from math import isfinite

import click
from flask import jsonify, request, session
from sqlalchemy import func, or_
from sqlalchemy.orm import joinedload

from listing_forms import DINING_HALLS, NEW_YORK, PAYMENT_METHODS, validate_window


def utc_now():
    # UTC without timezone matches the timestamp columns in scripts/alerts.sql.
    return datetime.now(timezone.utc).replace(tzinfo=None)


def local_now(stamp):
    return stamp.replace(tzinfo=timezone.utc).astimezone(NEW_YORK)


def matches(alert, listing, now):
    try:
        validate_window(listing.date, listing.start_time, listing.end_time, now)
        if not isfinite(listing.price) or listing.price < 0:
            return False
    except (ValueError, TypeError, OverflowError):
        return False
    if alert.day and listing.date != alert.day:
        return False
    if alert.available_now and (listing.date != now.date().isoformat()
                                or listing.start_time > now.strftime("%H:%M")):
        return False
    halls = {value.strip() for value in listing.dining_hall.split(",")}
    if alert.hall != "Any" and "Any" not in halls and alert.hall not in halls:
        return False
    if alert.payment == "Free":
        return listing.price == 0
    methods = {value.strip() for value in listing.payment_methods.split(",")}
    return alert.payment == "Any" or listing.price == 0 or "Any" in methods or alert.payment in methods


def register_alerts(app, db, User, SellerListing, BuyerListing, BlockedUser,
                    is_authenticated_session, is_uni_banned, Meetup, notify=None):
    models = {"seller": SellerListing, "buyer": BuyerListing}

    class ListingAlert(db.Model):
        __tablename__ = "swipe_alert"
        user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True,
                            autoincrement=False)
        listing_type = db.Column(db.String(6), nullable=False)
        after_id = db.Column(db.Integer, nullable=False)
        hall = db.Column(db.String(50), nullable=False)
        payment = db.Column(db.String(30), nullable=False)
        day = db.Column(db.String(10))
        available_now = db.Column(db.Boolean, nullable=False)
        expires_at = db.Column(db.DateTime, nullable=False)
        __table_args__ = (db.CheckConstraint("listing_type IN ('seller','buyer')"),)

        def public(self):
            return dict(type=self.listing_type, hall=self.hall, payment=self.payment,
                        day=self.day, available_now=self.available_now,
                        expires_at=self.expires_at.isoformat() + "Z")

    def uni(user):
        return user.email.split("@", 1)[0].lower()

    @app.route("/api/alerts", methods=["GET", "PUT", "DELETE"])
    def listing_alert():
        if not app.config.get("ALERTS_ENABLED"):
            return jsonify(error="Alerts are unavailable."), 404
        if not is_authenticated_session():
            return jsonify(error="Sign in to manage alerts."), 401
        query = User.query.filter_by(email=session["user_email"])
        if request.method in ("PUT", "DELETE"):
            if request.headers.get("Sec-Fetch-Site") == "cross-site" or not request.is_json:
                return jsonify(error="Invalid alert request."), 400
            # Serialize replacements even if this is the user's first alert.
            query = query.with_for_update()
        me = query.first()
        if not me or is_uni_banned(uni(me)):
            return jsonify(error="This account cannot create alerts."), 403
        now = utc_now()
        rows = ListingAlert.query.filter_by(user_id=me.id)
        if request.method in ("GET", "HEAD"):
            alert = rows.filter(ListingAlert.expires_at > now).first()
            return jsonify(alert=alert.public() if alert else None)
        if request.method == "DELETE":
            rows.delete(synchronize_session=False)
            db.session.commit()
            return jsonify(alert=None)

        data = request.get_json(silent=True)
        if (not isinstance(data, dict) or data.get("type") not in ("buyer", "seller")
                or data.get("hall") not in DINING_HALLS
                or data.get("payment") not in (*PAYMENT_METHODS, "Free")
                or data.get("date") not in ("all", "now", "today", "tomorrow")):
            return jsonify(error="Choose filters from the listing page."), 400

        model = models[data["type"]]
        alert = rows.with_for_update().first() or ListingAlert(user_id=me.id)
        # Each listing table has an independent sequence. Ignore edits and older posts.
        alert.after_id = db.session.query(func.max(model.id)).scalar() or 0
        alert.listing_type = data["type"]
        alert.hall, alert.payment = data["hall"], data["payment"]
        alert.available_now = data["date"] == "now"
        today = local_now(now).date()
        day = {"today": today, "tomorrow": today + timedelta(days=1)}.get(data["date"])
        alert.day = day.isoformat() if day else None
        alert.expires_at = now + timedelta(hours=24)
        if day == today:
            midnight = NEW_YORK.localize(datetime.combine(today + timedelta(days=1), datetime.min.time()))
            alert.expires_at = min(alert.expires_at, midnight.astimezone(timezone.utc).replace(tzinfo=None))
        db.session.add(alert)
        response = alert.public()
        db.session.commit()
        return jsonify(alert=response)

    def find_match(alert, me, now):
        my_uni = uni(me)
        blocks = BlockedUser.query.filter(or_(
            BlockedUser.blocker_uni == my_uni, BlockedUser.blocked_uni == my_uni))
        excluded = {my_uni}
        for block in blocks:
            excluded.update((block.blocker_uni, block.blocked_uni))
        model = models[alert.listing_type]
        candidates = model.query.options(joinedload(model.user)).filter(
            model.id > alert.after_id, model.is_active.is_(True), model.user_id != me.id,
            model.date >= now.date().isoformat()).order_by(model.id)
        for item in candidates:
            if item.price and not app.config.get("MEETUPS_ENABLED"):
                continue
            if not item.user or uni(item.user) in excluded or is_uni_banned(uni(item.user)):
                continue
            if not matches(alert, item, now):
                continue
            if app.config.get("MEETUPS_ENABLED") and Meetup.is_reserved(alert.listing_type, item.id):
                continue
            return item
        return None

    def claim(user_id):
        # Other workers skip this row. Commit before contacting the provider so
        # uncertain delivery never causes an automatic duplicate email.
        alert = ListingAlert.query.filter_by(user_id=user_id).with_for_update(skip_locked=True).first()
        if not alert:
            return None
        now = utc_now()
        me = db.session.get(User, user_id)
        if not me or is_uni_banned(uni(me)) or alert.expires_at <= now:
            db.session.delete(alert)
            return None
        listing = find_match(alert, me, local_now(now))
        if not listing:
            return None
        kind = "offer" if alert.listing_type == "seller" else "request"
        price = "Free" if listing.price == 0 else f"${listing.price:.2f}"
        body = (
            f"A new {kind} matches your Swipe Market alert. {price} on {listing.date}, "
            f"{listing.start_time}–{listing.end_time} Eastern.\n"
            f"https://swipemarketcu.com/?type={alert.listing_type}#listing-{alert.listing_type}-{listing.id}\n\n"
            "Availability can change. This one-time alert has ended."
        )
        db.session.delete(alert)
        return me.email, "New Swipe Market match", body

    @app.cli.command("send-alerts")
    def send_alerts():
        """Run once per minute with ALERTS_ENABLED and a configured notification sender."""
        sender = app.config.get("ALERT_NOTIFY", notify)
        if not app.config.get("ALERTS_ENABLED") or not callable(sender):
            raise click.ClickException("Alerts or their email sender are disabled.")
        subscribers = db.session.scalars(db.select(ListingAlert.user_id)).all()
        sent = failures = 0
        for user_id in subscribers:
            message = claim(user_id)
            db.session.commit()
            if message:
                try:
                    sender(*message)
                    sent += 1
                except Exception:
                    failures += 1
        click.echo(f"Sent {sent} alerts.")
        if failures:
            raise click.ClickException(f"{failures} alerts could not be confirmed. No automatic retries.")

    return ListingAlert
