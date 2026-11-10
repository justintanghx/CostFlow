-- Retained input column types verified against the read-only production schema.
-- Applied only in the source-rebuild acceptance lane, never to production.
-- The older generic fixture used real/timestamptz for several legacy text or
-- double-precision inputs. Do not coerce captured values to fit that fixture.
alter table cloud_project_budget_versions
  alter column budget_amount type double precision using budget_amount::double precision,
  add column if not exists content_hash text;
alter table cloud_project_cost_overrides add column if not exists content_hash text;
alter table cloud_cost_code_overrides add column if not exists content_hash text;
alter table cloud_contract_row_overrides add column if not exists content_hash text;
alter table cloud_project_mapping
  alter column confidence type double precision using confidence::double precision,
  alter column split_amount_total type double precision using split_amount_total::double precision;
alter table cloud_vendor_mapping
  alter column confidence type double precision using confidence::double precision;
alter table cloud_project_profile
  alter column floor_count type double precision using floor_count::double precision,
  alter column main_living_area type double precision using main_living_area::double precision,
  alter column main_floor_1_area type double precision using main_floor_1_area::double precision,
  alter column main_floor_2_area type double precision using main_floor_2_area::double precision,
  alter column main_floor_3_area type double precision using main_floor_3_area::double precision,
  alter column main_garage_area type double precision using main_garage_area::double precision,
  alter column main_porch_area type double precision using main_porch_area::double precision,
  alter column main_balcony_deck_area type double precision using main_balcony_deck_area::double precision,
  alter column main_exterior_wall_area type double precision using main_exterior_wall_area::double precision,
  alter column main_roof_area type double precision using main_roof_area::double precision,
  alter column adu_living_area type double precision using adu_living_area::double precision,
  alter column adu_garage_area type double precision using adu_garage_area::double precision,
  alter column adu_porch_area type double precision using adu_porch_area::double precision,
  alter column adu_balcony_deck_area type double precision using adu_balcony_deck_area::double precision,
  alter column adu_exterior_wall_area type double precision using adu_exterior_wall_area::double precision,
  alter column adu_roof_area type double precision using adu_roof_area::double precision,
  alter column plot_area type double precision using plot_area::double precision,
  alter column created_at type text using created_at::text,
  alter column updated_at type text using updated_at::text,
  alter column deleted_at type text using deleted_at::text,
  add column if not exists raw_json text,
  add column if not exists content_hash text;
alter table split_rows
  alter column updated_at type text using updated_at::text,
  alter column revision type integer using revision::integer,
  alter column deleted_at type text using deleted_at::text,
  add column if not exists content_hash text;
