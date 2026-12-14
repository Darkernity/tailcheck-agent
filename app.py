#!/usr/bin/env python3
"""TailCheck Agent entry point. Python standard library only.

HOST (default 127.0.0.1), PORT (default 8403), COINGECKO_API_KEY from env.
Live upstream failures are returned loudly; sample data is never substituted.
"""
import json
import os
import sqlite3
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from coingecko import Ambiguous, Client, NotFound, UpstreamError, is_mint
from engine import RULES_VERSION, _f, evaluate, pool_reserve, snapshot_hash
from solana_rpc import cross_check
from decision import decide
import alerts
import anchor
import board
import draft
import hooks
from market import MAX_USD, amount_usd, preflight, structure
from watchlist import Store, WatchError, bounded

ROOT = Path(__file__).parent
CACHE, LOCK = {}, threading.Lock()
CACHE_TTL = int(os.environ.get("CACHE_TTL_SECONDS", "300"))
HITS = defaultdict(deque)  # per-IP verdict and wallet calls, protects the API quota
RATE = int(os.environ.get("RATE_LIMIT_PER_5MIN", "30"))
WATCH_HITS = deque()
DRAFT_HITS = deque()
HOOK_HITS = deque()
WATCH_RATE = bounded("WATCH_WRITES_PER_5MIN", 8, 1, 100)
WATCH_GLOBAL_RATE = bounded("WATCH_GLOBAL_WRITES_PER_5MIN", 30, 1, 500)
MAJOR_MINTS = {  # wrapped SOL, native SOL, USDC, USDT, as used by Weekbook
    "So11111111111111111111111111111111111111112",
    "11111111111111111111111111111111",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def investigate(query, client=None, *, ticker_only=False, with_rpc=True):
    client = client or Client()
    mint, resolution = client.resolve(query, ticker_only=True) if ticker_only else client.resolve(query)
    snap = client.snapshot(mint)
    result = evaluate(snap)
    t = snap["token"]
    top = sorted(result["evidence"], key=lambda e: -e["points"])[:3]
    if result["refused"]:
        summary = ("I refuse to score this mint: mandatory evidence is missing ("
                   + ", ".join(result["missing_mandatory"]) + "). A made-up number would be worse than none.")
    else:
        drivers = ", ".join(f"{e['rule'].replace('_', ' ')} (+{e['points']})"
                            for e in top if e["points"])
        explanation = f"Main risk drivers include {drivers}." if drivers else "No rule added risk points."
        notice = ""
        if result["manual_review_required"]:
            notice = ("A CoinGecko public notice raises the label to CAUTION without adding points. "
                      if result["risk_score"] <= 24 else
                      "A CoinGecko public notice also needs review. It adds no points. ")
        coverage = result["uncertainty"]["coverage"]
        summary = (f"{t.get('name')} ({t.get('symbol')}) scores {result['risk_score']}/100 "
                   f"({result['verdict'].replace('_', ' ')}). {notice}{explanation} "
                   f"Data covered {round(coverage*6)} of 6 optional checks ({coverage:.0%}).")
    pools = sorted(snap["pools"], key=lambda p: (pool_reserve(p) is not None, pool_reserve(p)), reverse=True)
    calls = list(client.calls)
    if with_rpc:
        # Corroboration only. Keep the replayable CoinGecko snapshot, score,
        # refusal gates, coverage and hash independent of RPC availability.
        start = time.monotonic()
        rpc = cross_check(mint, snap.get("info") or {}, t)
        result["solana_rpc"] = rpc
        if rpc["status"] != "disabled":
            result["gaps"] = list(result["gaps"])
            calls.append({"tool": "solana.rpc", "endpoint": rpc["method"], "status": rpc["status"],
                          "ms": round((time.monotonic() - start) * 1000), "fetched_at": rpc["fetched_at"]})
            if rpc["status"] != "ok":
                result["gaps"].append("Solana RPC mint check " + rpc["status"].replace("_", " "))
            else:
                for field, row in rpc["comparisons"].items():
                    if field in rpc["conflicts"]:
                        result["gaps"].append("Solana RPC and CoinGecko disagree on " + field.replace("_", " "))
                    elif row["rpc"] is None:
                        result["gaps"].append("Solana RPC could not verify " + field.replace("_", " "))
    response = {"agent": "TailCheck Agent", "mint": mint, "as_of": now_iso(),
            "resolution": resolution, "token": {k: t.get(k) for k in
                ("name", "symbol", "decimals", "coingecko_coin_id", "image_url")},
            **result, "pools": pools[:10],
            "public_notice": (snap.get("listing") or {}).get("public_notice"),
            "notice_known": snap.get("listing") is not None,
            "snapshot_sha256": snapshot_hash(snap), "tools_called": calls,
            "report": {"summary": summary, "plan": [
                "Resolve the input to one Solana mint (never guess a ticker)",
                "Call CoinGecko onchain token, pools, info, top holders and contract listing in parallel",
                "Check mandatory gates; refuse with INSUFFICIENT_EVIDENCE if any is missing",
                f"Apply deterministic {RULES_VERSION} and attach provenance to every number",
                "State gaps, uncertainty, and what would change my mind"]},
            "attribution": "Data by CoinGecko API",
            "disclaimer": "Verdict and risk score are TailCheck's own rules, not CoinGecko "
                          "fields or ratings. Not financial advice. Read-only."}

    response["market_structure"] = structure(snap["pools"], snap["fetched"].get("pools"))
    response["decision"] = decide(response)
    return response


def wallet_triage(address, client=None):
    client = client or Client()
    balances, provenance = client.wallet_balances(address)
    holdings = []
    for b in balances:
        fields = {k: v for k, v in b.items() if isinstance(v, str)}
        value = _f(b.get("value_usd"))
        if value is not None and (value < 0 or (value == 0 and (_f(b.get("price_usd")) or 0) <= 0)):
            value = None  # an upstream zero without a positive unit price is unverified
        holdings.append({"mint": fields.get("address"), "symbol": fields.get("symbol"), "name": fields.get("name"),
                         "amount": _f(b.get("balance")), "usd_value": value})
    holdings.sort(key=lambda h: (h["usd_value"] is None, -(h["usd_value"] or 0)))
    priced = [h for h in holdings if h["usd_value"] is not None]
    total = sum(h["usd_value"] for h in priced) if priced or not holdings else None
    for h in holdings:
        h["share"] = h["usd_value"] / total if total and h["usd_value"] is not None else None

    def check(h):
        mint = h["mint"]
        card = {k: h[k] for k in ("mint", "symbol", "name", "usd_value")}
        card.update(verdict=None, risk_score=None)
        if not is_mint(mint):
            return {**card, "gaps": ["CoinGecko provided no valid Solana mint for this holding."]}
        try:
            r = investigate(mint, client, with_rpc=False)
            return {**card, **{k: r[k] for k in ("verdict", "risk_score", "gaps", "snapshot_sha256")},
                    "summary": r["report"]["summary"]}
        except UpstreamError as e:
            return {**card, "gaps": [str(e)]}
        except Exception as e:
            return {**card, "gaps": [f"Token evidence could not be evaluated ({type(e).__name__})."]}

    candidates = [h for h in priced if h["mint"] not in MAJOR_MINTS][:3]
    with ThreadPoolExecutor(max_workers=3) as ex:
        verdicts = list(ex.map(check, candidates))
    return {"agent": "TailCheck Agent", "address": address, "as_of": provenance["fetched_at"],
            "holdings_summary": {"count": len(holdings), "priced_total_usd": total,
                                 "unpriced_count": len(holdings) - len(priced)},
            "top_holdings": holdings[:10], "verdicts": verdicts, "provenance": provenance,
            "rules_version": RULES_VERSION, "tools_called": client.calls,
            "snapshot_sha256": snapshot_hash({"address": address, "balances": balances, "provenance": provenance}),
            "attribution": "Data by CoinGecko API", "caveats": [
                "Read-only. No wallet connection or signature is required.",
                "Balances are a point-in-time snapshot from CoinGecko.",
                "Unpriced holdings are excluded from the priced total and its shares.",
                "TailCheck calculates verdicts with its own rules, independently of CoinGecko ratings."]}


def patrol_candidates(address, client=None):
    """One explicit import, independent of the heavier top-three wallet triage."""
    client = client or Client(timeout=6)
    ranked = {}
    scanned = duplicates = excluded = 0
    total = None
    for page in range(1, 4):
        rows, source = client.wallet_balances(address, page=page)
        reported = source.get("total_holdings")
        if len(rows) > 100 or (reported is not None and (
                type(reported) is not int or reported < scanned + len(rows)
                or total is not None and reported != total)):
            raise UpstreamError(502, "wallet balances", "(inconsistent pagination)")
        total = reported if reported is not None else total
        scanned += len(rows)
        for row in rows:
            mint, amount = row.get("address"), _f(row.get("balance"))
            value, price = _f(row.get("value_usd")), _f(row.get("price_usd"))
            if (not is_mint(mint) or mint in MAJOR_MINTS or row.get("network", "solana") != "solana"
                    or not amount or amount <= 0 or value is not None and value < 0):
                excluded += 1
                continue
            if not value:
                value = _f(amount * price) if price and price > 0 else None
            if value is None:
                excluded += 1
                continue
            if mint in ranked:
                duplicates += 1
            ranked[mint] = max(value, ranked.get(mint, 0))
        if len(rows) < 100 or scanned == total:
            break
    remaining = max(0, total - scanned) if total is not None else (None if scanned == 300 else 0)
    return {"mints": sorted(ranked, key=ranked.get, reverse=True),
            "as_of": source["fetched_at"], "pages": page, "scanned": scanned,
            "scan_limit": 300, "excluded_rows": excluded, "duplicates": duplicates,
            "total_holdings": total, "unscanned_count": remaining}


LLMS = """# TailCheck Agent
Solana token due diligence powered by CoinGecko API data. No trade execution.
GET /api/verdict?q=<solana-mint|ticker|coingecko-id>
  Optional mode=ticker checks the first eight exact symbol matches, even if q is also a coin ID.
  -> JSON: mint, verdict (LOWER_RISK|CAUTION|HIGH_RISK|SEVERE_RISK|INSUFFICIENT_EVIDENCE),
     risk_score (null when refused), evidence[] with endpoint/field/fetched_at per rule,
     score_interval when scored, metrics with provenance, pools, gaps, uncertainty, what_would_change_my_mind,
     solana_rpc (unscored getAccountInfo, enabled unless explicitly disabled),
     tools_called, rules_version, snapshot_sha256.
  decision.state, decision.pause, decision.allow_research_draft and reasons are a
  research-only example policy. An upper bound >=25, gaps or a notice block drafts.
  cache_ttl_seconds is this server's configured TTL. served_at differs from as_of.
  409 = confirm a mint from candidates[] for fuzzy, ambiguous or truncated matches.
  truncated=true indicates more matching listings than checked.
  404 = unknown mint. 502/503 = upstream.
GET /api/wallet?address=<base58-solana-address>
  -> JSON: address, as_of, point-in-time holdings_summary, top_holdings (share of priced total),
     verdicts for up to 3 priced non-major mints, provenance, rules_version,
     snapshot_sha256, tools_called, caveats. Unpriced USD fields are null.
     Per-mint lookup failures appear in verdicts[].gaps. Read-only, no signature.
  200 with empty holdings when CoinGecko reports an empty balance list.
  400 = invalid Solana address. 404/502/503 = upstream. 429 = rate limit.
GET /api/preflight?mint=<full-mint>&amount_usd=<positive-USD>
  -> Verdict with research-only decision.pause, impact.estimate_pct (nullable),
     market_structure and spread_warning (null with fewer than two usable prices).
     Same cache as mint verdicts. Never a quote. No trading permission.
POST /api/draft JSON {mint, wallet (public), amount_atomic (positive u64 decimal string)}
  Uncached check costs 3. Only a fresh RESEARCH_READY decision with pause=false can send
  the public taker, sell mint and exact amount to Jupiter V2 for a USDC order. No automatic retry.
  paused = see decision.reasons, no order. simulated / simulation_failed = inspect simulation.err,
  logs and unitsConsumed. unknown = no verified result. Base64 unsigned transaction may expire.
  Mainnet simulateTransaction with sigVerify=false. No wallet connection, signing, execution or broadcast.
GET /api/alerts   GET /api/alerts.rss
  Recorded non-synthetic changes and errors. Optional mint, limit (1..60), before (next_before).
  JSON total covers all matching events across pages.
GET /api/demo   GET /api/demo?case=refusal
  Synthetic offline examples. The refusal case removes all pools before evaluation.
GET /api/watchlist
  Shared public mints, last_run (null until first patrol), interval and write availability.
  Default capacity 10. Use the server's returned limit for the deployed capacity.
GET /api/changes?mint=<full-mint>[&before=<window>&limit=30]
  Newest first. Includes baseline, change, no_change and error, plus next_before.
  no_change compares report fields only. Source clocks may be unknown or unchanged.
  Synthetic observations are explicitly marked. Errors are never scores.
GET /api/health   GET /api/markets   GET /api/openapi.json
Scores are TailCheck's own deterministic rules, not CoinGecko fields.
"""

OPENAPI = {"openapi": "3.0.3", "info": {"title": "TailCheck Agent", "version": "1.0.0"},
           "paths": {"/api/verdict": {"get": {"summary": "Solana token due diligence",
                      "parameters": [{"name": "q", "in": "query", "required": True,
                                      "schema": {"type": "string"}},
                                     {"name": "mode", "in": "query",
                                      "description": "ticker checks up to eight exact symbol matches, ignoring coin ID priority",
                                      "schema": {"type": "string", "enum": ["ticker"]}}],
                      "responses": {"200": {"description": "Verdict or refusal with evidence[].inputs, source_updates, decision (state, pause, allow_research_draft, reasons), cached, cache_ttl_seconds, served_at and unscored solana_rpc"},
                                    "400": {"description": "Missing or invalid query or mode"},
                                    "409": {"description": "Choose a mint. truncated means more matching listings than checked."},
                                    "404": {"description": "Unknown mint"},
                                    "429": {"description": "Per-IP rate limit"},
                                    "502": {"description": "CoinGecko upstream failure"},
                                    "503": {"description": "CoinGecko service unavailable or credentials missing"}}}},
                     "/api/demo": {"get": {"summary": "Synthetic, offline example",
                      "parameters": [{"name": "case", "in": "query",
                                      "description": "refusal removes all pools before running the rules",
                                      "schema": {"type": "string", "enum": ["sample", "refusal"]}}],
                      "responses": {"200": {"description": "Synthetic verdict or refusal with demo=true"},
                                    "400": {"description": "Unknown example"}}}},
                     "/api/wallet": {"get": {"summary": "Read-only Solana wallet triage",
                      "parameters": [{"name": "address", "in": "query", "required": True,
                                      "description": "Base58 address decoding to 32 bytes",
                                      "schema": {"type": "string", "minLength": 32, "maxLength": 44}}],
                      "responses": {"200": {"description": "CoinGecko holdings with a priced-only total, "
                                             "up to three non-major TailCheck verdicts with gaps, and provenance. "
                                             "Empty wallets return empty holdings and verdicts."},
                                    "400": {"description": "Invalid Solana address"},
                                    "404": {"description": "Wallet balances unavailable for this address"},
                                    "429": {"description": "Per-IP rate limit"},
                                    "502": {"description": "CoinGecko upstream failure"},
                                    "503": {"description": "CoinGecko service unavailable or credentials missing"}}}},
                     "/api/health": {"get": {"summary": "Health",
                                             "responses": {"200": {"description": "ok"}}}}}}


MINT_PARAM = {"name": "mint", "in": "query", "required": True,
              "schema": {"type": "string", "minLength": 32, "maxLength": 44}}
WATCH_RESPONSES = {"200": {"description": "Membership result, including idempotent repeats"},
                   "400": {"description": "Invalid mint or request"},
                   "403": {"description": "Writes disabled or cross-site request"},
                   "409": {"description": "List full or membership replaced"},
                   "413": {"description": "Body exceeds 512 bytes"},
                   "415": {"description": "JSON required"},
                   "429": {"description": "Write limit exceeded"},
                   "503": {"description": "Watch storage unavailable"}}
OPENAPI["paths"]["/api/watchlist"] = {
    "get": {"summary": "Shared mints and last patrol heartbeat",
            "responses": {"200": {"description": "items, limit, writable, interval_minutes and last_run"}}},
    "post": {"summary": "Add a public mint without fetching evidence",
             "requestBody": {"required": True, "content": {"application/json": {"schema": {
                 "type": "object", "required": ["mint"], "additionalProperties": False,
                 "properties": {"mint": MINT_PARAM["schema"]}}}}},
             "responses": {**WATCH_RESPONSES, "201": {"description": "Mint added"}}},
    "delete": {"summary": "Remove public mint, keep recorded history",
               "parameters": [MINT_PARAM, {"name": "added_at", "in": "query",
                                           "description": "Reject removal after a delete and re-add",
                                           "schema": {"type": "string"}}],
               "responses": WATCH_RESPONSES}}
OPENAPI["paths"]["/api/changes"] = {"get": {
    "summary": "Per-mint timeline including failed patrols, newest first",
    "parameters": [MINT_PARAM, {"name": "before", "in": "query", "schema": {"type": "integer", "minimum": 1}},
                   {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 60}}],
    "responses": {"200": {"description": "mint, observations and next_before. New observations may include market and priority_receipt."},
                  "400": {"description": "Invalid mint or page"},
                  "503": {"description": "Watch storage unavailable"}}}}


