"""Tools for the Tuesday Review Agent. Every dollar figure comes from here."""

import os
from statistics import median

import httpx
from google.adk.tools.tool_context import ToolContext

PERSON = "Jordan Kim (via review agent)"


async def _request(method, table, params=None, body=None):
    key = os.environ["SUPABASE_PUBLISHABLE_KEY"]
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.request(
            method,
            f"{os.environ['SUPABASE_URL'].rstrip('/')}/rest/v1/{table}",
            params=params,
            json=body,
            headers={"apikey": key, "Prefer": "return=minimal"},
        )
    response.raise_for_status()
    return response.json() if method == "GET" else None


async def _recommendations(**filters):
    return await _request(
        "GET", "promo_recommendations", {"select": "*", **filters}
    )


async def _decided_ids():
    rows = await _request(
        "GET", "promotion_decisions", {"select": "event_id,decision"}
    )
    return {row["event_id"]: row["decision"] for row in rows}


async def _upcoming():
    rows = await _recommendations(measurement="eq.forecast")
    latest = max((row["start_week"] for row in rows), default=None)
    return [row for row in rows if row["start_week"] == latest]


def _offer(row):
    discount = float(row["discount_pct"])
    return f"{row['mechanic']} {discount:.0f}%" if discount else row["mechanic"]


async def get_review_queue() -> dict:
    """List the promotions in this week's review, with advice and net margin.

    Use this first for any question about the week as a whole.
    """
    decided = await _decided_ids()
    rows = sorted(await _upcoming(), key=lambda row: row["incremental_gm"])
    return {
        "promotions": [
            {
                "event_id": row["event_id"],
                "product": row["name"],
                "brand": row["brand"],
                "offer": _offer(row),
                "regions": row["region_scope"],
                "start_week": row["start_week"],
                "net_margin_usd": row["incremental_gm"],
                "advice": row["advice"],
                "advice_text": row["advice_text"],
                "low_confidence": row["low_confidence"],
                "already_decided": decided.get(row["event_id"]),
            }
            for row in rows
        ]
    }


async def explain_promotion(event_id: str) -> dict:
    """Break down one promotion's net margin, its risks and any better offer.

    Args:
        event_id: The promotion ID, for example E0218.
    """
    rows = await _recommendations(event_id=f"eq.{event_id.strip().upper()}")
    if not rows:
        return {"error": f"No promotion found with ID {event_id}."}
    row = rows[0]
    result = {
        "event_id": row["event_id"],
        "product": row["name"],
        "brand": row["brand"],
        "offer": _offer(row),
        "regions": row["region_scope"],
        "status": row["measurement"],
        "margin_change_before_funding_usd": round(
            row["actual_gm"] - row["baseline_gm"], 2
        ),
        "vendor_funding_expected_usd": row["risk_adjusted_vendor_funding"],
        "vendor_funding_promised_usd": row["promised_funding"],
        "stock_up_loss_usd": row["stockup_gm"],
        "sibling_brand_loss_usd": row["sibling_gm"],
        "net_margin_usd": row["incremental_gm"],
        "display_required": row["display_required"],
        "display_rate_pct": row["execution_rate"]
        if row["display_required"]
        else None,
        "low_confidence": row["low_confidence"],
        "reason": row["reason"],
        "advice": row["advice"],
        "advice_text": row["advice_text"],
    }
    if row["change_to"]:
        result["better_offer"] = {
            "offer": row["change_to"],
            "net_margin_usd": round(row["incremental_gm"] + row["change_gain"], 2),
            "gain_usd": row["change_gain"],
        }
    return result


async def get_history(event_id: str) -> dict:
    """Show how past offers in the same product group did, by offer type.

    Args:
        event_id: The promotion ID to find comparable past offers for.
    """
    rows = await _recommendations()
    target = next(
        (r for r in rows if r["event_id"] == event_id.strip().upper()), None
    )
    if target is None:
        return {"error": f"No promotion found with ID {event_id}."}
    private_label = target["brand"] == "Larkmoor"
    groups = {}
    for row in rows:
        if (
            row["measurement"] == "measured"
            and row["subcategory"] == target["subcategory"]
            and (row["brand"] == "Larkmoor") == private_label
        ):
            groups.setdefault(_offer(row), []).append(row["incremental_gm"])
    return {
        "product_group": target["subcategory"],
        "compared_with": "Larkmoor brand" if private_label else "national brands",
        "offers": [
            {
                "offer": offer,
                "times_run": len(nets),
                "times_made_money": sum(net > 0 for net in nets),
                "median_net_usd": round(median(nets), 2),
                "total_net_usd": round(sum(nets), 2),
            }
            for offer, nets in sorted(groups.items())
        ],
    }


async def record_decision(
    event_id: str, decision: str, reason: str, tool_context: ToolContext
) -> dict:
    """Ask the user to confirm a decision, then save it to the decision log.

    Call this only when the user has said what they want to do and why.

    Args:
        event_id: The promotion ID.
        decision: One of Approved, Rejected or Changed.
        reason: The user's own reason, in their words.
    """
    event_id = event_id.strip().upper()
    decision = decision.strip().capitalize()
    reason = reason.strip()[:500]
    row = next((r for r in await _upcoming() if r["event_id"] == event_id), None)

    if row is None:
        return {"error": f"{event_id} is not in this week's review."}
    if decision not in ("Approved", "Rejected", "Changed"):
        return {"error": "Decision must be Approved, Rejected or Changed."}
    if event_id in await _decided_ids():
        return {"error": f"{event_id} already has a decision in the log."}
    if decision == "Changed" and row["advice"] != "CHANGE":
        return {"error": f"There is no suggested change for {event_id}."}
    if not reason:
        return {"error": "A reason is required. Ask the user for one."}
    override = decision == "Approved" and row["decision"] != "APPROVE"
    if override and len(reason.split()) < 3:
        return {"error": "Going against the advice needs a reason of 3+ words."}

    change_to = row["change_to"] if decision == "Changed" else None
    confirmation = tool_context.tool_confirmation
    if confirmation is None:
        label = f"{decision} → {change_to}" if change_to else decision
        tool_context.request_confirmation(
            hint=f"{label}: {row['name']} ({event_id}). Reason: {reason}"
        )
        return {"status": "waiting for the user to confirm"}
    if not confirmation.confirmed:
        return {"status": "cancelled", "message": "Nothing was saved."}

    await _request(
        "POST",
        "promotion_decisions",
        body={
            "event_id": event_id,
            "decision": decision,
            "reason": reason,
            "person": PERSON,
            "agent_decision": row["decision"],
            "agent_reason": row["reason"],
            "incremental_gm": row["incremental_gm"],
            "category": row["category"],
            "region": "All regions",
            "change_to": change_to,
        },
    )
    return {"status": "saved", "event_id": event_id, "decision": decision}
