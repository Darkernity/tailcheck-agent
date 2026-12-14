"""Temporary loopback-only, credential-free HTTP and stdio smoke. No external requests."""
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from urllib.request import ProxyHandler, Request, build_opener

from patrol_demo import MINT, ROOT, seed
import app


def check(base):
    local = build_opener(ProxyHandler({}))

    def request(path, method="GET"):
        data = json.dumps({"mint": MINT}).encode() if method == "POST" else None
        req = Request(base + path, data, {"Content-Type": "application/json"}, method=method)
        with local.open(req, timeout=5) as response:
            raw = response.read()
            return json.loads(raw) if path.startswith("/api/") else raw

    assert not request("/api/health")["coingecko_key_configured"]
    assert b'id="patrol"' in request("/") and b"readHistory" in request("/static/patrol.js")
    assert b"#patrol" in request("/static/patrol.css")
    assert request("/api/demo")["demo"]
    assert request("/api/demo?case=refusal")["risk_score"] is None
    assert request("/api/watchlist")["items"] == []
    assert request("/api/watchlist", "POST")["added"]
    assert request("/api/watchlist")["items"][0]["mint"] == MINT
    seed()
    observed = request("/api/changes?mint=" + MINT)["observations"]
    assert len(observed) == 7 and all(row["synthetic"] for row in observed)
    inputs = [{"jsonrpc": "2.0", "id": i, "method": "tools/call",
               "params": {"name": name, "arguments": args}}
              for i, (name, args) in enumerate([("tailcheck_watchlist", {}), ("tailcheck_changes", {"mint": MINT})])]
    result = subprocess.run([sys.executable, "-B", "mcp_server.py"], cwd=ROOT, check=True,
                            text=True, capture_output=True, env={"TAILCHECK_API_BASE": base},
                            input="".join(json.dumps(r)+"\n" for r in inputs), timeout=10)
    replies = [json.loads(json.loads(line)["result"]["content"][0]["text"])
               for line in result.stdout.splitlines()]
    assert replies[0]["last_run"]["synthetic"]
    assert replies[1]["observations"] == observed
    assert request("/api/watchlist?mint=" + MINT, "DELETE")["removed"]
    assert request("/api/watchlist")["items"] == []
    print("PASS · no-key HTTP demo, refusal, list add/read/delete, 7 synthetic rows and both stdio tools")


if __name__ == "__main__":
    with TemporaryDirectory() as d:
        os.environ.clear()
        os.environ["TAILCHECK_DB"] = str(Path(d) / "local.sqlite3")
        with ThreadingHTTPServer(("127.0.0.1", 0), app.H) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                check("http://127.0.0.1:" + str(server.server_port))
            finally:
                server.shutdown()
                thread.join()
