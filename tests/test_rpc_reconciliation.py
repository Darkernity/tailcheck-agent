"""Offline getAccountInfo contract tests. All provider values are synthetic."""
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from patrol_demo import MINT, SUPPLY, account, snapshot
import app
from coingecko import Client
import solana_rpc as rpc


class RpcReconciliationTests(unittest.TestCase):
    def setUp(self):
        clean = patch.dict(os.environ, {}, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        self.snap = snapshot()
        self.client = Client(key="")
        self.client.snapshot = lambda m: self.snap

    def actual(self):
        return app.investigate(MINT, self.client)

    def test_missing_setting_defaults_to_one_public_read_explicit_empty_off(self):
        with patch.object(rpc, "_request", return_value=account()) as request:
            self.assertEqual(self.actual()["solana_rpc"]["status"], "ok")
            request.assert_called_once_with("https://api.mainnet-beta.solana.com", MINT)
            for url in ("", "  "):
                with patch.dict(os.environ, SOLANA_RPC_URL=url):
                    self.assertEqual(self.actual()["solana_rpc"]["status"], "disabled")
            self.assertEqual(request.call_count, 1)

    def test_exact_max_u64_and_separate_authorities_program(self):
        for token2022 in (False, True):
            parsed = rpc._parse(account(token2022=token2022), self.snap["info"], self.snap["token"])
            self.assertEqual(parsed["supply"], SUPPLY)
            self.assertEqual(parsed["decimals"], 6)
            self.assertEqual(parsed["program"], "Token-2022" if token2022 else "SPL Token")
            rows = parsed["comparisons"]
            for field in ("supply", "decimals", "mint_authority", "freeze_authority"):
                self.assertEqual(rows[field]["status"], "match")
            self.assertIsNone(rows["program"]["coingecko"])
            self.assertEqual(rows["program"]["status"], "unknown")
            self.assertEqual(json.loads(json.dumps(rows))["supply"]["rpc"], SUPPLY)

    def test_one_base_unit_and_precision_conflicts_pause_without_rescoring(self):
        baseline = app.investigate(MINT, self.client, with_rpc=False)
        with patch.object(rpc, "_request", return_value=account(str(int(SUPPLY)-1), 5)):
            changed = self.actual()
        self.assertEqual(changed["solana_rpc"]["conflicts"], ["supply", "decimals"])
        self.assertEqual(changed["decision"]["reasons"], ["source_conflict"])
        self.assertEqual(changed["solana_rpc"]["comparisons"]["supply"]["status"], "mismatch")
        for key in ("risk_score", "score_interval", "verdict", "refused", "uncertainty", "snapshot_sha256"):
            self.assertEqual(changed[key], baseline[key])

    def test_no_rounding_or_guessing_with_unknown_fields(self):
        for bad in (float(SUPPLY), None, -1, 2**64, True, "", "1e9", "1.01", "+1", " 0", "١"):
            with self.subTest(bad=bad):
                row = rpc._parse(account(bad), {}, {"total_supply": "0"})
                self.assertIsNone(row["supply"])
                self.assertEqual(row["comparisons"]["supply"]["status"], "unknown")
                row = rpc._parse(account(), {}, {"total_supply": bad})
                self.assertEqual(row["comparisons"]["supply"]["status"], "unknown")
                self.assertEqual(row["conflicts"], [])
        parsed = rpc._parse(account(), {}, {"normalized_total_supply": SUPPLY})
        self.assertEqual({v["status"] for v in parsed["comparisons"].values()}, {"unknown"})
        for bad in ("6", 6.0, -1, 256, True, None):
            parsed = rpc._parse(account(decimals=bad), {}, {"decimals": 6})
            self.assertIsNone(parsed["decimals"])
            self.assertEqual(parsed["comparisons"]["decimals"]["status"], "unknown")

    def test_measured_zero_is_not_missing(self):
        result = rpc._parse(account("0", 0), {}, {"total_supply": "0.0", "decimals": 0})
        for key in ("supply", "decimals"):
            self.assertEqual(result["comparisons"][key]["status"], "match")
        self.assertEqual((result["supply"], result["decimals"]), ("0", 0))

    def test_errors_are_bounded_redacted_and_do_not_unblock_a_refusal(self):
        self.snap["pools"] = []
        baseline = app.investigate(MINT, self.client, with_rpc=False)
        for result in (TimeoutError("secret"), {"error": "secret"}, account(supply=None)):
            with patch.object(rpc, "_request", side_effect=[result]) as request:
                check = self.actual()
            request.assert_called_once()
            self.assertNotIn("secret", json.dumps(check))
            self.assertTrue(any("Solana RPC" in gap for gap in check["gaps"]))
            self.assertEqual(check["solana_rpc"]["comparisons"]["supply"]["status"], "unknown")
            self.assertEqual(check["snapshot_sha256"], baseline["snapshot_sha256"])
            self.assertIsNone(check["risk_score"])
            self.assertNotIn("score_interval", check)
            self.assertEqual(check["decision"]["state"], "INSUFFICIENT_EVIDENCE")

    def test_unavailable_rpc_keeps_scored_report_and_visible_gap(self):
        baseline = app.investigate(MINT, self.client, with_rpc=False)
        with patch.object(rpc, "_request", side_effect=TimeoutError()):
            degraded = self.actual()
        for key in ("risk_score", "score_interval", "verdict", "refused", "uncertainty", "snapshot_sha256"):
            self.assertEqual(degraded[key], baseline[key])
        self.assertEqual(degraded["solana_rpc"]["status"], "unavailable")
        self.assertIn("Solana RPC mint check unavailable", degraded["gaps"])
        self.assertTrue(degraded["decision"]["pause"])

    def test_slow_service_cannot_delay_or_mutate_report_after_deadline(self):
        release = threading.Event()
        slots = threading.BoundedSemaphore(1)

        def slow(url, mint):
            release.wait(2)
            return account()

        with patch.object(rpc, "_request", side_effect=slow) as invoke, \
                patch.object(rpc, "DEADLINE", 0.05), patch.object(rpc, "SLOTS", slots):
            start = time.monotonic()
            try:
                first = self.actual()
                self.assertLess(time.monotonic()-start, 1)
                self.assertEqual(first["solana_rpc"]["status"], "unavailable")
                self.assertEqual(self.actual()["solana_rpc"]["status"], "unavailable")
                invoke.assert_called_once()
            finally:
                release.set()
                self.assertTrue(slots.acquire(timeout=2))
                slots.release()
            self.assertEqual(first["solana_rpc"]["status"], "unavailable")
            self.assertEqual(self.actual()["solana_rpc"]["status"], "ok")
