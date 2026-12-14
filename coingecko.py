"""CoinGecko Pro REST client. Key comes only from COINGECKO_API_KEY env,
is sent only as the x-cg-pro-api-key header, and is never logged or returned."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

BASE = os.environ.get("COINGECKO_BASE_URL", "https://pro-api.coingecko.com/api/v3")
MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
def is_mint(q):
    if not isinstance(q, str) or not MINT_RE.fullmatch(q): return False
    n = 0
    for c in q: n = n*58 + _B58.index(c)
    return len(n.to_bytes((n.bit_length()+7)//8, "big") if n else b"") + (len(q)-len(q.lstrip("1"))) == 32


class UpstreamError(Exception):
    def __init__(self, status, path, detail=""):
        super().__init__(f"CoinGecko {status} for {path} {detail}".strip())
        self.status, self.path = status, path


class NotFound(UpstreamError):
    pass


class Ambiguous(Exception):
    def __init__(self, candidates, *, truncated=False):
        super().__init__("ambiguous ticker: choose a mint")
        self.candidates = candidates
        self.truncated = truncated


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Client:
    def __init__(self, key=None, timeout=30):
        self.key = key if key is not None else os.environ.get("COINGECKO_API_KEY", "")
        self.timeout = timeout
        self.calls = []  # tool trace: path/status/ms only, never headers

    def get(self, path):
        if not self.key:
            raise UpstreamError(503, path, "(COINGECKO_API_KEY not configured)")
        req = urllib.request.Request(BASE + path, headers={
            "accept": "application/json", "user-agent": "TailCheck-Agent/1.0"})
        req.add_unredirected_header("x-cg-pro-api-key", self.key)
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.load(r)
                self.calls.append({"tool": "coingecko.get", "endpoint": path,
                                   "status": r.status, "ms": int((time.time() - t0) * 1000),
                                   "fetched_at": _now()})
                return data
        except urllib.error.HTTPError as e:
            self.calls.append({"tool": "coingecko.get", "endpoint": path, "status": e.code,
                               "ms": int((time.time() - t0) * 1000), "fetched_at": _now()})
            if e.code == 404:
                raise NotFound(404, path) from None
            raise UpstreamError(e.code, path) from None
        except Exception as e:  # network/timeout: loud, no fake fallback
            self.calls.append({"tool": "coingecko.get", "endpoint": path, "status": "network_error",
                               "ms": int((time.time() - t0) * 1000), "fetched_at": _now()})
            raise UpstreamError(502, path, f"({type(e).__name__})") from None

    def wallet_balances(self, address, *, page=None):
        # Endpoint and response fields adapted from our team's Weekbook balance reader.
        path = f"/onchain/wallets/{address}/balances?networks=solana"
        if page is not None:
            path += f"&per_page=100&page={page}"
        data = self.get(path)
        try:
            balances = data["data"]["attributes"]["balances"]
        except (KeyError, TypeError):
            balances = None
        if not isinstance(balances, list) or not all(isinstance(b, dict) for b in balances):
            raise UpstreamError(502, path, "(unexpected wallet balances response)")
        attrs = data["data"]["attributes"]
        if attrs.get("wallet_address", address) != address or data["data"].get("id", address) != address:
            raise UpstreamError(502, path, "(wallet mismatch)")
        source = {"endpoint": path, "field": "data.attributes.balances", "fetched_at": _now()}
        if page is not None:
            source["total_holdings"] = attrs.get("total_holdings")
        return balances, source

    def resolve(self, query, *, ticker_only=False):
        """Default to mint or exact coin ID. Explicit ticker searches also
        consider symbols that collide with a CoinGecko ID."""
        q = query.strip()
        if not ticker_only and is_mint(q):
            return q, {"input_kind": "mint", "candidates": []}
        search = self.get("/search?query=" + urllib.parse.quote(q, safe=""))
        found = search.get("coins") if isinstance(search, dict) else None
        if not isinstance(found, list) or not all(isinstance(c, dict) and isinstance(c.get("id"), str)
                                                  and c["id"] for c in found):
            raise UpstreamError(502, "/search", "(unexpected search response)")
        # Match before the eight-listing limit. A fuzzy match, even if the
        # only one returned, must be confirmed by selecting its exact mint.
        exact_id = [] if ticker_only else [c for c in found if c["id"].lower() == q.lower()]
        keys = ("symbol",) if ticker_only else ("symbol", "name")
        exact = [c for c in found if any(isinstance(c.get(k), str) and c[k].lower() == q.lower()
                                         for k in keys)]
        matched = exact_id or exact or ([] if ticker_only else found)
        if not matched:
            raise NotFound(404, "/search", f"(no coin matches {q!r})")
        pool = matched[:8]

        def with_mint(c):
            try:
                coin_id = urllib.parse.quote(c["id"], safe="")
                d = self.get(f"/coins/{coin_id}?localization=false&tickers=false&market_data=false"
                             "&community_data=false&developer_data=false")
            except NotFound:
                return None
            if not isinstance(d, dict) or not isinstance(d.get("platforms"), dict):
                raise UpstreamError(502, "/coins/" + coin_id, "(unexpected platforms response)")
            mint = d["platforms"].get("solana")
            if not is_mint(mint):
                return None
            return {"id": c["id"], "name": c.get("name"), "symbol": c.get("symbol"),
                    "market_cap_rank": c.get("market_cap_rank"), "mint": mint}

        with ThreadPoolExecutor(max_workers=8) as ex:
            cands = [c for c in ex.map(with_mint, pool) if c]
        # Several listings for one mint are still one Solana identity.
        unique = {}
        for candidate in cands:
            unique.setdefault(candidate["mint"], candidate)
        cands = list(unique.values())
        if not cands:
            raise NotFound(404, "/search", f"(no valid Solana mint among {len(pool)} checked matches for {q!r})")
        if len(matched) > len(pool):
            # An unchecked listing might refer to another mint.
            raise Ambiguous(cands, truncated=True)
        if exact_id and len(cands) == 1:
            return cands[0]["mint"], {"input_kind": "coingecko_id", "candidates": cands}
        if exact and len(cands) == 1:
            return cands[0]["mint"], {"input_kind": "ticker_unique", "candidates": cands}
        raise Ambiguous(cands)

    def snapshot(self, mint):
        paths = {
            "token": f"/onchain/networks/solana/tokens/{mint}",
            "pools": f"/onchain/networks/solana/tokens/{mint}/pools?page=1",
            "info": f"/onchain/networks/solana/tokens/{mint}/info",
            "top_holders": f"/onchain/networks/solana/tokens/{mint}/top_holders",
            "listing": f"/coins/solana/contract/{mint}",
        }
        raw, gaps, fetched = {}, [], {}

        def fetch(item):
            name, path = item
            try:
                data = self.get(path)
                if not isinstance(data, dict):
                    raise UpstreamError(502, path, "(unexpected response)")
                return name, data, _now()
            except NotFound:
                return name, None, _now()

        with ThreadPoolExecutor(max_workers=5) as ex:
            for name, data, timestamp in ex.map(fetch, paths.items()):
                raw[name], fetched[name] = data, timestamp
                if data is None and name not in ("token", "listing"):
                    gaps.append(f"{name} endpoint returned 404")
        if raw["token"] is None:
            raise NotFound(404, paths["token"], "(mint not found in CoinGecko onchain index)")

        def attributes(section):
            if raw[section] is None:
                return None
            record = raw[section].get("data")
            if not isinstance(record, dict) or not isinstance(record.get("attributes"), dict):
                raise UpstreamError(502, paths[section], "(unexpected token response)")
            return record["attributes"]

        token = attributes("token")
        if token.get("address") != mint:
            raise UpstreamError(502, paths["token"], "(missing or mismatched mint address)")
        rows = raw["pools"].get("data") if raw["pools"] is not None else []
        if not isinstance(rows, list):
            raise UpstreamError(502, paths["pools"], "(unexpected pools response)")
        pools = []
        for p in rows:
            if not isinstance(p, dict) or not isinstance(p.get("attributes"), dict) or not p["attributes"]:
                raise UpstreamError(502, paths["pools"], "(unexpected pool record)")
            a = dict(p["attributes"])
            a["dex"] = (((p.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
            pools.append(a)
        listing = None
        if raw["listing"] is not None:
            d = raw["listing"]
            if not d.get("id"):
                raise UpstreamError(502, paths["listing"], "(unexpected listing response)")
            listing = {"id": d.get("id"), "name": d.get("name"), "symbol": d.get("symbol"),
                       "market_cap_rank": d.get("market_cap_rank"),
                       "categories": d.get("categories"), "public_notice": d.get("public_notice"),
                       "preview_listing": d.get("preview_listing"),
                       "last_updated": d.get("last_updated")}
        return {"mint": mint, "fetched": fetched, "endpoints": paths,
                "token": token,
                "pools": pools,
                "info": attributes("info"),
                "top_holders": attributes("top_holders"),
                "listing": listing, "gaps": gaps}

    def markets(self):
        return self.get("/coins/markets?vs_currency=usd&category=solana-ecosystem"
                        "&per_page=8&page=1&order=market_cap_desc")

    def trending(self):
        return self.get("/search/trending")
