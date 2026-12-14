"""Exercise the real HTTP parser and handlers over memory streams and temporary SQLite."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode, urlsplit

from patrol_demo import MINT, ROOT, seed
import app
import mcp_server as mcp
from watchlist import Store

BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
LIST = "/api/watchlist"
CHANGES = "/api/changes?mint=" + MINT


def http(method="GET", path=LIST, body=None, *, peer="127.0.0.1", headers=None):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode() if body is not None else b""
    fields = {"Host": "localhost", "Content-Length": str(len(raw)), "Content-Type": "application/json"}
    fields.update(headers or {})
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
    conn, result = Mock(), BytesIO()
    conn.makefile.return_value = BytesIO(head.encode() + b"\r\n" + raw)
    conn.sendall.side_effect = result.write
    app.H(conn, (peer, 0), None)
    response, data = result.getvalue().split(b"\r\n\r\n", 1)
    return int(response.split()[1]), json.loads(data) if b"application/json" in response else data.decode()


def call(tool, args):
    return {"jsonrpc": "2.0", "method": "tools/call", "id": 1,
            "params": {"name": tool, "arguments": args}}


def transport(req, timeout):
    if req.get_method() != "GET":
        raise AssertionError("MCP tried to write")
    url = urlsplit(req.full_url)
    status, obj = http(path=url.path + ("?" + url.query if url.query else ""))
    if status != 200:
        raise AssertionError(status)
    stream = BytesIO(json.dumps(obj).encode())
    stream.status = status
    return stream


class WatchApiTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for change in (patch.dict(os.environ, {"TAILCHECK_DB": str(Path(directory.name)/"watch.sqlite3"),
                                               "WATCHLIST_LIMIT": "1"}, clear=True),
                       patch.object(app, "WATCH_HITS", deque()),
                       patch.object(app, "WATCH_RATE", 20), patch.object(app, "WATCH_GLOBAL_RATE", 30)):
            change.start()
            self.addCleanup(change.stop)

    def add(self, mint=MINT, **kwargs):
        return http("POST", body={"mint": mint}, **kwargs)

    def test_no_key_home_and_empty_states_without_any_upstream(self):
        with patch("app.Client", side_effect=AssertionError("unexpected live lookup")), \
                patch("solana_rpc._request", side_effect=AssertionError("unexpected RPC")):
            home = http(path="/")[1]
            self.assertIn('href="#patrol"', home)
            self.assertIn('id="patrol"', home)
            for path in ("/static/patrol.js", "/static/patrol.css"):
                self.assertEqual(http(path=path)[0], 200)
            self.assertEqual(http(path="/static/../app.py")[0], 404)
            self.assertTrue(http(path="/api/demo")[1]["demo"])
            self.assertIsNone(http(path="/api/demo?case=refusal")[1]["risk_score"])
            self.assertIsNone(http()[1]["last_run"])
            self.assertEqual(http()[1]["items"], [])
            self.add()
            self.assertEqual(http(path=CHANGES)[1]["observations"], [])
            self.assertIsNone(http()[1]["items"][0]["latest"])
            self.assertFalse(http(path="/api/health")[1]["coingecko_key_configured"])

    def test_round_trip_lost_ack_replay_and_stale_deletion(self):
        first = self.add()
        self.assertEqual(first[0], 201)
        self.assertTrue(first[1]["added"])
        retry = self.add()
        self.assertEqual(retry[0], 200)
        self.assertFalse(retry[1]["added"])
        self.assertEqual(first[1]["added_at"], retry[1]["added_at"])
        self.assertEqual(len(http()[1]["items"]), 1)
        self.assertEqual(self.add(BONK)[0], 409)
        target = LIST + "?" + urlencode({"mint": MINT, "added_at": first[1]["added_at"]})
        self.assertTrue(http("DELETE", target)[1]["removed"])
        self.assertFalse(http("DELETE", target)[1]["removed"])
        self.add()
        self.assertEqual(http("DELETE", target)[0], 409)
        self.assertEqual(Store().read()["items"][0]["mint"], MINT)

    def test_bad_mints_query_body_and_media(self):
        for invalid in ("BONK", "0"*32, "1"*33, "A"*32, None, True, {}, [], " " + BONK):
            self.assertEqual(self.add(invalid)[0], 400)
        duplicate = ('{"mint":"'+MINT+'","mint":"'+BONK+'"}').encode()
        for raw in (b"", b"{", b"\xff", duplicate, {"mint": MINT, "score": 9}, ["x"]):
            self.assertEqual(http("POST", body=raw)[0], 400)
        self.assertEqual(http("POST", body=b" "*513)[0], 413)
        self.assertEqual(self.add(headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.add(headers={"Transfer-Encoding": "chunked"})[0], 400)
        self.assertEqual(http("DELETE", LIST+"?mint=invalid")[0], 400)
        for suffix in ("&mint="+BONK, "&before=-1", "&before=1e4", "&limit=61", "&limit=0", "&ignored=true"):
            self.assertEqual(http(path=CHANGES+suffix)[0], 400)
        self.assertEqual(http(path="/api/changes")[0], 400)
        self.assertEqual(http()[1]["items"], [])

    def test_atomic_capacity_under_contention(self):
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(self.add, (MINT, BONK)))
        self.assertEqual(sorted(r[0] for r in replies), [201, 409])
        self.assertEqual(len(Store().read()["items"]), 1)

    def test_write_switch_and_cross_site_denial(self):
        for headers in ({"Origin": "null"}, {"Origin": "https://other.invalid"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.add(headers=headers)[0], 403)
        self.assertEqual(self.add(headers={"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"})[0], 201)
        with patch.dict(os.environ, WATCHLIST_WRITES="0"):
            self.assertFalse(http()[1]["writable"])
            self.assertEqual(self.add()[0], 403)
            self.assertEqual(http("DELETE", LIST+"?mint="+MINT)[0], 403)
        self.assertEqual(len(http()[1]["items"]), 1)

    def test_socket_and_global_budget_ignore_forwarded_headers_and_recover(self):
        with patch.object(app, "WATCH_RATE", 1), patch.object(app, "WATCH_GLOBAL_RATE", 2), \
                patch.object(app.time, "monotonic", return_value=1000) as tick:
            self.assertEqual(self.add()[0], 201)
            self.assertEqual(self.add(headers={"X-Forwarded-For": "spoof"})[0], 429)
            self.assertEqual(self.add(peer="192.0.2.2")[0], 200)
            self.assertEqual(self.add(peer="192.0.2.3")[0], 429)
            self.assertEqual(http()[0], 200)
            tick.return_value += 300
            self.assertEqual(http("DELETE", LIST+"?mint="+MINT)[0], 200)

    def test_db_failure_distinct_from_empty_and_contract_listed(self):
        with patch.dict(os.environ, TAILCHECK_DB=str(Store().path.parent)):
            self.assertEqual(http()[0], 503)
            self.assertEqual(http(path=CHANGES)[0], 503)
            self.assertEqual(http(path="/api/demo")[0], 200)
        paths = http(path="/api/openapi.json")[1]["paths"]
        self.assertEqual(set(paths[LIST]), {"get", "post", "delete"})
        self.assertEqual(set(paths["/api/changes"]), {"get"})
        self.assertIn("/api/changes", http(path="/llms.txt")[1])

    def test_explicit_base_stdio_advertises_seven_tools(self):
        msg = {"jsonrpc": "2.0", "method": "tools/list", "id": 2}
        proc = subprocess.run([sys.executable, "-B", "mcp_server.py"], text=True, cwd=ROOT,
                              env={"TAILCHECK_API_BASE": "http://127.0.0.1:8403"},
                              input=json.dumps(msg)+"\n", capture_output=True, check=True, timeout=5)
        tools = json.loads(proc.stdout)["result"]["tools"]
        self.assertEqual(len(tools), 7)
        required = {t["name"]: t["inputSchema"]["required"] for t in tools}
        self.assertEqual(required["tailcheck_watchlist"], [])
        self.assertEqual(required["tailcheck_changes"], ["mint"])
        self.assertEqual(required["tailcheck_alerts"], [])
        self.assertEqual(required["tailcheck_preflight"], ["mint", "amount_usd"])

    def test_read_only_mcp_tools_through_http_handlers(self):
        seed()
        with patch("mcp_server.urllib.request.urlopen", side_effect=transport) as opened:
            for name, args, path in [("tailcheck_watchlist", {}, LIST), ("tailcheck_changes", {"mint": MINT}, CHANGES)]:
                reply = mcp.handle_request(call(name, args), base="http://localhost")["result"]
                self.assertFalse(reply["isError"])
                received = json.loads(reply["content"][0]["text"])
                expected = http(path=path)[1]
                if path == LIST:
                    self.assertTrue(received.pop("server_time"))
                    expected.pop("server_time")
                self.assertEqual(received, expected)
            for name, args in [("tailcheck_watchlist", {"mint": MINT}), ("tailcheck_changes", {"mint": "BONK"}),
                               ("tailcheck_changes", {"mint": MINT, "delete": True}), ("tailcheck_add", {})]:
                self.assertEqual(mcp.handle_request(call(name, args))["error"]["code"], -32602)
            self.assertEqual(opened.call_count, 2)
        self.assertEqual(len(Store().history(MINT)["observations"]), 7)

    def test_stdio_process_reopens_both_tools_with_in_memory_transport(self):
        seed()
        # The process and stdio are real. The only substituted boundary is the HTTP socket.
        adapter = """import runpy, sys, urllib.request
sys.path.insert(0, "tests")
from test_watch_api import transport
urllib.request.urlopen = transport
runpy.run_path("mcp_server.py", run_name="__main__")
"""
        requests = [call("tailcheck_watchlist", {}), call("tailcheck_changes", {"mint": MINT})]
        requests[1]["id"] = 2
        proc = subprocess.run([sys.executable, "-B", "-c", adapter], text=True, cwd=ROOT,
                              env={"TAILCHECK_API_BASE": "http://localhost", "TAILCHECK_DB": str(Store().path)},
                              input="".join(json.dumps(msg)+"\n" for msg in requests),
                              capture_output=True, check=True, timeout=5)
        self.assertEqual(proc.stderr, "")
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2])
        data = [json.loads(r["result"]["content"][0]["text"]) for r in replies]
        self.assertTrue(data[0]["last_run"]["synthetic"])
        self.assertEqual(data[1], Store().history(MINT))
