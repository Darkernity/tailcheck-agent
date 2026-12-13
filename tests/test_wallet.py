import json
import sys
import unittest
from collections import defaultdict, deque
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import coingecko
from engine import snapshot_hash

WALLET = "J8DF274FN8GHueeaYAAkU4Nk8awP4ZJeVozsJH7ATLxs"
WALLET_ROUTE = f"/api/wallet?address={WALLET}"
BALANCES = f"/onchain/wallets/{WALLET}/balances?networks=solana"
BASE = "https://coingecko.invalid/api/v3"
BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
JUP = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
RAY = "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R"
WIF = "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm"
MAJORS = ("So11111111111111111111111111111111111111112", "11111111111111111111111111111111",
          "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB")
FIXTURE = json.loads((ROOT / "fixtures/sample_snapshot.json").read_text())


def get(path):
    # Feed the real HTTP handler without opening a socket.
    response = BytesIO()
    conn = Mock()
    conn.makefile.return_value = BytesIO(f"GET {path} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode())
    conn.sendall.side_effect = response.write
    app.H(conn, ("127.0.0.1", 0), None)
    headers, body = response.getvalue().split(b"\r\n\r\n", 1)
    return int(headers.split()[1]), body


def record(attributes):
    return {"data": {"attributes": attributes}}


def evidence(mint, pools):
    token = f"/onchain/networks/solana/tokens/{mint}"
    return {token: record({**FIXTURE["token"], "address": mint}),
            token + "/pools?page=1": {"data": [{"attributes": p} for p in pools]},
            token + "/info": record(FIXTURE["info"]),
            token + "/top_holders": record(FIXTURE["top_holders"]),
            f"/coins/solana/contract/{mint}": FIXTURE["listing"]}


class WalletTests(unittest.TestCase):
    def setUp(self):
        self.urlopen = Mock(side_effect=AssertionError("Unexpected CoinGecko request"))
        for change in (patch.object(app, "CACHE", {}), patch.object(app, "CACHE_TTL", 300),
                       patch.object(app, "HITS", defaultdict(deque)), patch.object(app, "RATE", 30),
                       patch.object(app, "Client", lambda: coingecko.Client(key="offline-test")),
                       patch.object(coingecko, "BASE", BASE),
                       patch.object(coingecko.urllib.request, "urlopen", self.urlopen)):
            change.start()
            self.addCleanup(change.stop)

    def upstream(self, responses):
        def open_response(req, *, timeout):
            payload = responses[req.full_url.removeprefix(BASE)]
            if isinstance(payload, int):
                raise HTTPError(req.full_url, payload, "Mock HTTP error", {}, BytesIO())
            response = BytesIO(json.dumps(payload).encode())
            response.status = 200
            return response
        self.urlopen.side_effect = open_response

    def test_wallet_ranks_priced_holdings_and_isolates_token_failures(self):
        rows = [{"address": mint, "balance": "5", "value_usd": "1000"} for mint in MAJORS]
        rows += [{"address": WIF, "balance": "2", "value_usd": "20"},
                 {"address": RAY, "balance": "3", "value_usd": "30"},
                 {"address": BONK, "balance": "7", "value_usd": "70", "symbol": "USDC"},
                 {"address": JUP, "balance": "4", "value_usd": "40"},
                 {"address": "unpriced", "balance": "9", "value_usd": None},
                 {"address": "unverified-zero", "balance": "5", "value_usd": "0"},
                 {"address": "missing-value", "balance": "2"}]
        self.upstream({BALANCES: record({"balances": rows}), **evidence(BONK, FIXTURE["pools"]),
                       **evidence(JUP, []), **evidence(RAY, []),
                       f"/onchain/networks/solana/tokens/{RAY}": 404})
        status, body = get(WALLET_ROUTE)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["address"], WALLET)
        self.assertEqual(data["holdings_summary"], {"count": 11, "priced_total_usd": 4160, "unpriced_count": 3})
        top = data["top_holdings"]
        self.assertEqual(len(top), 10)
        self.assertEqual({h["mint"] for h in top[:4]}, set(MAJORS))
        self.assertEqual(top[4], {"mint": BONK, "symbol": "USDC", "name": None, "amount": 7,
                                  "usd_value": 70, "share": 70 / 4160})
        for holding in top[-2:]:
            self.assertIsNone(holding["usd_value"])
            self.assertIsNone(holding["share"])
        scored, refused, failed = data["verdicts"]
        self.assertEqual([scored["mint"], refused["mint"], failed["mint"]], [BONK, JUP, RAY])
        self.assertIsInstance(scored["risk_score"], int)
        self.assertEqual(refused["verdict"], "INSUFFICIENT_EVIDENCE")
        self.assertIsNone(refused["risk_score"])
        self.assertIn("Solana DEX pools", refused["gaps"])
        self.assertIsNone(failed["verdict"])
        self.assertIsNone(failed["risk_score"])
        self.assertIn("404", failed["gaps"][0])
        provenance = data["provenance"]
        self.assertEqual(provenance["endpoint"], BALANCES)
        self.assertEqual(data["as_of"], provenance["fetched_at"])
        self.assertEqual(data["rules_version"], app.RULES_VERSION)
        self.assertEqual(data["snapshot_sha256"], snapshot_hash(
            {"address": WALLET, "balances": rows, "provenance": provenance}))
        self.assertEqual(len(data["tools_called"]), 16)
        self.assertEqual(self.urlopen.call_count, 16)

    def test_nonempty_wallet_with_no_prices_has_no_usd_total(self):
        self.upstream({BALANCES: record({"balances": [{"address": BONK, "balance": "7", "value_usd": "0"}]})})
        status, body = get(WALLET_ROUTE)
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["holdings_summary"], {"count": 1, "priced_total_usd": None, "unpriced_count": 1})
        self.assertIsNone(data["top_holdings"][0]["usd_value"])
        self.assertEqual(data["verdicts"], [])
        self.urlopen.assert_called_once()

    def test_empty_wallet_cache_and_shared_verdict_rate_limit(self):
        self.upstream({BALANCES: record({"balances": []})})
        with patch.object(app, "RATE", 7), patch.object(app, "investigate", return_value={"verdict": "CAUTION"}):
            status, body = get(WALLET_ROUTE)
            self.assertEqual(status, 200)
            data = json.loads(body)
            self.assertEqual(data["holdings_summary"], {"count": 0, "priced_total_usd": 0, "unpriced_count": 0})
            self.assertEqual(data["top_holdings"], [])
            self.assertEqual(data["verdicts"], [])
            self.assertFalse(data["cached"])
            self.assertEqual(json.loads(get(WALLET_ROUTE)[1]), {**data, "cached": True})
            status, body = get(f"/api/verdict?q={WALLET}")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"verdict": "CAUTION", "cached": False})
            self.assertEqual(get(WALLET_ROUTE)[0], 429)
        self.urlopen.assert_called_once()

    def test_invalid_addresses_return_400_without_upstream_calls(self):
        for address in ("", "0x1234", "0X1234", "0" * 40, "z" * 44):
            with self.subTest(address=address):
                status, body = get(f"/api/wallet?address={address}")
                self.assertEqual(status, 400)
                self.assertIn("Solana", json.loads(body)["error"])
        self.urlopen.assert_not_called()

    def test_balance_errors_are_distinct_from_empty_wallets(self):
        for payload, expected in ((record({}), 502), (record({"balances": None}), 502), (404, 404), (503, 503)):
            with self.subTest(payload=payload):
                self.upstream({BALANCES: payload})
                status, body = get(WALLET_ROUTE)
                self.assertEqual(status, expected)
                self.assertIn("error", json.loads(body))

    def test_wallet_is_discoverable_from_http_entry_points(self):
        self.assertIn(b"/api/wallet?address=", get("/llms.txt")[1])
        spec = json.loads(get("/api/openapi.json")[1])
        self.assertEqual(spec["paths"]["/api/wallet"]["get"]["parameters"][0]["name"], "address")
        self.assertIn(WALLET.encode(), get("/")[1])
