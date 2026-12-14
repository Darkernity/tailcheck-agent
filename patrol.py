#!/usr/bin/env python3
"""Run one UTC window. Only a local operator or timer can start this process."""
import board
import hooks
import fcntl
import hashlib
import json
import sys
import time

from app import investigate
from coingecko import Client, UpstreamError
from decision import SOURCES, timestamp
from watchlist import Store, WatchError, bounded, iso, utc

TRACKED = ("risk_score", "verdict", "notice_sha256", "decision")


def source_clocks(previous, current):
    """A changed response does not establish that any source clock advanced."""
    result = {}
    for key in SOURCES:
        old = timestamp(previous["source_updates"].get(key))
        new = timestamp(current["source_updates"].get(key))
        if not old or not new or old > timestamp(previous["as_of"]) or new > timestamp(current["as_of"]):
            result[key] = "unknown"
        else:
            result[key] = "advanced" if new > old else "unchanged" if new == old else "older"
    return result


def failure(reason):
    return "error", {"error": reason, "risk_score": None, "score_interval": None,
                     "verdict": None, "decision": None, "as_of": None, "cached": None,
                     "snapshot_sha256": None, "notice_sha256": None, "gaps": [reason],
                     "source_updates": {}, "changed_fields": []}


def observation(mint, report, previous):
    if (report.get("mint") != mint or report.get("cached") or report.get("demo") or report.get("replay")
            or not timestamp(report.get("as_of")) or not report.get("snapshot_sha256")):
        return failure("Invalid, cached or replayed investigation.")
    notice = report.get("public_notice")
    if notice is not None and not isinstance(notice, str):
        return failure("Unexpected public notice format.")
    notice = (notice or "").strip()
    digest = hashlib.sha256(notice.encode()).hexdigest() if notice else None
    row = {k: report[k] for k in ("as_of", "risk_score", "verdict", "decision", "gaps", "source_updates",
                                  "snapshot_sha256", "rules_version", "refused", "missing_mandatory")}
    token = report.get("token")
    symbol = token.get("symbol") if isinstance(token, dict) else None
    row["symbol"] = symbol[:36] if isinstance(symbol, str) else None
    row["market"] = board.market_summary(report)
    row.update(cached=False, score_interval=report.get("score_interval"), notice_sha256=digest,
               notice_known=report.get("notice_known", "public_notice" in report),
               solana_rpc=report.get("solana_rpc"), changed_fields=[])
    if not previous or previous["rules_version"] != row["rules_version"]:
        return "baseline", row
    if timestamp(row["as_of"]) <= timestamp(previous["as_of"]):
        return failure("Investigation time did not advance.")
    row["previous_window"] = previous["window"]
    row["source_clocks"] = source_clocks(previous, row)
    comparable = [key for key in TRACKED if key != "notice_sha256"
                  or (row["notice_known"] and previous.get("notice_known", True))]
    row["changed_fields"] = [key for key in comparable if row[key] != previous[key]]
    return ("change" if row["changed_fields"] else "no_change"), row


def collect(store, mint, fetch, synthetic):
    """No HTTP verdict cache. Never expose provider URLs, bodies or exception text."""
    previous = store.previous(mint)
    if previous and previous["synthetic"] != synthetic:
        previous = None
    client = Client(timeout=10) if fetch is None else None
    try:
        report = fetch(mint) if fetch is not None else investigate(mint, client=client)
        return observation(mint, report, previous), None
    except UpstreamError as exc:
        code = exc.status
        # Parallel requests may have returned a quota error after the first exception.
        codes = [code] + ([call["status"] for call in client.calls] if client else [])
        stop = next((c for c in codes if c in (401, 403, 429, 503)), None)
        reason = ("CoinGecko 404. The mint is not indexed." if code == 404 else
                  f"CoinGecko {code}. Check provider access or availability.")
        return failure(reason), f"Skipped after CoinGecko {stop}." if stop else None
    except Exception:
        return failure("Investigation failed. No valid report."), None


def execute(store, fetch, now, sleep):
    started = now()
    seconds = store.interval * 60
    window = int(started.timestamp()) // seconds * seconds
    spacing = bounded("PATROL_SPACING_SECONDS", 15, 5, 60)
    last = store.latest_run()
    if last and last["window"] > window:
        raise WatchError(503, "Clock or interval moved behind the last patrol.")
    if last and last["window"] < window and not last["finished_at"]:
        # The OS releases the lock on process death. Never backfill an old window with today's price.
        for item in store.pending(last):
            store.save(last, item["mint"], iso(started), *failure("Interrupted before a result was saved."))
        store.finish(last, iso(started))
    synthetic = fetch is not None or now is not utc
    run = store.start(window, iso(started), synthetic)
    if run["synthetic"] != synthetic:
        raise WatchError(503, "Cannot mix live and synthetic patrols.")
    if run["finished_at"]:
        return {**store.read()["last_run"], "reused": True}
    pending = store.pending(run)
    stop = store.stop_reason(window)
    fetched = False
    for item in pending:
        mint = item["mint"]
        if not stop and fetched and not item.get("over_limit"):
            sleep(spacing)
        if int(now().timestamp()) >= window + seconds:
            stop = "Skipped because the patrol window closed."
        if stop:
            status, record = failure(stop)
        elif item.get("over_limit"):
            status, record = failure("Skipped after the watchlist limit was reduced.")
        elif not store.active(item):
            status, record = failure("Removed from the list before investigation.")
        else:
            (status, record), stop = collect(store, mint, fetch, synthetic)
            fetched = True
            if stop:
                record["stop"] = stop
        store.save(run, mint, iso(now()), status, record)
    store.finish(run, iso(now()))
    return store.read()["last_run"]


def run_once(*, fetch=None, now=utc, sleep=time.sleep):
    """Injection is for isolated tests/demos only. Label the whole run, including errors."""
    store = Store()
    with open(str(store.path) + ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "busy"}
        result = execute(store, fetch, now, sleep)
        if not result.get("synthetic") and hooks.allowed():
            try:
                hooks.Hooks(store).drain()
            except Exception:
                print("Webhook delivery unavailable. Check subscriptions.", file=sys.stderr)
        return result


def main():
    try:
        result = run_once()
    except Exception as exc:
        result = {"status": "error", "error": type(exc).__name__}
    print(json.dumps(result), flush=True)
    return int(result["status"] not in ("ok", "empty", "busy"))


if __name__ == "__main__":
    sys.exit(main())
