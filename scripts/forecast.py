from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import loguniform, randint, uniform
from sqlalchemy import create_engine
from sklearn.compose import ColumnTransformer
from sklearn.model_selection import RandomizedSearchCV
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder
from xgboost import XGBRegressor

ROOT = Path(__file__).resolve().parents[1]

CATEGORICAL_FEATURES = ["mechanic", "category", "region"]
NUMERIC_FEATURES = [
    "discount_pct",
    "display_required",
    "vendor_funding_per_unit",
    "weeks",
    "baseline_units",
    "month",
]
FEATURES = CATEGORICAL_FEATURES + NUMERIC_FEATURES
DISPLAY_PROBABILITY = {"North": 0.77, "Central": 0.77, "South": 0.47}
RANDOM_SEED = 42
CHANGE_OPTIONS = [
    ("TPR", 15),
    ("TPR", 20),
    ("TPR", 25),
    ("TPR", 30),
    ("MULTIBUY", 20),
    ("MULTIBUY", 25),
    ("MULTIBUY", 33),
    ("BOGO", 50),
]


def database_engine():
    database_url = os.environ["DATABASE_URL"]
    database_url = database_url.replace(
        "postgresql://",
        "postgresql+psycopg://",
        1,
    )
    return create_engine(database_url, pool_pre_ping=True)


def read_database_snapshot():
    engine = database_engine()
    try:
        connection = engine.connect().execution_options(
            isolation_level="REPEATABLE READ"
        )
        with connection:
            with connection.begin():
                return {
                    "lift": pd.read_sql(
                        "select * from promo_store_week_lift",
                        connection,
                    ),
                    "promotions": pd.read_sql(
                        "select * from promotions",
                        connection,
                    ),
                    "products": pd.read_sql(
                        "select * from products",
                        connection,
                    ),
                    "stores": pd.read_sql(
                        "select * from stores",
                        connection,
                    ),
                    "sales": pd.read_sql(
                        "select * from sales_weekly",
                        connection,
                    ),
                }
    finally:
        engine.dispose()


def to_bool(values):
    if pd.api.types.is_bool_dtype(values):
        return values.astype(bool)
    return values.astype(str).str.lower().map({"true": True, "false": False})


def time_folds(data, n_folds=4, min_train_frac=0.4):
    starts = np.sort(data["week_start"].unique())
    cut_points = np.linspace(
        int(len(starts) * min_train_frac), len(starts), n_folds + 1
    ).astype(int)
    positions = np.arange(len(data))
    folds = []

    for index in range(n_folds):
        train_until = starts[cut_points[index] - 1]
        validate_until = starts[
            min(cut_points[index + 1], len(starts)) - 1
        ]
        train = positions[(data["week_start"] <= train_until).values]
        validate = positions[
            (
                (data["week_start"] > train_until)
                & (data["week_start"] <= validate_until)
            ).values
        ]
        folds.append((train, validate))

    return folds


def prepare_training_data(lift, promotions, products, stores):
    promo_columns = [
        "event_id",
        "mechanic",
        "discount_pct",
        "display_required",
        "vendor_funding_per_unit",
        "weeks",
    ]
    lift = lift.drop(
        columns=[
            "mechanic",
            "discount_pct",
            "display_required",
            "vendor_funding_per_unit",
            "weeks",
            "category",
            "region",
        ],
        errors="ignore",
    )

    training = (
        lift.merge(
            promotions[promo_columns],
            on="event_id",
            how="inner",
            validate="many_to_one",
        )
        .merge(
            products[["sku", "category"]],
            on="sku",
            how="inner",
            validate="many_to_one",
        )
        .merge(
            stores[["store_id", "region"]],
            on="store_id",
            how="inner",
            validate="many_to_one",
        )
    )

    training["week_start"] = pd.to_datetime(training["week_start"])
    training["display_required"] = to_bool(training["display_required"])
    training["month"] = training["week_start"].dt.month
    training["target_lift_ratio"] = (
        training["units"] / training["baseline_units"]
    )
    training = training[
        (training["baseline_units"] > 0)
        & (training["units"] >= 0)
        & np.isfinite(training["target_lift_ratio"])
    ].copy()

    return training.sort_values(
        ["week_start", "event_id", "store_id"]
    ).reset_index(drop=True)


