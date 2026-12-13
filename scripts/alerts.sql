-- Optional PostgreSQL setup after backup and before enabling ALERTS_ENABLED.
-- Fail rather than modifying an existing relation with the same name.
BEGIN;
SET LOCAL lock_timeout = '3s';
CREATE TABLE swipe_alert (
    user_id integer PRIMARY KEY REFERENCES "user"(id),
    listing_type varchar(6) NOT NULL CHECK (listing_type IN ('seller','buyer')),
    after_id integer NOT NULL,
    hall varchar(50) NOT NULL,
    payment varchar(30) NOT NULL,
    day varchar(10),
    available_now boolean NOT NULL,
    expires_at timestamp without time zone NOT NULL
);
COMMIT;
