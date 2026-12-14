"""Bounded scheduling only. Also an offline verifier: python3 -B policy.py < board.json."""
import hashlib
import json
import re
import sys

VERSION = "priority-recheck-v1"
CAP = 3
EVENT_KEYS = ("mint", "window", "previous_window", "status", "changed_fields", "decision",
              "risk_score", "verdict")
PIN = "81e4f6d6262e53de22881a4ab9e1592f674987f6225e949fa293d5b90f022f0d"


def digest(data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def gate(event):
    """Only prioritize a scored change that already paused the research draft."""
    if event["status"] == "error":
        return "observation_error"
    decision = event["decision"]
    if not isinstance(decision, dict) or decision.get("policy") != "research-only-v1":
        return "unknown_policy"
    if (event["status"] != "change" or not event["changed_fields"]
            or not isinstance(event["changed_fields"], list)
            or any(k not in ("risk_score", "decision", "verdict", "notice_sha256")
                   for k in event["changed_fields"])):
        return "unknown_change"
    if (type(event["risk_score"]) is not int or not 0 <= event["risk_score"] <= 100
            or event["verdict"] not in ("LOWER_RISK", "CAUTION", "HIGH_RISK", "SEVERE_RISK")):
        return "score_unavailable"
    if (decision.get("pause") is not True or decision.get("allow_research_draft") is not False
            or decision.get("state") not in ("HUMAN_REVIEW", "RETRY_REQUIRED")
            or not isinstance(decision.get("reasons"), list) or not decision["reasons"]
            or not all(isinstance(s, str) and s for s in decision["reasons"])):
        return "no_verified_pause"
    expected = {"RETRY_REQUIRED": {"source_conflict"},
                "HUMAN_REVIEW": {"public_notice", "upper_bound_or_verdict",
                                 "unresolved_checks", "holder_time_unknown"}}
    if not set(decision["reasons"]).issubset(expected[decision["state"]]):
        return "unknown_reason"
    if (type(event["window"]) is not int or type(event["previous_window"]) is not int
            or not 0 < event["previous_window"] < event["window"]):
        return "unknown_window"
    return "paused_change"


def rule(event, mode):
    result = gate(event)
    # The earlier on-chain alert predates snapshot hashes in this projection.
    if (mode != "archive" and result == "paused_change"
            and (not isinstance(event.get("snapshot_sha256"), str)
                 or not re.fullmatch("[a-f0-9]{64}", event["snapshot_sha256"]))):
        return "missing_fingerprint"
    return result


def receipts(events, interval, mode):
    """Pure function. One complete event set per window, no prices or floating point in the hash."""
    if (mode not in ("worker", "synthetic", "archive") or type(interval) is not int
            or not 30 <= interval <= 1440):
        raise ValueError("Invalid policy context")
    eligible = [e for e in events if rule(e, mode) == "paused_change"]
    eligible.sort(key=lambda e: (-e["risk_score"], e["mint"]))
    priority = {e["mint"]: i for i, e in enumerate(eligible[:CAP], 1)}
    result = []
    for e in sorted(events, key=lambda e: e["mint"]):
        reason = rule(e, mode)
        rank = priority.get(e["mint"])
        if not rank and reason == "paused_change":
            reason = "window_cap"
        if mode == "archive":
            action, rank = "replay_only", None
        else:
            action = "prioritize_read" if rank else "no_priority"
        body = {"policy": VERSION, "mode": mode, "event": e, "interval_minutes": interval,
                "cap": CAP, "rank": rank, "reason": reason, "action": action,
                "due_window": e["window"] + interval*60 if rank else None,
                "trade_authorized": False}
        result.append({**body, "sha256": digest(body)})
    return result


def project(row):
    return {**{k: row.get(k) for k in EVENT_KEYS}, "observed_at": row["observed_at"],
            "snapshot_sha256": row.get("snapshot_sha256")}


def archive(raw):
    if hashlib.sha256(raw).hexdigest() != PIN:
        raise ValueError("Archive changed")
    event = json.loads(raw)
    return {"source": event, "source_sha256": PIN,
            "receipt": receipts([project({**event, "observed_at": event["date_published"]})],
                                30, "archive")[0]}


def verify_round(rows, mode, interval):
    events = [r["event"] for r in rows]
    if len({e["mint"] for e in events}) != len(events) or len({e["window"] for e in events}) != 1:
        raise ValueError("Duplicate mint or mixed windows")
    if digest(receipts(events, interval, mode)) != digest(rows):
        raise ValueError("Policy or receipt mismatch")


def verify(board):
    """Check internal consistency, never authenticate the service or prove a network read."""
    if board["policy"] != VERSION or board["cap"] != CAP:
        raise ValueError("Unknown policy")
    pinned = board["archive"]
    if pinned is not None:
        raw = json.dumps(pinned["source"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        if digest(archive(raw.encode())) != digest(pinned):
            raise ValueError("Archived replay mismatch")
    count = 0
    for block in board["rounds"]:
        if type(block["synthetic"]) is not bool or type(block["window"]) is not int:
            raise ValueError("Unknown patrol provenance")
        rows = [x["receipt"] for x in block["items"]]
        verify_round(rows, "synthetic" if block["synthetic"] else "worker", block["interval_minutes"])
        if rows[0]["event"]["window"] != block["window"]:
            raise ValueError("Wrong window")
        count += len(rows)
    if not count and pinned is None:
        raise ValueError("Nothing to check")
    return {"receipts_checked": count, "archive_checked": pinned is not None,
            "scope": "policy + digests only, no verification of source truth, follow-up or devnet"}


if __name__ == "__main__":
    try:
        print(json.dumps(verify(json.load(sys.stdin))))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        sys.exit("FAIL: malformed board, changed archive or policy mismatch")
