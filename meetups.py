"""Opt-in, typed single-swipe reservations. No schema creation or mail on import."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from math import isfinite
import re

import pytz
from flask import Blueprint, g, jsonify, request, session
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload

from listing_forms import DINING_HALLS, PAYMENT_METHODS, local_datetime, validate_window


NY = pytz.timezone("America/New_York")
GRACE = timedelta(minutes=30)
EARLY = timedelta(minutes=15)
REPORT_WINDOW = timedelta(hours=24)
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

    def sandbox():
        return app.config.get("STAGING") is True

    def replies():
        result = app.extensions.get("staging_replies") if sandbox() else None
        if result and (result.service is delivery() or (result.simulated and not delivery())):
            return result

    def venmo():
        # Never read or mutate rehearsal profiles from a production request.
        return app.extensions.get("venmo_profile") if sandbox() else None

    def venmo_match(row):
        return sandbox() and row.price > 0 and row.payment == "Venmo"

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
        owner_issue = db.Column(db.String(16))
        requester_issue = db.Column(db.String(16))

        __table_args__ = (
            db.CheckConstraint("owner_id <> requester_id"),
            db.CheckConstraint("listing_type IN ('seller', 'buyer')"),
            db.CheckConstraint("price >= 0"),
            db.CheckConstraint("status IN ('pending','accepted','completed','declined','canceled','expired')"),
            db.CheckConstraint("owner_issue IN ('no_show','no_payment','no_swipe','advance_payment','no_exchange')"),
            db.CheckConstraint("requester_issue IN ('no_show','no_payment','no_swipe','advance_payment','no_exchange')"),
            db.CheckConstraint("(owner_issue IS NULL AND requester_issue IS NULL) OR "
                               "(price > 0 AND status = 'accepted')"),
            db.Index("swipe_meetup_reservation", "listing_type", "listing_id", unique=True,
                     postgresql_where=text(RESERVED), sqlite_where=text(RESERVED)),
            db.Index("swipe_meetup_request", "listing_type", "listing_id", "requester_id",
                     unique=True, postgresql_where=text(PENDING), sqlite_where=text(PENDING)),
        )

        @classmethod
        def reserved(cls):
            return cls.query.filter(or_(
                cls.status == "completed",
                cls.owner_issue.isnot(None), cls.requester_issue.isnot(None),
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
        def block_pair(cls, first, second):
            # Use the same rule for a profile block and a private meetup block.
            # cancel_blocked takes listing locks in order, before any meetup lock.
            if not BlockedUser.query.filter_by(blocker_uni=first, blocked_uni=second).first():
                cls.cancel_blocked(first, second)
                db.session.add(BlockedUser(blocker_uni=first, blocked_uni=second))
                db.session.commit()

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
                # The inline route read the meetup before taking either lock.
                # Refresh it in case a check-in committed while the block waited.
                rows = affected.filter_by(listing_type=kind, listing_id=key)
                for row in rows.with_for_update().populate_existing():
                    if replies():
                        replies().revoke(row)
                    if delivery():
                        delivery().cancel_for(row)
                    if not row.protected_on_block(utc_minute()):
                        row.cancel(listing)

        def cancel(self, listing):
            # Blocking hides both parties, but must not erase an unresolved report.
            if self.locked:
                return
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

        @property
        def both_here(self):
            return self.owner_arrived and self.requester_arrived

        @property
        def flagged(self):
            return self.owner_issue is not None or self.requester_issue is not None

        @property
        def locked(self):
            # Once either student checks in, the other must not be able to
            # erase their reporting window by blocking them or canceling.
            return self.flagged or (self.price > 0 and (self.owner_arrived or self.requester_arrived))

        def my_issue(self):
            return self.owner_issue if self.owner_id == g.me.id else self.requester_issue

        def can_report(self):
            # Expiry is computed on read. Only an accepted reservation, not a
            # pending proposal that timed out, is eligible for a late report.
            return (self.price > 0 and self.status == "accepted" and self.my_issue() is None
                    and self.at_utc >= g.now - REPORT_WINDOW)

        def protected_on_block(self, now):
            # No-shows are reportable from the appointment, even if neither
            # person checked in. A block must leave that window intact.
            return self.status == "accepted" and (self.locked or (self.price > 0 and self.at_utc <= now))

        def report_only(self):
            return (self.protected_on_block(g.now) and self.at_utc >= g.now - REPORT_WINDOW
                    and self.other() is not None and self.other().email.split("@")[0].lower() in (g.blocked or ()))

        def serialize(self, report_only=False):
            dt, state = self.local(), self.state()
            mine = self.owner_id == g.me.id
            active = state == "accepted" and not self.flagged and not report_only
            can_report = self.can_report()
            data = dict(
                id=self.id, listing_id=self.listing_id, listing_type=self.listing_type,
                date=dt.strftime("%Y-%m-%d"), time=dt.strftime("%H:%M"),
                at_utc=self.at_utc.isoformat() + "Z",
                was_accepted=self.status in ("accepted", "completed"),
                price=self.price, hall=self.hall, payment=self.payment, status=state,
                is_owner=mine, can_check_in=active and g.now >= self.at_utc - EARLY,
                contact_email=self.other().email if active and not sandbox() and (not self.price or self.both_here) else None,
                flagged=self.flagged, my_issue=self.my_issue(), can_report=can_report,
                can_report_no_show=can_report and g.now >= self.at_utc, report_only=report_only,
            )
            if replies() and active:
                data.update(sharing=replies().choices(self, g.me), **replies().contact(self, g.me))
                if venmo_match(self) and venmo():
                    data["venmo"] = venmo().view(self, g.me.id, data["can_check_in"])
            if not report_only:
                data.update(
                    arrived=self.owner_arrived if mine else self.requester_arrived,
                    other_arrived=self.requester_arrived if mine else self.owner_arrived,
                    completed=self.owner_completed if mine else self.requester_completed,
                    other_completed=self.requester_completed if mine else self.owner_completed,
                )
            return data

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

    def delivery():
        if sandbox() and app.config.get("STAGING_DELIVERY"):
            return app.extensions.get("test_delivery")

    def after_commit(row):
        # Delivery is best effort. Never return a failed reservation response
        # after commit, or put addresses, failure bodies or reasons in logs.
        if not delivery():
            return
        try:
            delivery().cancel_for(row)
            first, second = [u.email.split("@")[0].lower() for u in (row.owner, row.requester)]
            if is_uni_banned(first) or is_uni_banned(second) or BlockedUser.query.filter(or_(
                and_(BlockedUser.blocker_uni == first, BlockedUser.blocked_uni == second),
                and_(BlockedUser.blocker_uni == second, BlockedUser.blocked_uni == first),
            )).first():
                return
            for user in (row.owner, row.requester):
                if user.email.lower() in app.config["STAGING_TESTERS"]:
                    delivery().send(row, user, utc_minute(), exclude=getattr(g, "reply_origin", None))
        except Exception:
            app.logger.warning("Test delivery unavailable")

    @api.post("/delivery")
    def preferences():
        service = replies() or delivery()
        if not service:
            return fail("Test delivery is disabled.", 404)
        result = service.update(g.me.email.lower(), request.get_json(), utc_minute())
        if result is None:
            return fail("Check your test delivery settings.", 400)
        return jsonify(success=True, delivery=result)

    @api.post("/venmo")
    def forget_username():
        # A seller can revoke sharing even when their last match has closed.
        profile = venmo()
        if not profile:
            return fail("Payment rehearsal unavailable.", 404)
        data = request.get_json()
        if set(data) != {"username", "revision"} or data["username"] != "":
            return fail("Choose Remove username.", 400)
        if profile.change(g.me.id, "", data["revision"]) is None:
            return fail("Settings changed. Refresh your meetups.")
        db.session.commit()
        return jsonify(success=True, venmo_profile=profile.read(g.me.id))

    def deadline(row):
        # The entire minute at +30 is still inside the check-in window.
        return row.at_utc + GRACE + timedelta(minutes=1)

    @api.post("/delivery/check")
    def check_deadlines():
        # No sends on GET. Only an opted-in participant with a recent timeout
        # can collect their own missed check-in or missing confirmation notice.
        if not delivery() or request.get_json() or not delivery().preferences(g.me.email.lower()):
            return fail("Test delivery unavailable.", 403)
        now = utc_minute()
        rows = own().filter(Meetup.status == "accepted", Meetup.price > 0,
                            Meetup.at_utc >= now - GRACE - timedelta(hours=1),
                            Meetup.at_utc < now - GRACE).order_by(Meetup.id.desc()).limit(30)
        for row in rows:
            if allowed(row.other()) and any(delivery().pending(row, g.me, now, deadline(row))):
                delivery().send(row, g.me, now, deadline(row))
                break
        return jsonify(success=True)

    @api.get("")
    def inbox():
        g.now = utc_minute()
        query = own().options(selectinload(Meetup.owner), selectinload(Meetup.requester))
        # Keep every upcoming action visible. Limit the rest of the history.
        # The history cap must not hide a report action.
        active = or_(and_(Meetup.status == "pending", Meetup.at_utc >= g.now),
                     and_(Meetup.status == "accepted", or_(
                         Meetup.at_utc >= g.now - GRACE,
                         and_(Meetup.price > 0, or_(
                             Meetup.at_utc >= g.now - REPORT_WINDOW,
                             Meetup.owner_issue.isnot(None), Meetup.requester_issue.isnot(None),
                             and_(Meetup.owner_arrived, Meetup.requester_arrived),
                         )),
                     )))
        rows = query.filter(active).order_by(Meetup.at_utc, Meetup.id).all()
        rows.extend(query.filter(~active).order_by(Meetup.id.desc()).limit(30).all())
        meetups, visible = [], []
        for row in rows:
            if allowed(row.other()):
                meetups.append(row.serialize())
                visible.append(row)
            elif row.report_only():
                meetups.append(row.serialize(report_only=True))
        if sandbox():
            from demo_messages import messages_for
            extra = {}
            if venmo():
                extra["venmo_profile"] = venmo().read(g.me.id)
            if delivery() and (settings := delivery().preferences(g.me.email.lower())):
                extra["delivery"] = settings
                extra["delivery_due"] = any(
                    any(delivery().pending(row, g.me, g.now, deadline(row))) for row in visible
                )
            messages = messages_for(visible, g.me.id, g.now)
            if replies() and (settings := replies().settings(g.me.email.lower())):
                extra["delivery"] = settings
                by_id = {row.id: row for row in visible}
                messages = [replies().decorate(by_id[int(msg["id"].split("-")[0])], g.me, g.now, msg)
                            for msg in messages]
            return jsonify(success=True, meetups=meetups, **extra,
                           messages=messages)
        return jsonify(success=True, meetups=meetups)

    def lock_listing(kind, key):
        # Always take this lock BEFORE the meetup lock. Edits/deletes follow
        # the same order. Partial unique indexes are the final invariant.
        return models[kind].query.filter_by(id=key).with_for_update().populate_existing().first()

    def save(row, subject):
        db.session.flush()
        data, recipient = row.serialize(), row.other().email
        db.session.commit()
        if sandbox():
            after_commit(row)
            return jsonify(success=True, meetup=data)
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
        return perform(meeting_id, action, request.get_json())

    @api.post("/<int:meeting_id>/block")
    def block_match(meeting_id):
        if not valid_id(meeting_id) or request.get_json():
            return fail("Check the meetup.", 400)
        g.now = utc_minute()
        row = own().filter_by(id=meeting_id).first()
        if (not row or not row.other() or
                (row.state() not in ("pending", "accepted") and not row.can_report())):
            return fail("Meetup unavailable.", 404)
        other = row.other().email.split("@")[0].lower()
        if (other == g.uni or not re.fullmatch(r"[a-z0-9._+-]{1,20}", other)
                or not re.fullmatch(r"[a-z0-9._+-]{1,20}", g.uni)):
            return fail("Unable to block this match.", 400)
        Meetup.block_pair(g.uni, other)
        return jsonify(success=True)

    @api.post("/<int:meeting_id>/availability")
    def availability(meeting_id):
        """Recheck the original listing without reserving or contacting anyone."""
        if not valid_id(meeting_id) or request.get_json():
            return fail("Check the meetup.", 400)
        row = own().filter_by(id=meeting_id, requester_id=g.me.id, status="canceled").first()
        if not row or not allowed(row.owner):
            return fail("Meetup unavailable.", 404)
        kind, key = row.listing_type, row.listing_id
        listing = db.session.get(models[kind], key, populate_existing=True)
        if (not listing or not listing.is_active or listing.user_id != row.owner_id
                or not isfinite(listing.price) or listing.price < 0 or Meetup.is_reserved(kind, key)):
            return fail("That swipe is no longer available. Try another listing.")
        try:
            validate_window(listing.date, listing.start_time, listing.end_time,
                            utc_minute().replace(tzinfo=timezone.utc))
        except (TypeError, ValueError, OverflowError):
            return fail("That time has passed. Try another listing.")
        if own().filter_by(listing_type=kind, listing_id=key, requester_id=g.me.id,
                           status="pending").filter(Meetup.at_utc >= utc_minute()).first():
            return fail("You already have a pending request for this listing.")
        return jsonify(success=True, listing=dict(type=kind, id=key, price=listing.price,
                       date=listing.date, start=listing.start_time, end=listing.end_time,
                       halls=listing.dining_hall, payment=listing.payment_methods))

    def perform(meeting_id, action, data):
        if not valid_id(meeting_id):
            return fail()
        key = own().filter_by(id=meeting_id).with_entities(Meetup.listing_type, Meetup.listing_id).first()
        if not key:
            return fail("Meetup unavailable.", 404)
        listing = lock_listing(*key)
        row = own().filter_by(id=meeting_id).with_for_update().populate_existing().first()
        g.now = utc_minute()
        if not row or not listing or listing.user_id != row.owner_id:
            return fail()
        blocked = not allowed(row.other())
        if blocked and (action != "report" or not row.report_only()):
            return fail()
        state = row.state()
        owner = row.owner_id == g.me.id
        if action == "report":
            if not row.can_report():
                return fail("A report is no longer available for this meetup.")
            reason = data.get("reason")
            buyer = owner == (row.listing_type == "buyer")
            reasons = ("no_show", "no_exchange") + (("no_swipe", "advance_payment") if buyer else ("no_payment",))
            if set(data) != {"reason"} or reason not in reasons:
                return fail("Choose a listed reason for your side of the exchange.", 400)
            if reason == "no_show" and g.now < row.at_utc:
                return fail("Wait until the scheduled time to report a no-show.")
            if owner:
                row.owner_issue = reason
            else:
                row.requester_issue = reason
            listing.is_active = False
            # Testers get only a neutral status. No report details leave the inbox.
            result = row.serialize(report_only=blocked)
            db.session.commit()
            after_commit(row)
            return jsonify(success=True, meetup=result)
        if row.flagged:
            return fail("This meetup is locked because a problem was reported.")
        if action == "hide" and not data and state == "accepted" and replies():
            replies().change(row, g.me, dict(email=False, phone=False), hide=True)
            return save(row, "Contact preference updated")
        if action in ("venmo", "review", "received"):
            profile = venmo()
            if (not profile or not replies() or not venmo_match(row) or state != "accepted"
                    or row.owner_completed or row.requester_completed or profile.receipt(row)):
                return fail("This payment check is no longer available.")
            seller = profile.seller(row) == g.me.id
            if action == "venmo":
                if not seller:
                    return fail("Only the student giving the swipe can share a username.", 403)
                if not profile.share(row, replies().contact_model, data):
                    return fail("Refresh your meetup and check the Venmo username.", 400)
                # This is a private setting. No change notification or handle
                # should go to a provider, including a previously queued reply.
                result = row.serialize()
                db.session.commit()
                return jsonify(success=True, meetup=result)
            if data or not row.both_here or g.now < row.at_utc - EARLY:
                return fail("Both students must be checked in for this action.")
            if action == "review" and not seller:
                # No write, no redirect and no evidence of payment. The buyer
                # sees the terms and recipient from this fresh, locked lookup.
                return jsonify(success=True, meetup=row.serialize())
            if action != "received" or not seller:
                return fail("This action is unavailable for your side of this meetup.", 403)
            record = profile.record(row, replies().contact_model)
            record.received_at = g.now
            record.venmo_revision = None
            record.revision += 1
            return save(row, "Seller reported receiving payment")
        if action == "share" and state == "accepted" and replies():
            if not replies().change(row, g.me, data):
                return fail("Choose available contact details to share.", 400)
            return save(row, "Contact preference updated")
        if action == "cancel" and (state == "accepted" or (state == "pending" and not owner)):
            if row.locked:
                return fail("Check-in has started. Report a problem if the exchange did not happen.")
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
                if venmo_match(row) and venmo() and replies():
                    venmo().bind(row, replies().contact_model)
                db.session.flush()
                Meetup.withdraw_pending(*key)
                return save(row, "Meetup accepted")
        if state == "accepted" and action in ("arrive", "complete"):
            if g.now < row.at_utc - EARLY:
                return fail("Check in starting 15 minutes before your meetup.")
            if action == "complete" and row.price > 0 and not row.both_here:
                return fail("Both students must check in before confirming this paid swipe.")
            if action == "complete" and venmo_match(row) and (not venmo() or not venmo().receipt(row)):
                return fail("The seller needs to check their own Venmo activity and confirm receipt first.")
            field = ("owner_" if owner else "requester_") + ("arrived" if action == "arrive" else "completed")
            if getattr(row, field):
                return fail("Already confirmed.")
            setattr(row, field, True)
            if row.owner_completed and row.requester_completed:
                row.status = "completed"
                return save(row, "Swipe completed")
            return save(row, "Your match has arrived" if action == "arrive" else "Your match confirmed the swipe")
        return fail()

    def conversation(channel, command):
        g.now = utc_minute()

        def find(key):
            row = own().filter_by(id=key).first()
            return row if row and allowed(row.other()) else None

        def current():
            rows = own().filter(Meetup.status.in_(["pending", "accepted"]),
                                Meetup.at_utc >= g.now - REPORT_WINDOW).order_by(Meetup.at_utc, Meetup.id)
            return [r for r in rows if (r.state() != "expired" or r.can_report()) and allowed(r.other())]

        def hide_all():
            # Only the authenticated sender's own shares. Revoke even a pending
            # grant so a delayed confirmation or stale tab cannot bring it back.
            rows = [r for r in current() if r.state() == "accepted" and not r.flagged]
            if venmo():
                venmo().change(g.me.id, "", venmo().read(g.me.id)["revision"])
            for row in rows:
                replies().change(row, g.me, dict(email=False, phone=False), hide=True)
            db.session.commit()
            if delivery():
                for row in rows:
                    # HIDE ALL revokes contact permissions, not reminders.
                    delivery().cancel_for(row, keep_opening=True)

        return replies().handle(g.me, channel, command, g.now, find, current, perform, hide_all)

    @api.post("/reply")
    def simulate():
        # Signed provider events are the only entry point for actual delivery.
        if not replies() or not replies().simulated:
            return fail("Simulated replies are off.", 404)
        data = request.get_json()
        if (set(data) != {"channel", "command"} or data["channel"] not in ("sms", "email")
                or not isinstance(data["command"], str) or len(data["command"]) > 80):
            return fail("Check the reply.", 400)
        return jsonify(success=True, **conversation(data["channel"], data["command"]))

    def receive(address, channel, command):
        # The provider callback supplies a verified destination, never a session cookie.
        if (not app.config.get("MEETUPS_ENABLED") or not delivery() or not replies()
                or replies().simulated or address not in app.config["STAGING_TESTERS"]
                or channel not in replies().destinations):
            return
        g.me = User.query.filter(func.lower(User.email) == address).one_or_none()
        g.uni, g.blocked = address.split("@")[0], None
        if not g.me or is_uni_banned(g.uni):
            return
        g.reply_origin = (address, channel)
        outcome = conversation(channel, command)
        if command != "STOP":
            key = outcome.get("meeting_id") or outcome.get("confirmation_for")
            row = own().filter_by(id=key).first() if key else None
            if key and (not row or not allowed(row.other())):
                return
            delivery().respond(address, channel, outcome["reply"], g.now, row,
                               enrollment=command in ("START", "JOIN"), commands=outcome["commands"])

    app.extensions["meetup_receiver"] = receive

    app.register_blueprint(api)
    return Meetup
