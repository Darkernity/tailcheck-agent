"""No remote calls. Exercise policy, refusal and freshness with synthetic clocks."""
from copy import deepcopy
from datetime import timedelta
import json
import unittest
from unittest.mock import Mock, patch

import app
from coingecko import Ambiguous, UpstreamError
from decision import SOURCES, decide
from engine import evaluate
import research_client as client
from test_engine import FIX, NOW
from test_wallet import BONK, JUP, get


def report(at=NOW, notice=None, ttl=9):
    s = deepcopy(FIX)
    s["mint"] = BONK
    s["info"]["is_honeypot"] = "no"
    s["listing"]["public_notice"] = notice
    stamp = at.isoformat()
    for section in ("token", "info", "listing"):
        s[section]["last_updated"] = stamp
    for pool in s["pools"]:
        pool["last_updated_at"] = stamp
    s["info"]["holders"]["last_updated"] = stamp
    s["top_holders"]["last_updated_at"] = stamp
    s["fetched"] = {k: stamp for k in s["fetched"]}
    r = dict(evaluate(s, at), mint=BONK, resolution={"input_kind":"mint"}, public_notice=notice,
             as_of=stamp, cached=False, cache_ttl_seconds=ttl, served_at=stamp, snapshot_sha256="synthetic")
    r["decision"] = decide(r)
    return r


