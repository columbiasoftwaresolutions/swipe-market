"""Test credit in the single-worker, disposable staging database only.

One row per accepted paid reservation. Balances are computed over all of a
student's reservations, including blocked matches and archived history. No
mutable counters, real payment methods, transfers, callbacks or refund jobs.
"""
from decimal import Decimal

START_CENTS = 2500
METHOD = "Test hold"


def cents(price):
    amount = Decimal(str(price)) * 100
    if not amount.is_finite() or amount <= 0 or amount != amount.to_integral_value():
        raise ValueError("Choose a positive whole number of test cents.")
    return int(amount)


def consented(data, price):
    amount = data.get("authorize_cents")
    return type(amount) is int and amount == cents(price)


def buyer_id(row):
    return row.owner_id if row.listing_type == "buyer" else row.requester_id


def install(app, db, Meetup, grace):
    """Called from staging.py only, before creating the private test tables."""
    if not app.config.get("STAGING") or str(db.engine.url) != "sqlite:///:memory:":
        raise RuntimeError("Test credits require disposable staging storage.")

    class DemoHold(db.Model):
        __tablename__ = "demo_hold"
        meetup_id = db.Column(db.Integer, db.ForeignKey("swipe_meetup.id"), primary_key=True)
        amount_cents = db.Column(db.BigInteger, nullable=False)
        decision = db.Column(db.String(7))
        reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
        meetup = db.relationship(Meetup, backref=db.backref("test_hold", uselist=False))
        __table_args__ = (
            db.CheckConstraint("amount_cents > 0"),
            db.CheckConstraint("decision IN ('refund','release')"),
            db.CheckConstraint("(decision IS NULL) = (reviewer_id IS NULL)"),
        )

        @staticmethod
        def describe(row, now):
            if not row.price:
                return None
            hold = row.test_hold
            amount = hold.amount_cents if hold else cents(row.price)

            def result(state, reason=None):
                return dict(state=state, amount_cents=amount, reason=reason)

            if hold is None:
                if row.status in ("accepted", "completed"):
                    raise RuntimeError("Missing test reservation")
                return result("pending" if row.status == "pending" and now <= row.at_utc else "void")
            if hold.decision:
                return result("released" if hold.decision == "release" else "refunded", "review")
            if row.status == "canceled":
                return result("refunded", "canceled")
            if row.flagged:
                return result("disputed", "reported")
            if row.status == "completed" and row.both_here and row.owner_completed and row.requester_completed:
                return result("released")
            # Missing confirmation after both check-ins could mean a swipe
            # was consumed. Never resolve this from silence or a single claim.
            if now > row.at_utc + grace:
                return result("disputed", "unconfirmed") if row.both_here else result("refunded", "no_show")
            return result("held")

        @classmethod
        def wallet(cls, user_id, now):
            held = paid = earned = 0
            rows = Meetup.query.join(cls).filter(db.or_(
                Meetup.owner_id == user_id, Meetup.requester_id == user_id
            )).options(db.joinedload(Meetup.test_hold))
            for row in rows:
                hold = cls.describe(row, now)
                cost = hold["amount_cents"]
                if buyer_id(row) == user_id:
                    if hold["state"] in ("held", "disputed"):
                        held += cost
                    elif hold["state"] == "released":
                        paid += cost
                elif hold["state"] == "released":
                    earned += cost
            return dict(available_cents=START_CENTS + earned - paid - held,
                        held_cents=held, earned_cents=earned)

        @classmethod
        def reserve(cls, row, now):
            amount = cents(row.price)
            if cls.wallet(buyer_id(row), now)["available_cents"] < amount:
                return False
            db.session.add(cls(meetup=row, amount_cents=amount))
            return True

    app.extensions["demo_hold"] = DemoHold
    return DemoHold