def train_model(training):
    preprocess = ColumnTransformer(
        [
            (
                "categorical",
                OneHotEncoder(handle_unknown="ignore", sparse_output=False),
                CATEGORICAL_FEATURES,
            ),
            ("numeric", "passthrough", NUMERIC_FEATURES),
        ]
    )
    pipeline = Pipeline(
        [
            ("preprocess", preprocess),
            (
                "model",
                XGBRegressor(
                    objective="reg:squarederror",
                    eval_metric="rmse",
                    random_state=RANDOM_SEED,
                    n_jobs=-1,
                    tree_method="hist",
                ),
            ),
        ]
    )

    param_dist = {
        "model__n_estimators": randint(100, 700),
        "model__learning_rate": loguniform(0.01, 0.3),
        "model__max_depth": randint(2, 8),
        "model__min_child_weight": randint(1, 15),
        "model__subsample": uniform(0.6, 0.4),
        "model__colsample_bytree": uniform(0.4, 0.6),
        "model__gamma": uniform(0, 5),
        "model__reg_alpha": loguniform(1e-3, 10),
        "model__reg_lambda": loguniform(0.1, 20),
    }
    search = RandomizedSearchCV(
        pipeline,
        param_distributions=param_dist,
        n_iter=60,
        scoring="neg_root_mean_squared_error",
        refit=True,
        cv=time_folds(training),
        random_state=RANDOM_SEED,
        n_jobs=1,
        verbose=0,
        return_train_score=True,
    )
    search.fit(training[FEATURES], training["target_lift_ratio"])
    print(f"Best CV RMSE: {-search.best_score_:0.3f}")
    return search.best_estimator_


def baseline_units_for_store(sales, sku, store_id, start, weeks):
    prior = sales[
        (sales["store_id"] == store_id)
        & (sales["sku"] == sku)
        & (sales["event_id"] == "")
        & (sales["week_start"] >= start - pd.Timedelta(days=56))
        & (sales["week_start"] < start)
    ].sort_values("week_start", ascending=False)

    if prior.empty:
        prior = sales[
            (sales["sku"] == sku) & (sales["event_id"] == "")
        ].sort_values("week_start", ascending=False).head(160)

    if prior.empty:
        return 0.0

    return float(prior.head(8)["units"].mean()) * weeks


def build_feature_rows(promotions, products, stores, sales):
    latest_week = pd.to_datetime(promotions["start_week_of"]).max()
    upcoming = promotions[
        pd.to_datetime(promotions["start_week_of"]) == latest_week
    ].copy()
    upcoming["start_week_of"] = pd.to_datetime(upcoming["start_week_of"])
    upcoming["display_required"] = to_bool(upcoming["display_required"])

    rows = []
    for promo in upcoming.to_dict("records"):
        eligible_stores = (
            stores
            if promo["region_scope"] == "All"
            else stores[stores["region"] == promo["region_scope"]]
        )
        product = products[products["sku"] == promo["sku"]].iloc[0]

        for store in eligible_stores.to_dict("records"):
            baseline_units = baseline_units_for_store(
                sales,
                promo["sku"],
                store["store_id"],
                promo["start_week_of"],
                int(promo["weeks"]),
            )
            rows.append(
                {
                    "event_id": promo["event_id"],
                    "regular_price": float(product["regular_price"]),
                    "unit_cost": float(product["unit_cost"]),
                    "discount_pct": float(promo["discount_pct"]),
                    "mechanic": promo["mechanic"],
                    "display_required": bool(promo["display_required"]),
                    "vendor_funding_per_unit": float(
                        promo["vendor_funding_per_unit"]
                    ),
                    "category": product["category"],
                    "region": store["region"],
                    "weeks": int(promo["weeks"]),
                    "baseline_units": baseline_units,
                    "month": promo["start_week_of"].month,
                }
            )

    return upcoming, pd.DataFrame(rows)


