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
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from coingecko import Ambiguous, Client, NotFound, UpstreamError
from engine import RULES_VERSION, evaluate, snapshot_hash

ROOT = Path(__file__).parent
CACHE, LOCK = {}, threading.Lock()
CACHE_TTL = int(os.environ.get("CACHE_TTL_SECONDS", "300"))
HITS = defaultdict(deque)  # per-IP verdict calls, protects the API quota
RATE = int(os.environ.get("RATE_LIMIT_PER_5MIN", "30"))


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


LLMS = """# TailCheck Agent
Read-only Solana token due-diligence agent powered by CoinGecko API data.
GET /api/verdict?q=<solana-mint|ticker|coingecko-id>
  -> JSON: mint, verdict (LOWER_RISK|CAUTION|HIGH_RISK|SEVERE_RISK|INSUFFICIENT_EVIDENCE),
     risk_score (null when refused), evidence[] with endpoint/field/fetched_at per rule,
     metrics with provenance, pools, gaps, uncertainty, what_would_change_my_mind,
     tools_called, rules_version, snapshot_sha256.
  409 = ambiguous ticker, candidates[] lists mints. 404 = unknown mint. 502/503 = upstream.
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
                     "/api/health": {"get": {"summary": "Health",
                                             "responses": {"200": {"description": "ok"}}}}}}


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

    def rate_ok(self):
        ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0]
        q, t = HITS[ip], time.time()
        while q and q[0] < t - 300:
            q.popleft()
        if len(q) >= RATE:
            return False
        q.append(t)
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
