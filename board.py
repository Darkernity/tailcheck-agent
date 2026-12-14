"""Read one SQLite snapshot. No CoinGecko, RPC, draft or write calls here."""
import json
import math

import anchor
import policy
from watchlist import iso, utc

GUIDE = """
GET /api/board
  Latest started patrol roster with nullable page-1 pool data, sorted by spread descending,
  unknowns last. The worker records priority-recheck-v1 for changes and errors only.
  Up to 3 scored paused changes per round move to the front of the next scheduled read,
  highest score first, full mint breaks ties. No order or transfer is authorized.
  rounds covers up to 4 receipt windows among the last 48 runs. Synthetic runs stay marked.
  archive is a replay of a pinned BONK alert, never a queue entry or chain verification.
  Verify the decisions and hashes offline with python3 -B policy.py < board.json.
"""
SPEC = {"get": {"summary": "Patrol board and bounded recheck receipts, read-only",
        "description": GUIDE, "responses": {
            "200": {"description": "last_run (nullable), overdue, rows with mint, status, risk_score and market "
                    "(nullable spread_pct, median_usd, low_usd, high_usd, total_reserve_usd, fetched_at), "
                    "rounds[].items[] with receipt and follow_up, archive (nullable). "
                    "Follow-up states: none, queued, expired, skipped, pending, failed, observed."},
            "400": {"description": "No parameters accepted"},
            "503": {"description": "Patrol evidence unknown"}}}}


def market_summary(report):
    """Collect bounded scalar fields only. No substitution of index or stock prices."""
    market = report.get("market_structure")
    if not isinstance(market, dict):
        return None
    result = {}
    for k in ("pool_count", "priced_count", "reserve_count"):
        v = market.get(k)
        if type(v) is not int or v < 0:
            return None
        result[k] = v
    if max(result["priced_count"], result["reserve_count"]) > result["pool_count"]:
        return None
    for k in ("low_usd", "median_usd", "high_usd", "spread_pct", "total_reserve_usd"):
        v = market.get(k)
        result[k] = v if type(v) in (float, int) and math.isfinite(v) and v >= 0 else None
    if not result["priced_count"]:
        result["median_usd"] = None
    if (result["priced_count"] < 2 or not result["median_usd"] or not result["low_usd"]
            or not result["high_usd"] or not result["low_usd"] <= result["median_usd"] <= result["high_usd"]):
        result.update(low_usd=None, high_usd=None, spread_pct=None)
    if not result["pool_count"] or result["reserve_count"] != result["pool_count"]:
        result["total_reserve_usd"] = None
    stamp = market.get("fetched_at")
    result["fetched_at"] = stamp if isinstance(stamp, str) else None
    return result


def follow_up(db, receipt, now):
    due = receipt["due_window"]
    if due is None:
        return {"state": "none"}
    mint = receipt["event"]["mint"]
    run = db.execute("SELECT * FROM runs WHERE window=?", (due,)).fetchone()
    if not run:
        return {"state": "expired" if now.timestamp() >= due+receipt["interval_minutes"]*60 else "queued"}
    match = next(((i, item) for i, item in enumerate(json.loads(run["roster"]), 1)
                     if item["mint"] == mint and item.get("priority_from") == receipt["sha256"]), None)
    if match is None:
        return {"state": "skipped"}
    position, scheduled = match
    order = {"position": position, "original_position": scheduled.get("original_position")}
    row = db.execute("SELECT * FROM observations WHERE mint=? AND window=?", (mint, due)).fetchone()
    if not row:
        return {"state": "pending", **order}
    obs = json.loads(row["record"])
    return {"state": "failed" if row["status"] == "error" else "observed", **order,
            "status": row["status"], "observed_at": row["observed_at"], "risk_score": obs.get("risk_score"),
            "snapshot_sha256": obs.get("snapshot_sha256"), "decision": obs.get("decision")}


