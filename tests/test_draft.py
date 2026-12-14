import base64
from collections import defaultdict, deque
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, parse_qs

from patrol_demo import report, MINT
from test_wallet import BONK, WALLET, JUP
from test_watch_api import http
from coingecko import _B58, UpstreamError
import app
import draft

BODY = {"mint": BONK, "wallet": WALLET, "amount_atomic": "18446744073709551615"}
CONFLICT = json.loads(Path(__file__).with_name("bonk-conflict.json").read_text())


def order():
    address = 0
    for c in WALLET:
        address = address * 58 + _B58.index(c)
    tx = b"\1" + bytes(64) + b"\x80\1\0\0\1" + address.to_bytes(32, "big") + bytes(34)
    return {"inputMint": BONK, "outputMint": draft.USDC, "inAmount": BODY["amount_atomic"],
            "outAmount": "1236012", "requestId": "test-only", "router": "mock", "feeBps": 2,
            "transaction": base64.b64encode(tx).decode(), "routePlan": [{"percent": 100}]}


def simulation(err=None):
    return {"id": 1, "jsonrpc": "2.0", "result": {"context": {"slot": 42},
            "value": {"err": err, "unitsConsumed": 15, "logs": ["x" * 500] * 8}}}


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.clock = 100
        self.ready = report(BONK)
        self.live = Mock(return_value=self.ready)
        self.send = Mock(side_effect=AssertionError("unexpected outbound"))
        for change in (patch.dict(os.environ, {}, clear=True),
                       patch.multiple(app, CACHE={}, HITS=defaultdict(deque), DRAFT_HITS=deque(),
                                      RATE=30, investigate=self.live),
                       patch.multiple(draft, request=self.send, GATE=draft.OrderGate(lambda: self.clock))):
            change.start()
            self.addCleanup(change.stop)

    def post(self, body=BODY, **kw):
        return http("POST", "/api/draft", body, **kw)

    def test_real_bonk_conflict_overrides_primed_ready_cache_zero_order_or_simulation(self):
        self.assertEqual(http(path="/api/verdict?q=" + BONK)[1]["decision"]["state"], "RESEARCH_READY")
        self.live.return_value = CONFLICT
        for _ in range(2):
            code, result = self.post()
            self.assertEqual((code, result["status"], result["risk_score"]), (200, "paused", 10))
            self.assertFalse(result["cached"])
            self.assertEqual(result["decision"]["reasons"], ["source_conflict"])
            self.assertEqual(result["solana_rpc"]["slot"], 481392799)
            self.assertNotIn("transaction", result)
        self.assertEqual(self.live.call_count, 3)
        self.send.assert_not_called()

    def test_never_relax_pause_nonready_unknown_or_demo(self):
        for extra in ({"demo": True}, {"replay": True}, {"synthetic": True}, {"cached": True},
                      {"decision": {"state": "RESEARCH_READY", "pause": True}}, {"mint": JUP},
                      {"gaps": ["missing"]}, {"decision": None}):
            self.live.return_value = {**self.ready, **extra}
            self.assertEqual(self.post()[1]["status"], "paused")
        self.live.reset_mock()
        self.assertEqual(self.post({**BODY, "mint": MINT})[1]["status"], "paused")
        self.live.assert_not_called()
        self.send.assert_not_called()

    def test_zero_float_exponent_overflow_and_noncanonical_digits_rejected(self):
        for n in (0, 1, 1.1, True, "0", "-1", "01", "1e2", "18446744073709551616", " 1"):
            self.assertEqual(self.post({**BODY, "amount_atomic": n})[0], 400)
        self.live.assert_not_called()
        self.send.assert_not_called()

    def test_same_origin_strict_body_and_fresh_cost(self):
        for extra in ({"mint": "BONK"}, {"wallet": "abc"}, {"demo": True}, {"mint": draft.USDC}):
            self.assertEqual(self.post({**BODY, **extra})[0], 400)
        self.assertEqual(self.post((json.dumps(BODY)[:-1]+',"wallet":"'+WALLET+'"}').encode())[0],400)
        self.assertEqual(self.post(headers={"Origin": "https://other.invalid"})[0], 403)
        self.assertEqual(http("POST", "/api/draft?wallet=" + WALLET, BODY)[0], 400)
        with patch.object(app, "RATE", 2):
            self.assertEqual(self.post()[0], 429)
        self.live.assert_not_called()
        self.send.assert_not_called()

    def test_fresh_failure_and_disabled_order_no_transport(self):
        self.live.side_effect = UpstreamError(429, "private")
        code, value = self.post()
        self.assertEqual(code, 502)
        self.assertTrue(value["decision"]["pause"])
        self.assertNotIn("private", str(value))
        self.live.side_effect = None
        for url in ("", draft.ORDER+"?key=b", draft.ORDER+"/../execute", "https://api.jup.ag.evil/swap/v2/order",
                    "http://api.jup.ag/swap/v2/order", "https://a@api.jup.ag/swap/v2/order"):
            with patch.dict(os.environ, JUPITER_ORDER_URL=url):
                self.assertEqual(self.post()[1]["status"], "unknown")
        with patch.dict(os.environ, DRAFT_RPC_URL="https://localhost"):
            self.assertEqual(self.post()[1]["status"], "unknown")
        self.send.assert_not_called()

    def test_ready_full_u64_order_and_unsigned_simulate_only(self):
        self.send.side_effect = [(200, order()), (200, simulation())]
        code, data = self.post()
        self.assertEqual((code, data["status"]), (200, "simulated"))
        self.assertEqual(data["quote"]["outAmount"], "1236012")
        self.assertEqual(data["transaction"], order()["transaction"])
        self.assertEqual(data["simulation"]["unitsConsumed"], 15)
        self.assertEqual(data["simulation"]["logs"], ["x"*240]*6)
        first, second = self.send.call_args_list
        self.assertEqual(first.args[0].split("?")[0], draft.ORDER)
        self.assertEqual(parse_qs(urlsplit(first.args[0]).query), {
            "inputMint": [BONK], "outputMint": [draft.USDC], "amount": [BODY["amount_atomic"]], "taker": [WALLET]})
        self.assertIsNone(first.args[1])
        payload = second.args[1]
        self.assertEqual(payload["method"], "simulateTransaction")
        self.assertIs(payload["params"][1]["sigVerify"], False)
        self.assertEqual(payload["params"][0], data["transaction"])
        self.assertNotIn(WALLET, json.dumps(data))

    def test_err_and_missing_err_are_never_success(self):
        err = {"InstructionError": [1, "InvalidArgument"]}
        bad = simulation()
        del bad["result"]["value"]["err"]
        for response, status in [(simulation(err), "simulation_failed"), (bad, "unknown"),
                                 ({"error": "secret"}, "unknown"), (None, "unknown")]:
            self.clock += 2
            self.send.side_effect = [(200, order()), (200, response)]
            data = self.post()[1]
            self.assertEqual(data["status"], status)
            self.assertIn("transaction", data)
            if status == "simulation_failed":
                self.assertEqual(data["simulation"]["err"], err)

    def test_bad_order_never_simulated(self):
        for k, v in (("inputMint", JUP), ("outputMint", JUP), ("inAmount", 1), ("outAmount", "0"),
                     ("transaction", None), ("transaction", "AAAA"), ("requestId", ""),
                     ("routePlan", []), ("taker", JUP), ("errorCode", 1)):
            self.clock += 2
            self.send.side_effect = [(200, {**order(), k:v})]
            result = self.post()[1]
            self.assertEqual(result["status"], "unknown")
            self.assertNotIn("transaction", result)
        self.assertEqual(self.send.call_count, 10)
        self.assertFalse(draft.unsigned(order()["transaction"], JUP))

    def test_403_429_global_cooldown_and_two_second_minimum(self):
        self.send.side_effect = [(429, None), (403, None), (200, {}), (200, {})]
        for pause in (300, 300, 2):
            self.assertEqual(self.post()[1]["status"], "unknown")
            self.clock += pause - .01
            self.assertIn("cooling", self.post({**BODY, "wallet": JUP})[1]["reason"])
            self.clock += .02
        self.assertEqual(self.post()[1]["status"], "unknown")
        self.assertEqual(self.send.call_count, 4)

    def test_concurrent_gate_rejects_instead_of_queueing(self):
        started, release = threading.Event(), threading.Event()
        def blocked(*_):
            started.set()
            release.wait(3)
            return 200, {}
        worker = threading.Thread(target=draft.GATE.get, args=(blocked, "test"))
        worker.start()
        try:
            self.assertTrue(started.wait(1))
            self.assertEqual(self.post()[1]["status"], "unknown")
            self.send.assert_not_called()
        finally:
            release.set()
            worker.join()