def build_forecasts(model, upcoming, feature_rows):
    forecasts = []

    for promo in upcoming.to_dict("records"):
        event_rows = feature_rows[feature_rows["event_id"] == promo["event_id"]]
        predicted_ratios = model.predict(event_rows[FEATURES])
        baseline_units = event_rows["baseline_units"].to_numpy()
        pred_units = float(np.sum(baseline_units * predicted_ratios))

        regular_price = float(promo["regular_price"])
        unit_cost = float(promo["unit_cost"])
        promo_price = regular_price * (
            1 - float(promo["discount_pct"]) / 100
        )
        predicted_sales = pred_units * promo_price
        baseline_gm = float(
            np.sum(
                baseline_units
                * (event_rows["regular_price"] - event_rows["unit_cost"])
            )
        )
        promo_gm = pred_units * (promo_price - unit_cost)

        exp_funding = 0.0
        for region in event_rows["region"].unique():
            region_rows = event_rows[event_rows["region"] == region]
            region_ratio = predicted_ratios[
                event_rows["region"].to_numpy() == region
            ]
            region_units = float(
                np.sum(region_rows["baseline_units"].to_numpy() * region_ratio)
            )
            prob = (
                DISPLAY_PROBABILITY[region]
                if promo["display_required"]
                else 1.0
            )
            exp_funding += (
                region_units
                * float(promo["vendor_funding_per_unit"])
                * prob
            )

        incr_gm = promo_gm + exp_funding - baseline_gm
        forecasts.append(
            {
                "event_id": promo["event_id"],
                "predicted_units": round(pred_units, 1),
                "predicted_sales": round(predicted_sales, 2),
                "baseline_gm": round(baseline_gm, 2),
                "forecast_incremental_gm": round(incr_gm, 2),
            }
        )

    return sorted(forecasts, key=lambda item: item["event_id"])


def build_scenarios(model, upcoming, feature_rows):
    """Predict units by region for each alternative offer.

    Assumes the vendor keeps funding the same share of the discount.
    """
    scenarios = {}
    for promo in upcoming.to_dict("records"):
        rows = feature_rows[feature_rows["event_id"] == promo["event_id"]]
        discount = float(promo["discount_pct"])
        if discount == 0:
            scenarios[promo["event_id"]] = []
            continue
        price = float(promo["regular_price"])
        funding = float(promo["vendor_funding_per_unit"])
        funding_share = funding / (price * discount / 100)
        options = []
        for mechanic, option_discount in CHANGE_OPTIONS:
            if (mechanic, option_discount) == (promo["mechanic"], discount):
                continue
            option_funding = funding_share * price * option_discount / 100
            option_rows = rows.assign(
                mechanic=mechanic,
                discount_pct=float(option_discount),
                vendor_funding_per_unit=option_funding,
            )
            units = option_rows["baseline_units"].to_numpy() * model.predict(
                option_rows[FEATURES]
            )
            options.append(
                {
                    "mechanic": mechanic,
                    "discount_pct": option_discount,
                    "funding_per_unit": round(option_funding, 2),
                    "units": {
                        region: round(
                            float(units[(rows["region"] == region).to_numpy()].sum()), 1
                        )
                        for region in rows["region"].unique()
                    },
                }
            )
        scenarios[promo["event_id"]] = options
    return scenarios


def write_to_supabase(forecasts):
    supabase_url = os.environ.get("SUPABASE_URL")
    supabase_key = os.environ.get("SUPABASE_SECRET_KEY") or os.environ.get(
        "SUPABASE_SERVICE_ROLE_KEY"
    )

    if not supabase_url and not supabase_key:
        print("Skipping Supabase upload: SUPABASE_URL and key are not set")
        return
    if not supabase_url or not supabase_key:
        raise RuntimeError(
            "Both SUPABASE_URL and SUPABASE_SECRET_KEY "
            "(or SUPABASE_SERVICE_ROLE_KEY) are required"
        )

    from supabase import create_client

    updated_at = datetime.now(timezone.utc).isoformat()
    rows = [{**forecast, "updated_at": updated_at} for forecast in forecasts]
    response = (
        create_client(supabase_url, supabase_key)
        .table("promo_forecasts")
        .upsert(rows, on_conflict="event_id")
        .execute()
    )
    print(f"Upserted {len(response.data)} forecasts to promo_forecasts")


def main():
    snapshot = read_database_snapshot()
    training = prepare_training_data(
        snapshot["lift"],
        snapshot["promotions"],
        snapshot["products"],
        snapshot["stores"],
    )
    model = train_model(training)

    promotions = snapshot["promotions"]
    products = snapshot["products"]
    stores = snapshot["stores"]
    sales = snapshot["sales"].copy()
    sales["event_id"] = sales["event_id"].fillna("")
    sales["week_start"] = pd.to_datetime(sales["week_start"])

    upcoming, feature_rows = build_feature_rows(
        promotions, products, stores, sales
    )
    upcoming = upcoming.merge(
        products[["sku", "regular_price", "unit_cost"]],
        on="sku",
        how="left",
        validate="many_to_one",
    )

    forecasts = build_forecasts(model, upcoming, feature_rows)
    scenarios = build_scenarios(model, upcoming, feature_rows)
    for forecast in forecasts:
        forecast["scenarios"] = scenarios[forecast["event_id"]]
    write_to_supabase(forecasts)


if __name__ == "__main__":
    main()
