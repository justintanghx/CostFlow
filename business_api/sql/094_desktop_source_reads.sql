-- The ordinary Business API serves the signed organization's installed source records.
-- Apply in one transaction. Keep the existing source write and authenticated policies.
CREATE POLICY desktop_business_source_read ON public.cloud_source_batches
  FOR SELECT TO costflow_business USING (org_id = 'local');
CREATE POLICY desktop_business_source_read ON public.cloud_source_rows
  FOR SELECT TO costflow_business USING (org_id = 'local');
GRANT SELECT ON public.cloud_source_batches, public.cloud_source_rows TO costflow_business;
