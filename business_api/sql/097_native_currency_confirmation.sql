-- A separate operator decision, never a modification of the provider document.
alter table public.business_native_approval_instances
    add column usd_confirmation jsonb
        check (usd_confirmation is null or
               (jsonb_typeof(usd_confirmation)='object' and
                usd_confirmation ?& array['instance_code','approval_code','request_no',
                                           'observed_currency','total_minor','tenant_key']));
-- The ordinary importer can read this field but has no authority to confirm it.
revoke insert, update on public.business_native_approval_instances from costflow_business;
grant insert(org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at,
             applied_record_key,applied,processing_error),
      update(org_id,tenant_key,instance_code,approval_code,serial_number,instance,observed_at,
             applied_record_key,applied,processing_error)
    on public.business_native_approval_instances to costflow_business;
