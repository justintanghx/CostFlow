-- Three legacy scheduler relations only. No production rows.
CREATE TABLE public.business_api_source_schedule_configs (
    org_id text NOT NULL,
    source_id text NOT NULL,
    enabled boolean DEFAULT false NOT NULL,
    publish_enabled boolean DEFAULT false NOT NULL,
    time_zone text DEFAULT 'UTC'::text NOT NULL,
    local_time time without time zone DEFAULT '02:00:00'::time without time zone NOT NULL,
    config_revision bigint DEFAULT 1 NOT NULL,
    activated_at timestamp with time zone DEFAULT clock_timestamp() NOT NULL,
    CONSTRAINT business_api_source_schedule_configs_org_id_check CHECK ((org_id = 'local'::text))
);

CREATE TABLE public.business_api_source_schedule_heads (
    org_id text NOT NULL,
    source_id text NOT NULL
);

CREATE TABLE public.business_api_source_schedule_slots (
    org_id text NOT NULL,
    source_id text NOT NULL,
    run_id uuid DEFAULT gen_random_uuid() NOT NULL,
    slot_date date NOT NULL,
    config_revision bigint NOT NULL,
    state text NOT NULL,
    generation smallint NOT NULL,
    claim_id uuid NOT NULL,
    lease_until timestamp with time zone NOT NULL,
    retry_at timestamp with time zone,
    failure_code text,
    publication_receipt jsonb,
    trigger_key text NOT NULL,
    trigger_kind text NOT NULL,
    request_hash text,
    requested_by text,
    actor_session_id text,
    grant_id uuid,
    created_at timestamp with time zone,
    CONSTRAINT business_api_source_schedule_slots_check CHECK (((state = 'published'::text) = (publication_receipt IS NOT NULL))),
    CONSTRAINT business_api_source_schedule_slots_check1 CHECK (((trigger_kind = 'legacy'::text) OR ((request_hash IS NOT NULL) AND (request_hash ~ '^[0-9a-f]{64}$'::text)))),
    CONSTRAINT business_api_source_schedule_slots_generation_check CHECK (((generation >= 0) AND (generation <= 3))),
    CONSTRAINT business_api_source_schedule_slots_state_check CHECK ((state = ANY (ARRAY['ready'::text, 'running'::text, 'retry_wait'::text, 'published'::text, 'failed'::text, 'cancelled'::text]))),
    CONSTRAINT business_api_source_schedule_slots_trigger_kind_check CHECK ((trigger_kind = ANY (ARRAY['legacy'::text, 'nightly'::text, 'request'::text])))
);

ALTER TABLE ONLY public.business_api_source_schedule_configs
    ADD CONSTRAINT business_api_source_schedule_configs_pkey PRIMARY KEY (org_id, source_id);

ALTER TABLE ONLY public.business_api_source_schedule_heads
    ADD CONSTRAINT business_api_source_schedule_heads_pkey PRIMARY KEY (org_id, source_id);

ALTER TABLE ONLY public.business_api_source_schedule_slots
    ADD CONSTRAINT business_api_source_schedule_slots_pkey PRIMARY KEY (org_id, source_id, run_id);

CREATE INDEX business_api_source_run_pending ON public.business_api_source_schedule_slots USING btree (org_id, source_id, config_revision, state, created_at, run_id);

CREATE UNIQUE INDEX business_api_source_run_trigger_unique ON public.business_api_source_schedule_slots USING btree (org_id, source_id, trigger_key);

CREATE INDEX business_api_source_schedule_running_idx ON public.business_api_source_schedule_slots USING btree (org_id, source_id) WHERE (state = 'running'::text);

ALTER TABLE ONLY public.business_api_source_schedule_heads
    ADD CONSTRAINT business_api_source_schedule_heads_org_id_source_id_fkey FOREIGN KEY (org_id, source_id) REFERENCES public.business_api_source_schedule_configs(org_id, source_id);

ALTER TABLE ONLY public.business_api_source_schedule_slots
    ADD CONSTRAINT business_api_source_schedule_slots_org_id_source_id_fkey FOREIGN KEY (org_id, source_id) REFERENCES public.business_api_source_schedule_heads(org_id, source_id);

CREATE POLICY api_source_schedule_configs_local ON public.business_api_source_schedule_configs TO costflow_business USING ((org_id = 'local'::text)) WITH CHECK ((org_id = 'local'::text));

CREATE POLICY api_source_schedule_heads_local ON public.business_api_source_schedule_heads TO costflow_business USING ((org_id = 'local'::text)) WITH CHECK ((org_id = 'local'::text));

CREATE POLICY api_source_schedule_slots_local ON public.business_api_source_schedule_slots TO costflow_business USING ((org_id = 'local'::text)) WITH CHECK ((org_id = 'local'::text));

ALTER TABLE public.business_api_source_schedule_configs ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.business_api_source_schedule_heads ENABLE ROW LEVEL SECURITY;

ALTER TABLE public.business_api_source_schedule_slots ENABLE ROW LEVEL SECURITY;

GRANT ALL ON TABLE public.business_api_source_schedule_configs TO anon;

GRANT ALL ON TABLE public.business_api_source_schedule_configs TO authenticated;

GRANT ALL ON TABLE public.business_api_source_schedule_configs TO service_role;

GRANT SELECT,INSERT,UPDATE ON TABLE public.business_api_source_schedule_configs TO costflow_business;

GRANT ALL ON TABLE public.business_api_source_schedule_heads TO anon;

GRANT ALL ON TABLE public.business_api_source_schedule_heads TO authenticated;

GRANT ALL ON TABLE public.business_api_source_schedule_heads TO service_role;

GRANT SELECT,INSERT,UPDATE ON TABLE public.business_api_source_schedule_heads TO costflow_business;

GRANT ALL ON TABLE public.business_api_source_schedule_slots TO anon;

GRANT ALL ON TABLE public.business_api_source_schedule_slots TO authenticated;

GRANT ALL ON TABLE public.business_api_source_schedule_slots TO service_role;

GRANT SELECT,INSERT,UPDATE ON TABLE public.business_api_source_schedule_slots TO costflow_business;
