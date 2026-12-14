"""Deterministic, versioned due-diligence rules for TailCheck Agent.

Pure functions only: no network, no clock unless `now` is passed in, so the
same recorded snapshot always replays to the same verdict. Scores and labels
here are TailCheck's own rules -- they are NOT CoinGecko fields.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone

RULES_VERSION = "tailcheck-rules-1.0.1"


def _f(v):
    try:
        if v is None or v == "" or isinstance(v, bool):
            return None
        x = float(v)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError, OverflowError):
        return None


def flag(value):
    """Preserve unknown values. In particular 0/1 and arbitrary strings are not booleans."""
    if value is True or value == "yes":
        return "yes"
    if value is False or value == "no":
        return "no"
    return None


def pool_reserve(pool):
    reserve = _f(pool.get("reserve_in_usd"))
    return reserve if reserve is not None and reserve >= 0 else None


def _percentage(value):
    number = _f(value)
    return number if number is not None and 0 <= number <= 100 else None


def _fields(value):
    """Malformed optional objects supply no evidence."""
    return value if isinstance(value, dict) else {}


def _parse_ts(s):
    if not s:
        return None
    try:
        value = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return value if value.tzinfo else None
    except ValueError:
        return None


def snapshot_hash(snapshot: dict) -> str:
    blob = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def evaluate(snapshot: dict, now: datetime | None = None) -> dict:
    """snapshot: {mint, fetched:{section:iso}, endpoints:{section:path},
    token:{attrs}|None, pools:[pool,...], info:{attrs}|None,
    top_holders:{...}|None, listing:{...}|None, gaps:[str]}"""
    now = now or datetime.now(timezone.utc)
    token = snapshot.get("token") or {}
    pools = snapshot.get("pools") or []
    info = snapshot.get("info") or {}
    listing = snapshot.get("listing")
    top = snapshot.get("top_holders") or {}
    fetched = snapshot.get("fetched") or {}
    endpoints = snapshot.get("endpoints") or {}
    gaps = list(snapshot.get("gaps") or [])
    evidence, metrics = [], {}

    def updated(obj):
        fields = _fields(obj)
        return fields.get("last_updated_at") or fields.get("last_updated")

    pool_dates = [_parse_ts(updated(p)) for p in pools]
    updates = {"token": updated(token), "info": updated(info), "listing": updated(listing),
               "top_10": updated(info.get("holders")), "top_holders": updated(top),
               "pools": min(pool_dates).isoformat() if pool_dates and all(pool_dates) else None}

    def prov(section, field):
        return {"endpoint": endpoints.get(section), "field": field,
                "fetched_at": fetched.get(section), "mint": snapshot.get("mint")}

    def metric(name, value, section, field, formula=None):
        metrics[name] = {"value": value, **prov(section, field)}
        if formula:
            metrics[name]["formula"] = formula
        return value

    def inputs(section, field):
        # Preserve provider values before numeric conversions, rounding or ratios.
        if section == "pools" and field == "data[]":
            return {"pool_addresses": [p.get("address") for p in pools]}
        if section == "pools" and field.startswith("data[].attributes."):
            key = field.split(".")[-1]
            return {key: [p.get(key) for p in pools]}
        record = {"token": token, "listing": listing, "info": info, "top_holders": top}.get(section)
        if section == "pools":
            record = deepest
        values = {}
        for path in field.removeprefix("data.attributes.").split(" / "):
            item = record
            for part in path.split("."):
                item = _fields(item).get(part.removesuffix("[0]"))
                if part.endswith("[0]"):
                    item = item[0] if isinstance(item, list) and item else None
            values[path] = item
        if section == "pools":
            values["pool_address"] = deepest.get("address")
        return values

    def rule(name, section, field, observed, threshold, points, note=""):
        evidence.append({"rule": name, "observed": observed, "threshold": threshold,
                         "points": points, "note": note, "inputs": inputs(section, field),
                         "source": section, "source_updated_at": updates[
                             "top_10" if name == "holder_concentration_top10" else section],
                         **prov(section, field)})
        return points

    price = metric("price_usd", _f(token.get("price_usd")), "token", "data.attributes.price_usd")
    reserve = metric("total_reserve_in_usd", _f(token.get("total_reserve_in_usd")),
                     "token", "data.attributes.total_reserve_in_usd")
    mcap = metric("market_cap_usd", _f(token.get("market_cap_usd")), "token", "data.attributes.market_cap_usd")
    fdv = metric("fdv_usd", _f(token.get("fdv_usd")), "token", "data.attributes.fdv_usd")
    vol24 = metric("volume_h24_usd", _f(_fields(token.get("volume_usd")).get("h24")),
                   "token", "data.attributes.volume_usd.h24")
    metric("normalized_total_supply", _f(token.get("normalized_total_supply")),
           "token", "data.attributes.normalized_total_supply")

    # ---- mandatory gates: refuse rather than invent a score ----
    missing = []
    if not token:
        missing.append("onchain token identity")
    if price is None or price <= 0:
        missing.append("price_usd")
    if reserve is None or reserve <= 0:
        missing.append("total_reserve_in_usd (DEX liquidity)")
    if not pools:
        missing.append("Solana DEX pools")
    if missing:
        return {"rules_version": RULES_VERSION, "source_updates": updates, "verdict": "INSUFFICIENT_EVIDENCE",
                "risk_score": None, "refused": True, "missing_mandatory": missing,
                "evidence": evidence, "metrics": metrics, "gaps": gaps + missing,
                "uncertainty": {"level": "high", "coverage": 0.0,
                                "reasons": [f"mandatory evidence missing: {m}" for m in missing]},
                "what_would_change_my_mind": [
                    f"CoinGecko returns {m} for this mint" for m in missing]}

    score = 0
    measured_pools = [pool for pool in pools if pool_reserve(pool) is not None]
    deepest = max(measured_pools, key=pool_reserve, default={})
    page_reserve = sum(pool_reserve(pool) for pool in measured_pools)
    if len(measured_pools) != len(pools):
        gaps.append("Missing or invalid pool reserves excluded from the page 1 comparison")
    metric("pools_on_page_1", len(pools), "pools", "data[]", "count of page 1 (may be truncated)")
    metric("deepest_pool_reserve_usd", pool_reserve(deepest), "pools",
           "data[].attributes.reserve_in_usd", "maximum reported nonnegative reserve on page 1")

    # Liquidity (single rule on token reserve; pool rules below measure shape, not size again)
    pts = 0 if reserve >= 1_000_000 else 6 if reserve >= 250_000 else 12 if reserve >= 50_000 \
        else 18 if reserve >= 10_000 else 24
    score += rule("dex_liquidity", "token", "data.attributes.total_reserve_in_usd", reserve,
                  ">= $1M:0, >=$250k:6, >=$50k:12, >=$10k:18, else:24", pts)

    share = pool_reserve(deepest) / page_reserve if page_reserve else None
    if share is not None:
        metric("deepest_pool_share", round(share, 4), "pools", "data[].attributes.reserve_in_usd",
               "deepest / sum(valid page 1 reserves)")
        score += rule("liquidity_concentration", "pools", "data[].attributes.reserve_in_usd",
                      round(share, 4), ">90%:6, >75%:4, >50%:2, else:0",
                      6 if share > .9 else 4 if share > .75 else 2 if share > .5 else 0,
                      "share among measured page-1 pools only")
    score += rule("pool_count", "pools", "data[]", len(pools), "1:6, 2:4, 3-4:2, >=5:0",
                  6 if len(pools) == 1 else 4 if len(pools) == 2 else 2 if len(pools) <= 4 else 0,
                  "page 1 count; truncation can only understate pool count")

    ages = [(now - t).total_seconds() / 86400 for t in
            (_parse_ts(p.get("pool_created_at")) for p in pools) if t and t <= now]
    if ages:
        age = max(ages)
        metric("oldest_pool_age_days", round(age, 2), "pools", "data[].attributes.pool_created_at",
               "now - min(pool_created_at on page 1)")
        score += rule("oldest_pool_age", "pools", "data[].attributes.pool_created_at", round(age, 2),
                      "<1d:10, <7d:7, <30d:4, <90d:2, else:0",
                      10 if age < 1 else 7 if age < 7 else 4 if age < 30 else 2 if age < 90 else 0)
    else:
        gaps.append("pool_created_at missing for all pools")

    if vol24 is not None and vol24 >= 0 and mcap and mcap > 0:
        r = vol24 / mcap
        metric("volume_to_mcap", round(r, 6), "token", "volume_usd.h24 / market_cap_usd",
               "volume_usd.h24 / market_cap_usd")
        score += rule("volume_to_mcap", "token", "volume_usd.h24 / market_cap_usd", round(r, 6),
                      "<0.1%:6, <0.5%:3, >50%:8, >20%:4, else:0",
                      6 if r < .001 else 3 if r < .005 else 8 if r > .5 else 4 if r > .2 else 0)
    else:
        gaps.append("24h volume or market cap missing")
    if fdv and fdv > 0 and mcap and mcap > 0:
        r = fdv / mcap
        metric("fdv_to_mcap", round(r, 4), "token", "fdv_usd / market_cap_usd", "fdv_usd / market_cap_usd")
        score += rule("fdv_to_mcap", "token", "fdv_usd / market_cap_usd", round(r, 4),
                      ">3:8, >1.5:5, >1.1:2, else:0",
                      8 if r > 3 else 5 if r > 1.5 else 2 if r > 1.1 else 0)

    pc = _fields(deepest.get("price_change_percentage"))
    for k, label in (("m5", "5m"), ("h1", "1h"), ("h24", "24h")):
        metric(f"deepest_pool_price_change_{label}_pct", _f(pc.get(k)), "pools",
               f"data[].attributes.price_change_percentage.{k}", "deepest pool on page 1")
    h24, h1 = _f(pc.get("h24")), _f(pc.get("h1"))
    if h24 is not None:
        score += rule("volatility_24h", "pools", "price_change_percentage.h24", h24,
                      "|x|>50%:8, >25%:5, >10%:2, else:0",
                      8 if abs(h24) > 50 else 5 if abs(h24) > 25 else 2 if abs(h24) > 10 else 0)
    if h1 is not None:
        score += rule("volatility_1h", "pools", "price_change_percentage.h1", h1,
                      "|x|>20%:4, >10%:2, else:0", 4 if abs(h1) > 20 else 2 if abs(h1) > 10 else 0)
    transactions = _fields(deepest.get("transactions"))
    traders = _f(_fields(transactions.get("h24")).get("unique_traders"))
    if traders is not None and traders >= 0 and traders.is_integer():
        traders = int(traders)
        metric("deepest_pool_unique_traders_h24", traders, "pools",
               "data[].attributes.transactions.h24.unique_traders")
        score += rule("trader_breadth", "pools", "transactions.h24.unique_traders", traders,
                      "<20:6, <100:3, else:0", 6 if traders < 20 else 3 if traders < 100 else 0)

    holders = _fields(info.get("holders"))
    top10 = _percentage(_fields(holders.get("distribution_percentage")).get("top_10"))
    if holders.get("count") is not None:
        metric("holder_count", holders["count"], "info", "data.attributes.holders.count")
    # Check each response independently. A fresh /info cannot refresh /top_holders.
    def stale(label, timestamp):
        updated = _parse_ts(timestamp)
        if timestamp is not None and (not updated or updated > now or (now - updated).total_seconds() > 86400):
            gaps.append(f"{label} timestamp invalid, in the future or older than 24h. Concentration skipped.")
            return True
        return False

    if stale("Top 10", holders.get("last_updated")):
        top10 = None
    if top10 is not None:
        metric("top_10_holder_pct", top10, "info", "data.attributes.holders.distribution_percentage.top_10")
        score += rule("holder_concentration_top10", "info", "holders.distribution_percentage.top_10",
                      top10, ">80%:12, >60%:9, >40%:5, >25%:2, else:0",
                      12 if top10 > 80 else 9 if top10 > 60 else 5 if top10 > 40 else 2 if top10 > 25 else 0,
                      "includes exchange/pool wallets; labels not separated")
    else:
        gaps.append("holder distribution missing")
    hl = top.get("holders") or []
    top1 = None
    if isinstance(hl, list) and hl and not stale("Top holder", top.get("last_updated_at")):
        top1 = _percentage(_fields(hl[0]).get("percentage"))
        metric("top_1_holder_pct", top1, "top_holders", "data.attributes.holders[0].percentage")
        if top1 is not None:
            score += rule("holder_concentration_top1", "top_holders", "holders[0].percentage", top1,
                          ">30%:8, >15%:5, >10%:2, else:0",
                          8 if top1 > 30 else 5 if top1 > 15 else 2 if top1 > 10 else 0,
                          f"holders snapshot last_updated_at={top.get('last_updated_at')}")
    if top1 is None:
        gaps.append("top holders missing")

    # Unknown authorities already carry a penalty. Only add the remaining
    # distance to the active penalty when computing the sensitivity ceiling.
    exposure = 12 if top10 is None else 0
    for key, pts_yes, pts_missing in (("mint_authority", 10, 4), ("freeze_authority", 8, 3)):
        v = info.get(key)
        metric(key, v, "info", f"data.attributes.{key}")
        if flag(v) == "yes":
            score += rule(key, "info", key, v, f"active:{pts_yes}, revoked:0, missing:{pts_missing}", pts_yes)
        elif flag(v) == "no":
            score += rule(key, "info", key, v, f"active:{pts_yes}, revoked:0, missing:{pts_missing}", 0)
        else:
            exposure += pts_yes - pts_missing
            gaps.append(f"{key} unverified")
            score += rule(key, "info", key, v, f"active:{pts_yes}, revoked:0, missing:{pts_missing}",
                          pts_missing, "unverified is never treated as revoked")
    hp = info.get("is_honeypot")
    metric("is_honeypot", hp, "info", "data.attributes.is_honeypot")
    if flag(hp) is None:
        exposure += 20
        gaps.append("honeypot check unverified")
    score += rule("honeypot", "info", "is_honeypot", hp, "yes:20, no:0, unknown:0+gap",
                  20 if flag(hp) == "yes" else 0, "a negative or unknown flag does not establish safety")
    dev = _percentage(info.get("developer_holding_percentage"))
    if dev is not None:
        metric("developer_holding_pct", dev, "info", "data.attributes.developer_holding_percentage")
        score += rule("developer_holding", "info", "developer_holding_percentage", dev,
                      ">10%:6, >5%:3, else:0", 6 if dev > 10 else 3 if dev > 5 else 0)
    if info:
        metric("gt_score", _f(info.get("gt_score")), "info", "data.attributes.gt_score")
        metric("gt_verified", info.get("gt_verified"), "info", "data.attributes.gt_verified")
        if info.get("gt_verified") is False:
            score += rule("geckoterminal_unverified", "info", "gt_verified", False, "false:3", 3)

    notice = (listing or {}).get("public_notice")
    if listing is None:
        gaps.append("not listed on CoinGecko main site (contract lookup 404)")
        score += rule("coingecko_listing", "listing", "id", None, "unlisted:6, rank>1000:3, >300:1", 6)
    else:
        rank = _f(listing.get("market_cap_rank"))
        rank = int(rank) if rank and rank > 0 and rank.is_integer() else None
        metric("coingecko_market_cap_rank", rank, "listing", "market_cap_rank")
        score += rule("coingecko_listing", "listing", "market_cap_rank", rank,
                      "unlisted:6, rank>1000:3, >300:1, else:0",
                      3 if rank and rank > 1000 else 1 if rank and rank > 300 else 0)
        if notice:
            rule("public_notice", "listing", "public_notice", "present",
                 "0 points (no keyword scoring); manual review + verdict floor CAUTION", 0,
                 "CoinGecko public notice exists; read it before acting")

    score = min(100, score)
    verdict = "LOWER_RISK" if score <= 24 else "CAUTION" if score <= 49 else \
        "HIGH_RISK" if score <= 74 else "SEVERE_RISK"
    if notice and verdict == "LOWER_RISK":
        verdict = "CAUTION"

    optional = [top10 is not None, top1 is not None, flag(info.get("mint_authority")) is not None,
                flag(info.get("freeze_authority")) is not None, bool(ages), "volume_to_mcap" in metrics]
    coverage = round(sum(optional) / len(optional), 3)
    level = "low" if coverage >= .85 else "medium" if coverage >= .6 else "high"

    change = []
    for e in sorted(evidence, key=lambda x: -x["points"]):
        if e["points"] > 0 and len(change) < 4:
            change.append(f"{e['rule']} improves past its next threshold "
                          f"(observed {e['observed']}; scale: {e['threshold']})")
    change += [f"missing evidence arrives: {g}" for g in gaps[:2]]
    if not change:
        change = ["liquidity, holder concentration or authority evidence deteriorates"]

    return {"rules_version": RULES_VERSION, "source_updates": updates, "verdict": verdict, "risk_score": score,
            "refused": False, "missing_mandatory": [], "evidence": evidence,
            "metrics": metrics, "gaps": gaps,
            "uncertainty": {"level": level, "coverage": coverage,
                            "reasons": gaps or ["all optional evidence present"]},
            "what_would_change_my_mind": change,
            "public_notice_present": bool(notice), "manual_review_required": bool(notice),
            "score_interval": [score, min(100, score + exposure)],
            "score_interval_note": "Current score to adverse case for missing top 10, mint/freeze and honeypot evidence only. No statistical confidence implied."}
