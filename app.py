#!/usr/bin/env python3
"""TailCheck Agent entry point. Python standard library only.

HOST (default 127.0.0.1), PORT (default 8403), COINGECKO_API_KEY from env.
Live upstream failures are returned loudly; sample data is never substituted.
"""
import json
import os
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from coingecko import Ambiguous, Client, NotFound, UpstreamError, is_mint
from engine import RULES_VERSION, _f, evaluate, snapshot_hash

ROOT = Path(__file__).parent
CACHE, LOCK = {}, threading.Lock()
CACHE_TTL = int(os.environ.get("CACHE_TTL_SECONDS", "300"))
HITS = defaultdict(deque)  # per-IP verdict and wallet calls, protects the API quota
RATE = int(os.environ.get("RATE_LIMIT_PER_5MIN", "30"))
MAJOR_MINTS = {  # wrapped SOL, native SOL, USDC, USDT, as used by Weekbook
    "So11111111111111111111111111111111111111112",
    "11111111111111111111111111111111",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
}


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def investigate(query, client=None):
    client = client or Client()
    mint, resolution = client.resolve(query)
    snap = client.snapshot(mint)
    result = evaluate(snap)
    t = snap["token"]
    top = sorted(result["evidence"], key=lambda e: -e["points"])[:3]
    if result["refused"]:
        summary = ("I refuse to score this mint: mandatory evidence is missing ("
                   + ", ".join(result["missing_mandatory"]) + "). A made-up number would be worse than none.")
    else:
        drivers = ", ".join(f"{e['rule']} (+{e['points']})" for e in top if e["points"]) or "no rule added risk points"
        summary = (f"{t.get('name')} ({t.get('symbol')}) scores {result['risk_score']}/100 "
                   f"({result['verdict']}) under {RULES_VERSION}. Main risk drivers: {drivers}. "
                   f"Uncertainty is {result['uncertainty']['level']}; every figure below names its "
                   "CoinGecko endpoint, field and fetch time.")
    pools = sorted(snap["pools"], key=lambda p: float(p.get("reserve_in_usd") or 0), reverse=True)
    return {"agent": "TailCheck Agent", "mint": mint, "as_of": now_iso(),
            "resolution": resolution, "token": {k: t.get(k) for k in
                ("name", "symbol", "decimals", "coingecko_coin_id", "image_url")},
            **result, "pools": pools[:10],
            "public_notice": (snap.get("listing") or {}).get("public_notice"),
            "snapshot_sha256": snapshot_hash(snap), "tools_called": client.calls,
            "report": {"summary": summary, "plan": [
                "Resolve the input to one Solana mint (never guess a ticker)",
                "Call CoinGecko onchain token, pools, info, top holders and contract listing in parallel",
                "Check mandatory gates; refuse with INSUFFICIENT_EVIDENCE if any is missing",
                f"Apply deterministic {RULES_VERSION} and attach provenance to every number",
                "State gaps, uncertainty, and what would change my mind"]},
            "attribution": "Data by CoinGecko API",
            "disclaimer": "Verdict and risk score are TailCheck's own rules, not CoinGecko "
                          "fields or ratings. Not financial advice. Read-only."}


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
            r = investigate(mint, client)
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


LLMS = """# TailCheck Agent
Read-only Solana token due-diligence agent powered by CoinGecko API data.
GET /api/verdict?q=<solana-mint|ticker|coingecko-id>
  -> JSON: mint, verdict (LOWER_RISK|CAUTION|HIGH_RISK|SEVERE_RISK|INSUFFICIENT_EVIDENCE),
     risk_score (null when refused), evidence[] with endpoint/field/fetched_at per rule,
     metrics with provenance, pools, gaps, uncertainty, what_would_change_my_mind,
     tools_called, rules_version, snapshot_sha256.
  409 = ambiguous ticker, candidates[] lists mints. 404 = unknown mint. 502/503 = upstream.
GET /api/wallet?address=<base58-solana-address>
  -> JSON: address, as_of, point-in-time holdings_summary, top_holdings (share of priced total),
     verdicts for up to 3 priced non-major mints, provenance, rules_version,
     snapshot_sha256, tools_called, caveats. Unpriced USD fields are null.
     Per-mint lookup failures appear in verdicts[].gaps. Read-only, no signature.
  200 with empty holdings when CoinGecko reports an empty balance list.
  400 = invalid Solana address. 404/502/503 = upstream. 429 = rate limit.
GET /api/health   GET /api/markets   GET /api/openapi.json
Scores are TailCheck's own deterministic rules, not CoinGecko fields.
"""