def read(store):
    now = utc()
    with store.connection() as db:
        runs = db.execute("SELECT * FROM runs ORDER BY window DESC LIMIT 48").fetchall()
        latest = runs[0] if runs else None
        summary = store.summary(db, latest)
        rows, rounds = [], []
        for run in runs:
            events = []
            query = "SELECT * FROM observations WHERE window=?"
            if run is not latest:
                query += " AND status IN ('change','error')"
            records = db.execute(query+" ORDER BY mint", (run["window"],)).fetchall()
            decoded = {r["mint"]: store.decode(r) for r in records}
            if run is latest:
                for item in json.loads(run["roster"]):
                    mint = item["mint"]
                    obs = decoded.get(mint, {})
                    valid = obs.get("status") in ("baseline", "no_change", "change")
                    rows.append({"mint": mint, "symbol": obs.get("symbol") if valid else None,
                                 "status": obs.get("status", "pending"), "observed_at": obs.get("observed_at"),
                                 "risk_score": obs.get("risk_score") if valid else None,
                                 "verdict": obs.get("verdict") if valid else None,
                                 "decision": obs.get("decision") if valid else None,
                                 "market": obs.get("market") if valid else None})
            for mint, obs in decoded.items():
                if "priority_receipt" in obs:
                    receipt = obs["priority_receipt"]
                    if receipt["event"] != policy.project({**obs, "mint": mint}):
                        raise ValueError("Evidence mismatch")
                    events.append(receipt)
            if events:
                if len(events) != sum(o["status"] in ("change","error") for o in decoded.values()):
                    raise ValueError("Incomplete receipt window")
                interval = events[0]["interval_minutes"]
                policy.verify_round(events, "synthetic" if run["synthetic"] else "worker", interval)
                rounds.append({"window": run["window"], "synthetic": bool(run["synthetic"]),
                               "interval_minutes": interval, "items": [
                    {"receipt": r, "follow_up": follow_up(db, r, now)} for r in events]})
                if len(rounds) == 4:
                    break
    def order(row):
        spread = (row["market"] or {}).get("spread_pct")
        return (spread is None, -(spread or 0), row["mint"])
    try:
        pinned = policy.archive(anchor.SOURCE.read_bytes())
    except (ValueError, OSError, KeyError, TypeError):
        pinned = None
    return {"policy": policy.VERSION, "cap": policy.CAP, "server_time": iso(now), "last_run": summary,
            "overdue": bool(latest and now.timestamp() >= latest["window"] + (store.interval+5)*60),
            "rows": sorted(rows, key=order), "rounds": rounds, "archive": pinned}

# OpenAPI 3.0 intentionally leaves additive fields open for the v1 history client.
MARKET = {"type":"object","nullable":True,"properties":{
    **{k:{"type":"number","nullable":True} for k in ("low_usd","high_usd","median_usd","spread_pct","total_reserve_usd")},
    **{k:{"type":"integer"} for k in ("pool_count","priced_count","reserve_count")},
    "fetched_at":{"type":"string","nullable":True}}}
ROW = {"type":"object","required":["mint","risk_score","market","status"],"properties":{
    "mint":{"type":"string"},"risk_score":{"type":"integer","nullable":True},"market":MARKET,
    "status":{"type":"string","enum":["baseline","change","no_change","error","pending"]}}}
RECEIPT = {"type":"object","required":["policy","mode","event","action","sha256","trade_authorized"],
           "properties":{"policy":{"type":"string","enum":[policy.VERSION]},
             "mode":{"type":"string","enum":["worker","synthetic","archive"]},
             "event":{"type":"object"}, "rank":{"type":"integer","nullable":True,"maximum":policy.CAP},
             "due_window":{"type":"integer","nullable":True}, "reason":{"type":"string"},
             "action":{"type":"string","enum":["prioritize_read","no_priority","replay_only"]},
             "sha256":{"type":"string","pattern":"^[0-9a-f]{64}$"},
             "trade_authorized":{"type":"boolean","enum":[False]}}}
PAIR = {"type":"object","required":["receipt","follow_up"],"properties":{
    "receipt":RECEIPT,"follow_up":{"type":"object","required":["state"],"properties":{
        "state":{"type":"string","enum":["none","queued","pending","observed","failed","skipped","expired"]}}}}}
ROUND = {"type":"object","required":["window","synthetic","items"],"properties":{
    "window":{"type":"integer"},"synthetic":{"type":"boolean"},"items":{"type":"array","items":PAIR}}}
SPEC["get"]["responses"]["200"]["content"] = {"application/json":{"schema":{
    "type":"object","required":["policy","cap","last_run","rows","rounds","archive","overdue"],
    "properties":{"policy":{"type":"string","enum":[policy.VERSION]},"cap":{"type":"integer","enum":[policy.CAP]},
        "last_run":{"type":"object","nullable":True},"overdue":{"type":"boolean"},
        "rows":{"type":"array","items":ROW},"rounds":{"type":"array","maxItems":4,"items":ROUND},
        "archive":{"type":"object","nullable":True,"properties":{"receipt":RECEIPT}}}}}}
