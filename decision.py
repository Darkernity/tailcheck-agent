"""Conservative example policy for research notes. Independent of scoring."""
from datetime import datetime

POLICY = "research-only-v1"
SOURCES = ("token", "pools", "info", "top_10", "top_holders", "listing")


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def decision(state, *reasons):
    ready = state == "RESEARCH_READY"
    return {"policy": POLICY, "state": state, "pause": not ready,
            "allow_research_draft": ready, "reasons": list(reasons)}


def decide(report, http_status=200):
    if http_status == 409 or report.get("truncated") or report.get("candidates"):
        return decision("CONFIRM_MINT", "choose_full_mint")
    if http_status != 200:
        return decision("RETRY_REQUIRED", f"http_{http_status}")
    if report.get("refused") or report.get("missing_mandatory") or report.get("verdict") == "INSUFFICIENT_EVIDENCE":
        return decision("INSUFFICIENT_EVIDENCE", "mandatory_evidence_missing")
    rpc = report.get("solana_rpc") or {}
    if not isinstance(rpc, dict):
        return decision("RETRY_REQUIRED", "invalid_source_record")
    if rpc.get("conflicts"):
        return decision("RETRY_REQUIRED", "source_conflict")
    evidence = report.get("evidence") or []
    if not isinstance(evidence, list) or not all(isinstance(e, dict) for e in evidence):
        return decision("RETRY_REQUIRED", "invalid_ledger")
    if report.get("public_notice") or report.get("public_notice_present") or report.get("manual_review_required") or any(
            e.get("rule") == "public_notice" for e in evidence):
        return decision("HUMAN_REVIEW", "public_notice")
    if report.get("cached") or report.get("demo") or report.get("replay"):
        return decision("RETRY_REQUIRED", "cached_or_replayed_evidence")
    resolution = report.get("resolution")
    if not isinstance(resolution, dict) or resolution.get("input_kind") != "mint":
        return decision("CONFIRM_MINT", "use_full_mint")
    interval = report.get("score_interval")
    score = report.get("risk_score")
    required = {"dex_liquidity", "pool_count", "mint_authority", "freeze_authority",
                "honeypot", "coingecko_listing"}
    if (type(score) is not int or not isinstance(interval, list) or len(interval) != 2
            or not all(type(x) is int for x in interval) or interval[0] != score
            or not 0 <= score <= interval[1] <= 100 or not evidence
            or not required.issubset(e.get("rule") for e in evidence)
            or not isinstance(report.get("metrics"), dict)
            or not isinstance(report.get("source_updates"), dict)
            or not isinstance(report.get("uncertainty"), dict)
            or report.get("missing_mandatory") != []
            or report.get("refused") is not False or report.get("manual_review_required") is not False
            or report.get("public_notice_present") is not False or not isinstance(report.get("gaps"), list)
            or any(type(e.get("points")) is not int or e["points"] < 0 for e in evidence)
            or min(100, sum(e["points"] for e in evidence)) != score):
        return decision("RETRY_REQUIRED", "incomplete_or_inconsistent_report")
    reasons = []
    if interval[1] >= 25 or report.get("verdict") != "LOWER_RISK":
        reasons.append("upper_bound_or_verdict")
    if report["gaps"] or report["uncertainty"].get("coverage") != 1:
        reasons.append("unresolved_checks")
    if not all(timestamp((report.get("source_updates") or {}).get(k)) for k in ("top_10", "top_holders")):
        reasons.append("holder_time_unknown")
    if reasons:
        return decision("HUMAN_REVIEW", *reasons)
    return decision("RESEARCH_READY", "example_policy_satisfied")
