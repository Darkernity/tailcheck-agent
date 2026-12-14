"""Synthetic patrol walkthrough. Run directly for an isolated loopback server."""
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import engine
import patrol
import solana_rpc
from coingecko import Client, UpstreamError
from watchlist import Store, iso

MINT = "11111111111111111111111111111111"  # Identifier from the synthetic fixture only.
START = datetime(2026, 12, 11, tzinfo=timezone.utc)
SUPPLY = "18446744073709551615"


def account(supply=SUPPLY, decimals=6, *, token2022=False):
    owner = list(solana_rpc.PROGRAMS)[int(token2022)]
    info = {"isInitialized": True, "mintAuthority": None, "freezeAuthority": None,
            "supply": supply, "decimals": decimals}
    data = {"program": solana_rpc.PROGRAMS[owner][0], "parsed": {"type": "mint", "info": info}}
    return {"jsonrpc": "2.0", "id": 1, "result": {"context": {"slot": 1234},
                                                "value": {"owner": owner, "data": data}}}


def snapshot(mint=MINT, at=START, *, notice=None, refused=False):
    snap = json.loads((ROOT / "fixtures/sample_snapshot.json").read_text())
    snap["mint"] = mint
    snap["token"].update(address=mint, total_supply=SUPPLY, decimals=6,
                         normalized_total_supply="18446744073709.551615")
    snap["listing"].update(public_notice=notice, last_updated=iso(at))
    snap["info"]["is_honeypot"] = "no"
    snap["fetched"] = dict.fromkeys(snap["fetched"], iso(at))
    if refused:
        snap["pools"] = []
    return snap


def report(mint=MINT, at=START, *, notice=None, refused=False, mismatch=False):
    client = Client(key="")
    client.snapshot = lambda m: snapshot(m, at, notice=notice, refused=refused)

    def rpc(m, info, token):
        payload = account(supply="100" if mismatch else SUPPLY)
        return {"method": solana_rpc.METHOD, "mint": m, "fetched_at": iso(at),
                **solana_rpc._parse(payload, info, token)}

    with patch.object(app, "cross_check", rpc), patch.object(app, "now_iso", lambda: iso(at)), \
            patch.object(app, "evaluate", lambda snap: engine.evaluate(snap, at)):
        return app.investigate(mint, client)


def seed():
    with patch("watchlist.utc", return_value=START):
        Store().edit(MINT)
    cases = [{}, {}, {"refused": True}, None, {"mismatch": True}, {},
             {"notice": "Synthetic notice for review."}]
    for i, case in enumerate(cases):
        at = START + timedelta(minutes=30*i)

        def fetch(mint):
            if case is None:
                raise UpstreamError(502, "/synthetic")
            return report(mint, at, **case)

        patrol.run_once(now=lambda: at, fetch=fetch)


if __name__ == "__main__":
    # Never seed a configured database. No live credentials, providers or writes.
    with TemporaryDirectory() as folder, patch.dict(os.environ, {
        "TAILCHECK_DB": str(Path(folder) / "synthetic.sqlite3"), "SOLANA_RPC_URL": ""
    }, clear=True):
        seed()
        os.environ["WATCHLIST_WRITES"] = "0"
        with ThreadingHTTPServer(("127.0.0.1", 8404), app.H) as server:
            print("SYNTHETIC only · http://127.0.0.1:8404/#patrol", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
