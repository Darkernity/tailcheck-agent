"""Temporary loopback-only, credential-free HTTP and stdio smoke. No external requests."""
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from xml.etree import ElementTree
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from urllib.request import ProxyHandler, Request, build_opener

from patrol_demo import MINT, ROOT, seed, report
from test_watch_api import http
from test_wallet import BONK, WALLET, record
import coingecko
import draft
import patrol
import app


def check(base=None):
    local = build_opener(ProxyHandler({}))

    def request(path, method="GET", body=None):
        body = body or ({"mint": MINT} if method == "POST" else None)
        if not base:
            status, data = http(method, path, body)
            assert status in (200, 201), (path, status)
            print(method, path.split("?")[0], status)
            return data.encode() if isinstance(data, str) else data
        data = json.dumps(body).encode() if body else None
        req = Request(base + path, data, {"Content-Type": "application/json"}, method=method)
        with local.open(req, timeout=5) as response:
            raw = response.read()
            print(method, path.split("?")[0], response.status)
            return json.loads(raw) if response.headers.get_content_type() == "application/json" else raw

    assert not request("/api/health")["coingecko_key_configured"]
    home = request("/")
    assert b'id="patrol"' in home and b"readHistory" in request("/static/patrol.js")
    assert b"#patrol" in request("/static/patrol.css")
    assert b"/static/draft.js" in home and b"/api/draft" in request("/static/draft.js")
    assert b"/api/draft" in request("/llms.txt")
    assert "post" in request("/api/openapi.json")["paths"]["/api/draft"]
    assert request("/api/demo")["demo"]
    assert request("/api/demo?case=refusal")["risk_score"] is None
    roster = request("/api/watchlist")
    assert roster["items"] == [] and roster["limit"] == 10
    assert request("/api/watchlist", "POST")["added"]
    assert request("/api/watchlist")["items"][0]["mint"] == MINT
    seed()
    observed = request("/api/changes?mint=" + MINT)["observations"]
    assert len(observed) == 7 and all(row["synthetic"] for row in observed)
    board = request("/api/board")
    import policy
    assert policy.verify(board)["receipts_checked"] > 0
    assert all(b["synthetic"] for b in board["rounds"])
    assert board["archive"]["receipt"]["action"] == "replay_only"
    assert b"/api/board" in request("/static/board.js")
    inbox = request("/api/alerts")
    assert inbox["items"] == [] and inbox["total"] == 0
    assert ElementTree.fromstring(request("/api/alerts.rss")).tag == "rss"
    with patch("app.investigate", return_value=report(BONK)):
        assert request("/api/preflight?mint="+BONK+"&amount_usd=400000")["impact"]["estimate_pct"] == 50
        assert request("/api/verdict?q="+BONK)["cached"]
        if base:
            inputs = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
                       "params": {"name": name, "arguments": args}}
                      for i, (name, args) in enumerate([("tailcheck_watchlist", {}), ("tailcheck_changes", {"mint": MINT}),
                                                             ("tailcheck_alerts", {}),
                                                             ("tailcheck_preflight", {"mint": BONK, "amount_usd": 100})])]
            result = subprocess.run([sys.executable, "-B", "mcp_server.py"], cwd=ROOT, check=True,
                                    text=True, capture_output=True, env={"TAILCHECK_API_BASE": base},
                                    input="".join(json.dumps(r)+"\n" for r in inputs), timeout=10)
            replies = [json.loads(json.loads(line)["result"]["content"][0]["text"])
                       for line in result.stdout.splitlines()]
            assert replies[0]["last_run"]["synthetic"]
            assert replies[1]["observations"] == observed
            assert replies[2]["items"] == [] and replies[3]["impact"]["status"] == "estimate"
    # Real HTTP handler, recorded conflict and injected order/RPC transport. No network access.
    from test_draft import BODY, CONFLICT, order, simulation
    eligible = report(BONK)
    with patch("app.investigate", return_value=CONFLICT) as fresh, patch("draft.request") as provider, \
            patch.object(draft, "GATE", draft.OrderGate()):
        paused = request("/api/draft", "POST", BODY)
        assert paused["status"] == "paused" and paused["decision"]["reasons"] == ["source_conflict"]
        assert paused["cached"] is False and "transaction" not in paused
        provider.assert_not_called()
        fresh.return_value = eligible
        provider.side_effect = [(200, order()), (200, simulation("InvalidArgument"))]
        failed = request("/api/draft", "POST", BODY)
        assert failed["status"] == "simulation_failed" and failed["simulation"]["err"] == "InvalidArgument"
        assert fresh.call_count == 2 and provider.call_count == 2
        assert provider.call_args.args[1]["params"][1]["sigVerify"] is False
        print("PASS · recorded BONK pause, zero downstream calls and injected simulation failure")
    assert request("/api/watchlist?mint=" + MINT, "DELETE")["removed"]
    assert request("/api/watchlist")["items"] == []
    with patch.object(coingecko.Client, "get", return_value=record({"balances":[
            {"address": BONK, "balance": "1", "value_usd": "1"}]})):
        assert request("/api/watchlist/wallet", "POST", {"address": WALLET})["added"] == [BONK]
        assert request("/api/watchlist")["items"][0]["mint"] == BONK
    # A real credential-free worker records its own configuration failure.
    with patch.dict(os.environ, TAILCHECK_DB=str(Path(os.environ["TAILCHECK_DB"]).with_name("nokey.sqlite3"))):
        request("/api/watchlist", "POST", {"mint": BONK})
        run = patrol.run_once()
        assert run["status"] == "error" and not run["synthetic"]
        item = request("/api/alerts")["items"][0]
        readback = request("/api/board")["rounds"][0]["items"][0]
        assert readback["receipt"]["mode"] == "worker"
        assert readback["receipt"]["reason"] == "observation_error"
        assert readback["follow_up"] == {"state":"none"}
        assert item["mint"] == BONK and item["risk_score"] is None and "503" in item["summary"]
        assert ElementTree.fromstring(request("/api/alerts.rss")).findtext("./channel/item/guid") == item["id"]
        print("PASS · real unconfigured worker error, empty score, JSON and RSS", item["id"])
    print("PASS · isolated synthetic HTTP smoke" + (" + four stdio tools" if base else " · memory transport"))


if __name__ == "__main__":
    with TemporaryDirectory() as d:
        os.environ.clear()
        os.environ["TAILCHECK_DB"] = str(Path(d) / "local.sqlite3")
        if "--in-process" in sys.argv:
            check()
            sys.exit(0)
        with ThreadingHTTPServer(("127.0.0.1", 0), app.H) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                check("http://127.0.0.1:" + str(server.server_port))
            finally:
                server.shutdown()
                thread.join()