class ResearchTests(unittest.TestCase):
    later = NOW + timedelta(seconds=10)

    def pair(self, second, first=None):
        wait = Mock()
        fetch = Mock(side_effect=[first or report(), second])
        result = client.run(BONK, fetch, wait=wait, now=Mock(side_effect=[NOW, self.later]))
        wait.assert_called_once_with(10)
        self.assertEqual([call.args for call in fetch.call_args_list], [(BONK,), (BONK,)])
        self.assertEqual(len(result["observations"]), 2)
        return result

    def test_notice_zero_changes_decision_at_same_low_score(self):
        plain, notice = report(), report(notice="Read this")
        self.assertLess(plain["score_interval"][1],25)
        self.assertEqual(notice["risk_score"],plain["risk_score"])
        self.assertEqual(plain["decision"]["state"],"RESEARCH_READY")
        self.assertEqual(notice["decision"]["state"],"HUMAN_REVIEW")
        self.assertEqual(notice["verdict"],"CAUTION")
        self.assertTrue(notice["decision"]["pause"])
        self.assertFalse(notice["decision"]["allow_research_draft"])
        item = next(x for x in notice["evidence"] if x["rule"]=="public_notice")
        self.assertEqual((item["points"], item["inputs"]["public_notice"]), (0,"Read this"))
        with patch("research_client.research_note",side_effect=AssertionError("draft called")):
            result = client.observation(notice, BONK, NOW)
            self.assertNotIn("draft", result)
            self.assertFalse(result["draft_generated"])
        self.assertTrue(client.observation(plain,BONK,NOW)["draft_generated"])

    def test_rule_inputs_include_pre_rounding_values_and_provider_clock(self):
        s = deepcopy(FIX)
        s["token"]["volume_usd"]["h24"] = "99999.999"
        s["top_holders"]["last_updated_at"] = "2026-12-10T23:50:00Z"
        rows = {x["rule"]:x for x in evaluate(s, NOW)["evidence"]}
        r = rows["volume_to_mcap"]
        self.assertEqual(r["points"],6)
        self.assertEqual(r["inputs"], {"volume_usd.h24":"99999.999","market_cap_usd":"100000000"})
        self.assertIsNone(r["source_updated_at"])
        self.assertNotEqual(rows["holder_concentration_top1"]["source_updated_at"],r["fetched_at"])
        self.assertEqual(rows["holder_concentration_top1"]["inputs"]["holders[0].percentage"],"5")
        for e in rows.values():
            self.assertTrue(e["inputs"] and e["endpoint"] and e["field"] and e["fetched_at"])

    def test_missing_mandatory_never_generates_a_draft(self):
        r=app.offline_demo("refusal")
        self.assertEqual(r["decision"]["state"],"INSUFFICIENT_EVIDENCE")
        self.assertIsNone(r["risk_score"])
        self.assertNotIn("score_interval",r)
        self.assertFalse(client.observation(r,r["mint"],NOW)["draft_generated"])

    def test_ticker_is_rejected_before_mcp(self):
        fetch = Mock()
        self.assertEqual(client.run("PEPE",fetch)["decision"]["state"],"CONFIRM_MINT")
        fetch.assert_not_called()

    def test_http_error_contract_and_ttl(self):
        with patch.object(app,"CACHE",{}), patch.object(app,"CACHE_TTL",71), patch.object(app,"investigate") as invoke:
            invoke.side_effect=[Ambiguous([{"mint":BONK}]), UpstreamError(429,"/pools"),report()]
            for state in ("CONFIRM_MINT","RETRY_REQUIRED","RESEARCH_READY","RETRY_REQUIRED"):
                status, body=get("/api/verdict?q="+BONK)
                d=json.loads(body)
                self.assertEqual(d["decision"]["state"],state)
                self.assertEqual(d["cache_ttl_seconds"],71)
                self.assertTrue(d["served_at"])
            self.assertEqual(invoke.call_count,3)
            self.assertTrue(d["cached"])
            self.assertEqual(json.loads(get("/api/health")[1])["cache_ttl_seconds"],71)

    def test_missing_fields_conflicts_and_score_ceiling_block(self):
        for delta in (dict(score_interval=None),dict(score_interval=[0,25]),dict(refused=None),
                      dict(uncertainty=None),dict(public_notice_present=None),dict(manual_review_required=None),
                      dict(solana_rpc={"conflicts":["mint_authority"]}),dict(source_updates={}),
                      dict(resolution={"input_kind":"ticker"}),dict(risk_score=False),dict(evidence=[])):
            self.assertTrue(decide({**report(), **delta})["pause"],delta)
        self.assertFalse(decide({**report(),"new_provider_field":999})["pause"])

    def test_draft_cannot_bypass_server_pause_or_expiry(self):
        for r in (dict(report(), decision={}),dict(report(), mint=JUP),dict(report(),cached=True),
                  dict(report(),cached=None),dict(report(),as_of="invalid"),dict(report(),as_of=self.later.isoformat()),
                  dict(report(notice="notice"), decision=report()["decision"])):
            self.assertFalse(client.observation(r,BONK,NOW)["draft_generated"])
        self.assertFalse(client.observation(report(),BONK,self.later)["draft_generated"])

    def test_comparable_unchanged_and_changed(self):
        self.assertEqual(self.pair(report(self.later))["status"],"unchanged")
        r=self.pair(report(self.later,notice="Read before continuing"))
        self.assertEqual(r["status"],"changed")
        self.assertIn("public_notice",r["fields"])
        self.assertEqual(r["side_by_side"]["decision"],["RESEARCH_READY","HUMAN_REVIEW"])
        self.assertEqual(r["side_by_side"]["draft_generated"],[True,False])

    def test_cache_reuse_is_not_a_new_observation(self):
        cached = report()
        cached["cached"] = True
        cached["decision"] = decide(cached)
        result = self.pair(cached)
        self.assertEqual(result["status"], "cache_reused")
        self.assertEqual(result["side_by_side"]["cached"], [False,True])
        self.assertEqual(result["side_by_side"]["draft_generated"],[True,False])

    def test_unknown_or_old_provider_timestamp_blocks_change_claim(self):
        for time, verdict in ((None,"source_time_unknown"),("?", "source_time_unknown"),
                              (NOW.isoformat(),"source_not_newer")):
            r=report(self.later)
            r["source_updates"]["listing"]=time
            d=self.pair(r)
            self.assertEqual(d["status"],verdict)
            self.assertFalse(d["observations"][1]["draft_generated"])
            self.assertEqual(set(d["source_clocks"]),set(SOURCES))

    def test_recheck_timeout_wrong_mint_and_failure_leave_no_second_draft(self):
        for error in (TimeoutError(), dict(error="HTTP 502"), dict(report(),mint=JUP), None):
            r=self.pair(error)
            self.assertEqual(r["status"],"recheck_failed")
            self.assertFalse(r["observations"][1]["draft_generated"])
            self.assertIsNone(r["side_by_side"]["verdict"][1])

    def test_no_guess_for_missing_ttl_or_failed_first_call(self):
        for value, state in ((dict(report(),cache_ttl_seconds=None),"ttl_unknown"),(TimeoutError(),"first_failed")):
            fetch=Mock(side_effect=[value])
            wait=Mock()
            result=client.run(BONK,fetch,wait=wait,now=lambda:NOW)
            self.assertEqual(result["status"],state)
            self.assertFalse(result["observations"][0]["draft_generated"])
            wait.assert_not_called()
            fetch.assert_called_once_with(BONK)

    def test_incomplete_or_tampered_ledger_cannot_issue_a_draft(self):
        for delta in (dict(evidence=[None]), dict(evidence=[{"points":0}]),dict(metrics=None),
                      dict(missing_mandatory=None),dict(source_updates=None),dict(solana_rpc="failed")):
            self.assertTrue(decide({**report(),**delta})["pause"])
        self.assertFalse(client.observation(dict(report(),snapshot_sha256=None),BONK,NOW)["draft_generated"])

    def test_rules_change_cached_baseline_and_undated_second_are_not_unchanged(self):
        cached=dict(report(),cached=True)
        cached["decision"]=decide(cached)
        for a,b,status in ((cached,report(self.later),"cached_baseline"),
                           (report(),dict(report(self.later),rules_version="next"),"different_rules"),
                           (report(),dict(report(self.later),as_of=None),"unusable_observation")):
            result=self.pair(b,a)
            self.assertEqual(result["status"],status)
            self.assertTrue(result["side_by_side"]["caller_pause"][1])
            self.assertFalse(result["side_by_side"]["draft_generated"][1])
