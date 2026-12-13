-- Run with psql -X -v ON_ERROR_STOP=1 -f scripts/preflight.sql
-- Catalog metadata only. An absent extension table is valid with its flag off.
BEGIN READ ONLY;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '15s';

DO $preflight$
DECLARE
    listing_columns text[] := ARRAY[
        'id integer', 'dining_hall character varying(200)', 'date character varying(100)',
        'start_time character varying(100)', 'end_time character varying(100)',
        'price double precision', 'payment_methods character varying(200)', 'user_id integer',
        'created_at timestamp without time zone?', 'is_active boolean'
    ];
    spec record;
    rel regclass;
    missing text;
    predicate text;
    quoted_values text[];
BEGIN
    IF current_schema() IS DISTINCT FROM 'public' THEN
        RAISE EXCEPTION 'Expected public as the default schema';
    END IF;

    -- A trailing ? denotes a nullable column. Use the server's canonical type
    -- names to catch e.g. a shorter payment field or a timestamp with a zone.
    FOR spec IN SELECT * FROM (VALUES
        ('user', ARRAY['id integer', 'name character varying(100)', 'email character varying(100)',
                       'phone character varying(50)?', 'created_at timestamp without time zone?']),
        ('seller_listing', listing_columns),
        ('buyer_listing', listing_columns),
        ('contact_record', ARRAY['id integer', 'listing_id integer', 'listing_type character varying(10)',
                                'user_email character varying(100)', 'contact_time timestamp without time zone?']),
        ('blocked_user', ARRAY['id integer', 'blocker_uni character varying(20)',
                               'blocked_uni character varying(20)', 'created_at timestamp without time zone?']),
        ('swipe_alert', ARRAY['user_id integer', 'listing_type character varying(6)', 'after_id integer',
                              'hall character varying(50)', 'payment character varying(30)',
                              'day character varying(10)?', 'available_now boolean',
                              'expires_at timestamp without time zone']),
        ('swipe_meetup', ARRAY['id integer', 'listing_type character varying(6)', 'listing_id integer',
                               'owner_id integer', 'requester_id integer', 'at_utc timestamp without time zone',
                               'hall character varying(50)', 'payment character varying(30)', 'price double precision',
                               'status character varying(10)', 'owner_arrived boolean', 'requester_arrived boolean',
                               'owner_completed boolean', 'requester_completed boolean',
                               'owner_issue character varying(16)?', 'requester_issue character varying(16)?'])
    ) AS required(tab, fields) LOOP
        rel := to_regclass(format('public.%I', spec.tab));
        IF rel IS NULL AND spec.tab IN ('swipe_alert', 'swipe_meetup') THEN
            RAISE NOTICE '% absent. Keep its feature disabled.', spec.tab;
            CONTINUE;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_class WHERE oid = rel AND relkind = 'r' AND relpersistence = 'p')
           OR rel IS DISTINCT FROM to_regclass(format('%I', spec.tab)) THEN
            RAISE EXCEPTION 'Missing, shadowed or invalid table public.%', spec.tab;
        END IF;
        SELECT string_agg(field, ', ') INTO missing FROM (
            SELECT unnest(spec.fields)
            EXCEPT
            SELECT attname || ' ' || format_type(atttypid, atttypmod) ||
                   CASE WHEN attnotnull THEN '' ELSE '?' END
            FROM pg_attribute WHERE attrelid = rel AND attnum > 0 AND NOT attisdropped
        ) AS diff(field);
        IF missing IS NOT NULL THEN
            RAISE EXCEPTION 'Missing or incompatible columns on %: %', spec.tab, missing;
        END IF;
        IF spec.tab IN ('swipe_alert', 'swipe_meetup') AND EXISTS (
            SELECT 1 FROM pg_attribute a
            WHERE a.attrelid = rel AND NOT a.attisdropped AND
                a.attname IN ('listing_type', 'price', 'status', 'owner_id', 'requester_id',
                              'owner_issue', 'requester_issue')
                AND NOT EXISTS (
                    SELECT 1 FROM pg_constraint c WHERE c.conrelid = rel AND c.contype = 'c'
                    AND c.convalidated AND a.attnum = ANY(c.conkey)
                    AND (a.attname IN ('owner_id', 'requester_id') OR cardinality(c.conkey) = 1)
                )
        ) THEN
            RAISE EXCEPTION 'Missing or unvalidated check constraint on %', spec.tab;
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_index WHERE indrelid = rel AND indisprimary AND indisvalid
                AND indnkeyatts = 1 AND pg_get_indexdef(indexrelid, 1, false) =
                    CASE WHEN spec.tab = 'swipe_alert' THEN 'user_id' ELSE 'id' END
        ) THEN
            RAISE EXCEPTION 'Invalid primary key on %', spec.tab;
        END IF;
        IF EXISTS (
            SELECT 1 FROM pg_attribute a
            WHERE a.attrelid = rel AND NOT a.attisdropped AND a.attname IN ('user_id','owner_id','requester_id')
            AND NOT EXISTS (
                SELECT 1 FROM pg_constraint c JOIN pg_attribute target
                  ON target.attrelid = c.confrelid AND target.attname = 'id'
                WHERE c.conrelid = rel AND c.contype = 'f' AND c.convalidated
                  AND c.confrelid = 'public."user"'::regclass AND c.conkey = ARRAY[a.attnum]
                  AND c.confkey = ARRAY[target.attnum] AND c.confdeltype = 'a'
            )
        ) THEN
            RAISE EXCEPTION 'Invalid reference to user.id on %', spec.tab;
        END IF;
    END LOOP;

    IF to_regclass('public.swipe_meetup') IS NOT NULL THEN
        IF pg_get_serial_sequence('public.swipe_meetup', 'id') IS NULL OR NOT EXISTS (
            SELECT 1 FROM pg_attribute WHERE attrelid = 'public.swipe_meetup'::regclass
                AND attname = 'id' AND (atthasdef OR attidentity <> '')
        ) THEN
            RAISE EXCEPTION 'Missing meetup ID sequence';
        END IF;
        -- Check the actual indexed keys and predicates, not just index names.
        FOR spec IN SELECT * FROM (VALUES
            ('swipe_meetup_reservation', ARRAY['listing_type','listing_id'],
             'status=ANYARRAY[''accepted'',''completed'']', ARRAY['accepted','completed']),
            ('swipe_meetup_request', ARRAY['listing_type','listing_id','requester_id'],
             'status=''pending''', ARRAY['pending'])
        ) AS expected(idx, keys, filter_text, statuses) LOOP
            SELECT regexp_replace(pg_get_expr(i.indpred, i.indrelid),
                       '::(text|character varying)(\[\])?|[[:space:]()]', '', 'g')
                , ARRAY(SELECT m[1] FROM regexp_matches(pg_get_expr(i.indpred, i.indrelid),
                        $literal$'([^']*)'$literal$, 'g') AS matches(m))
            INTO predicate, quoted_values FROM pg_index i
            WHERE i.indrelid = 'public.swipe_meetup'::regclass
              AND i.indexrelid = to_regclass('public.' || spec.idx)
              AND i.indisunique AND i.indisvalid AND i.indisready
              AND ARRAY(SELECT pg_get_indexdef(i.indexrelid, n, false)
                        FROM generate_series(1, i.indnkeyatts) AS n ORDER BY n) = spec.keys;
            -- Check literals separately so removing SQL formatting cannot turn a
            -- different value such as 'pend ing' into a valid reservation status.
            IF predicate IS DISTINCT FROM spec.filter_text OR quoted_values IS DISTINCT FROM spec.statuses THEN
                RAISE EXCEPTION 'Missing or incompatible unique index %', spec.idx;
            END IF;
        END LOOP;
    END IF;
    RAISE NOTICE 'Swipe Market schema preflight passed.';
END;
$preflight$;

ROLLBACK;
