"""Offline patrol acceptance, including interrupted writes and competing processes."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from patrol_demo import MINT, ROOT, START, report, seed, snapshot
import app
import patrol
from coingecko import UpstreamError
from watchlist import Store, WatchError, iso

OTHER = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"


class PatrolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state/test.sqlite3"
        self.env = {"TAILCHECK_DB": str(self.path), "SOLANA_RPC_URL": ""}
        clean = patch.dict(os.environ, self.env, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        self.store = Store()
        self.store.edit(MINT)
        self.sleep = Mock()

    def run_at(self, index, fetch=None, **changes):
        at = START + timedelta(minutes=30*index)
        if fetch is None:
            fetch = lambda m: report(m, at, **changes)
        return patrol.run_once(now=lambda: at, sleep=self.sleep, fetch=fetch)

    def history(self, mint=MINT):
        return Store().history(mint)["observations"]

    def test_persistent_baseline_clocks_hash_and_zero(self):
        self.assertIsNone(Store().read()["last_run"])
        self.assertEqual(self.run_at(0)["counts"], {"baseline": 1})
        self.assertEqual(self.run_at(1)["counts"], {"no_change": 1})
        new, old = self.history()
        self.assertNotEqual(new["snapshot_sha256"], old["snapshot_sha256"])
        self.assertEqual(new["changed_fields"], [])
        self.assertEqual(new["source_clocks"]["token"], "unknown")
        self.assertEqual(new["source_clocks"]["listing"], "advanced")
        self.assertEqual(new["source_clocks"]["top_10"], "unchanged")
        self.assertIsNone(new["source_updates"]["token"])
        self.assertTrue(new["synthetic"])
        self.assertIs(new["cached"], False)
        self.assertEqual((old["risk_score"], old["score_interval"]), (0, [0, 0]))
        self.assertFalse(old["decision"]["pause"])
        self.assertEqual(new["solana_rpc"]["status"], "ok")
        self.assertEqual(new["as_of"], new["observed_at"])
        self.assertEqual(Store().read()["last_run"]["finished_at"], new["observed_at"])
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_notice_edit_without_score_change_and_decision_only(self):
        self.run_at(0, notice="First")
        self.run_at(1, notice="Edited")
        self.run_at(2, notice="Edited", mismatch=True)
        latest, middle, first = self.history()
        self.assertEqual(middle["status"], "change")
        self.assertEqual(middle["changed_fields"], ["notice_sha256"])
        self.assertNotEqual(middle["notice_sha256"], first["notice_sha256"])
        self.assertEqual(middle["risk_score"], first["risk_score"])
        self.assertEqual(middle["decision"]["reasons"], ["public_notice"])
        self.assertEqual(latest["changed_fields"], ["decision"])
        self.assertEqual(latest["decision"]["reasons"], ["source_conflict"])

    def test_changed_fields_exclude_gap_interval_and_hash_noise(self):
        self.run_at(0)
        original = report(at=START+timedelta(minutes=30))
        old = self.history()[0]
        for field, value in (("risk_score", 2), ("verdict", "CAUTION"), ("public_notice", "Notice"),
                             ("decision", {"state": "HUMAN_REVIEW"}), ("score_interval", [0, 10]),
                             ("gaps", ["new gap"]), ("snapshot_sha256", "a"*64)):
            with self.subTest(field=field):
                data = deepcopy(original)
                data[field] = value
                status, row = patrol.observation(MINT, data, old)
                expected = {"public_notice": "notice_sha256"}.get(field, field)
                if expected in patrol.TRACKED:
                    self.assertEqual((status, row["changed_fields"]), ("change", [expected]))
                else:
                    self.assertEqual((status, row["changed_fields"]), ("no_change", []))

    def test_loud_failure_does_not_replace_the_last_good_result(self):
        self.run_at(0)
        error = self.run_at(1, Mock(side_effect=TimeoutError("provider secret")))
        self.assertEqual(error["status"], "error")
        self.run_at(2)
        new, failed, base = self.history()
        self.assertEqual(new["previous_window"], base["window"])
        self.assertEqual(new["status"], "no_change")
        self.assertEqual(failed["status"], "error")
        for field in ("risk_score", "score_interval", "decision", "verdict", "snapshot_sha256",
                      "notice_sha256", "as_of", "cached"):
            self.assertIsNone(failed[field])
        self.assertNotIn("provider secret", json.dumps(failed))
        self.assertTrue(failed["error"])

    def test_refusal_remains_a_valid_observation(self):
        self.run_at(0)
        self.run_at(1, refused=True)
        current = self.history()[0]
        self.assertEqual(current["verdict"], "INSUFFICIENT_EVIDENCE")
        self.assertIn("Solana DEX pools", current["gaps"])
        self.assertEqual(current["status"], "change")
        self.assertIsNone(current["risk_score"])
        self.assertIsNone(current["score_interval"])
        self.assertTrue(current["decision"]["pause"])

    def test_duplicate_window_skips_network_and_roster_expansion(self):
        self.run_at(0)
        self.store.edit(OTHER)
        retry = Mock()
        self.assertTrue(self.run_at(0, retry)["reused"])
        retry.assert_not_called()
        self.assertEqual(len(self.history()), 1)
        self.assertEqual(self.history(OTHER), [])
        self.run_at(1)
        self.sleep.assert_called_once_with(15)
        self.assertEqual(len(self.history(OTHER)), 1)
        self.assertEqual(len(self.history()), 2)

    def test_real_investigation_path_bypasses_verdict_cache(self):
        with patch.object(app, "CACHE", {("verdict", "", MINT): (float("inf"), {"error": "cached"})}), \
                patch.object(patrol.Client, "snapshot", side_effect=snapshot) as source, \
                patch.object(app.H, "cached", side_effect=AssertionError("HTTP cache was used")):
            for i in range(2):
                at = START + timedelta(minutes=i*30)
                with patch.object(app, "now_iso", return_value=iso(at)):
                    result = patrol.run_once(now=lambda: at)
                self.assertEqual(result["status"], "ok")
        self.assertEqual(source.call_count, 2)
        self.assertTrue(all(r["cached"] is False for r in self.history()))

    def test_429_stops_the_batch_and_skips_are_visible(self):
        self.store.edit(OTHER)
        provider = Mock(side_effect=UpstreamError(429, "/do-not-expose"))
        run = self.run_at(0, provider)
        self.assertEqual(run["counts"], {"error": 2})
        provider.assert_called_once_with(MINT)
        self.sleep.assert_not_called()
        self.assertIn("429", self.history()[0]["error"])
        self.assertIn("Skipped", self.history(OTHER)[0]["error"])
        self.assertNotIn("/do-not-expose", json.dumps(self.history()))

    def test_unavailable_listing_does_not_imply_notice_removed(self):
        self.run_at(0, notice="A notice")
        new = report(at=START+timedelta(minutes=30), notice="A notice")
        new.update(notice_known=False, public_notice=None)
        self.run_at(1, lambda m: new)
        row = self.history()[0]
        self.assertEqual(row["changed_fields"], [])
        self.assertFalse(row["notice_known"])

    def test_lowered_limit_surfaces_a_skip_without_spending_quota(self):
        self.store.edit(OTHER)
        fetch = Mock(return_value=report())
        with patch.dict(os.environ, WATCHLIST_LIMIT="1"):
            result = self.run_at(0, fetch=fetch)
        fetch.assert_called_once_with(MINT)
        self.assertEqual(result["status"], "partial")
        self.assertIn("limit", self.history(OTHER)[0]["error"])

    def test_parallel_quota_response_wins_over_an_earlier_network_error(self):
        self.store.edit(OTHER)
        def fail(client, mint):
            client.calls.extend([{"status": "network_error"}, {"status": 429}])
            raise UpstreamError(502, "/synthetic")
        with patch.object(patrol.Client, "snapshot", fail):
            result = patrol.run_once(now=lambda: START, sleep=self.sleep)
        self.assertEqual(result["counts"], {"error": 2})
        self.assertIn("429", self.history(OTHER)[0]["error"])
        self.sleep.assert_not_called()

    def test_cached_replayed_mismatched_and_old_responses_are_errors(self):
        self.run_at(0)
        for i, delta in enumerate((dict(cached=True), dict(demo=True), dict(mint=OTHER),
                                   dict(replay=True), dict(as_of=iso(START))), 1):
            self.run_at(i, lambda m: {**report(m, START+timedelta(minutes=30*i)), **delta})
            self.assertEqual(self.history()[0]["status"], "error")

    def test_in_flight_run_does_not_block_reads_or_duplicate_work(self):
        waiting, unblock = threading.Event(), threading.Event()
        self.store.edit(OTHER)

        def slow(mint):
            waiting.set()
            self.assertTrue(unblock.wait(4))
            return report(mint)

        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(self.run_at, 0, slow)
            try:
                self.assertTrue(waiting.wait(2))
                self.assertEqual(Store().read()["last_run"]["status"], "running")
                self.assertEqual(self.run_at(0)["status"], "busy")
                self.store.edit(OTHER, remove=True)
                self.store.edit(OTHER)
            finally:
                unblock.set()
            self.assertEqual(task.result()["status"], "partial")
        self.assertEqual(len(self.history()), 1)
        self.assertIn("Removed", self.history(OTHER)[0]["error"])

    def test_process_interruption_resumes_only_uncommitted_mints(self):
        self.store.edit(OTHER)
        with self.assertRaises(KeyboardInterrupt):
            self.run_at(0, Mock(side_effect=[report(), KeyboardInterrupt()]))
        self.assertEqual(self.store.read()["last_run"]["counts"], {"baseline": 1})
        retry = Mock(return_value=report(OTHER))
        run = self.run_at(0, retry)
        retry.assert_called_once_with(OTHER)
        self.assertEqual(run["counts"], {"baseline": 2})
        self.assertEqual(len(self.history()), 1)

    def test_old_interrupted_run_never_backfilled_with_new_values(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_at(0, Mock(side_effect=KeyboardInterrupt()))
        self.run_at(1)
        new, failed = self.history()
        self.assertEqual(new["status"], "baseline")
        self.assertEqual(failed["status"], "error")
        self.assertIn("Interrupted", failed["error"])
        self.assertIsNone(failed["as_of"])

    def test_empty_list_and_offline_cli_persist_across_processes(self):
        def command():
            return subprocess.run([sys.executable, "-B", "patrol.py"], env=self.env, cwd=ROOT,
                                  capture_output=True, text=True, timeout=5)
        first = command()
        self.assertEqual(first.returncode, 1)
        self.assertEqual(first.stderr, "")
        self.assertEqual(json.loads(first.stdout)["status"], "error")
        self.assertIn("503", self.history()[0]["error"])
        self.assertIsNone(self.history()[0]["risk_score"])
        self.env["TAILCHECK_DB"] += ".empty"
        empty = command()
        self.assertEqual(empty.returncode, 0)
        self.assertEqual(json.loads(empty.stdout)["status"], "empty")

    def test_history_pagination_and_removed_mint(self):
        seed()
        self.store.edit(MINT, remove=True)
        self.assertEqual(self.store.read()["items"], [])
        window = None
        history = []
        while True:
            page = self.store.history(MINT, before=window, limit=2)
            history.extend(page["observations"])
            window = page["next_before"]
            if window is None:
                break
        self.assertEqual(len(history), 7)
        self.assertEqual(len(set(r["window"] for r in history)), 7)
        self.assertEqual(history, self.history())
        self.assertTrue(all(r["synthetic"] for r in history))
        self.assertEqual({r["status"] for r in history}, {"change", "no_change", "baseline", "error"})

    def test_schema_guard_limits_and_rollback_of_failed_write(self):
        with self.assertRaises(sqlite3.IntegrityError), self.store.connection(write=True) as db:
            db.execute("INSERT INTO watchlist VALUES (?,?)", (OTHER, iso(START)))
            db.execute("INSERT INTO watchlist VALUES (?,?)", (MINT, iso(START)))
        self.assertEqual(len(self.store.read()["items"]), 1)
        with patch.dict(os.environ, PATROL_INTERVAL_MINUTES="29"), self.assertRaises(ValueError):
            Store()
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=2")
        with self.assertRaises(WatchError):
            Store()
