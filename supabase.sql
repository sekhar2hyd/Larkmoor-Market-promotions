create table if not exists products (
  sku text primary key,
  category text,
  subcategory text,
  brand text,
  description text,
  regular_price numeric,
  unit_cost numeric
);

alter table products enable row level security;

create table if not exists stores (
  store_id text primary key,
  store_name text,
  region text
);

alter table stores enable row level security;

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

alter table promotions enable row level security;

create table if not exists promo_execution (
  event_id text,
  store_id text,
  display_executed text,
  primary key (event_id, store_id)
);

alter table promo_execution enable row level security;

create table if not exists vendor_claims (
  event_id text,
  store_id text,
  week_start date,
  units_claimed numeric,
  funding_per_unit numeric,
  amount numeric,
  status text
);

alter table vendor_claims enable row level security;

create table if not exists sales_weekly (
  week_start date,
  store_id text,
  sku text,
  units numeric,
  net_sales numeric,
  event_id text,
  primary key (week_start, store_id, sku)
);

alter table sales_weekly enable row level security;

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

alter table promotion_decisions enable row level security;

create table if not exists promo_forecasts (
  event_id text primary key,
  predicted_units numeric not null,
  predicted_sales numeric not null,
  baseline_gm numeric not null,
  forecast_incremental_gm numeric not null,
  updated_at timestamptz not null default now()
);

alter table promo_forecasts
  drop column if exists percent_of_10pct_target,
  drop column if exists flag;

alter table promo_forecasts enable row level security;

do $$
begin
  if to_regclass('public.promo_store_week_lift') is not null then
    alter table public.promo_store_week_lift enable row level security;
  end if;
end
$$;

create table if not exists promo_recommendations (
  event_id text primary key references promotions(event_id),
  sku text references products(sku),
  name text,
  category text,
  subcategory text,
  brand text,
  start_week date,
  weeks integer,
  mechanic text,
  discount_pct numeric,
  region_scope text,
  display_required boolean,
  regular_price numeric,
  unit_cost numeric,
  baseline_units numeric,
  actual_units numeric,
  incremental_units numeric,
  baseline_gm numeric,
  actual_gm numeric,
  paid_vendor_funding numeric,
  promised_funding numeric,
  risk_adjusted_vendor_funding numeric,
  stockup_gm numeric,
  sibling_gm numeric,
  measurement text check (measurement in ('measured', 'partial', 'forecast')),
  incremental_gm numeric,
  execution_rate numeric,
  baseline_coverage numeric,
  confidence integer,
  low_confidence boolean,
  decision text,
  reason text,
  region_metrics jsonb,
  updated_at timestamptz not null default now()
);

alter table promo_recommendations add column if not exists subcategory text;
alter table promo_recommendations add column if not exists brand text;
alter table promo_recommendations add column if not exists display_required boolean;
alter table promo_recommendations add column if not exists regular_price numeric;
alter table promo_recommendations add column if not exists unit_cost numeric;
alter table promo_recommendations add column if not exists baseline_units numeric;
alter table promo_recommendations add column if not exists actual_units numeric;
alter table promo_recommendations add column if not exists incremental_units numeric;
alter table promo_recommendations add column if not exists actual_gm numeric;
alter table promo_recommendations add column if not exists paid_vendor_funding numeric;
alter table promo_recommendations add column if not exists promised_funding numeric;
alter table promo_recommendations add column if not exists risk_adjusted_vendor_funding numeric;
alter table promo_recommendations add column if not exists stockup_gm numeric;
alter table promo_recommendations add column if not exists sibling_gm numeric;
alter table promo_recommendations add column if not exists measurement text;
alter table promo_recommendations add column if not exists baseline_coverage numeric;
alter table promo_recommendations add column if not exists low_confidence boolean;

do $$
begin
  if not exists (
    select 1
    from pg_constraint
    where conrelid = 'public.promo_recommendations'::regclass
      and conname = 'promo_recommendations_measurement_check'
  ) then
    alter table public.promo_recommendations
      add constraint promo_recommendations_measurement_check
      check (measurement in ('measured', 'partial', 'forecast'));
  end if;
end
$$;

alter table promo_recommendations enable row level security;

grant select on table public.promo_recommendations to anon, authenticated;
grant select on table public.promo_forecasts to anon, authenticated;
grant usage on schema public to service_role;

grant select, insert, update, delete
  on table public.promo_recommendations,
           public.promo_forecasts
  to service_role;
do $$
begin
  if not exists (
    select 1
    from pg_policies
    where schemaname = 'public'
      and tablename = 'promo_recommendations'
      and policyname = 'public read'
  ) then
    create policy "public read"
      on public.promo_recommendations
      for select
      to anon, authenticated
      using (true);
  else
    alter policy "public read"
      on public.promo_recommendations
      to anon, authenticated
      using (true);
  end if;

  if not exists (
    select 1
    from pg_policies
    where schemaname = 'public'
      and tablename = 'promo_forecasts'
      and policyname = 'public read'
  ) then
    create policy "public read"
      on public.promo_forecasts
      for select
      to anon, authenticated
      using (true);
  else
    alter policy "public read"
      on public.promo_forecasts
      to anon, authenticated
      using (true);
  end if;
end
$$;


-- Keep / change / drop advice
alter table promo_forecasts
  add column if not exists scenarios jsonb;

alter table promo_recommendations
  add column if not exists advice text,
  add column if not exists advice_text text,
  add column if not exists change_to text,
  add column if not exists change_gain numeric;

alter table promotion_decisions
  add column if not exists category text,
  add column if not exists region text,
  add column if not exists change_to text;

alter table promotion_decisions
  drop constraint if exists promotion_decisions_decision_check;
alter table promotion_decisions
  add constraint promotion_decisions_decision_check
  check (decision in ('Approved', 'Rejected', 'Changed'));
