"""Opt-in, typed single-swipe reservations. No schema creation or mail on import."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from math import isfinite

import pytz
from flask import Blueprint, g, jsonify, request, session
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload

from listing_forms import DINING_HALLS, PAYMENT_METHODS, local_datetime, validate_window


NY = pytz.timezone("America/New_York")
GRACE = timedelta(minutes=30)
EARLY = timedelta(minutes=15)
RESERVED = "status IN ('accepted', 'completed')"
PENDING = "status = 'pending'"


def utc_minute():
    # The persisted timestamp is UTC, without a database-specific timezone.
    return datetime.now(timezone.utc).replace(tzinfo=None, second=0, microsecond=0)


def valid_id(value):
    return type(value) is int and 0 < value <= 2147483647


def matches(listing, hall, payment, date, clock, price):
    try:
        validate_window(listing.date, listing.start_time, listing.end_time,
                        g.now.replace(tzinfo=timezone.utc))
    except (TypeError, ValueError, OverflowError):
        return False
    halls = listing.dining_hall.split(", ")
    methods = listing.payment_methods.split(", ")
    return (
        date == listing.date and listing.start_time <= clock < listing.end_time
        and hall in DINING_HALLS and hall != "Any" and ("Any" in halls or hall in halls)
        and type(price) in (int, float) and price == listing.price and isfinite(price)
        and price >= 0
        and (payment == "None" if price == 0 else (
            payment in PAYMENT_METHODS and payment != "Any"
            and ("Any" in methods or payment in methods)
        ))
    )


def register_meetups(app, db, User, SellerListing, BuyerListing, BlockedUser,
                     is_authenticated_session, is_uni_banned, notify=None):
    api = Blueprint("meetups", __name__, url_prefix="/api/meetups")
    models = {"seller": SellerListing, "buyer": BuyerListing}

    class Meetup(db.Model):
        __tablename__ = "swipe_meetup"
        id = db.Column(db.Integer, primary_key=True)
        listing_type = db.Column(db.String(6), nullable=False)
        listing_id = db.Column(db.Integer, nullable=False)
        owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        requester_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
        owner = db.relationship(User, foreign_keys=[owner_id])
        requester = db.relationship(User, foreign_keys=[requester_id])
        at_utc = db.Column(db.DateTime, nullable=False)
        hall = db.Column(db.String(50), nullable=False)
        payment = db.Column(db.String(30), nullable=False)
        price = db.Column(db.Float, nullable=False)
        status = db.Column(db.String(10), nullable=False, default="pending")
        owner_arrived = db.Column(db.Boolean, nullable=False, default=False)
        requester_arrived = db.Column(db.Boolean, nullable=False, default=False)
        owner_completed = db.Column(db.Boolean, nullable=False, default=False)
        requester_completed = db.Column(db.Boolean, nullable=False, default=False)

        __table_args__ = (
            db.CheckConstraint("owner_id <> requester_id"),
            db.CheckConstraint("listing_type IN ('seller', 'buyer')"),
            db.CheckConstraint("price >= 0"),
            db.CheckConstraint("status IN ('pending','accepted','completed','declined','canceled','expired')"),
            db.Index("swipe_meetup_reservation", "listing_type", "listing_id", unique=True,
                     postgresql_where=text(RESERVED), sqlite_where=text(RESERVED)),
            db.Index("swipe_meetup_request", "listing_type", "listing_id", "requester_id",
                     unique=True, postgresql_where=text(PENDING), sqlite_where=text(PENDING)),
        )

        @classmethod
        def reserved(cls):
            return cls.query.filter(or_(
                cls.status == "completed",
                and_(cls.status == "accepted", cls.at_utc >= utc_minute() - GRACE),
            ))

        @classmethod
        def reserved_keys(cls):
            return set(cls.reserved().with_entities(cls.listing_type, cls.listing_id).all())

        @classmethod
        def is_reserved(cls, kind, key):
            return cls.reserved().filter_by(listing_type=kind, listing_id=key).first() is not None

        @classmethod
        def completed_counts(cls):
            totals = Counter()
            for field in (cls.owner_id, cls.requester_id):
                totals.update(dict(db.session.query(field, func.count(cls.id))
                                   .filter(cls.status == "completed").group_by(field).all()))
            return dict(totals)

        @classmethod
        def withdraw_pending(cls, kind, key):
            cls.query.filter_by(listing_type=kind, listing_id=key, status="pending").update(
                {"status": "canceled"}, synchronize_session=False)

        @classmethod
        def cancel_blocked(cls, first, second):
            def user_ids(uni):
                return select(User.id).where(func.lower(User.email).startswith(
                    uni.lower() + "@", autoescape=True))
            a, b = user_ids(first), user_ids(second)
            affected = cls.query.filter(cls.status.in_(["pending", "accepted"]), or_(
                and_(cls.owner_id.in_(a), cls.requester_id.in_(b)),
                and_(cls.owner_id.in_(b), cls.requester_id.in_(a)),
            ))
            keys = affected.with_entities(cls.listing_type, cls.listing_id).distinct().all()
            for kind, key in sorted(keys):
                listing = lock_listing(kind, key)
                for row in affected.filter_by(listing_type=kind, listing_id=key).with_for_update():
                    row.cancel(listing)

        def cancel(self, listing):
            # Only restore a reservation that has not been consumed. On rollback
            # to the original app, closed/reserved listings remain safely hidden.
            now = utc_minute()
            if (self.status == "accepted" and self.at_utc >= now - GRACE and listing
                    and listing.user_id == self.owner_id and not self.owner_completed
                    and not self.requester_completed):
                try:
                    end = local_datetime(listing.date, listing.end_time)
                    if end > now.replace(tzinfo=timezone.utc):
                        listing.is_active = True
                except (OverflowError, ValueError):
                    pass  # Malformed legacy times cannot safely be reopened.
            self.status = "canceled"

        def local(self):
            return self.at_utc.replace(tzinfo=timezone.utc).astimezone(NY)

        def state(self):
            if self.status == "pending" and self.at_utc < g.now:
                return "expired"
            if self.status == "accepted" and self.at_utc < g.now - GRACE:
                return "expired"
            return self.status

        def other(self):
            return self.requester if self.owner_id == g.me.id else self.owner

        def serialize(self):
            dt, state = self.local(), self.state()
            mine = self.owner_id == g.me.id
            return dict(
                id=self.id, listing_id=self.listing_id, listing_type=self.listing_type,
                date=dt.strftime("%Y-%m-%d"), time=dt.strftime("%H:%M"),
                price=self.price, hall=self.hall, payment=self.payment, status=state,
                is_owner=mine, can_check_in=state == "accepted" and g.now >= self.at_utc - EARLY,
                arrived=self.owner_arrived if mine else self.requester_arrived,
                other_arrived=self.requester_arrived if mine else self.owner_arrived,
                completed=self.owner_completed if mine else self.requester_completed,
                other_completed=self.requester_completed if mine else self.owner_completed,
                contact_email=self.other().email if state == "accepted" else None,
            )

    def fail(message="This meetup is no longer available.", code=409):
        db.session.rollback()
        return jsonify(error=message, success=False), code

    @api.errorhandler(SQLAlchemyError)
    def database_error(error):
        if isinstance(error, IntegrityError):
            return fail("This request changed. Refresh and try again.")
        app.logger.warning("Meetups unavailable: %s", type(error).__name__)
        return fail("Meetups temporarily unavailable. Refresh and try again.", 503)

    @api.before_request
    def guard():
        if not app.config.get("MEETUPS_ENABLED"):
            return fail("Meetups are unavailable.", 404)
        if not is_authenticated_session():
            return fail("Sign in to manage meetups.", 401)
        if request.method == "POST":
            if not request.is_json or not isinstance(request.get_json(silent=True), dict):
                return fail("A JSON object is required.", 400)
        g.me = User.query.filter_by(email=session["user_email"]).first()
        if not g.me:
            return fail("Complete your profile before requesting a meetup.", 403)
        g.uni = g.me.email.split("@")[0].lower()
        if is_uni_banned(g.uni):
            return fail("Meetups unavailable.", 403)
        g.blocked = None

    def allowed(other):
        if other is None:
            return False
        # Read block status after acquiring the listing lock on writes.
        if g.blocked is None:
            blocks = BlockedUser.query.filter(or_(
                BlockedUser.blocker_uni == g.uni, BlockedUser.blocked_uni == g.uni))
            g.blocked = {b.blocked_uni if b.blocker_uni == g.uni else b.blocker_uni for b in blocks}
        uni = other.email.split("@")[0].lower()
        return uni != g.uni and uni not in g.blocked and not is_uni_banned(uni)

    def own():
        return Meetup.query.filter(or_(Meetup.owner_id == g.me.id, Meetup.requester_id == g.me.id))

    @api.get("")
    def inbox():
        g.now = utc_minute()
        query = own().options(selectinload(Meetup.owner), selectinload(Meetup.requester))
        # Keep every upcoming action visible. Limit the rest of the history.
        active = or_(and_(Meetup.status == "pending", Meetup.at_utc >= g.now),
                     and_(Meetup.status == "accepted", Meetup.at_utc >= g.now - GRACE))
        rows = query.filter(active).order_by(Meetup.at_utc, Meetup.id).all()
        rows.extend(query.filter(~active).order_by(Meetup.id.desc()).limit(30).all())
        return jsonify(success=True, meetups=[r.serialize() for r in rows if allowed(r.other())])

    def lock_listing(kind, key):
        # Always take this lock BEFORE the meetup lock. Edits/deletes follow
        # the same order. Partial unique indexes are the final invariant.
        return models[kind].query.filter_by(id=key).with_for_update().populate_existing().first()

    def save(row, subject):
        db.session.flush()
        data, recipient = row.serialize(), row.other().email
        db.session.commit()
        # Delivery failure never rolls back a reservation or invites a retry
        # of a successful action. No contact details go into the notification.
        callback = app.config.get("MEETUP_NOTIFY", notify)
        sent = False
        if callback:
            body = (f"{subject}. {data['hall']} entrance on {data['date']} "
                    f"at {data['time']} ET. Open Swipe Market to see details.")
            try:
                sent = callback(recipient, "[Swipe Market] " + subject, body) is not False
            except Exception:
                app.logger.warning("Meetup notification failed")
        return jsonify(success=True, meetup=data, notification_sent=sent)

    @api.post("")
    def propose():
        args = request.get_json()
        kind, key = args.get("listing_type"), args.get("listing_id")
        date, clock = args.get("date"), args.get("time")
        hall, payment, price = args.get("hall"), args.get("payment"), args.get("price")
        if not (valid_id(key) and all(isinstance(v, str) for v in (kind, date, clock, hall, payment))
                and kind in models):
            return fail("Invalid request details.", 400)
        try:
            at = local_datetime(date, clock).astimezone(timezone.utc).replace(tzinfo=None)
        except (ValueError, OverflowError):
            return fail("Choose a valid New York time.", 400)
        listing = lock_listing(kind, key)
        g.now = utc_minute()
        if not listing or not listing.is_active or not allowed(listing.user) or at < g.now:
            return fail()
        if not matches(listing, hall, payment, date, clock, price):
            return fail("Check the hall, time, price and payment against this listing.", 400)
        if Meetup.is_reserved(kind, key):
            return fail()
        # Clear stale partial-index entries only on a new write to this key.
        rows = Meetup.query.filter_by(listing_type=kind, listing_id=key)
        rows.filter(or_(and_(Meetup.status == "pending", Meetup.at_utc < g.now),
                        and_(Meetup.status == "accepted", Meetup.at_utc < g.now - GRACE))).update(
            {"status": "expired"}, synchronize_session=False)
        if rows.filter_by(requester_id=g.me.id, status="pending").first():
            return fail("You already have a request for this listing.")
        row = Meetup(listing_type=kind, listing_id=key, requester_id=g.me.id, owner_id=listing.user_id,
                     price=listing.price, at_utc=at, hall=hall, payment=payment)
        db.session.add(row)
        return save(row, "New meetup request")

    @api.post("/<int:meeting_id>/<action>")
    def act(meeting_id, action):
        if not valid_id(meeting_id):
            return fail()
        key = own().filter_by(id=meeting_id).with_entities(Meetup.listing_type, Meetup.listing_id).first()
        if not key:
            return fail("Meetup unavailable.", 404)
        listing = lock_listing(*key)
        row = own().filter_by(id=meeting_id).with_for_update().populate_existing().first()
        g.now = utc_minute()
        if not row or not listing or listing.user_id != row.owner_id or not allowed(row.other()):
            return fail()
        state = row.state()
        owner = row.owner_id == g.me.id
        if action == "cancel" and (state == "accepted" or (state == "pending" and not owner)):
            row.cancel(listing)
            return save(row, "Meetup canceled")
        if state == "pending" and owner:
            if action == "pass":
                row.status = "declined"
                return save(row, "Meetup declined")
            if action == "accept":
                dt = row.local()
                if not listing.is_active or Meetup.is_reserved(*key) or not matches(
                    listing, row.hall, row.payment, dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M"), row.price
                ):
                    return fail()
                listing.is_active = False
                row.status = "accepted"
                db.session.flush()
                Meetup.withdraw_pending(*key)
                return save(row, "Meetup accepted")
        if state == "accepted" and action in ("arrive", "complete"):
            if g.now < row.at_utc - EARLY:
                return fail("Check in starting 15 minutes before your meetup.")
            field = ("owner_" if owner else "requester_") + ("arrived" if action == "arrive" else "completed")
            if getattr(row, field):
                return fail("Already confirmed.")
            setattr(row, field, True)
            if row.owner_completed and row.requester_completed:
                row.status = "completed"
                return save(row, "Swipe completed")
            return save(row, "Your match has arrived" if action == "arrive" else "Your match confirmed the swipe")
        return fail()

    app.register_blueprint(api)
    return Meetup
