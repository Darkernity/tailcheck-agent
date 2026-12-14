"""Unscored evidence from one CoinGecko token-pools page, never a trade quote."""
from math import isfinite
from statistics import median

from engine import _f, pool_reserve

SPREAD_WARNING_PCT = 2.0
MAX_USD = 1_000_000_000_000


def amount_usd(value):
    amount = _f(value)
    if amount is None or not 0 < amount <= MAX_USD or "_" in str(value):
        raise ValueError("Use a positive USD amount up to 1 trillion.")
    return amount


def percentage(value, denominator):
    if value is None or not denominator:
        return None
    result = (value / denominator) * 100
    return result if isfinite(result) else None


def structure(pools, fetched_at):
    # token_price_usd refers to the queried token, even on the quote side.
    # Never substitute the base, the other side or the token-wide index price.
    rows = []
    for pool in pools:
        price = _f(pool.get("token_price_usd"))
        rows.append({"address": pool.get("address"), "dex": pool.get("dex"), "name": pool.get("name"),
                     "price_usd": price if price and price > 0 else None,
                     "reserve_usd": pool_reserve(pool)})
    prices = sorted(r["price_usd"] for r in rows if r["price_usd"] is not None)
    middle = median(prices) if prices else None
    if middle and not isfinite(middle):
        middle = None
    reserves = [r["reserve_usd"] for r in rows if r["reserve_usd"] is not None]
    # An unknown reserve could be the largest. Withhold portfolio-wide claims.
    total = sum(reserves) if rows and len(reserves) == len(rows) else None
    if total is not None and not isfinite(total):
        total = None
    deepest = max(rows, key=lambda r: r["reserve_usd"]) if total else None
    for row in rows:
        p = row["price_usd"]
        row["deviation_pct"] = percentage(p - middle, middle) if p and middle else None
        row["share_pct"] = percentage(row["reserve_usd"], total)
    spread = percentage(prices[-1] - prices[0], middle) if len(prices) >= 2 else None
    return {
        "scope": "CoinGecko token pools, page 1 only", "fetched_at": fetched_at,
        "pool_count": len(rows), "priced_count": len(prices), "reserve_count": len(reserves),
        "median_usd": middle, "low_usd": prices[0] if len(prices) >= 2 else None,
        "high_usd": prices[-1] if len(prices) >= 2 else None, "spread_pct": spread,
        "spread_warning_pct": SPREAD_WARNING_PCT,
        "spread_warning": spread >= SPREAD_WARNING_PCT if spread is not None else None,
        "total_reserve_usd": total, "deepest_pool": deepest,
        "deepest_share_pct": deepest["share_pct"] if deepest else None,
        "liquidity_hhi": sum(r["share_pct"] ** 2 for r in rows) if total else None,
        "pools": rows,
    }


def preflight(report, amount):
    market = report["market_structure"]
    deepest = market["deepest_pool"]
    side = deepest["reserve_usd"] / 2 if deepest else None
    impact = percentage(amount, side + amount) if side else None
    return {**report, "amount_usd": amount, "impact": {
        "status": "estimate" if impact is not None else "unknown",
        "estimate_pct": impact, "assumed_side_usd": side,
        "model": "Constant product x*y=k. One balanced pool, half its total USD reserve per side. "
                 "Average output shortfall versus spot = amount / (side + amount). "
                 "Ignores fees, concentrated liquidity and routing. Estimate only. No quote or execution."},
        "spread_warning": market["spread_warning"],
        "preflight_note": "The decision only controls a research draft. Size and spread are unscored. "
                          "No trading permission, quote or guarantee."}
