"""In-memory HTTP parser, real SQLite reopen, no network, no signers."""
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from patrol_demo import START, ROOT, report
from test_watch_api import http
from test_wallet import BONK, JUP, RAY, WIF, WALLET
import anchor
import app
import board
import market
import patrol
import policy
from watchlist import Store, iso

SAMPLE = json.loads((ROOT / "tests/bonk-pools.json").read_text())
MINTS = [BONK, JUP, RAY, WIF]


def sample_board():
    status, data = http(path="/api/board")
    assert status == 200
    return data


class Board(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, {"TAILCHECK_DB": str(Path(folder.name)/"patrol.sqlite3")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.store = Store()
        self.store.enroll(MINTS)
        clock = patch("board.utc", return_value=START + timedelta(minutes=31))
        clock.start()
        self.addCleanup(clock.stop)
        self.calls = []

    def run_at(self, n, override=None):
        when = START + timedelta(minutes=n*30)
        def read(mint):
            self.calls.append(mint)
            if override:
                return override(mint, when)
            result = report(mint, when, mismatch=n>0)
            result["market_structure"] = market.structure([
                {"token_price_usd": x, "reserve_in_usd": 9}
                for x in [100, 100+MINTS.index(mint)]], iso(when))
            if n:
                result.update(risk_score=[0, 33, 81, 53][MINTS.index(mint)],
                              verdict=["LOWER_RISK", "CAUTION", "SEVERE_RISK", "HIGH_RISK"][MINTS.index(mint)])
            return result
        return patrol.run_once(fetch=read, now=lambda: when, sleep=lambda _: None)

    def test_archived_real_fields_and_pinned_digest(self):
        m = board.market_summary(SAMPLE)
        self.assertEqual(m["priced_count"], len(SAMPLE["prices"]))
        fresh = market.structure([{"token_price_usd": p} for p in SAMPLE["prices"]], None)
        self.assertAlmostEqual(fresh["spread_pct"], m["spread_pct"])
        self.assertAlmostEqual(m["spread_pct"], 1.441717183465095)
        archive = sample_board()["archive"]
        self.assertEqual(archive["source"]["mint"], BONK)
        self.assertEqual(archive["source_sha256"], anchor.EXPECTED)
        self.assertEqual(archive["receipt"]["reason"], "paused_change")
        self.assertEqual(archive["receipt"]["action"], "replay_only")
        self.assertIsNone(archive["receipt"]["due_window"])
        self.assertFalse(archive["receipt"]["trade_authorized"])

    def test_empty_unknown_and_failure_isolation(self):
        with patch("app.Client", side_effect=AssertionError), patch("anchor.request", side_effect=AssertionError):
            d = sample_board()
            self.assertEqual((d["last_run"], d["rows"], d["rounds"]), (None, [], []))
            with patch("anchor.SOURCE") as src:
                src.read_bytes.return_value = b"{}"
                self.assertIsNone(sample_board()["archive"])
            with patch("board.read", side_effect=OSError("private path")):
                self.assertEqual(http(path="/api/board"), (503, {"error": "Patrol evidence unknown."}))
                self.assertTrue(http(path="/api/demo")[1]["demo"])
                self.assertEqual(http(path="/")[0], 200)
        self.assertEqual(http(path="/api/board?sort=risk")[0], 400)
        self.assertEqual(set(http(path="/api/openapi.json")[1]["paths"]["/api/board"]), {"get"})
        self.assertIn("priority-recheck-v1", http(path="/llms.txt")[1])

    def test_latest_round_only_real_zero_and_no_carry_after_failure(self):
        self.run_at(0)
        d = sample_board()
        self.assertTrue(d["last_run"]["synthetic"])
        self.assertEqual([r["mint"] for r in d["rows"]], MINTS[::-1])
        self.assertEqual(d["rows"][-1]["market"]["spread_pct"], 0)
        self.assertEqual(d["rounds"], [])
        self.run_at(1, Mock(side_effect=TimeoutError("do not leak")))
        failed = sample_board()
        self.assertTrue(all(r["market"] is None and r["risk_score"] is None for r in failed["rows"]))
        self.assertNotIn("do not leak", json.dumps(failed))
        self.assertEqual({i["receipt"]["reason"] for i in failed["rounds"][0]["items"]}, {"observation_error"})

    def test_missing_one_price_and_partial_reserve(self):
        data = market.structure([{"token_price_usd": 1, "reserve_in_usd": 9}, {}], None)
        summary = board.market_summary({"market_structure": data})
        self.assertIsNone(summary["total_reserve_usd"])
        self.assertIsNone(summary["spread_pct"])
        for obj in ({}, {"market_structure": None}, {"market_structure": {"pool_count": False}}):
            self.assertIsNone(board.market_summary(obj))

    def test_commit_reopen_lost_reply_priority_and_result_with_no_extra_calls(self):
        with patch("draft.request", side_effect=AssertionError) as send:
            self.run_at(0)
            self.run_at(1)
            first = sample_board()
            block = first["rounds"][0]
            self.assertTrue(block["synthetic"])
            self.assertEqual({i["follow_up"]["state"] for i in block["items"]}, {"queued", "none"})
            self.assertEqual(policy.verify(first)["receipts_checked"], 4)
            receipt = Store().history(BONK)["observations"][0]["priority_receipt"]
            self.assertEqual(receipt["reason"], "window_cap")
            self.assertTrue(all(not i["receipt"]["trade_authorized"] for i in block["items"]))
            self.calls.clear()
            self.assertTrue(self.run_at(1)["reused"])
            self.assertEqual(sample_board(), first)
            self.run_at(2)
            self.assertEqual(self.calls, [RAY, WIF, JUP, BONK])
            second = sample_board()
            self.assertEqual(second["rounds"][0]["window"], block["window"])
            for item in second["rounds"][0]["items"]:
                r, f = item["receipt"], item["follow_up"]
                if r["rank"]:
                    self.assertEqual(f["position"], r["rank"])
                    self.assertEqual(f["original_position"], MINTS.index(r["event"]["mint"])+1)
                    self.assertEqual((f["state"], f["status"]), ("observed", "no_change"))
                    observed = Store().history(r["event"]["mint"])["observations"][0]
                    self.assertEqual(f["snapshot_sha256"], observed["snapshot_sha256"])
            self.assertEqual(Store().alerts()["items"], [])
            send.assert_not_called()

    def test_legacy_rows_no_backfill_and_synthetic_boundary(self):
        self.run_at(0)
        self.run_at(1)
        with self.store.connection(write=True) as db:
            for row in db.execute("SELECT * FROM observations").fetchall():
                data = json.loads(row["record"])
                for k in ("symbol", "market", "priority_receipt"):
                    data.pop(k, None)
                db.execute("UPDATE observations SET record=? WHERE mint=? AND window=?",
                           (json.dumps(data), row["mint"], row["window"]))
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        legacy = sample_board()
        self.assertEqual(legacy["rounds"], [])
        self.assertTrue(all(r["market"] is None for r in legacy["rows"]))
        self.calls.clear()
        self.run_at(2)
        self.assertEqual(self.calls, MINTS)
        self.run_at(3, lambda m, t: report(m, t, notice="Synthetic"))
        run = Store().start(int(START.timestamp())+7200, iso(START+timedelta(hours=2)), False)
        self.assertFalse(any("priority_from" in i for i in json.loads(run["roster"])))
        self.assertTrue(all(r["status"] == "pending" and not r["market"] for r in sample_board()["rows"]))

    def test_removed_readded_and_failed_read_never_count_as_observed(self):
        self.run_at(0)
        self.run_at(1)
        self.store.edit(RAY, remove=True)
        self.store.edit(RAY)
        self.run_at(2, Mock(side_effect=TimeoutError))
        rows = sample_board()["rounds"][1]["items"]
        states = {i["receipt"]["event"]["mint"]: i["follow_up"]["state"] for i in rows}
        self.assertEqual(states, {BONK:"none", JUP:"failed", WIF:"failed", RAY:"skipped"})

    def test_expiration_and_gap_no_replay(self):
        self.run_at(0)
        self.run_at(1)
        self.calls.clear()
        self.run_at(3)
        self.assertEqual(self.calls, MINTS)
        with patch("board.utc", return_value=START+timedelta(hours=2)):
            data = sample_board()
            self.assertEqual({i["follow_up"]["state"] for i in data["rounds"][0]["items"]},
                             {"expired","none"})

    def test_ready_refusal_and_malformed_gate_fail_closed(self):
        event = sample_board()["archive"]["receipt"]["event"]
        self.assertEqual(policy.gate(event), "paused_change")
        self.assertEqual(policy.rule(event,"worker"),"missing_fingerprint")
        event = {**event, "snapshot_sha256": "0"*64}
        self.assertEqual(policy.rule(event,"worker"),"paused_change")
        for change in ({"previous_window":None},{"risk_score": None}, {"risk_score": True}, {"risk_score": -1}, {"decision": None},
                       {"changed_fields": []}, {"changed_fields":["surprise"]}, {"verdict": "BAD"},
                       *({"decision": {**event["decision"], **edits}} for edits in [
                           {"pause": False}, {"state": "RESEARCH_READY"}, {"policy": "future"},
                           {"allow_research_draft": True}, {"reasons": ["future"]}, {"reasons": []}])):
            r = policy.receipts([{**event, **change}], 30, "worker")[0]
            self.assertEqual(r["action"], "no_priority")
            self.assertFalse(r["trade_authorized"])
            self.assertIsNone(r["due_window"])

    def test_commit_failure_then_resume_priority_consumed_once(self):
        self.run_at(0)
        with patch("policy.receipts", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.run_at(1)
        self.assertEqual(sample_board()["rounds"], [])
        self.calls.clear()
        self.run_at(1)
        self.assertEqual(self.calls, [])
        with self.assertRaises(KeyboardInterrupt):
            self.run_at(2, Mock(side_effect=KeyboardInterrupt))
        states = [x["follow_up"]["state"] for x in sample_board()["rounds"][0]["items"]]
        self.assertEqual(states.count("pending"), 3)
        self.calls.clear()
        self.run_at(2)
        self.assertEqual(len(self.calls), 4)

    def test_tampered_digest_and_rehashed_false_priority_fail_cli(self):
        self.run_at(0)
        self.run_at(1)
        data = sample_board()
        def check(d):
            return subprocess.run([sys.executable,"-B","policy.py"], input=json.dumps(d),
                                   cwd=ROOT, text=True, capture_output=True, timeout=5)
        self.assertEqual(json.loads(check(data).stdout)["receipts_checked"], 4)
        for wrong in ("sha256","rank","archive"):
            tampered = deepcopy(data)
            r = tampered["rounds"][0]["items"][0]["receipt"]
            if wrong == "archive":
                tampered["archive"]["source"]["risk_score"] = 12
            else:
                r[wrong] = 999
                if wrong == "rank":
                    r["sha256"] = policy.digest({k:v for k,v in r.items() if k!="sha256"})
            self.assertNotEqual(check(tampered).returncode, 0)

    def test_read_only_proxy_still_allows_board_and_history(self):
        for h in ("X-Forwarded-For", "X-Forwarded-Proto", "Forwarded"):
            headers = {h:"test"}
            self.assertFalse(http(headers=headers)[1]["writable"])
            self.assertEqual(http("DELETE","/api/watchlist?mint="+BONK,headers=headers)[0], 403)
            self.assertEqual(http(path="/api/changes?mint="+BONK,headers=headers)[0], 200)
            with patch("app.Client", side_effect=AssertionError):
                self.assertEqual(http("POST","/api/watchlist/wallet",{"address":WALLET},headers=headers)[0],403)
        self.assertEqual(len(self.store.read()["items"]), 4)
        with patch.dict(os.environ, WATCHLIST_PROXY_WRITES="1"):
            self.assertTrue(http(headers=headers)[1]["writable"])
            with patch.dict(os.environ, WATCHLIST_WRITES="0"):
                self.assertFalse(http(headers=headers)[1]["writable"])

    def test_browser_policy_and_390_contract(self):
        self.run_at(0)
        self.run_at(1)
        self.run_at(2)
        subprocess.run(["node","tests/board_ui.cjs"], input=json.dumps(sample_board()),
                       text=True, cwd=ROOT, timeout=8, check=True)
