"""Offline acceptance through the actual HTTP parser, temporary SQLite and MCP."""
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from patrol_demo import START, report, seed
from test_wallet import BONK, JUP, RAY, WIF, WALLET, MAJORS, record
from test_watch_api import http, call, transport
import app
import coingecko
from market import structure
import mcp_server as mcp
import patrol
from watchlist import Store, iso

IMPORT = "/api/watchlist/wallet"
PREFLIGHT = "/api/preflight?mint=" + BONK + "&amount_usd="
ALERTS = "/api/alerts"


def holding(mint, value="5", **kwargs):
    return dict(address=mint, value_usd=value, balance="1", **kwargs)


class PhaseTwo(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for change in (patch.dict(os.environ, {"TAILCHECK_DB": str(Path(folder.name)/"test.sqlite3"),
                                               "WATCHLIST_LIMIT": "3"}, clear=True),
                       patch.multiple(app, CACHE={}, HITS=defaultdict(deque), WATCH_HITS=deque(),
                                      WATCH_RATE=20, RATE=30)):
            change.start()
            self.addCleanup(change.stop)

    def enroll(self, **kw):
        return http("POST", IMPORT, {"address": WALLET}, **kw)

    def test_paged_ranked_deduplicated_capacity_and_replay(self):
        Store().edit(JUP)
        rows = [holding(BONK, "1", symbol="SOL"), holding(WIF, "0", price_usd="8"),
                holding(RAY, "9"), holding(JUP), holding(WIF)] + [holding(m) for m in MAJORS]
        rows.extend([holding("invalid")] * (100-len(rows)))
        pages = [record({"balances": part, "total_holdings": 101}) for part in (rows, [holding(BONK, "22")])]
        with patch.object(coingecko.Client, "get", side_effect=pages) as lookup:
            status, first = self.enroll()
            self.assertEqual((status, first["added"], first["already_watched"]), (200, [BONK, RAY], [JUP]))
            self.assertEqual((first["truncated"], first["truncated_count"]), ([WIF], 1))
            self.assertEqual((first["scanned"], first["unscanned_count"], first["duplicates"]), (101, 0, 2))
            self.assertTrue(lookup.call_args.args[0].endswith("per_page=100&page=2"))
            original = Store().read()["items"]
            again = self.enroll()[1]
            self.assertEqual(again["added"], [])
            self.assertTrue(again["cached"])
            self.assertEqual(lookup.call_count, 2)
            self.assertEqual(original, Store().read()["items"])
            self.assertNotIn(WALLET, json.dumps(original))
        self.assertEqual(patrol.run_once(now=lambda: START, fetch=lambda m: report(m), sleep=lambda _: None)
                         ["counts"], {"baseline": 3})

    def test_scan_limit_separate_from_truncated_candidates(self):
        page = record({"balances": [holding(BONK)]*100, "total_holdings": 590})
        with patch.object(coingecko.Client, "get", return_value=page) as lookup:
            data = self.enroll()[1]
        self.assertEqual(lookup.call_count, 3)
        self.assertEqual((data["unscanned_count"], data["truncated_count"], data["scanned"]), (290, 0, 300))

    def test_unknown_price_zero_wrong_network_and_major_exclusions(self):
        rows = [holding(WIF, "0"), holding(JUP, None), holding(BONK, network="eth"),
                {**holding(RAY), "balance": "0"}] + [holding(m) for m in MAJORS]
        with patch.object(coingecko.Client, "get", return_value=record({"balances": rows})):
            data = self.enroll()[1]
        self.assertEqual((data["eligible_count"], data["excluded_rows"]), (0, len(rows)))

    def test_no_lookup_when_frozen_cross_site_or_limited(self):
        with patch("app.Client", side_effect=AssertionError):
            self.assertEqual(self.enroll(headers={"Origin": "null"})[0], 403)
            self.assertEqual(http("POST", IMPORT, {"address": "x"})[0], 400)
            self.assertEqual(http("POST", IMPORT, {"mint": JUP})[0], 400)
            with patch.dict(os.environ, WATCHLIST_WRITES="0"):
                self.assertEqual(self.enroll()[0], 403)
            with patch.object(app, "RATE", 2):
                self.assertEqual(self.enroll()[0], 429)
            with patch.object(app, "WATCH_RATE", 1):
                self.assertEqual(self.enroll()[0], 429)

    def test_partial_lookup_failure_cannot_write(self):
        for responses in [[record({"wallet_address": BONK, "balances": [holding(WIF)]})],
                          [record({"balances": [holding(RAY)]*100}), coingecko.UpstreamError(429, "test")]]:
            with patch.object(coingecko.Client, "get", side_effect=responses):
                self.assertEqual(self.enroll()[0], 502)
                self.assertEqual(Store().read()["items"], [])

    def test_concurrent_batch_and_single_capacity(self):
        store = Store()
        with ThreadPoolExecutor(2) as ex:
            list(ex.map(store.enroll, ([BONK, WIF], [JUP, RAY])))
        self.assertEqual(len(Store().read()["items"]), 3)

    def test_alerts_filter_recorded_changes_and_errors_with_cursor(self):
        store = Store()
        store.enroll([BONK, RAY])
        # Emulate production-shaped persisted rows only inside this disposable DB.
        for i in range(3):
            at = START + timedelta(minutes=30*i)
            run = store.start(int(at.timestamp()), iso(at), False)
            for mint in [BONK, RAY]:
                event = patrol.observation(mint, report(mint, at, notice="test" if i==2 else None),
                                           store.previous(mint))
                if i == 2 and mint == RAY:
                    event = patrol.failure("Test < & >")
                store.save(run, mint, iso(at), *event)
            store.finish(run, iso(at))
        store.edit(RAY, remove=True)
        data = http(path=ALERTS)[1]
        self.assertEqual([r["status"] for r in data["items"]], ["error", "change"])
        self.assertIn("notice_sha256", data["items"][1]["changed_fields"])
        self.assertIsNone(data["items"][0]["risk_score"])
        one = http(path=ALERTS+"?limit=1")[1]
        two = http(path=ALERTS+"?limit=1&before="+one["next_before"])[1]
        self.assertEqual(one["items"] + two["items"], data["items"])
        self.assertIsNone(two["next_before"])
        self.assertEqual(http(path=ALERTS+"?mint="+BONK)[1]["items"], two["items"])
        rss = ET.fromstring(http(path=ALERTS+".rss")[1])
        self.assertEqual([n.text for n in rss.iter("guid")], [x["id"] for x in data["items"]])
        self.assertIn("Test < & >", rss.findall("./channel/item/description")[0].text)

    def test_feed_never_turns_walkthrough_into_live_alerts(self):
        seed()
        self.assertEqual(http(path=ALERTS)[1]["items"], [])
        for q in ("limit=61","mint=ABC","limit=0","before=2","before=xx."+JUP,"limit=2&limit=2"):
            self.assertEqual(http(path=ALERTS+"?"+q)[0], 400)
        with patch.dict(os.environ, TAILCHECK_DB=str(Store().path.parent)):
            self.assertEqual(http(path=ALERTS)[0], 503)
            self.assertEqual(http(path="/api/demo")[0], 200)

    def test_market_sides_median_spread_and_hhi(self):
        rows = [{"token_price_usd": str(v), "base_token_price_usd": 999, "reserve_in_usd": r}
                for v, r in [(9, 25), (11, 75)]]
        result = structure(rows, None)
        self.assertEqual([x["deviation_pct"] for x in result["pools"]], [-10, 10])
        self.assertEqual((result["median_usd"],result["spread_pct"],result["deepest_share_pct"],
                          result["liquidity_hhi"]), (10,20,75,6250))
        self.assertTrue(result["spread_warning"])
        equal = structure(rows[:1]*2, None)
        self.assertEqual(equal["spread_pct"], 0)
        self.assertIs(equal["spread_warning"], False)

    def test_unknown_reserves_do_not_inflate_shares_or_guess_base_side(self):
        result = structure([{"token_price_usd": "0.009", "reserve_in_usd":10},
                            {"base_token_price_usd":1}, {"token_price_usd":"nan", "reserve_in_usd":-1}], None)
        self.assertEqual(result["priced_count"],1)
        for field in ("spread_pct","spread_warning","deepest_share_pct","liquidity_hhi","deepest_pool"):
            self.assertIsNone(result[field])
        self.assertIsNone(result["pools"][1]["deviation_pct"])

    def test_preflight_size_independent_verdict_and_cache_pause(self):
        data = report(BONK)
        with patch.object(app, "investigate", return_value=data) as investigate:
            a = http(path=PREFLIGHT+"100000")[1]
            b = http(path=PREFLIGHT+"400000")[1]
            legacy = http(path="/api/verdict?q="+BONK)[1]
            investigate.assert_called_once()
        self.assertEqual((a["impact"]["estimate_pct"],b["impact"]["estimate_pct"]), (20,50))
        self.assertFalse(a["decision"]["pause"])
        self.assertTrue(b["cached"] and b["decision"]["pause"])
        self.assertIsNone(b["spread_warning"])
        for key in ("risk_score","rules_version","evidence","snapshot_sha256","score_interval"):
            self.assertEqual(legacy[key],a[key])
        self.assertNotIn("impact",legacy)

    def test_preflight_refusal_and_invalid_requests_pause(self):
        with patch.object(app, "investigate", return_value=report(BONK, refused=True)) as lookup:
            for amount in ("0","1_00","-1","NaN","1e999","1000000000001","3&amount_usd=5",""):
                code, data = http(path=PREFLIGHT+amount)
                self.assertEqual(code,400)
                self.assertTrue(data["decision"]["pause"])
            lookup.assert_not_called()
            answer=http(path=PREFLIGHT+"72.3")[1]
            self.assertIsNone(answer["risk_score"])
            self.assertTrue(answer["decision"]["pause"])
            self.assertEqual(answer["impact"]["status"],"unknown")

    def test_mcp_readonly_routes_and_openapi(self):
        paths = http(path="/api/openapi.json")[1]["paths"]
        for path in [IMPORT, ALERTS, ALERTS+".rss", "/api/preflight"]:
            self.assertIn(path,paths)
        with patch("mcp_server.urllib.request.urlopen", side_effect=transport), \
                patch.object(app, "investigate", return_value=report(BONK)):
            for name,args,field in [("tailcheck_alerts", {"mint":BONK},"items"),
                                    ("tailcheck_preflight", {"mint":BONK,"amount_usd":12},"impact")]:
                reply=mcp.handle_request(call(name,args),base="http://localhost")
                self.assertIn(field,json.loads(reply["result"]["content"][0]["text"]))
            for args in [{"mint":BONK,"amount_usd":True},{"mint":"x","amount_usd":1},{"mint":BONK}]:
                self.assertEqual(mcp.handle_request(call("tailcheck_preflight",args))["error"]["code"],-32602)

    @unittest.skipUnless(shutil.which("node"), "JS checks need Node 18+")
    def test_form_deep_link_stale_reply_alert_and_enrollment_controls(self):
        store = Store()
        store.edit(JUP)
        store.edit(WIF)
        empty = store.read()
        with patch.object(coingecko.Client, "get", return_value=record({
                "balances": [holding(BONK, "18"), holding(RAY)]})):
            receipt = self.enroll()[1]
        run = store.start(12, iso(START), False)
        store.save(run, BONK, iso(START), *patrol.failure("<synthetic>"))
        data = report(BONK)
        data["market_structure"] = structure([
            {"token_price_usd": p, "reserve_in_usd": 800000, "name":"<script>"} for p in (1, 2)],iso(START))
        with patch("app.investigate", return_value=data):
            flight = http(path=PREFLIGHT+"100000")[1]
        payload = {"flight":flight,"receipt":receipt,"watch":store.read(),"empty":empty,
                   "wallet":WALLET,"feed":http(path=ALERTS)[1]}
        result = subprocess.run(["node","tests/phase2_ui.cjs"],cwd=app.ROOT, text=True, timeout=8,
                                input=json.dumps(payload), capture_output=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_actual_keyless_worker_error_reopens_without_seed_or_fake_time(self):
        Store().edit(BONK)
        result = patrol.run_once()
        self.assertEqual(result["status"], "error")
        self.assertFalse(result["synthetic"])
        data = http(path=ALERTS)[1]
        self.assertEqual(len(data["items"]), 1)
        event = data["items"][0]
        self.assertEqual((event["status"], event["mint"], event["risk_score"]), ("error", BONK, None))
        self.assertIn("503", event["summary"])
        self.assertEqual(Store().history(BONK)["observations"][0]["window"], event["window"])
        rss = ET.fromstring(http(path=ALERTS+".rss")[1])
        self.assertEqual(rss.findtext("./channel/item/guid"), event["id"])

    def test_real_investigation_mapping_includes_rows_beyond_display_cap(self):
        client = coingecko.Client(key="")
        from test_wallet import FIXTURE, evidence
        rows = [dict(FIXTURE["pools"][0], address=str(i), token_price_usd=p)
                for i,p in enumerate([1]*10+[3])]
        with patch.object(client, "get", side_effect=evidence(BONK,rows).__getitem__):
            result = app.investigate(BONK, client, with_rpc=False)
        self.assertEqual(len(result["pools"]),10)
        market = result["market_structure"]
        self.assertEqual(market["pool_count"],11)
        self.assertEqual(market["high_usd"],3)
        self.assertEqual(market["spread_pct"],200)
        self.assertEqual(market["pools"][-1]["deviation_pct"],200)

    def test_feed_budget_independent_of_wallet_and_verdict(self):
        for _ in range(30):
            self.assertEqual(http(path=ALERTS)[0],200)
            self.assertEqual(http(path=ALERTS+".rss")[0],200)
        self.assertEqual(http(path=ALERTS)[0],429)
        with patch.object(app, "investigate", return_value=report(BONK)):
            self.assertEqual(http(path=PREFLIGHT+"1")[0],200)
