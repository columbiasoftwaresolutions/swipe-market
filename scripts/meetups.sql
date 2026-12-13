-- PostgreSQL only. Run after a verified backup, before enabling meetups.
-- The transaction is additive and fails closed if the table already exists.
BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE swipe_meetup (
    id serial PRIMARY KEY,
    listing_type varchar(6) NOT NULL CHECK (listing_type IN ('seller','buyer')),
    listing_id integer NOT NULL,
    owner_id integer NOT NULL REFERENCES "user"(id),
    requester_id integer NOT NULL REFERENCES "user"(id),
    at_utc timestamp without time zone NOT NULL,
    hall varchar(50) NOT NULL,
    payment varchar(30) NOT NULL,
    price double precision NOT NULL CHECK (price >= 0),
    status varchar(10) NOT NULL CHECK (status IN ('pending','accepted','completed','declined','canceled','expired')),
    owner_arrived boolean NOT NULL,
    requester_arrived boolean NOT NULL,
    owner_completed boolean NOT NULL,
    requester_completed boolean NOT NULL,
    owner_issue varchar(16) CHECK (owner_issue IN ('no_show','no_payment','no_swipe','advance_payment','no_exchange')),
    requester_issue varchar(16) CHECK (requester_issue IN ('no_show','no_payment','no_swipe','advance_payment','no_exchange')),
    CHECK ((owner_issue IS NULL AND requester_issue IS NULL) OR (price > 0 AND status = 'accepted')),
    CHECK (owner_id <> requester_id)
);
CREATE INDEX ix_swipe_meetup_owner_id ON swipe_meetup (owner_id);
CREATE INDEX ix_swipe_meetup_requester_id ON swipe_meetup (requester_id);
CREATE UNIQUE INDEX swipe_meetup_reservation ON swipe_meetup (listing_type,listing_id)
    WHERE status IN ('accepted','completed');
CREATE UNIQUE INDEX swipe_meetup_request ON swipe_meetup (listing_type,listing_id,requester_id)
    WHERE status = 'pending';
COMMIT;
