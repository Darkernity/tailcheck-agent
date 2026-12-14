#!/usr/bin/env python3
"""One confirmed mint over local stdio MCP. No transactions, persistence or background loop."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from coingecko import is_mint
from decision import SOURCES, decide, decision, timestamp
from mcp_server import PROTOCOL_VERSION


def utc_now():
    return datetime.now(timezone.utc)


@contextmanager
def mcp():
    # Never inherit a provider credential. The public API base is opt-in here.
    env = {"TAILCHECK_API_BASE": os.environ.get("TAILCHECK_API_BASE", "http://127.0.0.1:8403")}
    with subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("mcp_server.py"))],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env) as proc:
        def request(method, params, number=None):
            call = {"jsonrpc": "2.0", "method": method, "params": params}
            if number is not None:
                call["id"] = number
            print(json.dumps(call), file=proc.stdin, flush=True)
            if number is not None:
                reply = json.loads(proc.stdout.readline())
                if reply.get("id") != number or "error" in reply:
                    raise ValueError("MCP request failed")
                return reply["result"]

        try:
            request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                   "clientInfo": {"name": "research-client", "version": "1"}}, 1)
            request("notifications/initialized", {})
            number = 1

            def fetch(mint):
                nonlocal number
                number += 1
                result = request("tools/call", {"name": "tailcheck_verdict", "arguments": {"q": mint}}, number)
                text = result["content"][0]["text"]
                if result["isError"]:
                    status = text.splitlines()[0]
                    return {"error": status if status.startswith("HTTP ") and status[5:].isdigit() else "MCP failure"}
                return json.loads(text)
            yield fetch
        finally:
            proc.stdin.close()


def research_note(report):
    return {"mint": report["mint"], "as_of": report["as_of"], "label": report["verdict"],
            "summary": "Review the reported evidence and source limitations."}


def observation(report, mint, received, previous=None):
    """Fail closed on identity, stale data or disagreement with the server policy."""
    record = {"received_at": received.isoformat(), "draft_generated": False, "caller_pause": True}
    if not isinstance(report, dict) or report.get("error") or report.get("mint") != mint:
        reason = "confirm_mint" if isinstance(report, dict) and report.get("error") == "HTTP 409" else "no_valid_report"
        record["decision"] = decision("CONFIRM_MINT" if reason == "confirm_mint" else "RETRY_REQUIRED", reason)
        record["error"] = (report.get("error") or "wrong_mint") if isinstance(report, dict) else "invalid_response"
        return record
    ttl = report.get("cache_ttl_seconds")
    source = report.get("source_updates") or {}
    as_of = timestamp(report.get("as_of"))
    local = decide(report)
    server = report.get("decision")
    stale = not as_of or type(ttl) is not int or ttl < 0 or not 0 <= (received-as_of).total_seconds() <= max(1, ttl)
    if (local != server or type(report.get("cached")) is not bool or not report.get("rules_version")
            or not report.get("snapshot_sha256")):
        local = decision("RETRY_REQUIRED", "contract_mismatch")
    elif stale and local["allow_research_draft"]:
        local = decision("RETRY_REQUIRED", "expired_or_unknown_time")
    metrics = report.get("metrics") or {}
    signals = {k: (metrics.get(k) or {}).get("value") for k in (
        "total_reserve_in_usd", "deepest_pool_reserve_usd", "top_10_holder_pct", "top_1_holder_pct",
        "mint_authority", "freeze_authority", "is_honeypot", "volume_to_mcap")}
    signals.update(public_notice=report.get("public_notice"), gaps=report.get("gaps"),
                   interval=report.get("score_interval"), score=report.get("risk_score"),
                   verdict=report.get("verdict"), decision=local["state"])
    record.update(as_of=report.get("as_of"), served_at=report.get("served_at"),
                  source_updates={k: source.get(k) for k in SOURCES},
                  cached=report.get("cached"), cache_ttl_seconds=ttl, stale_or_unknown=stale,
                  rules_version=report.get("rules_version"), snapshot_sha256=report.get("snapshot_sha256"),
                  replay=bool(report.get("replay") or report.get("demo")),
                  signals=signals, decision=local)
    if local["allow_research_draft"] and previous is not None:
        status = compare(previous, record)["status"]
        if status not in ("changed", "unchanged"):
            record["draft_blocked_by"] = status
            record["caller_pause"] = True
            return record
    record["caller_pause"] = local["pause"]
    if local["allow_research_draft"]:
        record["draft"] = research_note(report)
        record["draft_generated"] = True
    return record


def compare(first, second):
    """Compare the named observations only when all clocks support the claim."""
    if first.get("error") or second.get("error"):
        return {"status": "recheck_failed"}
    if second["cached"]:
        return {"status": "cache_reused"}
    if first["cached"]:
        return {"status": "cached_baseline"}
    if first["replay"] or second["replay"]:
        return {"status": "replay_only"}
    if first["rules_version"] != second["rules_version"]:
        return {"status": "different_rules"}
    if any(r["decision"]["state"] in ("RETRY_REQUIRED", "CONFIRM_MINT") or r["stale_or_unknown"]
           for r in (first, second)):
        return {"status": "unusable_observation"}
    if timestamp(second["as_of"]) <= timestamp(first["as_of"]):
        return {"status": "no_new_fetch"}
    if any(r["decision"]["state"] == "INSUFFICIENT_EVIDENCE" for r in (first, second)):
        return {"status": "evidence_missing"}
    dates = {}
    for k in SOURCES:
        a, b = (timestamp(r["source_updates"][k]) for r in (first, second))
        if not a or not b or a > timestamp(first["as_of"]) or b > timestamp(second["as_of"]):
            dates[k] = "unknown"
        else:
            dates[k] = "advanced" if b > a else "not_newer"
    if "not_newer" in dates.values():
        status = "source_not_newer"
    elif "unknown" in dates.values():
        status = "source_time_unknown"
    else:
        changed = [k for k, value in first["signals"].items() if value != second["signals"][k]]
        return {"status": "changed" if changed else "unchanged", "fields": changed, "source_clocks": dates}
    return {"status": status, "source_clocks": dates}


def run(mint, fetch, *, once=False, wait=time.sleep, now=utc_now, announce=None):
    if not is_mint(mint):
        return {"decision": decision("CONFIRM_MINT", "full_mint_required"), "observations": []}

    def read(previous=None):
        try:
            return observation(fetch(mint), mint, now(), previous)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
            return observation({"error": "invalid_or_failed_mcp_call"}, mint, now())

    first = read()
    result = {"mint": mint, "observations": [first]}
    ttl = first.get("cache_ttl_seconds")
    if once or first.get("error"):
        result["status"] = "first_failed" if first.get("error") else "single"
    elif type(ttl) is not int or ttl < 0:
        result["status"] = "ttl_unknown"
    else:
        result["wait_seconds"] = ttl + 1
        if announce:
            announce(first, ttl + 1)
        wait(ttl + 1)
        second = read(first)
        result["observations"].append(second)
        result.update(compare(first, second))
        pair = (first, second)
        result["side_by_side"] = {
            **{k: [r.get(k) for r in pair] for k in (
                "received_at", "as_of", "served_at", "cached", "rules_version", "caller_pause", "draft_generated")},
            **{k + "_updated": [r.get("source_updates", {}).get(k) for r in pair] for k in SOURCES},
            "verdict": [r.get("signals", {}).get("verdict") for r in pair],
            "decision": [r["decision"]["state"] for r in pair],
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mint", help="Confirmed full Solana mint only")
    parser.add_argument("--once", action="store_true", help="Skip the one automatic recheck")
    args = parser.parse_args()
    if not is_mint(args.mint):
        print(json.dumps(run(args.mint, None)))
        return 2

    def announce(first, delay):
        print(json.dumps({"first": first, "one_recheck_in_seconds": delay}), file=sys.stderr, flush=True)
    with mcp() as fetch:
        result = run(args.mint, fetch, once=args.once, announce=announce)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return int(result["status"] in {"first_failed", "recheck_failed", "ttl_unknown"})


if __name__ == "__main__":
    sys.exit(main())