OPENAPI["paths"]["/api/preflight"] = {"get": {
    "summary": "Read-only research decision and unscored constant-product impact estimate",
    "parameters": [MINT_PARAM, {"name": "amount_usd", "in": "query", "required": True,
                                "schema": {"type": "number", "exclusiveMinimum": True,
                                           "minimum": 0, "maximum": MAX_USD}}],
    "responses": {**OPENAPI["paths"]["/api/verdict"]["get"]["responses"],
                  "200": {"description": "Verdict including refusal, decision.pause, amount_usd, impact "
                          "(estimate_pct or null, model), market_structure, nullable spread_warning. No quote."}}}}
OPENAPI["paths"]["/api/watchlist/wallet"] = {"post": {
    "summary": "Add priced non-major mints from up to 300 wallet rows to the public patrol",
    "requestBody": {"required": True, "content": {"application/json": {"schema": {
        "type": "object", "required": ["address"], "additionalProperties": False,
        "properties": {"address": MINT_PARAM["schema"]}}}}},
    "responses": {**WATCH_RESPONSES, "200": {"description": "added, already_watched, truncated_count, "
                  "truncated, limit, scan_limit, scanned and unscanned_count (null if unknown)"},
                  "502": {"description": "Wallet lookup failed before enrollment"}}}}
