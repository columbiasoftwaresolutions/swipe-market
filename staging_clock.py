"""Best-effort deadline notices for a single, disposable staging process."""
from datetime import timedelta
from threading import RLock, Thread
from time import sleep

from flask import request
from sqlalchemy import and_, or_
from sqlalchemy.orm import joinedload

import meetups


def install_clock(app, db, Meetup, BlockedUser, is_uni_banned, delivery, *, start=True):
    """Return one polling pass for tests. The clock never modifies a meetup."""
    def enabled():
        return (app.config.get("STAGING") is True and app.config.get("MEETUPS_ENABLED") is True
                and app.config.get("STAGING_DELIVERY") is True and delivery is not None
                and app.extensions.get("test_delivery") is delivery)

    if not enabled():
        return
    if "staging_clock" in app.extensions:
        return app.extensions["staging_clock"]

    def require_memory():
        if str(db.engine.url) != "sqlite:///:memory:" or not app.extensions.get("staging_replies"):
            raise RuntimeError("The test clock requires in-memory staging with meetup replies.")

    with app.app_context():
        require_memory()

    # Flask-SQLAlchemy shares one SQLite connection between these threads.
    # Release it only after the request's transaction and session have ended.
    lock = RLock()

    @app.before_request
    def lock_staging():
        lock.acquire()
        request.environ["staging.clock.lock"] = True

    @app.teardown_request
    def unlock_staging(_error):
        if request.environ.pop("staging.clock.lock", False):
            try:
                db.session.remove()
            finally:
                lock.release()

    def tick():
        with lock, app.app_context():
            if not enabled():
                return
            require_memory()
            now = meetups.utc_minute()
            # The minute at +30 still permits confirmation. The next 60
            # minutes are shared with the inbox's catch-up window.
            cutoff = now - meetups.GRACE - timedelta(minutes=1)
            opening = now + meetups.EARLY
            rows = (Meetup.query.options(joinedload(Meetup.owner), joinedload(Meetup.requester))
                    .filter(Meetup.status == "accepted", Meetup.price > 0,
                            or_(and_(Meetup.at_utc <= cutoff, Meetup.at_utc > cutoff - timedelta(hours=1)),
                                and_(Meetup.at_utc <= opening, Meetup.at_utc > opening - timedelta(minutes=5))),
                            Meetup.owner_issue.is_(None), Meetup.requester_issue.is_(None)).all())
            if not rows:
                return
            blocked = {(b.blocker_uni, b.blocked_uni) for b in BlockedUser.query}
            testers = app.config["STAGING_TESTERS"]
            for row in rows:
                participants = (row.owner, row.requester)
                if not all(u and u.email.lower() in testers for u in participants):
                    continue
                a, b = (u.email.split("@")[0].lower() for u in participants)
                if (a == b or is_uni_banned(a) or is_uni_banned(b)
                        or (a, b) in blocked or (b, a) in blocked):
                    continue
                if row.owner_completed and row.requester_completed:
                    continue
                if row.at_utc > cutoff:
                    delivery.open_checkin(row, now)
                    continue
                deadline = row.at_utc + meetups.GRACE + timedelta(minutes=1)
                for user in participants:
                    # Delivery rechecks consent, deduplicates against inbox
                    # checks and enqueues provider work outside the DB thread.
                    delivery.send(row, user, now, deadline=deadline)

    def run():
        while enabled() and not app.testing:
            sleep(30)
            if app.testing:
                return
            try:
                tick()
            except Exception:
                # Never log the query, recipient or message.
                app.logger.warning("Staging deadline check unavailable")

    app.extensions["staging_clock"] = tick
    if start and not app.testing:
        Thread(target=run, name="staging-deadlines", daemon=True).start()
    return tick
