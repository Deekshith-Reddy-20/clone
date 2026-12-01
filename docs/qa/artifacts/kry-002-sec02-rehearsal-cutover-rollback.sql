-- Rollback for KRY-002 SEC02 rehearsal cutover (karyuk_cc_rehearsal ONLY).
-- Returns karyuk_app / karyuk_runtime to the pre-cutover privilege gap
-- (no schema USAGE / table DML). Point any rehearsal API back at the
-- migration-owner DSN before applying if the process still needs the DB.

DO $$
BEGIN
  IF current_database() <> 'karyuk_cc_rehearsal' THEN
    RAISE EXCEPTION 'refusing database % — rehearsal only', current_database();
  END IF;
END $$;

BEGIN;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM karyuk_app;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM karyuk_app;
REVOKE ALL ON FUNCTION app.enter_workspace(uuid, uuid) FROM karyuk_app;
REVOKE ALL ON FUNCTION app.enter_actor(uuid) FROM karyuk_app;
REVOKE ALL ON FUNCTION app.enter_call(uuid) FROM karyuk_app;
REVOKE ALL ON FUNCTION app.enter_inbound_key(text) FROM karyuk_app;
REVOKE ALL ON FUNCTION app.enter_webhook_event(uuid) FROM karyuk_app;
REVOKE USAGE ON SCHEMA app FROM karyuk_app;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
  REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM karyuk_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  REVOKE USAGE, SELECT ON SEQUENCES FROM karyuk_app;

COMMIT;
