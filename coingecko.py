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
    def __init__(self, candidates):
        super().__init__("ambiguous ticker: choose a mint")
        self.candidates = candidates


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
            "x-cg-pro-api-key": self.key, "accept": "application/json",
            "user-agent": "TailCheck-Agent/1.0"})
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

    def wallet_balances(self, address):
        # Endpoint and response fields adapted from our team's Weekbook balance reader.
        path = f"/onchain/wallets/{address}/balances?networks=solana"
        data = self.get(path)
        try:
            balances = data["data"]["attributes"]["balances"]
        except (KeyError, TypeError):
            balances = None
        if not isinstance(balances, list) or not all(isinstance(b, dict) for b in balances):
            raise UpstreamError(502, path, "(unexpected wallet balances response)")
        return balances, {"endpoint": path, "field": "data.attributes.balances", "fetched_at": _now()}

    def resolve(self, query):
        """Mint is the primary key. A ticker is never guessed: if several
        Solana mints match exactly, raise Ambiguous with the candidates."""
        q = query.strip()
        if is_mint(q):
            return q, {"input_kind": "mint", "candidates": []}
        found = self.get("/search?query=" + urllib.parse.quote(q)).get("coins") or []
        if not found:
            raise NotFound(404, "/search", f"(no coin matches {q!r})")
        exact_id = [c for c in found if c["id"].lower() == q.lower()]
        pool = exact_id or found[:8]

        def with_mint(c):
            try:
                d = self.get(f"/coins/{c['id']}?localization=false&tickers=false&market_data=false"
                             "&community_data=false&developer_data=false")
            except NotFound:
                return None
            mint = (d.get("platforms") or {}).get("solana")
            if not mint:
                return None
            return {"id": c["id"], "name": c.get("name"), "symbol": c.get("symbol"),
                    "market_cap_rank": c.get("market_cap_rank"), "mint": mint}

        with ThreadPoolExecutor(max_workers=8) as ex:
            cands = [c for c in ex.map(with_mint, pool) if c]
        if not cands:
            raise NotFound(404, "/search", f"(matches for {q!r} have no Solana mint)")
        if exact_id and len(cands) == 1:
            return cands[0]["mint"], {"input_kind": "coingecko_id", "candidates": cands}
        exact = [c for c in cands if (c["symbol"] or "").lower() == q.lower()
                 or (c["name"] or "").lower() == q.lower()]
        chosen = exact if exact else cands
        if len(chosen) == 1:
            return chosen[0]["mint"], {"input_kind": "ticker_unique", "candidates": cands}
        raise Ambiguous(chosen)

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
                return name, self.get(path), None
            except NotFound:
                return name, None, "404"

        with ThreadPoolExecutor(max_workers=5) as ex:
            for name, data, err in ex.map(fetch, paths.items()):
                raw[name], fetched[name] = data, _now()
                if err and name not in ("token", "listing"):
                    gaps.append(f"{name} endpoint returned 404")
        if raw["token"] is None:
            raise NotFound(404, paths["token"], "(mint not found in CoinGecko onchain index)")
        _addr = ((raw["token"].get("data") or {}).get("attributes") or {}).get("address")
        if _addr and _addr != mint:
            raise UpstreamError(502, paths["token"], "(returned mint does not match requested mint)")
        pools = []
        for p in (raw["pools"] or {}).get("data") or []:
            a = dict(p.get("attributes") or {})
            a["dex"] = (((p.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id")
            pools.append(a)
        listing = None
        if raw["listing"]:
            d = raw["listing"]
            listing = {"id": d.get("id"), "name": d.get("name"), "symbol": d.get("symbol"),
                       "market_cap_rank": d.get("market_cap_rank"),
                       "categories": d.get("categories"), "public_notice": d.get("public_notice"),
                       "preview_listing": d.get("preview_listing")}
        return {"mint": mint, "fetched": fetched, "endpoints": paths,
                "token": (raw["token"].get("data") or {}).get("attributes") or {},
                "pools": pools,
                "info": ((raw["info"] or {}).get("data") or {}).get("attributes"),
                "top_holders": ((raw["top_holders"] or {}).get("data") or {}).get("attributes"),
                "listing": listing, "gaps": gaps}

    def markets(self):
        return self.get("/coins/markets?vs_currency=usd&category=solana-ecosystem"
                        "&per_page=8&page=1&order=market_cap_desc")

    def trending(self):
        return self.get("/search/trending")
