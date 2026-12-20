\set ON_ERROR_STOP on
\getenv migrator_password POSTGRES_MIGRATOR_PASSWORD
\getenv runtime_password POSTGRES_RUNTIME_PASSWORD

BEGIN;
-- This service runs as the bootstrap operator against the selected application database.
DO $$
BEGIN
    IF current_user IN ('takt_migrator', 'takt_runtime') THEN
        RAISE EXCEPTION 'A separate database bootstrap role is required';
    END IF;
END $$;

SELECT format('CREATE ROLE %I NOLOGIN', name)
FROM (VALUES ('takt_migrator'), ('takt_runtime')) AS roles(name)
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = name)
\gexec

ALTER ROLE takt_migrator WITH LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB
    NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD :'migrator_password';
ALTER ROLE takt_runtime WITH LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB
    NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD :'runtime_password';

-- Role attributes alone would not block SET ROLE into another pre-existing role.
SELECT format('REVOKE %I FROM %I', parent.rolname, child.rolname)
FROM pg_auth_members membership
JOIN pg_roles parent ON parent.oid = membership.roleid
JOIN pg_roles child ON child.oid = membership.member
WHERE child.rolname IN ('takt_migrator', 'takt_runtime')
\gexec

SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC, takt_runtime, takt_migrator',
              current_database())
\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO takt_runtime, takt_migrator', current_database())
\gexec

REVOKE ALL ON SCHEMA public FROM PUBLIC, takt_runtime;
ALTER SCHEMA public OWNER TO takt_migrator;
GRANT USAGE ON SCHEMA public TO takt_runtime;
-- PostgreSQL looks up pg_catalog implicitly before public; pg_temp is explicitly last.
SELECT format('ALTER ROLE %I IN DATABASE %I SET search_path TO public, pg_temp',
              name, current_database())
FROM (VALUES ('takt_migrator'), ('takt_runtime')) AS roles(name)
\gexec

-- Existing Takt installations have all their domain objects in this dedicated schema.
-- Transfer only application relations and enum types in this database.
SELECT format('ALTER TABLE %I.%I OWNER TO takt_migrator', namespace.nspname, relation.relname)
FROM pg_class relation
JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
WHERE namespace.nspname = 'public' AND relation.relkind IN ('r', 'p')
  AND relation.relowner <> 'takt_migrator'::regrole
\gexec
SELECT format('ALTER SEQUENCE %I.%I OWNER TO takt_migrator', namespace.nspname, relation.relname)
FROM pg_class relation
JOIN pg_namespace namespace ON namespace.oid = relation.relnamespace
WHERE namespace.nspname = 'public' AND relation.relkind = 'S'
  AND relation.relowner <> 'takt_migrator'::regrole
\gexec
SELECT format('ALTER TYPE %I.%I OWNER TO takt_migrator', namespace.nspname, typename.typname)
FROM pg_type typename
JOIN pg_namespace namespace ON namespace.oid = typename.typnamespace
WHERE namespace.nspname = 'public' AND typename.typtype = 'e'
  AND typename.typowner <> 'takt_migrator'::regrole
\gexec

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC, takt_runtime;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC, takt_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO takt_runtime;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO takt_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE takt_migrator IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO takt_runtime;
ALTER DEFAULT PRIVILEGES FOR ROLE takt_migrator IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO takt_runtime;

DO $$
BEGIN
    IF to_regclass('public.alembic_version') IS NOT NULL THEN
        REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM takt_runtime;
    END IF;
END $$;
COMMIT;
