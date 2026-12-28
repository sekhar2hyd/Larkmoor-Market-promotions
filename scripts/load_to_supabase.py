"""Load the repository CSV extracts into Supabase with PostgreSQL upserts."""

import os
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import MetaData, Table, create_engine, inspect, text
from sqlalchemy.dialects.postgresql import insert

ROOT_DIR = Path(__file__).resolve().parents[1]
SEED_DIR = ROOT_DIR / "seed"
CLEANED_SALES_PATH = (
    ROOT_DIR / "EDA" / "larkmoor_clean" / "sales_weekly_clean.csv"
)
LIFT_PATH = (
    ROOT_DIR / "EDA" / "larkmoor_clean" / "promo_store_week_lift.csv"
)
DEPENDENCY_ORDER = ("products", "stores", "promotions")
BATCH_SIZE = 1_000


def _csv_paths_in_load_order(data_dir: Path) -> list[Path]:
    csv_paths = {
        path.stem: path
        for path in data_dir.glob("*.csv")
        if path.stem != "sales_weekly"
    }
    csv_paths["sales_weekly"] = CLEANED_SALES_PATH
    ordered = [
        csv_paths.pop(name)
        for name in DEPENDENCY_ORDER
        if name in csv_paths
    ]
    ordered.extend(sorted(csv_paths.values(), key=lambda path: path.name))
    return ordered


def _load_csv(
    csv_path: Path,
    engine: Any,
) -> None:
    table_name = (
        "sales_weekly"
        if csv_path == CLEANED_SALES_PATH
        else csv_path.stem
    )
    table = Table(
        table_name,
        MetaData(),
        autoload_with=engine,
        schema="public",
    )
    primary_key = inspect(engine).get_pk_constraint(
        table_name,
        schema="public",
    )["constrained_columns"]

    print(f"Loading {csv_path.name} -> {table_name}")
    total_rows = 0
    csv_chunks = pd.read_csv(csv_path, chunksize=BATCH_SIZE)
    for chunk in csv_chunks:
        normalized = chunk.astype(object).where(pd.notna(chunk), None)
        rows = normalized.to_dict(orient="records")
        with engine.begin() as connection:
            statement = insert(table).values(rows)
            if primary_key:
                update_columns = {
                    key: statement.excluded[key]
                    for key in chunk.columns
                    if key not in primary_key
                }
                statement = statement.on_conflict_do_update(
                    index_elements=primary_key,
                    set_=update_columns,
                )
            connection.execute(statement)
        total_rows += len(rows)

    print(f"Loaded {total_rows} rows")


def main() -> None:
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is required")

    csv_paths = _csv_paths_in_load_order(SEED_DIR)
    if not csv_paths:
        raise RuntimeError(f"No CSV files found in {SEED_DIR}")

    database_url = database_url.replace(
        "postgresql://",
        "postgresql+psycopg://",
        1,
    )
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        for csv_path in csv_paths:
            _load_csv(csv_path, engine)
        pd.read_csv(LIFT_PATH).to_sql(
            "promo_store_week_lift",
            engine,
            schema="public",
            if_exists="replace",
            index=False,
        )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "alter table public.promo_store_week_lift "
                    "enable row level security"
                )
            )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
