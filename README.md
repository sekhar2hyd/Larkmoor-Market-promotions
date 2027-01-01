# Larkmoor Promotion Engine

A mobile-first PWA for reviewing promotion recommendations and recording human decisions.

## Run locally

Serve the repository root with any static server, for example:

```bash
python -m http.server 4173
```

Then open `http://localhost:4173`.

## One-time Supabase setup

The six supplied CSV extracts live in `seed/` as initial-load data. Run
`supabase.sql` in the Supabase SQL editor, then set `DATABASE_URL` to the
project's **Session pooler** connection string, replacing
`[YOUR-DATABASE-PASSWORD]`:

```text
postgresql://postgres.apimayjzkpufnutxaofi:[YOUR-DATABASE-PASSWORD]@aws-1-us-west-2.pooler.supabase.com:5432/postgres
```

Then run:

```bash
python -m pip install -r pipeline/requirements.txt
python scripts/load_to_supabase.py
```

The loader reads `seed/*.csv`, writes in batches of 1,000 rows, and loads
`products`, `stores`, and `promotions` before the remaining tables. It loads
`EDA/larkmoor_clean/sales_weekly_clean.csv` into `sales_weekly` so the database
contains the cleaned columns used by the model, and replaces
`promo_store_week_lift` with
`EDA/larkmoor_clean/promo_store_week_lift.csv`. It uses PostgreSQL upserts for
tables with primary keys and appends tables without one.

## Forecast model

`scripts/forecast.py` reads `promo_store_week_lift`, `promotions`, `products`,
`stores`, and `sales_weekly` through the Postgres `DATABASE_URL`. It trains an
XGBoost regressor on the lift table and predicts the lift ratio (`promo units ÷
baseline units`) using discount, mechanic, display requirement, vendor funding,
category, region, weeks, baseline units, and month.

The recommendations builder reads the source tables through `DATABASE_URL`,
computes the promotion decisions, and upserts them to
`promo_recommendations`. The forecast builder uses the promo-loss notebook's
time-ordered cross-validation and randomized XGBoost tuning setup, then
upserts one forecast per upcoming event to `promo_forecasts`.

```bash
python -m pip install -r pipeline/requirements.txt
python scripts/recommendations.py
python scripts/forecast.py
```

The workflow runs the recommendations and forecast scripts in order. Add these
repository secrets:

- `DATABASE_URL`: the Session pooler connection string.
- `SUPABASE_URL`: the project URL.
- `SUPABASE_SECRET_KEY`: a Supabase secret key or service-role key with database
  write access.

Never expose the secret key in frontend code.

## Data flow

1. `seed/*.csv` and the cleaned sales extract are loaded into Supabase once by
   `scripts/load_to_supabase.py`.
2. The nightly recommendations and forecast scripts read the same Supabase source
   tables through `DATABASE_URL`.
3. The scripts upsert `promo_recommendations` and `promo_forecasts`.
4. The PWA reads both tables directly from Supabase, so online users receive the
   latest data without JSON files.

## Tuesday Review Agent

`agent/` holds a chat agent built with Google's Agent Development Kit (ADK). It
answers questions about the weekly review using the saved recommendations, and
saves a decision only after the user confirms it.

Run it locally:

```bash
cd agent
python -m venv .venv
# Windows: .venv\Scripts\activate   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
# copy .env.example to .env and fill it in, then:
python -m uvicorn main:app --port 8080
```

Set `AGENT_URL` at the top of `app.js` to the agent's address. While it is empty,
the Ask screen stays hidden. The agent uses only the Supabase publishable key;
the Gemini key belongs in `.env` locally and in Secret Manager on Google Cloud.

## Colab analysis notebooks

- [Data cleaning and EDA](./EDA/Larkmoor_Data_Cleaning_EDA_commented.ipynb) profiles and cleans the supplied data, validates changes, and performs exploratory analysis.
- [XGBoost modeling and performance evaluation](./Model/Larkmoor_XGBoost_Promo_Loss_Model_commented.ipynb) builds and evaluates the promotion-loss model.

## Deploy

Import the repository in Vercel and deploy it as a static project. No environment variables or build step are required.

## Supabase environment

For the Supabase Next.js helpers, set these values in `.env.local`:

- `NEXT_PUBLIC_SUPABASE_URL`
- `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY`

`NEXT_PUBLIC_SUPABASE_ANON_KEY` is also supported as a fallback for projects that use a legacy anonymous key.
