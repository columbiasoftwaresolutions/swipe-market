"""Exercise the staging clock with synthetic rows and no provider or live thread."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
FIRST, SECOND = "seller@columbia.edu", "buyer@barnard.edu"
AT = datetime(2035, 1, 2, 17)


class ClockTests(unittest.TestCase):
    def test_reminder_worker_observes_original_cutoff_including_queue_time(self):
        from types import SimpleNamespace
        from staging_delivery import Delivery
        user = SimpleNamespace(email=FIRST, id=1)
        row = SimpleNamespace(id=2, status="accepted", price=7, at_utc=AT + timedelta(minutes=15),
                              flagged=False, owner_completed=False, requester_completed=False)
        for kind, start, minutes in (("opening", AT, 5), ("deadline", AT + timedelta(minutes=46), 60)):
            for offset in (0, 1):
                with self.subTest(kind=kind, offset=offset):
                    worker, transport = Mock(), Mock()
                    transport.available.return_value = {"sms_available": True, "email_available": False}
                    service = Delivery(transport, worker)
                    service.subscriptions[FIRST] = {"sms": AT - timedelta(hours=1)}
                    queued = start + timedelta(minutes=minutes - 1)
                    notice = dict(id="2-update", subject="Test", email="Test", sms="Test")
                    with patch("staging_delivery.messages_for", return_value=[notice]):
                        service.send(row, user, queued, **{kind: start})
                    worker.submit.assert_called_once()
                    dispatch, *args = worker.submit.call_args.args
                    with patch("meetups.utc_minute", return_value=queued + timedelta(minutes=offset)):
                        dispatch(*args)
                    self.assertEqual(transport.send.call_count, 1 - offset)

    def test_deadlines_in_clean_staging_process(self):
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(ROOT / "tests"),
                   STAGING_TESTERS=f"{FIRST},{SECOND}", STAGING_GOOGLE_CLIENT_ID="fixture",
                   STAGING_MEETUPS="1")
        result = subprocess.run([sys.executable, "-c", "from test_staging_clock import exercise; exercise()"],
                                cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


def exercise():
    from staging import app, db, User, Meetup, BlockedUser
    from app import is_uni_banned
    from staging_clock import install_clock
    from staging_delivery import Delivery
    from staging_replies import Replies

    transport = Mock()
    transport.available.return_value = dict(sms_available=True, email_available=True)
    transport.phone_suffix.return_value = "0123"
    delivery = Delivery(transport)
    args = (app, db, Meetup, BlockedUser, is_uni_banned, delivery)
    with patch("staging_clock.Thread") as thread:
        assert install_clock(*args) is None
        app.config.update(TESTING=True, STAGING_DELIVERY=True)
        app.extensions["test_delivery"] = delivery
        contact = app.extensions["staging_replies"].contact_model
        app.extensions["staging_replies"] = Replies(
            delivery, app.config["STAGING_TESTERS"], contact, {"sms": "+12025550123"})
        with app.app_context(), patch.object(db.engine, "url", "sqlite:///unsafe.db"):
            try:
                install_clock(*args, start=False)
            except RuntimeError:
                pass
            else:
                raise AssertionError("The clock must reject persistent databases")
        tick = install_clock(*args, start=False)
        assert tick is install_clock(*args)
        thread.assert_not_called()

    def enroll(address, at=AT):
        assert delivery.update(address, {"sms": True, "email": False}, at)

    with app.app_context():
        assert str(db.engine.url) == "sqlite:///:memory:"
        seller = User(email=FIRST, name="Seller")
        buyer = User(email=SECOND, name="Buyer")
        db.session.add_all([seller, buyer])
        db.session.flush()

        def seed(key, age, *, arrived=False, reported=False, status="accepted", price=7):
            row = Meetup(id=key, owner=seller, requester=buyer, listing_type="seller", listing_id=key,
                         at_utc=AT - timedelta(minutes=age), hall="Ferris", payment="Cash" if price else "None",
                         price=price, owner_completed=arrived, requester_completed=status == "completed",
                         status=status, requester_arrived=arrived, owner_arrived=True,
                         owner_issue="no_exchange" if reported else None)
            db.session.add(row)
            if key == 1:
                db.session.add(contact(meetup=row, requester_email=True))

        seed(1, 31)
        seed(2, 90, arrived=True)
        seed(3, 91)
        seed(4, 30)
        seed(5, 31, reported=True)
        seed(6, 31, arrived=True, status="completed")
        seed(7, 31, status="pending")
        seed(8, 31, price=0)
        seed(9, 31, status="canceled")
        db.session.commit()

    enroll(FIRST, AT - timedelta(hours=2))
    enroll(SECOND)  # No retroactive messages after or exactly at expiry.
    with patch("meetups.utc_minute", return_value=AT) as now, \
            patch("requests.Session.request", side_effect=AssertionError("Unexpected HTTP")) as network:
        with patch.dict(app.config, STAGING_DELIVERY=False):
            tick()
        with patch.dict(app.config, STAGING_TESTERS=frozenset([FIRST])):
            tick()
        with patch.dict(os.environ, BANNED_UNIS="buyer"):
            tick()
        for a, b in (("seller", "buyer"), ("buyer", "seller")):
            with app.app_context():
                db.session.add(BlockedUser(blocker_uni=a, blocked_uni=b))
                db.session.commit()
            tick()
            with app.app_context():
                BlockedUser.query.delete()
                db.session.commit()
        transport.send.assert_not_called()

        with ThreadPoolExecutor(max_workers=1) as pool:
            # Use a second thread to check the heartbeat sees the same
            # in-memory database as requests, without starting the daemon.
            pool.submit(tick).result(timeout=3)
        tick()
        assert transport.send.call_count == 2
        notices = {call.args[2]["id"].split("-")[0]: call.args[2]["sms"]
                   for call in transport.send.call_args_list}
        assert all(call.args[:2] == (FIRST, "sms") for call in transport.send.call_args_list)
        assert set(notices) == {"1", "2"}
        assert "Check-in window closed" in notices["1"] and "Missing confirmation" in notices["2"]
        assert all(SECOND not in text and "SHARE" not in text for text in notices.values())
        with app.app_context():
            assert Meetup.query.filter_by(status="accepted").count() == 6

        # A simultaneous or subsequent inbox refresh must not replay these.
        client = app.test_client()
        with client.session_transaction(base_url="https://localhost") as s:
            s.update(user_id="test", user_email=FIRST, verified_email=FIRST)
        response = client.post("/api/meetups/delivery/check", base_url="https://localhost", json={})
        assert response.status_code == 200 and transport.send.call_count == 2

        delivery.update(FIRST, {"sms": False, "email": False}, AT)
        now.return_value += timedelta(minutes=1)
        tick()
        assert transport.send.call_count == 3
        assert transport.send.call_args.args[:2] == (SECOND, "sms")
        assert transport.send.call_args.args[2]["id"].startswith("4-")

        # A booking made in advance gets a fresh HERE menu at -15 min.
        # No replay after a restart, STOP, first arrival, or late opt-in.
        opening = AT + timedelta(hours=4)
        now.return_value = opening - timedelta(minutes=25)
        enroll(FIRST, now.return_value)
        transport.send.reset_mock()
        with app.app_context():
            for key in range(10, 16):
                seed(key, -255, price=0 if key == 11 else 7)
            db.session.flush()
            for key in range(10, 16):
                row = db.session.get(Meetup, key)
                row.owner_arrived = False
                if key == 12:
                    continue  # no earlier notification in this process
                for user in (row.owner, row.requester):
                    delivery.send(row, user, now.return_value)
                if key == 10:
                    delivery.cancel_for(row, keep_opening=True)  # HIDE ALL
                if key == 13:
                    row.owner_arrived = True
                if key == 14:
                    row.requester_issue = "no_exchange"
                if key == 15:
                    row.status = "canceled"
                    delivery.cancel_for(row)
            db.session.commit()
        old = transport.send.call_args_list[0].args[2]
        assert "Check-in opens" in old["sms"] and "HERE" not in old["sms"]
        transport.send.reset_mock()
        now.return_value = opening - timedelta(minutes=1)
        tick()
        transport.send.assert_not_called()
        delivery.update(SECOND, {"sms": False, "email": False}, now.return_value)
        now.return_value = opening
        with patch.dict(app.config, STAGING_DELIVERY=False):
            tick()
        with patch.dict(os.environ, BANNED_UNIS="buyer"):
            tick()
        transport.send.assert_not_called()
        enroll(SECOND, opening)
        tick()
        tick()
        transport.send.assert_called_once()
        address, channel, notice = transport.send.call_args.args
        assert (address, channel) == (FIRST, "sms")
        assert notice["id"] == "10-check-in-open" and "Check-in is open" in notice["sms"]
        assert "HERE " in notice["sms"] and notice["codes"]["sms"] != old["codes"]["sms"]
        now.return_value += timedelta(minutes=5)
        tick()
        transport.send.assert_called_once()
        network.assert_not_called()
