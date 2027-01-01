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


def _promotion_end(promo):
    return pd.Timestamp(promo["start_week_of"]) + pd.Timedelta(
        weeks=int(promo["weeks"])
    )


def _promotion_active(promo, store, week):
    start = pd.Timestamp(promo["start_week_of"])
    end = _promotion_end(promo)
    scope = str(promo["region_scope"])
    return (
        scope == "All"
        or str(store["region"]) == scope
    ) and start <= week < end


def _active_promotions(promotions, store, week, subcategory=None):
    return [
        promo
        for promo in promotions
        if (subcategory is None or promo["subcategory"] == subcategory)
        and _promotion_active(promo, store, week)
    ]


MIN_PAST_RUNS = 2


def _money(value):
    return f"{'-' if value < 0 else '+'}${abs(value):,.0f}"


def add_advice(recommendations, forecasts, loss_rates):
    """Add keep / change / drop advice to upcoming promotions."""
    scenarios = (
        forecasts.set_index("event_id")["scenarios"].to_dict()
        if "scenarios" in forecasts
        else {}
    )
    past = [r for r in recommendations if r["measurement"] == "measured"]

    for rec in recommendations:
        rec.update(advice=None, advice_text=None, change_to=None, change_gain=None)
        if rec["measurement"] != "forecast":
            continue

        metrics = rec["region_metrics"]
        current = float(rec["incremental_gm"])

        if rec["decision"] == "APPROVE":
            rec["advice"] = "KEEP"
            rec["advice_text"] = "Run as planned."
            continue

        # Weak baseline: never suggest a new price, only protect the funding.
        if rec["low_confidence"] and rec["decision"] == "CHECK":
            weak = {
                region: m["promised_funding"] - m["expected_funding"]
                for region, m in metrics.items()
                if m["promised_funding"] > 0 and m["execution_rate"] < 70
            }
            rec["advice"] = "KEEP"
            rec["advice_text"] = (
                f"Keep the offer, but confirm displays in {' and '.join(weak)} "
                f"first. About ${sum(weak.values()):,.0f} of vendor funding "
                "is at risk there."
                if weak
                else "Keep the offer. The baseline is too weak to suggest "
                "a new price."
            )
            continue

        is_private_label = rec["brand"] == "Larkmoor"
        margin = rec["regular_price"] - rec["unit_cost"]
        best = None
        options = scenarios.get(rec["event_id"])
        for option in options if isinstance(options, list) else []:
            runs = [
                r["incremental_gm"] / r["baseline_gm"]
                for r in past
                if r["subcategory"] == rec["subcategory"]
                and (r["brand"] == "Larkmoor") == is_private_label
                and r["mechanic"] == option["mechanic"]
                and r["discount_pct"] == option["discount_pct"]
                and r["baseline_gm"] > 0
            ]
            if len(runs) < MIN_PAST_RUNS or pd.Series(runs).median() <= 0:
                continue

            promo_price = rec["regular_price"] * (1 - option["discount_pct"] / 100)
            net = 0.0
            for region, units in option["units"].items():
                base = float(metrics[region]["baseline_units"])
                show_rate = (
                    DISPLAY_PROBABILITY[region] if rec["display_required"] else 1.0
                )
                net += (
                    units * (promo_price - rec["unit_cost"])
                    - base * margin
                    + units * option["funding_per_unit"] * show_rate
                    + (units - base) * loss_rates[rec["event_id"]]
                )
            if best is None or net > best["net"]:
                best = {**option, "net": net, "past_runs": len(runs)}

        needed_gain = max(100.0, 0.10 * float(rec["baseline_gm"]))
        if best and best["net"] > 0 and best["net"] - current >= needed_gain:
            gain = best["net"] - current
            label = f"{best['mechanic']} {best['discount_pct']}%"
            rec["advice"] = "CHANGE"
            rec["change_to"] = label
            rec["change_gain"] = _round_number(gain, 2)
            rec["advice_text"] = (
                f"Change to {label}: {_money(best['net'])} instead of "
                f"{_money(current)}. Past offers like "
                f"this ({best['past_runs']}) typically made money. Needs the vendor to fund "
                f"about ${best['funding_per_unit']:.2f} a unit."
                if best["funding_per_unit"] > 0
                else f"Change to {label}: {_money(best['net'])} instead of "
                f"{_money(current)}."
            )
        elif rec["decision"] == "REJECT":
            rec["advice"] = "DROP"
            rec["advice_text"] = "Drop it. No alternative with a track record makes it pay."
        else:
            rec["advice"] = "CHECK"
            rec["advice_text"] = (
                "About break-even. No alternative with a track record does "
                "clearly better."
            )

    return recommendations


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
    promo_records = promotions.to_dict("records")
    for promo in promo_records:
        product = products_by_sku.get(str(promo["sku"]))
        promo["subcategory"] = (
            product["subcategory"] if product is not None else ""
        )
        promo["brand"] = product["brand"] if product is not None else ""
        promo["start_week"] = pd.Timestamp(promo["start_week_of"])
        promo["end_week"] = _promotion_end(promo)

    promos_by_sku = {}
    promos_by_subcategory = {}
    for promo in promo_records:
        promos_by_sku.setdefault(str(promo["sku"]), []).append(promo)
        promos_by_subcategory.setdefault(
            str(promo["subcategory"]), []
        ).append(promo)

    region_by_store = {
        str(store["store_id"]): str(store["region"])
        for store in store_rows
    }
    forecast_by_event = forecasts.set_index("event_id").to_dict("index")

    sales = sales.copy()
    sales["week_start"] = pd.to_datetime(sales["week_start"])
    sales["event_id"] = sales["event_id"].fillna("")
    sales_max_week = pd.Timestamp(sales["week_start"].max())

    sales_by_store_sku = {}
    sales_by_event = {}
    sales_by_store_sku_week = {}
    for row in sales.to_dict("records"):
        event_id = str(row["event_id"])
        store_sku_key = (str(row["store_id"]), str(row["sku"]))
        sales_by_store_sku.setdefault(store_sku_key, []).append(row)
        sales_by_store_sku_week[
            (
                str(row["store_id"]),
                str(row["sku"]),
                pd.Timestamp(row["week_start"]),
            )
        ] = row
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

    store_by_id = {
        str(store["store_id"]): store for store in store_rows
    }
    baseline_cache = {}

    def clean_baseline_rows(store_id, sku, cutoff):
        cache_key = (store_id, sku, pd.Timestamp(cutoff))
        if cache_key in baseline_cache:
            return baseline_cache[cache_key]

        product = products_by_sku.get(sku)
        if product is None:
            baseline_cache[cache_key] = []
            return []

        store = store_by_id.get(store_id)
        if store is None:
            baseline_cache[cache_key] = []
            return []

        subcategory = str(product["subcategory"])
        brand = str(product["brand"])
        rows = []
        for row in sales_by_store_sku.get((store_id, sku), []):
            week = pd.Timestamp(row["week_start"])
            if row["event_id"] != "":
                continue

            prior_ends = [
                promo["end_week"]
                for promo in promos_by_sku.get(sku, [])
                if promo["end_week"] <= week
                and str(promo["region_scope"]) in ("All", str(store["region"]))
            ]
            if prior_ends and week < max(prior_ends) + pd.Timedelta(
                weeks=3
            ):
                continue

            sibling_promos = [
                promo
                for promo in promos_by_subcategory.get(subcategory, [])
                if str(promo["brand"]) != brand
                and _promotion_active(promo, store, week)
            ]
            if sibling_promos:
                continue

            rows.append(row)

        baseline_cache[cache_key] = rows
        return rows

    def baseline_per_week(store_id, sku, cutoff):
        rows = clean_baseline_rows(store_id, sku, cutoff)
        return (
            float(pd.Series([r["units"] for r in rows]).mean())
            if rows
            else 0.0
        )

    def eligible_stores(promo):
        scope = str(promo["region_scope"])
        return [
            store
            for store in store_rows
            if scope == "All" or str(store["region"]) == scope
        ]

    def sibling_promotion_active(sibling_sku, store, week):
        sibling_product = products_by_sku.get(sibling_sku)
        if sibling_product is None:
            return True

        for promo in promos_by_sku.get(sibling_sku, []):
            if _promotion_active(promo, store, week):
                return True
            if promo["end_week"] <= week < (
                promo["end_week"] + pd.Timedelta(weeks=3)
            ):
                return True
        return False

    loss_metrics = {}
    for promo in promo_records:
        event_id = str(promo["event_id"])
        sku = str(promo["sku"])
        product = products_by_sku.get(sku)
        if product is None:
            continue

        product_margin = (
            float(product["regular_price"]) - float(product["unit_cost"])
        )
        store_losses = {}
        followup_complete = (
            promo["end_week"] + pd.Timedelta(weeks=2)
            <= sales_max_week
        )
        for store in eligible_stores(promo):
            store_id = str(store["store_id"])
            stockup_gm = 0.0
            baseline = baseline_per_week(
                store_id,
                sku,
                pd.Timestamp(promo["start_week"]),
            )
            followup_rows = []
            for offset in range(3):
                week = promo["end_week"] + pd.Timedelta(weeks=offset)
                if any(
                    _promotion_active(target, store, week)
                    for target in promos_by_sku.get(sku, [])
                ):
                    break
                if any(
                    str(sibling["brand"]) != str(product["brand"])
                    and _promotion_active(sibling, store, week)
                    for sibling in promos_by_subcategory.get(
                        str(product["subcategory"]), []
                    )
                ):
                    continue

                row = sales_by_store_sku_week.get((store_id, sku, week))
                if row is None:
                    continue
                followup_rows.append(row)
                incremental_units = float(row["units"]) - baseline
                stockup_gm += incremental_units * product_margin

            sibling_gm = 0.0
            for offset in range(int(promo["weeks"])):
                week = promo["start_week"] + pd.Timedelta(weeks=offset)
                active_subcategory_promos = [
                    target
                    for target in promos_by_subcategory.get(
                        str(product["subcategory"]), []
                    )
                    if _promotion_active(target, store, week)
                ]
                split_count = len(active_subcategory_promos)
                if split_count == 0:
                    continue

                for sibling_sku, sibling_product in products_by_sku.items():
                    if (
                        str(sibling_product["subcategory"])
                        != str(product["subcategory"])
                        or str(sibling_product["brand"])
                        == str(product["brand"])
                    ):
                        continue
                    if sibling_promotion_active(
                        str(sibling_sku),
                        store,
                        week,
                    ):
                        continue

                    sibling_row = sales_by_store_sku_week.get(
                        (store_id, str(sibling_sku), week)
                    )
                    if sibling_row is None:
                        continue

                    sibling_baseline = baseline_per_week(
                        store_id,
                        str(sibling_sku),
                        pd.Timestamp(promo["start_week"]),
                    )
                    incremental_units = (
                        float(sibling_row["units"]) - sibling_baseline
                    )
                    sibling_margin = (
                        float(sibling_product["regular_price"])
                        - float(sibling_product["unit_cost"])
                    )
                    sibling_gm += (
                        incremental_units
                        * sibling_margin
                        / split_count
                    )

            store_losses[store_id] = {
                "stockup_gm": stockup_gm,
                "sibling_gm": sibling_gm,
                "promo_incremental_units": _sum(
                    float(row["units"]) - baseline
                    for row in sales_by_event.get(
                        (event_id, store_id, sku),
                        [],
                    )
                ),
            }

        loss_metrics[event_id] = {
            "stores": store_losses,
            "followup_complete": followup_complete,
        }

    historical_stockup_gm = {}
    historical_stockup_units = {}
    historical_sibling_gm = {}
    historical_sibling_units = {}
    for promo in promo_records:
        event_id = str(promo["event_id"])
        metrics = loss_metrics.get(event_id)
        if metrics is None or not metrics["followup_complete"]:
            continue
        subcategory = str(promo["subcategory"])
        for store_metrics in metrics["stores"].values():
            historical_stockup_gm[subcategory] = (
                historical_stockup_gm.get(subcategory, 0.0)
                + store_metrics["stockup_gm"]
            )
            historical_stockup_units[subcategory] = (
                historical_stockup_units.get(subcategory, 0.0)
                + store_metrics["promo_incremental_units"]
            )
            historical_sibling_gm[subcategory] = (
                historical_sibling_gm.get(subcategory, 0.0)
                + store_metrics["sibling_gm"]
            )
            historical_sibling_units[subcategory] = (
                historical_sibling_units.get(subcategory, 0.0)
                + store_metrics["promo_incremental_units"]
            )

    recommendations = []
    loss_rates = {}
    for promo in promo_records:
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
            baseline_rows = clean_baseline_rows(
                store_id,
                sku,
                start,
            )
            store_baseline_per_week = (
                float(
                    pd.Series(
                        [row["units"] for row in baseline_rows],
                        dtype="float64",
                    ).mean()
                )
                if baseline_rows
                else 0.0
            )

            actual_rows = sales_by_event.get(
                (event_id, store_id, sku),
                [],
            )
            store_totals.append(
                {
                    "store_id": store_id,
                    "region": str(store["region"]),
                    "baseline_units": store_baseline_per_week * weeks,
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
                    "baseline_rows": len(baseline_rows),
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

        for store in store_totals:
            if not is_pending:
                store["baseline_units"] = (
                    store["baseline_units"]
                    / weeks
                    * len(store["actual_rows"])
                    if weeks
                    else 0.0
                )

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

        subcategory = str(product["subcategory"])
        historical_stockup_denominator = historical_stockup_units.get(
            subcategory,
            0.0,
        )
        historical_sibling_denominator = historical_sibling_units.get(
            subcategory,
            0.0,
        )
        stockup_rate = (
            historical_stockup_gm.get(subcategory, 0.0)
            / historical_stockup_denominator
            if historical_stockup_denominator
            else 0.0
        )
        sibling_rate = (
            historical_sibling_gm.get(subcategory, 0.0)
            / historical_sibling_denominator
            if historical_sibling_denominator
            else 0.0
        )

        loss_rates[event_id] = stockup_rate + sibling_rate

        if is_pending:
            forecast_incremental_units = actual_units - baseline_units
            stockup_gm = stockup_rate * forecast_incremental_units
            sibling_gm = sibling_rate * forecast_incremental_units
        else:
            stockup_gm = _sum(
                row["stockup_gm"]
                for row in loss_metrics[event_id]["stores"].values()
            )
            sibling_gm = _sum(
                row["sibling_gm"]
                for row in loss_metrics[event_id]["stores"].values()
            )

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
            region_store_ids = {
                str(store["store_id"]) for store in region_totals
            }
            if is_pending:
                region_forecast_incremental_units = (
                    region_actual_units - region_baseline_units
                )
                region_stockup_gm = (
                    stockup_rate * region_forecast_incremental_units
                )
                region_sibling_gm = (
                    sibling_rate * region_forecast_incremental_units
                )
            else:
                region_stockup_gm = _sum(
                    loss_metrics[event_id]["stores"].get(store_id, {}).get(
                        "stockup_gm",
                        0.0,
                    )
                    for store_id in region_store_ids
                )
                region_sibling_gm = _sum(
                    loss_metrics[event_id]["stores"].get(store_id, {}).get(
                        "sibling_gm",
                        0.0,
                    )
                    for store_id in region_store_ids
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
                + region_stockup_gm
                + region_sibling_gm
            )
            region_execution_rate = _exec_rate(region_totals)
            if is_pending:
                region_execution_rate = display_probability
            safety_cushion = 0.10 * region_baseline_gm
            region_decision = (
                "APPROVE"
                if region_incremental_gm > safety_cushion
                and region_execution_rate >= 0.70
                else "CHECK"
                if region_incremental_gm > 0
                else "REJECT"
            )
            region_reason = (
                "True incremental margin is positive, exceeds the safety "
                "cushion, and display execution is at least 70%. "
                if region_decision == "APPROVE"
                else "True incremental margin is positive, but is thin or "
                "display execution is below 70%. "
                if region_decision == "CHECK"
                else "True incremental margin is zero or negative."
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
                "stockup_gm": _round_number(region_stockup_gm, 2),
                "sibling_gm": _round_number(region_sibling_gm, 2),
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
            (
                metric["actual_gm"]
                - metric["baseline_gm"]
                + metric["expected_funding"]
                + metric["stockup_gm"]
                + metric["sibling_gm"]
            )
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
        if is_pending:
            execution_rate = (
                _sum(
                    DISPLAY_PROBABILITY[str(store["region"])]
                    for store in store_totals
                )
                / len(store_totals)
                if _as_bool(promo["display_required"])
                else 1.0
            )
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
        baseline_week_count = _sum(
            row["baseline_rows"] for row in store_totals
        )
        low_confidence = (
            baseline_week_count / max(1, len(store_totals)) < 12
        )
        if low_confidence:
            confidence = min(confidence, 49)
        safety_cushion = 0.10 * baseline_gm
        decision = (
            "APPROVE"
            if incremental_gm > safety_cushion and execution_rate >= 0.70
            else "CHECK"
            if incremental_gm > 0
            else "REJECT"
        )
        if incremental_gm <= 0:
            reason = (
                "True incremental margin is zero or negative."
                if promised_funding > 0
                else "True incremental margin is zero or negative."
            )
        elif incremental_gm <= safety_cushion:
            reason = "True incremental margin is positive but thin."
        elif execution_rate < 0.70:
            reason = (
                f"True incremental margin exceeds the safety cushion, but "
                f"display execution is "
                f"{execution_rate:.0%} (needs 70%)."
            )
        else:
            reason = (
                "True incremental margin exceeds the safety cushion "
                "with at least 70% display execution."
            )
        reason = reason.rstrip()
        if is_pending:
            reason = "Forecast-based (no sales yet): " + reason
        if low_confidence:
            reason = (
                "Low confidence: fewer than 12 clean baseline weeks. "
                + reason
            )

        measurement = (
            "forecast"
            if is_pending
            else "measured"
            if loss_metrics[event_id]["followup_complete"]
            else "partial"
        )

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
                "stockup_gm": _round_number(stockup_gm, 2),
                "sibling_gm": _round_number(sibling_gm, 2),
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
                "low_confidence": low_confidence,
                "measurement": measurement,
                "decision": decision,
                "reason": reason,
                "region_metrics": region_metrics,
            }
        )

    return add_advice(recommendations, forecasts, loss_rates)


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
                        "select event_id, predicted_units, predicted_sales, scenarios "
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
