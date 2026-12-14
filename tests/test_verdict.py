"""Offline contract tests. All search results and RPC observations are synthetic."""
import copy
import json
import os
import unittest
from collections import defaultdict, deque
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import Mock, patch

if __package__:
    from .test_wallet import BONK, JUP, WALLET, FIXTURE, evidence, get, record
else:
    from test_wallet import BONK, JUP, WALLET, FIXTURE, evidence, get, record
import app
import coingecko
import engine
import solana_rpc

NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


def rpc_body(value):
    return {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 456}, "value": value}}


def account(token_2022=False):
    return {"owner": ("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb" if token_2022 else
                      "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"),
            "data": {"program": "spl-token-2022" if token_2022 else "spl-token",
                     "parsed": {"type": "mint", "info": {"isInitialized": True,
                                "mintAuthority": None, "freezeAuthority": None}}}}


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.fixture = copy.deepcopy(FIXTURE)
        self.fixture["mint"] = BONK
        self.client = coingecko.Client(key="")
        self.client.snapshot = Mock(return_value=self.fixture)
        self.client.get = Mock(side_effect=AssertionError("Unexpected CoinGecko request"))
        for change in (patch.object(app, "Client", return_value=self.client),
                       patch.object(app, "CACHE", {}), patch.object(app, "CACHE_TTL", 300),
                       patch.object(app, "HITS", defaultdict(deque)), patch.object(app, "RATE", 30),
                       patch.dict(os.environ, SOLANA_RPC_URL="")):
            change.start()
            self.addCleanup(change.stop)

    def test_refusal_demo_replays_the_original_fixture_minus_pools(self):
        with patch("app.cross_check", side_effect=AssertionError("No RPC on demo")):
            status, body = get("/api/demo?case=refusal")
            self.assertEqual(status, 200)
            demo = json.loads(body)
            self.assertTrue(demo["demo"])
            self.assertEqual(demo["demo_case"], "refusal")
            self.assertEqual(demo["tools_called"], [])
            self.assertEqual(demo["pools"], [])
            self.assertIsNone(demo["risk_score"])
            self.assertNotIn("score_interval", demo)
            self.assertEqual(demo["verdict"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(demo["missing_mandatory"], ["Solana DEX pools"])
            self.assertIn("Removed all DEX pools", demo["report"]["summary"])
            self.assertEqual(demo["snapshot_sha256"], engine.snapshot_hash({**FIXTURE, "pools": []}))
            self.assertFalse(json.loads(get("/api/demo")[1])["refused"])
            self.assertEqual(get("/api/demo?case=invalid")[0], 400)
        self.client.snapshot.assert_not_called()

    def test_auto_mode_requires_confirmation_for_fuzzy_or_truncated_results(self):
        for coins, truncated in [([{"id": "xyzz", "symbol": "XYZZ"}], False),
                                 ([{"id": str(i), "symbol": "XYZ"} for i in range(9)], True)]:
            self.client.get.side_effect = [{"coins": coins}] + [{"platforms": {"solana": BONK}}] * 8
            status, body = get("/api/verdict?q=xyz")
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(body)["truncated"], truncated)
            self.assertEqual([c["mint"] for c in json.loads(body)["candidates"]], [BONK])
        self.client.snapshot.assert_not_called()

    def test_exact_matches_beyond_the_first_eight_fuzzy_hits_are_considered(self):
        coins = [{"id": str(i), "symbol": "XYZZ"} for i in range(8)] + [{"id": "exact", "symbol": "XYZ"}]
        self.client.get.side_effect = [{"coins": coins}, {"platforms": {"solana": BONK}}]
        status, body = get("/api/verdict?q=xyz")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["mint"], BONK)
        self.assertIn("/coins/exact?", self.client.get.call_args.args[0])
        self.client.snapshot.assert_called_once_with(BONK)

    def test_malformed_upstream_does_not_masquerade_as_a_score_or_refusal(self):
        del self.client.snapshot
        token = "/onchain/networks/solana/tokens/" + BONK
        pools = token + "/pools?page=1"
        route = "/api/verdict?q=" + BONK
        payloads = evidence(BONK, FIXTURE["pools"])
        for path, bad in [(token, None), (token, record(FIXTURE["token"])),
                          (token, record({**FIXTURE["token"], "address": JUP})),
                          (pools, {"data": None}), (pools, {"data": [{}]})]:
            with self.subTest(path=path, payload=bad):
                self.client.get.side_effect = {**payloads, path: bad}.__getitem__
                status, body = get(route)
                self.assertEqual(status, 502)
                self.assertNotIn("verdict", json.loads(body))
        self.client.get.side_effect = {**payloads, pools: {"data": []}}.__getitem__
        status, body = get(route)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["verdict"], "INSUFFICIENT_EVIDENCE")

    @patch("coingecko.urllib.request.urlopen")
    def test_provider_header_is_omitted_on_redirects(self, urlopen):
        response = BytesIO(b"{}")
        response.status = 200
        urlopen.return_value = response
        client = coingecko.Client(key="offline-test")
        client.get("/search")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("X-cg-pro-api-key"), "offline-test")
        redirect = coingecko.urllib.request.HTTPRedirectHandler().redirect_request(
            request, None, 302, "", {}, "https://other.invalid/")
        self.assertFalse(redirect.has_header("X-cg-pro-api-key"))
        self.assertNotIn("offline-test", json.dumps(client.calls))

    def test_ticker_does_not_reuse_cached_coin_id_or_guess_from_duplicate_names(self):
        coins = [{"id": "xyz", "symbol": "XYZ"}, {"id": "other", "symbol": "xyz"},
                 {"id": "alias", "symbol": "Xyz"}, {"id": "similar", "symbol": "XYZC"}]
        tokens = {"xyz": BONK, "other": JUP, "alias": BONK}

        def lookup(path):
            if path == "/search?query=xyz":
                return {"coins": coins}
            return {"platforms": {"solana": tokens[path.split("/")[2].split("?")[0]]}}
        self.client.get.side_effect = lookup
        path = "/api/verdict?q=xyz"
        status, body = get(path)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["mint"], BONK)
        status, body = get(path + "&mode=ticker")
        self.assertEqual(status, 409)
        self.assertFalse(json.loads(body)["truncated"])
        self.assertEqual([c["mint"] for c in json.loads(body)["candidates"]], [BONK, JUP])
        self.client.snapshot.assert_called_once_with(BONK)
        self.assertTrue(json.loads(get(path)[1])["cached"])
        self.assertEqual(get(path + "&mode=other")[0], 400)

    def test_truncated_symbol_search_still_requires_mint_choice(self):
        coins = [{"id": str(i), "symbol": "XYZ"} for i in range(9)]
        self.client.get.side_effect = [{"coins": coins}] + [{"platforms": {"solana": BONK}}] * 8
        status, body = get("/api/verdict?q=xyz&mode=ticker")
        self.assertEqual(status, 409)
        self.assertTrue(json.loads(body)["truncated"])
        self.assertEqual([c["mint"] for c in json.loads(body)["candidates"]], [BONK])
        self.client.snapshot.assert_not_called()

    def test_ticker_rejects_partial_or_invalid_matches_before_scoring(self):
        self.client.get.side_effect = [{"coins": [{"id": "test", "symbol": "TEST"},
                                                {"id": "testx", "symbol": "TESTX"}]},
                                       {"platforms": {"solana": "invalid"}}]
        self.assertEqual(get("/api/verdict?q=test&mode=ticker")[0], 404)
        self.client.snapshot.assert_not_called()

    def test_largest_page_reserve_excludes_missing_and_malformed_values(self):
        self.fixture["pools"] = [{"reserve_in_usd": "bad"}, {}, {"reserve_in_usd": "9"},
                                 {"reserve_in_usd": "100"}, {"reserve_in_usd": None}]
        report = app.investigate(BONK)
        denominator = report["metrics"]["deepest_pool_reserve_usd"]
        self.assertEqual(denominator["value"], 100)
        self.assertEqual(denominator["endpoint"], self.fixture["endpoints"]["pools"])
        self.assertEqual(report["pools"][0]["reserve_in_usd"], "100")
        self.fixture["pools"] = [{}]
        self.assertIsNone(app.investigate(BONK)["metrics"]["deepest_pool_reserve_usd"]["value"])

    def test_negative_reserve_cannot_raise_the_largest_pool_share_above_one(self):
        self.fixture["pools"] = [{"reserve_in_usd": x} for x in ("-50", None, "100", "0")]
        report = app.investigate(BONK)
        self.assertEqual(report["metrics"]["deepest_pool_share"]["value"], 1.0)
        self.assertEqual([p["reserve_in_usd"] for p in report["pools"][:2]], ["100", "0"])
        self.assertTrue(any("invalid pool reserves" in g for g in report["gaps"]))

    def test_boolean_flags_and_unknown_penalties_bound_the_same_adverse_case(self):
        for mint, freeze, honeypot, interval in [
                (True, True, True, [38, 38]), ("yes", "yes", "yes", [38, 38]),
                (False, False, False, [0, 0]), ("no", "no", "no", [0, 0]),
                (None, None, "unknown", [7, 38]), (1, 0, "unverified", [7, 38])]:
            with self.subTest(mint=mint, freeze=freeze, honeypot=honeypot):
                self.fixture["info"].update(mint_authority=mint, freeze_authority=freeze,
                                            is_honeypot=honeypot)
                report = engine.evaluate(self.fixture, NOW)
                self.assertEqual(report["score_interval"], interval)
                self.assertEqual(report["risk_score"], interval[0])
        self.fixture["token"]["price_usd"] = True
        self.assertEqual(engine.evaluate(self.fixture, NOW)["missing_mandatory"], ["price_usd"])

    def test_top_one_requires_a_usable_share_and_checks_its_own_timestamp(self):
        first = self.fixture["top_holders"]["holders"][0]
        first["percentage"] = 31
        valid = engine.evaluate(self.fixture, NOW)
        self.assertEqual(valid["risk_score"], 8)
        self.assertEqual(valid["uncertainty"]["coverage"], 1)
        for timestamp, percentage in [("2026-12-09T23:59:00Z", 31), ("2026-12-11T00:00:00", 31),
                                      ("2026-12-11T00:00:00Z", None), ("2026-12-11T00:00:00Z", 150)]:
            with self.subTest(timestamp=timestamp, percentage=percentage):
                first["percentage"] = percentage
                self.fixture["top_holders"]["last_updated_at"] = timestamp
                result = engine.evaluate(self.fixture, NOW)
                self.assertEqual(result["risk_score"], 0)
                self.assertEqual(result["uncertainty"]["coverage"], 0.833)
                self.assertEqual(result["metrics"]["top_10_holder_pct"]["value"], 20)
        self.fixture["info"]["holders"] = {"distribution_percentage": "invalid"}
        self.fixture["token"]["volume_usd"] = "invalid"
        self.fixture["top_holders"]["holders"] = [None]
        result = engine.evaluate(self.fixture, NOW)
        self.assertEqual(result["uncertainty"]["coverage"], 0.5)
        self.assertEqual(result["score_interval"], [0, 32])

    def test_stale_top_ten_does_not_hide_fresh_top_one(self):
        self.fixture["info"]["holders"]["last_updated"] = "2026-12-09T00:00:00Z"
        self.fixture["top_holders"]["holders"][0]["percentage"] = 31
        result = engine.evaluate(self.fixture, NOW)
        self.assertEqual(result["score_interval"], [8, 40])
        self.assertEqual(result["uncertainty"]["coverage"], 0.833)

    def test_rpc_ignores_mismatched_response_ids_and_compares_boolean_flags(self):
        payload = rpc_body(account())
        gecko = {"mint_authority": True, "freeze_authority": False}
        self.assertEqual(solana_rpc._parse(payload, gecko)["conflicts"], ["mint_authority"])
        for bad_id in (True, 1.0, "1", 2):
            self.assertEqual(solana_rpc._parse({**payload, "id": bad_id}, gecko)["status"], "unavailable")

    def test_summary_distinguishes_notice_floor_from_score_driven_label(self):
        self.fixture["listing"]["public_notice"] = "Please review"
        report = app.investigate(BONK)
        self.assertLessEqual(report["risk_score"], 24)
        self.assertIn("raises the label to CAUTION without adding points", report["report"]["summary"])
        self.fixture["token"]["total_reserve_in_usd"] = "1"
        self.fixture["info"]["mint_authority"] = "yes"
        report = app.investigate(BONK)
        self.assertGreater(report["risk_score"], 24)
        self.assertNotIn("raises the label", report["report"]["summary"])
        self.assertIn("also needs review", report["report"]["summary"])

    @patch("solana_rpc.HTTPSConnection")
    def test_rpc_is_opt_in_read_only_bounded_and_cached(self, connection):
        baseline = app.investigate(BONK)
        self.assertEqual(baseline["solana_rpc"]["status"], "disabled")
        connection.assert_not_called()
        os.environ["SOLANA_RPC_URL"] = "https://rpc.invalid/opaque?secret=example"
        conn = connection.return_value
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps(rpc_body(account())).encode()
        path = "/api/verdict?q=" + BONK
        status, body = get(path)
        self.assertEqual(status, 200)
        self.assertNotIn(b"opaque", body)
        self.assertNotIn(b"secret", body)
        self.assertNotIn(b"rpc.invalid", body)
        report = json.loads(body)
        rpc = report["solana_rpc"]
        self.assertEqual((rpc["status"], rpc["program"], rpc["slot"]), ("ok", "SPL Token", 456))
        self.assertEqual((rpc["mint_authority"], rpc["freeze_authority"]), ("revoked", "revoked"))
        self.assertEqual(rpc["conflicts"], [])
        self.assertEqual(report["tools_called"][-1]["endpoint"], "getAccountInfo")
        for key in ("risk_score", "score_interval", "uncertainty", "snapshot_sha256", "verdict"):
            self.assertEqual(report[key], baseline[key])
        self.assertTrue(json.loads(get(path)[1])["cached"])
        connection.assert_called_once_with("rpc.invalid", None, timeout=2)
        conn.request.assert_called_once()
        method, path, payload, headers = conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/opaque?secret=example"))
        self.assertEqual(headers, {"Content-Type": "application/json"})
        self.assertEqual(json.loads(payload), {"jsonrpc": "2.0", "id": 1, "method": "getAccountInfo",
                         "params": [BONK, {"encoding": "jsonParsed", "commitment": "finalized"}]})
        response.read.assert_called_once_with(solana_rpc.MAX_BYTES + 1)
        conn.close.assert_called_once()

    @patch("solana_rpc._request")
    def test_token_2022_conflict_does_not_change_score_or_hide_missing_authority(self, request):
        os.environ["SOLANA_RPC_URL"] = "https://rpc.invalid"
        value = account(True)
        info = value["data"]["parsed"]["info"]
        del info["mintAuthority"]
        info.update(freezeAuthority=JUP, extensions=[{"extension": "permanentDelegate"},
                                                    {"extension": "transferHook"}])
        request.return_value = rpc_body(value)
        baseline = app.investigate(BONK, with_rpc=False)
        result = app.investigate(BONK)
        check = result["solana_rpc"]
        self.assertEqual(check["program"], "Token-2022")
        self.assertEqual(check["extensions"], ["permanentDelegate", "transferHook"])
        self.assertEqual(check["mint_authority"], "unknown")
        self.assertEqual(check["freeze_authority"], "active")
        self.assertEqual(check["conflicts"], ["freeze_authority"])
        self.assertTrue(any("disagree" in g for g in result["gaps"]))
        self.assertEqual(result["risk_score"], baseline["risk_score"])
        self.assertEqual(result["uncertainty"], baseline["uncertainty"])

    @patch("solana_rpc._request")
    def test_rpc_does_not_rescue_refusal_or_leak_provider_errors(self, request):
        self.fixture["pools"] = []
        os.environ["SOLANA_RPC_URL"] = "https://rpc.invalid"
        wrong_type = account()
        wrong_type["data"]["parsed"]["type"] = "account"
        for response, status in [(rpc_body(account()), "ok"), (rpc_body(None), "not_found"),
                                 (rpc_body({**account(), "owner": BONK}), "unparsed"),
                                 (rpc_body(wrong_type), "unparsed"),
                                 (rpc_body({**account(), "data": ["raw", "base64"]}), "unparsed"),
                                 ({"error": "secret"}, "unavailable"), ({}, "unavailable"),
                                 (TimeoutError("secret"), "unavailable")]:
            with self.subTest(status=status):
                request.side_effect = [response]
                result = app.investigate(BONK)
                self.assertEqual(result["solana_rpc"]["status"], status)
                self.assertIsNone(result["risk_score"])
                self.assertEqual(result["verdict"], "INSUFFICIENT_EVIDENCE")
                self.assertNotIn("secret", json.dumps(result))
                if status != "ok":
                    self.assertTrue(any("Solana RPC" in gap for gap in result["gaps"]))

    @patch("solana_rpc.HTTPSConnection")
    def test_no_rpc_on_wallet_demo_or_non_https(self, connection):
        os.environ["SOLANA_RPC_URL"] = "http://rpc.invalid"
        self.assertEqual(app.investigate(BONK)["solana_rpc"]["status"], "unavailable")
        os.environ["SOLANA_RPC_URL"] = "https://rpc.invalid"
        app.offline_demo()
        self.client.wallet_balances = Mock(return_value=([{"address": BONK, "value_usd": "5"}],
                                                        {"fetched_at": "2026-12-11T00:00:00Z"}))
        self.assertIsNotNone(app.wallet_triage(WALLET)["verdicts"][0]["risk_score"])
        connection.assert_not_called()
