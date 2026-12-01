-- KRY-002 SEC02 rehearsal cutover (karyuk_cc_rehearsal ONLY)
-- Restores the 0018/0019 intended karyuk_app privileges so karyuk_runtime
-- (LOGIN, NOBYPASSRLS, GRANT karyuk_app) can enter tenant context and DML
-- under RLS. Does not change live karyuk_cc.

DO $$
BEGIN
  IF current_database() <> 'karyuk_cc_rehearsal' THEN
    RAISE EXCEPTION 'refusing database % — rehearsal only', current_database();
  END IF;
END $$;

BEGIN;

GRANT USAGE ON SCHEMA app TO karyuk_app;
GRANT USAGE ON SCHEMA public TO karyuk_app;

GRANT EXECUTE ON FUNCTION app.enter_workspace(uuid, uuid) TO karyuk_app;
GRANT EXECUTE ON FUNCTION app.enter_actor(uuid) TO karyuk_app;
GRANT EXECUTE ON FUNCTION app.enter_call(uuid) TO karyuk_app;
GRANT EXECUTE ON FUNCTION app.enter_inbound_key(text) TO karyuk_app;
GRANT EXECUTE ON FUNCTION app.enter_webhook_event(uuid) TO karyuk_app;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO karyuk_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO karyuk_app;

-- Auth path needs users; keep alembic_version away from the runtime role.
GRANT SELECT, INSERT, UPDATE ON TABLE public.users TO karyuk_app;
REVOKE ALL ON TABLE public.alembic_version FROM karyuk_app;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO karyuk_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO karyuk_app;

COMMIT;
