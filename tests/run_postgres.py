"""Run as a non-root user: python tests/run_postgres.py (PostgreSQL binaries on PATH).

Starts a disposable, private Unix-socket cluster. Ignores inherited credentials,
PostgreSQL settings and database URLs. Never connects to a pre-existing server.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
ROLE, PORT = "swipe_test", "54597"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def smoke_and_test(folder):
    import psycopg2

    def connection(name):
        conn = psycopg2.connect(host=str(folder), port=PORT, dbname=name, user=ROLE)
        with conn.cursor() as cur:
            cur.execute("SELECT current_setting('data_directory'), inet_server_addr(), current_database()")
            data, address, current = cur.fetchone()
            if Path(data).resolve() != folder / "data" or address is not None or current != name:
                raise RuntimeError("Refusing an unverified PostgreSQL instance")
        conn.rollback()
        return conn

    bootstrap = connection("postgres")
    bootstrap.autocommit = True
    with bootstrap.cursor() as cur:
        for name in ("fixtures", "restored", "integration"):
            cur.execute("CREATE DATABASE " + name)
    bootstrap.close()

    def fingerprint(name):
        db = connection(name)
        with db.cursor() as cur:
            cur.execute("SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema='public' ORDER BY table_name")
            rows = {}
            for (table,) in cur.fetchall():
                if table not in ("swipe_meetup", "swipe_alert"):
                    cur.execute(f'SELECT * FROM "{table}" ORDER BY id')
                    rows[table] = cur.fetchall()
        db.close()
        return hashlib.sha256(json.dumps(rows, default=str, sort_keys=True).encode()).hexdigest()

    def local_url(name):
        return f"postgresql+psycopg2://{ROLE}@/{name}?host={folder}&port={PORT}"

    # Initialize Flask once before test modules set their SQLite defaults.
    os.environ.update(DATABASE_URL=local_url("integration"), SECRET_KEY="test-only",
                      GOOGLE_CLIENT_ID="test", GOOGLE_CLIENT_SECRET="test", GMAIL_REFRESH_TOKEN="test")
    sys.path.insert(0, str(ROOT))
    from app import app, db, User, BuyerListing, SellerListing, ContactRecord, BlockedUser
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    engine = create_engine(local_url("fixtures"))
    legacy = (User, SellerListing, BuyerListing, ContactRecord, BlockedUser)
    db.metadata.create_all(engine, tables=[model.__table__ for model in legacy])
    with Session(engine) as s:
        first = User(name="Test", email="test@columbia.edu")
        second = User(name="Test 2", email="other@barnard.edu")
        listing = dict(date="2034-01-01", start_time="17:00", end_time="18:00",
                       price=4, dining_hall="Any", payment_methods="Cash")
        seller, buyer = SellerListing(user=first, **listing), BuyerListing(user=second, **listing)
        s.add_all((first, second, seller, buyer))
        s.flush()
        s.add_all((ContactRecord(listing_type="seller", listing_id=seller.id, user_email=second.email),
                   BlockedUser(blocker_uni="test", blocked_uni="third")))
        s.commit()
    engine.dispose()

    flags = ["-h", str(folder), "-p", PORT, "-U", ROLE]
    scripts = ROOT / "scripts"

    def sql(database, body, expected_error=None):
        result = subprocess.run(["psql", "-X", *flags, "-v", "ON_ERROR_STOP=1",
                                 "-d", database, "-f", "-"], text=True, input=body,
                                capture_output=True)
        if expected_error is None:
            if result.returncode:
                raise RuntimeError(result.stderr)
        elif result.returncode != 3 or expected_error not in result.stderr:
            raise RuntimeError(f"Expected SQL failure {expected_error!r}, got {result.stderr!r}")

    preflight = (scripts / "preflight.sql").read_text()
    sql("fixtures", preflight)
    before = fingerprint("fixtures")
    dump = folder / "synthetic.dump"
    run("pg_dump", *flags, "-Fc", "-f", dump, "fixtures")
    run("pg_restore", *flags, "--exit-on-error", "-d", "restored", dump)
    sql("restored", preflight)
    for script, table in (("meetups.sql", "swipe_meetup"), ("alerts.sql", "swipe_alert")):
        # Force an error just before the real migration's COMMIT. Closing the
        # failed psql session must roll back all DDL, including its indexes.
        migration = (scripts / script).read_text().strip()
        if not migration.endswith("COMMIT;"):
            raise RuntimeError(f"Expected a transactional migration in {script}")
        sql("fixtures", migration.removesuffix("COMMIT;") + "SELECT 1/0;\nCOMMIT;", "division by zero")
        check = connection("fixtures")
        with check.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", ("public." + table,))
            if cur.fetchone()[0] is not None:
                raise RuntimeError(f"{script} left a partial table after failure")
        check.close()
        if fingerprint("fixtures") != before:
            raise RuntimeError(f"{script} changed legacy data after rollback")
        sql("fixtures", preflight)
        sql("fixtures", migration)
        sql("fixtures", preflight)
    if not before == fingerprint("fixtures") == fingerprint("restored"):
        raise RuntimeError("Backup/restore or migration changed a legacy fixture")
    print("Fixture SHA-256 matched after restore and both migrations:", before, flush=True)

    # Deliberately malformed schemas exist only in these disposable copies.
    sql("restored", 'ALTER TABLE seller_listing RENAME COLUMN price TO wrong_price;')
    sql("restored", preflight, "Missing or incompatible columns on seller_listing")
    sql("fixtures", """ALTER INDEX swipe_meetup_request RENAME TO original_request;
        CREATE UNIQUE INDEX swipe_meetup_request ON swipe_meetup (listing_type,listing_id,requester_id)
        WHERE status = 'declined';""")
    sql("fixtures", preflight, "Missing or incompatible unique index swipe_meetup_request")
    sql("fixtures", """DROP INDEX swipe_meetup_request;
        CREATE UNIQUE INDEX swipe_meetup_request ON swipe_meetup (listing_type,listing_id,requester_id)
        WHERE status = 'pend ing';""")
    sql("fixtures", preflight, "Missing or incompatible unique index swipe_meetup_request")
    sql("fixtures", """DROP INDEX swipe_meetup_request;
        ALTER INDEX original_request RENAME TO swipe_meetup_request;""")
    sql("fixtures", preflight)
    sql("fixtures", "ALTER TABLE swipe_alert RENAME COLUMN hall TO wrong_hall;")
    sql("fixtures", preflight, "Missing or incompatible columns on swipe_alert")
    print("Preflight rejected incomplete tables and an incorrect unique predicate.", flush=True)

    # Ensure the tests target only the verified, disposable integration database.
    with app.app_context():
        with db.engine.connect() as conn:
            actual = conn.exec_driver_sql(
                "SELECT current_setting('data_directory'), inet_server_addr(), current_database()").one()
            if Path(actual[0]).resolve() != folder / "data" or tuple(actual[1:]) != (None, "integration"):
                raise RuntimeError("Refusing to run tests on another database")
        # Check real migration compatibility, not just ORM-generated tables.
        db.metadata.create_all(db.engine, tables=[model.__table__ for model in legacy])
        client = app.test_client()
        assert client.get("/readyz").status_code == 200
        app.config.update(MEETUPS_ENABLED=True, ALERTS_ENABLED=True)
        assert client.get("/readyz").status_code == 503
        for script in ("meetups.sql", "alerts.sql"):
            sql("integration", (scripts / script).read_text())
        sql("integration", preflight)
        assert client.get("/readyz").status_code == 200
        app.config.update(MEETUPS_ENABLED=False, ALERTS_ENABLED=False)
        for table in db.metadata.sorted_tables:
            db.session.execute(table.select().limit(0))
        db.session.remove()
    app.config["ISOLATED_POSTGRES"] = True
    suite = unittest.TestSuite()
    for pattern in ("test_meetups.py", "test_alerts.py", "test_listing_routes.py", "test_marketplace.py"):
        module = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern=pattern)
        if not module.countTestCases():
            raise RuntimeError(f"No tests found in {pattern}")
        suite.addTests(module)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    with app.app_context():
        db.engine.dispose()
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit(1)


def main():
    if os.geteuid() == 0:
        raise SystemExit("Use a non-root user for PostgreSQL tests")
    with TemporaryDirectory(prefix="swipe-pg-", dir="/tmp") as tmp:
        folder = Path(tmp).resolve()
        path = os.environ["PATH"]
        os.environ.clear()
        os.environ.update(PATH=path, HOME=tmp, LC_ALL="C", TZ="UTC")
        data = folder / "data"
        run("initdb", "-D", data, "--no-locale", "-E", "UTF8", "-U", ROLE,
            "--auth-local=trust", "--auth-host=reject", "--no-sync")
        options = f"-c listen_addresses='' -k {folder} -p {PORT} -c max_connections=15 -c shared_buffers=8MB"
        run("pg_ctl", "-D", data, "-l", folder / "postgres.log", "-o", options, "-w", "start")
        try:
            smoke_and_test(folder)
        finally:
            run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


if __name__ == "__main__":
    main()