OPENAPI = {"openapi": "3.0.3", "info": {"title": "TailCheck Agent", "version": "1.0.0"},
           "paths": {"/api/verdict": {"get": {"summary": "Solana token due diligence",
                      "parameters": [{"name": "q", "in": "query", "required": True,
                                      "schema": {"type": "string"}}],
                      "responses": {"200": {"description": "Verdict with evidence"},
                                    "409": {"description": "Ambiguous ticker"},
                                    "404": {"description": "Unknown mint"}}}},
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


def offline_demo():
    snap = json.loads((ROOT / "fixtures/sample_snapshot.json").read_text())
    # UI regression: same source row contains explicit null, omitted, and measured zero.
    snap["pools"][0]["price_change_percentage"] = {"m5": None, "h24": 0}
    at = datetime(2026, 12, 11, tzinfo=timezone.utc)
    return {"mint": snap["mint"], "token": snap["token"], "as_of": at.isoformat(),
            **evaluate(snap, at), "pools": snap["pools"], "tools_called": [],
            "snapshot_sha256": snapshot_hash(snap), "demo": True,
            "report": {"summary": "Synthetic example; no live CoinGecko calls.",
                       "plan": ["Replay the frozen synthetic Solana-shaped snapshot."]}}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass  # never log query strings/headers

    def send_body(self, code, body, ctype="application/json"):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b)

    def json(self, code, obj):
        self.send_body(code, json.dumps(obj))

    def rate_ok(self, cost=1):
        ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0]
        with LOCK:
            q, t = HITS[ip], time.time()
            while q and q[0] < t - 300:
                q.popleft()
            if len(q) + cost > RATE:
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
            CACHE[key] = (time.time(), val)
        return val, False

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path == "/":
                return self.send_body(200, (ROOT / "static/index.html").read_bytes(), "text/html")
            if u.path == "/api/health":
                return self.json(200, {"ok": True, "agent": "TailCheck Agent",
                                       "rules_version": RULES_VERSION,
                                       "coingecko_key_configured": bool(os.environ.get("COINGECKO_API_KEY")),
                                       "time": now_iso()})
            if u.path == "/llms.txt":
                return self.send_body(200, LLMS, "text/plain")
            if u.path == "/api/openapi.json":
                return self.json(200, OPENAPI)
            if u.path == "/api/demo":
                return self.json(200, offline_demo())
            if u.path == "/api/markets":
                val, hit = self.cached("markets", lambda: {
                    "coins": Client().markets(), "fetched_at": now_iso(),
                    "attribution": "Data by CoinGecko API"})
                return self.json(200, {**val, "cached": hit})
            if u.path == "/api/verdict":
                q = (parse_qs(u.query).get("q") or [""])[0].strip()
                if not q or len(q) > 120:
                    return self.json(400, {"error": "q is required (mint, ticker or CoinGecko id)"})
                if not self.rate_ok():
                    return self.json(429, {"error": "rate limit: try again in a few minutes"})
                val, hit = self.cached("v:" + q, lambda: investigate(q))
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
            return self.json(409, {"error": "ambiguous ticker", "candidates": e.candidates})
        except NotFound as e:
            return self.json(404, {"error": "not found", "detail": str(e)})
        except UpstreamError as e:
            return self.json(503 if e.status == 503 else 502,
                             {"error": "upstream CoinGecko failure", "detail": str(e)})
        except Exception as e:
            return self.json(500, {"error": "internal error", "detail": type(e).__name__})


if __name__ == "__main__":
    host, port = os.environ.get("HOST", "127.0.0.1"), int(os.environ.get("PORT", "8403"))
    print(f"TailCheck Agent on http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), H).serve_forever()
