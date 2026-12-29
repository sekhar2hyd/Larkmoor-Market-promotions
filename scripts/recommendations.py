"""Build promotion recommendations from a pandas snapshot."""

import os
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import create_engine


REGIONS = ("North", "Central", "South")
OUTPUT_REGION_ORDER = ("North", "South", "Central")
DISPLAY_PROBABILITY = {"North": 0.77, "Central": 0.77, "South": 0.47}


def _swap(rows, left, right):
    if left != right:
        rows[left], rows[right] = rows[right], rows[left]


def _sum(values):
    total = 0.0
    for value in values:
        total += value
    return total


def _swap_if_greater(rows, key, left, right):
    if left != right and key(rows[left]) > key(rows[right]):
        _swap(rows, left, right)


def _heapsort(rows, key, left, right):
    length = right - left + 1

    def down_heap(index, heap_length):
        value = key(rows[left + index - 1])
        while index <= heap_length // 2:
            child = 2 * index
            if (
                child < heap_length
                and key(rows[left + child - 1])
                < key(rows[left + child])
            ):
                child += 1
            if not value < key(rows[left + child - 1]):
                break
            rows[left + index - 1] = rows[left + child - 1]
            index = child
        rows[left + index - 1] = value

    for index in range(length // 2, 0, -1):
        down_heap(index, length)
    for index in range(length, 1, -1):
        _swap(rows, left, left + index - 1)
        down_heap(1, index - 1)


def _depth_limited_quicksort(rows, key, left, right, depth):
    while True:
        if depth == 0:
            _heapsort(rows, key, left, right)
            return

        index = left
        right_index = right
        middle = index + ((right_index - index) >> 1)
        _swap_if_greater(rows, key, index, middle)
        _swap_if_greater(rows, key, index, right_index)
        _swap_if_greater(rows, key, middle, right_index)
        pivot = key(rows[middle])

        while True:
            while key(rows[index]) < pivot:
                index += 1
            while pivot < key(rows[right_index]):
                right_index -= 1
            if index > right_index:
                break
            if index < right_index:
                _swap(rows, index, right_index)
            index += 1
            right_index -= 1
            if index > right_index:
                break

        depth -= 1
        if right_index - left <= right - index:
            if left < right_index:
                _depth_limited_quicksort(
                    rows,
                    key,
                    left,
                    right_index,
                    depth,
                )
            left = index
        else:
            if index < right:
                _depth_limited_quicksort(
                    rows,
                    key,
                    index,
                    right,
                    depth,
                )
            right = right_index

        if left >= right:
            return


def _powershell_sort(rows, key, descending=False):
    sorted_rows = list(rows)
    if len(sorted_rows) > 1:
        if descending:
            sort_key = lambda row: _DescendingKey(key(row))
        else:
            sort_key = lambda row: key(row)
        _depth_limited_quicksort(
            sorted_rows,
            sort_key,
            0,
            len(sorted_rows) - 1,
            32,
        )
    return sorted_rows


class _DescendingKey:
    def __init__(self, value):
        self.value = value

    def __lt__(self, other):
        return self.value > other.value

    def __gt__(self, other):
        return self.value < other.value


def _round_number(value, digits):
    power = 10 ** digits
    rounded = round(float(value) * power) / power
    if rounded == int(rounded):
        return int(rounded)
    return rounded


def _as_date(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _as_bool(value):
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def _exec_rate(rows):
    needed = [r for r in rows if r["display_needed"]]
    return _sum(r["executed"] for r in needed) / len(needed) if needed else 1.0


def build_recommendations(
    products,
    stores,
    promotions,
    sales,
    execution,
    claims,
    forecasts,
):
    """Return recommendations in the same shape as the original build."""
    products_by_sku = products.set_index("sku").to_dict("index")
    store_rows = stores.to_dict("records")
    forecast_by_event = forecasts.set_index("event_id").to_dict("index")

    sales = sales.copy()
    sales["week_start"] = pd.to_datetime(sales["week_start"])
    sales["event_id"] = sales["event_id"].fillna("")

    sales_by_store_sku = {}
    sales_by_event = {}
    sales_by_sku = {}
    for row in sales.to_dict("records"):
        event_id = str(row["event_id"])
        store_sku_key = (str(row["store_id"]), str(row["sku"]))
        sales_by_store_sku.setdefault(store_sku_key, []).append(row)
        sales_by_sku.setdefault(str(row["sku"]), []).append(row)
        if event_id:
            event_key = (
                event_id,
                str(row["store_id"]),
                str(row["sku"]),
            )
            sales_by_event.setdefault(event_key, []).append(row)

    execution_by_event_store = {}
    for row in execution.to_dict("records"):
        key = (str(row["event_id"]), str(row["store_id"]))
        execution_by_event_store[key] = row

    funding_by_event = {}
    for row in claims.to_dict("records"):
        if row["status"] == "Paid":
            event_id = str(row["event_id"])
            funding_by_event[event_id] = (
                funding_by_event.get(event_id, 0.0)
                + float(row["amount"])
            )

    region_by_store = {
        str(s["store_id"]): str(s["region"]) for s in store_rows
    }
    paid_by_event_region = {}
    for row in claims.to_dict("records"):
        if row["status"] == "Paid":
            key = (
                str(row["event_id"]),
                region_by_store.get(str(row["store_id"])),
            )
            paid_by_event_region[key] = (
                paid_by_event_region.get(key, 0.0) + float(row["amount"])
            )

    fallback_by_sku = {}
    for sku, rows in sales_by_sku.items():
        baseline_rows = [
            row for row in rows if row["event_id"] == ""
        ]
        baseline_rows = _powershell_sort(
            baseline_rows,
            key=lambda row: row["week_start"],
            descending=True,
        )
        fallback_rows = baseline_rows[:160]
        fallback_by_sku[sku] = (
            float(
                pd.Series(
                    [row["units"] for row in fallback_rows],
                    dtype="float64",
                ).mean()
            )
            if fallback_rows
            else 0.0
        )

    recommendations = []
    for promo in promotions.to_dict("records"):
        product = products_by_sku.get(str(promo["sku"]))
        if product is None:
            continue

        start = pd.Timestamp(promo["start_week_of"])
        weeks = int(promo["weeks"])
        scope = str(promo["region_scope"])
        event_id = str(promo["event_id"])
        sku = str(promo["sku"])
        eligible_stores = [
            store
            for store in store_rows
            if scope == "All"
            or str(store["region"]) == scope
        ]

        store_totals = []
        for store in eligible_stores:
            store_id = str(store["store_id"])
            store_sales = sales_by_store_sku.get((store_id, sku), [])
            baseline_rows = [
                row
                for row in store_sales
                if row["event_id"] == ""
                and start - pd.Timedelta(days=56)
                <= row["week_start"]
                < start
            ]
            baseline_rows = _powershell_sort(
                baseline_rows,
                key=lambda row: row["week_start"],
                descending=True,
            )
            baseline_rows = baseline_rows[:8]
            if baseline_rows:
                baseline_per_week = float(
                    pd.Series(
                        [row["units"] for row in baseline_rows],
                        dtype="float64",
                    ).mean()
                )
            else:
                baseline_per_week = fallback_by_sku.get(sku, 0.0)

            actual_rows = sales_by_event.get(
                (event_id, store_id, sku),
                [],
            )
            store_totals.append(
                {
                    "region": str(store["region"]),
                    "baseline_units": baseline_per_week * weeks,
                    "actual_units": _sum(
                        float(row["units"]) for row in actual_rows
                    ),
                    "actual_sales": _sum(
                        float(row["net_sales"]) for row in actual_rows
                    ),
                    "actual_rows": actual_rows,
                    "executed": (
                        execution_by_event_store.get(
                            (event_id, store_id),
                            {},
                        ).get("display_executed")
                        == "Yes"
                    ),
                    "display_needed": (
                        execution_by_event_store.get((event_id, store_id), {})
                        .get("display_executed")
                        != "Not required"
                    ),
                    "baseline_sample": bool(baseline_rows),
                }
            )

        is_pending = not any(s["actual_rows"] for s in store_totals)
        if is_pending and event_id in forecast_by_event:
            f = forecast_by_event[event_id]
            total_base = (
                _sum(s["baseline_units"] for s in store_totals) or 1.0
            )
            for s in store_totals:
                share = s["baseline_units"] / total_base
                s["actual_rows"] = [
                    {
                        "units": f["predicted_units"] * share,
                        "net_sales": f["predicted_sales"] * share,
                    }
                ]

        regular_price = float(product["regular_price"])
        unit_cost = float(product["unit_cost"])
        baseline_units = _sum(
            row["baseline_units"] for row in store_totals
        )
        actual_units = _sum(
            float(row["units"])
            for store in store_totals
            for row in store["actual_rows"]
        )
        actual_sales = _sum(
            float(row["net_sales"])
            for store in store_totals
            for row in store["actual_rows"]
        )
        baseline_gm = baseline_units * (regular_price - unit_cost)
        actual_gm = actual_sales - actual_units * unit_cost
        paid_funding = funding_by_event.get(event_id, 0.0)

        region_metrics_by_region = {}
        for region in REGIONS:
            region_totals = [
                row
                for row in store_totals
                if row["region"] == region
            ]
            region_baseline_units = _sum(
                row["baseline_units"] for row in region_totals
            )
            region_actual_units = _sum(
                float(row["units"])
                for store in region_totals
                for row in store["actual_rows"]
            )
            region_actual_sales = _sum(
                float(row["net_sales"])
                for store in region_totals
                for row in store["actual_rows"]
            )
            region_baseline_gm = region_baseline_units * (
                regular_price - unit_cost
            )
            region_actual_gm = (
                region_actual_sales - region_actual_units * unit_cost
            )
            promised_funding = (
                region_actual_units
                * float(promo["vendor_funding_per_unit"])
            )
            display_required = _as_bool(promo["display_required"])
            display_probability = (
                DISPLAY_PROBABILITY[region] if display_required else 1.0
            )
            if is_pending:
                expected_funding = (
                    promised_funding * display_probability
                )
            else:
                expected_funding = paid_by_event_region.get(
                    (event_id, region),
                    0.0,
                )
            region_incremental_gm = (
                region_actual_gm
                + expected_funding
                - region_baseline_gm
            )
            region_execution_rate = _exec_rate(region_totals)
            region_target = 0.10 * region_baseline_gm
            region_decision = (
                "APPROVE"
                if region_incremental_gm >= region_target
                and region_execution_rate >= 0.70
                else "CHECK"
                if region_incremental_gm > 0
                else "REJECT"
            )
            region_reason = (
                "Incremental GM is positive and display probability "
                "is at least 70%. "
                if region_decision == "APPROVE"
                else "Incremental GM is positive, but display "
                "probability is below 70%. "
                if region_decision == "CHECK"
                else "Incremental GM is negative."
            )
            region_metrics_by_region[region] = {
                "baseline_gm": _round_number(region_baseline_gm, 2),
                "actual_gm": _round_number(region_actual_gm, 2),
                "baseline_units": _round_number(
                    region_baseline_units,
                    1,
                ),
                "actual_units": _round_number(region_actual_units, 1),
                "incremental_units": _round_number(
                    region_actual_units - region_baseline_units,
                    1,
                ),
                "promised_funding": _round_number(
                    promised_funding,
                    2,
                ),
                "display_probability": _round_number(
                    display_probability * 100,
                    1,
                ),
                "expected_funding": _round_number(
                    expected_funding,
                    2,
                ),
                "incremental_gm": _round_number(
                    region_incremental_gm,
                    2,
                ),
                "execution_rate": _round_number(
                    region_execution_rate * 100,
                    1,
                ),
                "decision": region_decision,
                "reason": region_reason.rstrip(),
            }

        region_metrics = {
            region: region_metrics_by_region[region]
            for region in OUTPUT_REGION_ORDER
        }
        incremental_gm = _sum(
            metric["incremental_gm"]
            for metric in region_metrics.values()
        )
        promised_funding = _sum(
            metric["promised_funding"]
            for metric in region_metrics.values()
        )
        expected_funding = _sum(
            metric["expected_funding"]
            for metric in region_metrics.values()
        )
        execution_rate = _exec_rate(store_totals)
        baseline_coverage = (
            _sum(row["baseline_sample"] for row in store_totals)
            / len(store_totals)
            if store_totals
            else 0.0
        )
        confidence = min(
            99,
            int(
                round(
                    (
                        max(0.35, execution_rate) * 0.55
                        + max(0.25, baseline_coverage) * 0.45
                    )
                    * 100
                )
            ),
        )
        target_gm = 0.10 * baseline_gm
        decision = (
            "APPROVE"
            if incremental_gm >= target_gm and execution_rate >= 0.70
            else "CHECK"
            if incremental_gm > 0
            else "REJECT"
        )
        target_gm = baseline_gm * 0.10
        if incremental_gm <= 0:
            reason = (
                "Incremental GM is negative after expected vendor funding."
                if promised_funding > 0
                else "Incremental GM is negative; lift does not cover the discount."
            )
        elif incremental_gm < target_gm:
            reason = "Margin is positive but below the 10% target."
        elif execution_rate < 0.70:
            reason = (
                f"Meets the 10% target, but display execution is "
                f"{execution_rate:.0%} (needs 70%)."
            )
        else:
            reason = "Meets the 10% target with at least 70% display execution."
        reason = reason.rstrip()
        if is_pending:
            reason = "Forecast-based (no sales yet): " + reason

        recommendations.append(
            {
                "event_id": event_id,
                "sku": sku,
                "name": product["description"],
                "category": product["category"],
                "subcategory": product["subcategory"],
                "brand": product["brand"],
                "start_week": _as_date(promo["start_week_of"]),
                "weeks": weeks,
                "mechanic": promo["mechanic"],
                "discount_pct": int(float(promo["discount_pct"])),
                "region_scope": scope,
                "display_required": _as_bool(
                    promo["display_required"]
                ),
                "regular_price": _round_number(regular_price, 2),
                "unit_cost": _round_number(unit_cost, 2),
                "baseline_units": _round_number(baseline_units, 1),
                "actual_units": _round_number(actual_units, 1),
                "incremental_units": _round_number(
                    actual_units - baseline_units,
                    1,
                ),
                "baseline_gm": _round_number(baseline_gm, 2),
                "actual_gm": _round_number(actual_gm, 2),
                "paid_vendor_funding": _round_number(paid_funding, 2),
                "promised_funding": _round_number(
                    promised_funding,
                    2,
                ),
                "risk_adjusted_vendor_funding": _round_number(
                    expected_funding,
                    2,
                ),
                "incremental_gm": _round_number(incremental_gm, 2),
                "execution_rate": _round_number(
                    execution_rate * 100,
                    1,
                ),
                "baseline_coverage": _round_number(
                    baseline_coverage * 100,
                    1,
                ),
                "confidence": confidence,
                "decision": decision,
                "reason": reason,
                "region_metrics": region_metrics,
            }
        )

    return recommendations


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
                    "products": pd.read_sql(
                        "select * from products",
                        connection,
                    ),
                    "stores": pd.read_sql(
                        "select * from stores",
                        connection,
                    ),
                    "promotions": pd.read_sql(
                        "select * from promotions",
                        connection,
                    ),
                    "forecasts": pd.read_sql(
                        "select event_id, predicted_units, predicted_sales "
                        "from promo_forecasts",
                        engine,
                    ),
                    "sales": pd.read_sql(
                        "select * from sales_weekly",
                        connection,
                    ),
                    "execution": pd.read_sql(
                        "select * from promo_execution",
                        connection,
                    ),
                    "claims": pd.read_sql(
                        "select * from vendor_claims",
                        connection,
                    ),
                }
    finally:
        engine.dispose()


def write_to_supabase(recommendations):
    supabase_url = os.environ.get("SUPABASE_URL")
    supabase_key = os.environ.get("SUPABASE_SECRET_KEY") or os.environ.get(
        "SUPABASE_SERVICE_ROLE_KEY"
    )

    if not supabase_url and not supabase_key:
        print(
            "Skipping recommendations upload: "
            "SUPABASE_URL and key are not set"
        )
        return
    if not supabase_url or not supabase_key:
        raise RuntimeError(
            "Both SUPABASE_URL and SUPABASE_SECRET_KEY "
            "(or SUPABASE_SERVICE_ROLE_KEY) are required"
        )

    from supabase import create_client

    updated_at = datetime.now(timezone.utc).isoformat()
    rows = [
        {**recommendation, "updated_at": updated_at}
        for recommendation in recommendations
    ]
    response = (
        create_client(supabase_url, supabase_key)
        .table("promo_recommendations")
        .upsert(rows, on_conflict="event_id")
        .execute()
    )
    print(
        f"Upserted {len(response.data)} recommendations "
        "to promo_recommendations"
    )


def main():
    snapshot = read_database_snapshot()
    recommendations = build_recommendations(
        snapshot["products"],
        snapshot["stores"],
        snapshot["promotions"],
        snapshot["sales"],
        snapshot["execution"],
        snapshot["claims"],
        snapshot["forecasts"],
    )
    write_to_supabase(recommendations)


if __name__ == "__main__":
    main()
