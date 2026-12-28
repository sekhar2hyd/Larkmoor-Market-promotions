create table if not exists products (
  sku text primary key,
  category text,
  subcategory text,
  brand text,
  description text,
  regular_price numeric,
  unit_cost numeric
);

create table if not exists stores (
  store_id text primary key,
  store_name text,
  region text
);

create table if not exists promotions (
  event_id text primary key,
  sku text references products(sku),
  start_week_of date,
  weeks integer,
  mechanic text,
  discount_pct numeric,
  region_scope text,
  display_required boolean,
  vendor_funding_per_unit numeric
);

create table if not exists promo_execution (
  event_id text,
  store_id text,
  display_executed text,
  primary key (event_id, store_id)
);

create table if not exists vendor_claims (
  event_id text,
  store_id text,
  week_start date,
  units_claimed numeric,
  funding_per_unit numeric,
  amount numeric,
  status text
);

create table if not exists sales_weekly (
  week_start date,
  store_id text,
  sku text,
  units numeric,
  net_sales numeric,
  event_id text,
  primary key (week_start, store_id, sku)
);

alter table sales_weekly add column if not exists is_future boolean;
alter table sales_weekly add column if not exists units_raw numeric;
alter table sales_weekly add column if not exists flag_negative_units boolean;
alter table sales_weekly add column if not exists unit_price numeric;
alter table sales_weekly add column if not exists price_ratio numeric;
alter table sales_weekly add column if not exists robust_z numeric;
alter table sales_weekly add column if not exists flag_outlier boolean;

create table if not exists promotion_decisions (
  id bigint generated always as identity primary key,
  event_id text not null,
  decision text check (decision in ('Approved', 'Rejected')),
  reason text not null,
  person text not null,
  agent_decision text,
  agent_reason text,
  incremental_gm numeric,
  created_at timestamptz default now()
);

create table if not exists promo_forecasts (
  event_id text primary key,
  predicted_units numeric not null,
  predicted_sales numeric not null,
  baseline_gm numeric not null,
  forecast_incremental_gm numeric not null,
  percent_of_10pct_target numeric not null,
  flag text not null check (flag in ('ON TRACK', 'AT RISK', 'LOSS')),
  updated_at timestamptz not null default now()
);

alter table promo_forecasts enable row level security;