for path in ("/api/alerts", "/api/alerts.rss"):
    OPENAPI["paths"][path] = {"get": {
        "summary": "Recorded non-synthetic changes and errors, newest first",
        "parameters": [{**MINT_PARAM, "required": False}, {"name": "before", "in": "query",
            "schema": {"type": "string"}, "description": "next_before from JSON feed"},
            {"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 60}}],
        "responses": {"200": {"description": "RSS 2.0" if path.endswith("rss") else "JSON Feed with total, items and next_before"},
                      "400": {"description": "Invalid filter or cursor"}, "429": {"description": "Feed limit"},
                      "503": {"description": "Watch storage unavailable"}}}}


OPENAPI["paths"]["/api/draft"] = {"post": {
    "summary": "Fresh evidence gate, unsigned Jupiter V2 order to USDC and mainnet simulation only",
    "requestBody": {"required": True, "content": {"application/json": {"schema": {
        "type": "object", "required": ["mint", "wallet", "amount_atomic"], "additionalProperties": False,
        "properties": {"mint": MINT_PARAM["schema"], "wallet": MINT_PARAM["schema"],
                       "amount_atomic": {"type": "string", "pattern": "^[1-9][0-9]{0,19}$",
                                         "description": "Exact positive u64 decimal digits"}}}}}},
    "responses": {"400": {"description": "Invalid mint, public wallet or exact u64 amount"},
        "403": {"description": "Cross-site request"}, "413": WATCH_RESPONSES["413"],
        "415": WATCH_RESPONSES["415"], "429": {"description": "Draft or investigation budget reached"},
        "404": {"description": "Mint unavailable"}, "502": {"description": "Fresh evidence unavailable"},
        "503": {"description": "Provider or configuration unavailable"},
        "200": {"description": "paused (decision.reasons), simulated, simulation_failed or unknown. "
                "Only a fresh RESEARCH_READY decision with pause=false permits a quote, unsigned base64 transaction, requestId and "
                "simulation (sigVerify=false, err, logs, unitsConsumed, slot). No execution."}}}}


OPENAPI["paths"]["/api/board"] = board.SPEC
LLMS += board.GUIDE
LLMS += "Forwarded watchlist writes are disabled unless explicitly enabled. Check writable first.\n"


def offline_demo(case="sample"):
    snap = json.loads((ROOT / "fixtures/sample_snapshot.json").read_text())
    if case == "refusal":
        snap["pools"] = []
        change = "Removed all DEX pools before applying the same scoring rules."
    else:
        # UI regression: same row contains explicit null, omitted, and measured zero.
        snap["pools"][0]["price_change_percentage"] = {"m5": None, "h24": 0}
        change = "First pool shows a null 5m change, an omitted 1h change and a measured 24h zero."
    at = datetime(2026, 12, 11, tzinfo=timezone.utc)
    response = {"mint": snap["mint"], "token": snap["token"], "as_of": at.isoformat(),
            **evaluate(snap, at), "pools": snap["pools"], "tools_called": [],
            "snapshot_sha256": snapshot_hash(snap), "demo": True, "demo_case": case,
            "report": {"summary": f"Synthetic example. {change} No live CoinGecko calls.",
                       "plan": ["Load the synthetic fixture.", change, "Run the rules at the frozen time."]}}

    response["market_structure"] = structure(snap["pools"], snap["fetched"].get("pools"))
    response["decision"] = decide(response)
    return response


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass  # never log query strings/headers

    def send_body(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype if ctype == "image/png" else ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if urlparse(self.path).path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
            if code == 429:
                self.send_header("Retry-After", "300")
        self.end_headers()
        self.wfile.write(b)

    def json(self, code, obj):
        if urlparse(self.path).path in ("/api/verdict", "/api/preflight") and (code != 200 or "decision" in obj):
            obj = {**obj, "decision": decide(obj, code),
                   "cache_ttl_seconds": max(0, CACHE_TTL), "served_at": now_iso()}
        self.send_body(code, json.dumps(obj))

    def rate_ok(self, cost=1, *, feed=False):
        ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0]
        with LOCK:
            q, t = HITS[("feed", ip) if feed else ip], time.time()
            while q and q[0] < t - 300:
                q.popleft()
            if len(q) + cost > (60 if feed else RATE):
                return False
            q.extend([t] * cost)
            return True

    def cached(self, key, fn):
        with LOCK:
            hit = CACHE.get(key)
            if hit and time.time() - hit[0] < CACHE_TTL:
                return hit[1], True
        val = fn()
        with LOCK:
            now = time.time()
            for old in [k for k, (t, _) in CACHE.items() if now - t >= CACHE_TTL]:
                del CACHE[old]
            if len(CACHE) >= 512:
                CACHE.pop(next(iter(CACHE)))
            CACHE[key] = (now, val)
        return val, False

    def guard_write(self, *, bucket=None, peer_limit=None, total_limit=None):
        # Bound the entire queue. Never key a write allowance on an untrusted forwarding header.
        peer, tick = self.client_address[0], time.monotonic()
        bucket = WATCH_HITS if bucket is None else bucket
        with LOCK:
            while bucket and bucket[0][0] <= tick - 300:
                bucket.popleft()
            if (len(bucket) >= (total_limit or WATCH_GLOBAL_RATE)
                    or sum(ip == peer for _, ip in bucket) >= (peer_limit or WATCH_RATE)):
                raise WatchError(429, "Write limit reached. Try again in five minutes.")
            bucket.append((tick, peer))
        origin, host = self.headers.get("Origin"), self.headers.get("Host")
        if (self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or origin is not None and origin not in (f"http://{host}", f"https://{host}")):
            raise WatchError(403, "Cross-site writes are disabled.")
        if "Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) > 1:
            raise WatchError(400, "Use one explicit content length.")
        size = int(self.headers.get("Content-Length", "0"))
        if size > 512 or size < 0:
            raise WatchError(413, "Write body limit is 512 bytes.")
        return size

    def watch(self, u):
        forwarded = any(h in self.headers for h in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Proto",
                                                     "X-Forwarded-Host"))
        proxy_locked = forwarded and os.environ.get("WATCHLIST_PROXY_WRITES") != "1"
        try:
            params = parse_qs(u.query, keep_blank_values=True, max_num_fields=3)
            if any(len(values) != 1 for values in params.values()):
                raise WatchError(400, "Repeated parameters are not accepted.")
            query = {k: v[0] for k, v in params.items()}
            if self.command == "GET":
                if u.path in ("/api/alerts", "/api/alerts.rss"):
                    if set(query) - {"mint", "before", "limit"}:
                        raise WatchError(400, "Unknown feed parameter.")
                    if not self.rate_ok(feed=True):
                        raise WatchError(429, "Feed request limit reached.")
                    page = Store().alerts(query.get("mint"), query.get("before"), int(query.get("limit", 30)))
                    data = alerts.feed(page, query)
                    if u.path.endswith(".rss"):
                        return self.send_body(200, alerts.rss(data), "application/rss+xml")
                    return self.json(200, data)
                if u.path == "/api/watchlist":
                    data = Store().read()
                    data["writable"] = data["writable"] and not proxy_locked
                    return self.json(200, data)
                if set(query) - {"mint", "before", "limit"}:
                    raise WatchError(400, "Unknown history parameter.")
                before = int(query["before"]) if "before" in query else None
                return self.json(200, Store().history(query.get("mint"), before, int(query.get("limit", 30))))
            wallet = u.path == "/api/watchlist/wallet" and self.command == "POST"
            if not wallet and u.path != "/api/watchlist":
                return self.json(404, {"error": "not found"})
            size = self.guard_write()
            if proxy_locked:
                raise WatchError(403, "The shared list is read-only through this proxy.")
            if self.command == "DELETE":
                if size or set(query) - {"mint", "added_at"}:
                    raise WatchError(400, "Use DELETE with mint and optional added_at in the query.")
                return self.json(200, Store().edit(query.get("mint"), remove=True, added_at=query.get("added_at")))
            if self.headers.get_content_type() != "application/json":
                raise WatchError(415, "Send application/json.")
            self.connection.settimeout(5)
            raw = self.rfile.read(size)
            # Reject a duplicate "mint" instead of silently choosing the last address.
            body = json.loads(raw.decode("utf-8"),
                              object_pairs_hook=lambda pairs: dict(pairs) if len(pairs) == 1 else None)
            field = "address" if wallet else "mint"
            if len(raw) != size or query or not isinstance(body, dict) or set(body) != {field}:
                raise WatchError(400, f"Send a JSON object containing only {field}.")
            if wallet:
                address = body["address"]
                if not is_mint(address):
                    raise WatchError(400, "Enter a complete Solana wallet address.")
                store = Store()
                if not store.writable:
                    raise WatchError(403, "The shared list is currently read-only.")
                if not self.rate_ok(cost=3):
                    raise WatchError(429, "Wallet lookup limit reached.")
                scan, hit = self.cached(("scan", address), lambda: patrol_candidates(address))
                result = store.enroll(scan["mints"])
                return self.json(200, {**{k: v for k, v in scan.items() if k != "mints"},
                                       **result, "cached": hit})
            result = Store().edit(body["mint"])
            return self.json(201 if result["added"] else 200, result)
        except UpstreamError as exc:
            return self.json(503 if exc.status == 503 else 502,
                             {"error": "CoinGecko wallet lookup unavailable. No mints added."})
        except WatchError as exc:
            return self.json(exc.status, {"error": str(exc)})
        except (ValueError, RecursionError, TimeoutError):
            return self.json(400, {"error": "Invalid watch request."})
        except (sqlite3.Error, OSError):
            return self.json(503, {"error": "Watch storage unavailable. Refresh to check its state."})

    def read_object(self, u, bucket, peer_limit, total_limit):
        size = self.guard_write(bucket=bucket, peer_limit=peer_limit, total_limit=total_limit)
        if self.headers.get_content_type() != "application/json":
            raise WatchError(415, "Send application/json.")
        if u.query or u.params or u.fragment or not size:
            raise ValueError()
        self.connection.settimeout(5)
        raw = self.rfile.read(size)

        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError()
            return dict(pairs)

        body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        if len(raw) != size or not isinstance(body, dict):
            raise ValueError()
        return body

    def make_draft(self, u):
        try:
            body = self.read_object(u, DRAFT_HITS, 10, 30)
            if not draft.valid(body):
                raise ValueError()
            if not self.rate_ok(cost=3):
                raise WatchError(429, "Fresh check limit reached. Try again in five minutes.")
            result = draft.prepare(body, lambda m: investigate(m, Client(timeout=7)))
            return self.json(200, result)
        except WatchError as exc:
            code, message = exc.status, str(exc)
        except (ValueError, RecursionError, TimeoutError):
            code, message = 400, "Use a full sell mint, public wallet and positive atomic amount as digits."
        except NotFound:
            code, message = 404, "Mint unavailable."
        except UpstreamError as exc:
            code = 503 if exc.status == 503 else 502
            message = "Fresh CoinGecko evidence unavailable."
        except Exception:
            code, message = 503, "Fresh check unavailable."
        return self.json(code, {"status": "unknown", "error": message, "decision": decide({}, code)})

    def webhook(self,u):
        if not hooks.allowed():
            return self.json(404, {"error":"not found"})
        try:
            data = self.read_object(u, HOOK_HITS, 8, 20)
            if (not alerts.PUBLIC_URL.startswith("https://") or self.headers.get_all("Origin") != [alerts.PUBLIC_URL]
                    or self.headers.get_all("Host") != [urlparse(alerts.PUBLIC_URL).netloc]):
                raise WatchError(403, "Use the configured origin.")
            code, result = hooks.Hooks(Store()).manage(data)
            return self.json(code, result)
        except WatchError as exc:
            return self.json(exc.status, {"error":str(exc)})
        except (ValueError, RecursionError, TimeoutError):
            return self.json(400, {"error":"Invalid Webhook request."})
        except Exception:
            return self.json(503, {"error":"Webhook storage unavailable. Check status before retrying."})

    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/api/webhooks":
            return self.webhook(u)
        if u.path == "/api/draft":
            return self.make_draft(u)
        self.watch(u)

    def do_DELETE(self):
        self.watch(urlparse(self.path))

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path == "/static/share.png":
                return self.send_body(200, (ROOT / "static/share.png").read_bytes(), "image/png")
            if u.path == "/":
                page = (ROOT / "static/index.html").read_bytes()
                if anchor.config():
                    page = page.replace(b"</body>", b'<script src="/static/proof.js"></script></body>')
                return self.send_body(200, page, "text/html")
            if u.path in ("/api/anchor", "/static/proof.js"):
                meta = anchor.config()
                if not meta:
                    return self.json(404, {"error": "not found"})
                if u.path == "/api/anchor":
                    return self.json(200, anchor.lookup(meta))
                return self.send_body(200, (ROOT / "static/proof.js").read_bytes(), "text/javascript")
            if u.path in ("/static/patrol.js", "/static/patrol.css", "/static/draft.js", "/static/board.js"):
                mime = "text/css" if u.path.endswith(".css") else "text/javascript"
                return self.send_body(200, (ROOT / u.path[1:]).read_bytes(), mime)
            if u.path in ("/api/watchlist", "/api/changes", "/api/alerts", "/api/alerts.rss"):
                return self.watch(u)
            if u.path == "/api/board":
                if u.query:
                    return self.json(400, {"error": "No board parameters accepted."})
                try:
                    data = board.read(Store())
                    json.dumps(data, allow_nan=False)
                except (WatchError, sqlite3.Error, OSError, ValueError, KeyError, TypeError,
                        AttributeError, RecursionError, OverflowError):
                    return self.json(503, {"error": "Patrol evidence unknown."})
                return self.json(200, data)
            if u.path == "/api/health":
                return self.json(200, {"ok": True, "agent": "TailCheck Agent",
                                       "rules_version": RULES_VERSION, "cache_ttl_seconds": max(0, CACHE_TTL),
                                       "coingecko_key_configured": bool(os.environ.get("COINGECKO_API_KEY")),
                                       "time": now_iso()})
            if u.path == "/llms.txt":
                return self.send_body(200, LLMS + (hooks.GUIDE if hooks.allowed() else '') + (anchor.GUIDE if anchor.config() else ""), "text/plain")
            if u.path == "/api/openapi.json":
                paths = dict(OPENAPI["paths"])
                if hooks.allowed():
                    paths["/api/webhooks"] = hooks.SPEC
                if anchor.config():
                    paths["/api/anchor"] = anchor.SPEC
                return self.json(200, {**OPENAPI, "paths": paths})
            if u.path == "/api/demo":
                case = parse_qs(u.query, keep_blank_values=True).get("case", ["sample"])[0]
                if case not in ("sample", "refusal"):
                    return self.json(400, {"error": "case must be sample or refusal"})
                return self.json(200, offline_demo(case))
            if u.path == "/api/markets":
                val, hit = self.cached("markets", lambda: {
                    "coins": Client().markets(), "fetched_at": now_iso(),
                    "attribution": "Data by CoinGecko API"})
                return self.json(200, {**val, "cached": hit})
            if u.path == "/api/preflight":
                params = parse_qs(u.query, keep_blank_values=True)
                if (set(params) != {"mint", "amount_usd"} or any(len(a) != 1 for a in params.values())
                        or not is_mint(params["mint"][0])):
                    return self.json(400, {"error": "Send one full Solana mint and one amount_usd."})
                mint = params["mint"][0]
                try:
                    amount = amount_usd(params["amount_usd"][0])
                except ValueError as e:
                    return self.json(400, {"error": str(e)})
                if not self.rate_ok():
                    return self.json(429, {"error": "Check limit reached. Try again in five minutes."})
                val, hit = self.cached(("verdict", "", mint), lambda: investigate(mint))
                return self.json(200, {**preflight(val, amount), "cached": hit})
            if u.path == "/api/verdict":
                params = parse_qs(u.query)
                q = (params.get("q") or [""])[0].strip()
                mode = (params.get("mode") or [""])[0]
                if mode not in ("", "ticker"):
                    return self.json(400, {"error": "mode must be ticker or omitted"})
                if not q or len(q) > 120:
                    return self.json(400, {"error": "q is required (mint, ticker or CoinGecko id)"})
                if not self.rate_ok():
                    return self.json(429, {"error": "rate limit: try again in a few minutes"})
                val, hit = self.cached(("verdict", mode, q), lambda: investigate(q, ticker_only=mode == "ticker"))
                return self.json(200, {**val, "cached": hit})
            if u.path == "/api/wallet":
                address = (parse_qs(u.query).get("address") or [""])[0].strip()
                if address.lower().startswith("0x"):
                    return self.json(400, {"error": "0x addresses are Ethereum-style. TailCheck reads Solana wallets only."})
                if not is_mint(address):
                    return self.json(400, {"error": "address must be a Solana address (base58, exactly 32 decoded bytes)"})
                if not self.rate_ok(cost=3):  # balances + up to 3 verdicts upstream
                    return self.json(429, {"error": "rate limit: try again in a few minutes"})
                val, hit = self.cached("w:" + address, lambda: wallet_triage(address))
                return self.json(200, {**val, "cached": hit})
            return self.json(404, {"error": "not found"})
        except Ambiguous as e:
            return self.json(409, {"error": "ambiguous ticker", "candidates": e.candidates,
                                   "truncated": e.truncated})
        except NotFound as e:
            return self.json(404, {"error": "not found", "detail": str(e)})
        except UpstreamError as e:
            return self.json(503 if e.status == 503 else 502,
                             {"error": "upstream CoinGecko failure", "detail": str(e)})
        except Exception as e:
            return self.json(500, {"error": "internal error", "detail": type(e).__name__})


if __name__ == "__main__":
    host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8403"))
    with ThreadingHTTPServer((host, port), H) as server:
        print(f"TailCheck Agent on http://{host}:{server.server_port}", flush=True)
        server.serve_forever()
