import base64
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

from test_wallet import BONK, JUP, WALLET
from test_watch_api import http
import anchor

META = dict(program=JUP, account=BONK, publisher=WALLET, sha256=anchor.EXPECTED,
            signature="1"*63+"2", slot=66, unixTime=1797249900)


def account():
    blob = (b"TAILCHK1"+bytes.fromhex(anchor.EXPECTED)+anchor.decode(WALLET,32)
            + (66).to_bytes(8,"little") + META["unixTime"].to_bytes(8,"little"))
    return {"jsonrpc":"2.0","id":1,"result":{"context":{"slot":67},"value":{
        "owner":JUP,"executable":False,"data":[base64.b64encode(blob).decode(),"base64"]}}}


class ProofTests(unittest.TestCase):
    def setUp(self):
        path = Mock()
        path.stat.return_value.st_size=512
        self.meta = path.read_bytes
        self.meta.return_value=json.dumps(META).encode()
        self.send=Mock(return_value=(200,account()))
        params=patch.multiple(anchor,MANIFEST=path,CACHE={},request=self.send)
        params.start()
        self.addCleanup(params.stop)

    def test_absence_and_invalid_config_are_invisible(self):
        for content in (b"", b"{}", b'{"program":false}'):
            self.meta.return_value=content
            self.assertEqual(http(path="/api/anchor")[0],404)
            self.assertNotIn("proof.js",http(path="/")[1])
            self.assertNotIn("/api/anchor",http(path="/api/openapi.json")[1]["paths"])
            self.assertNotIn("/api/anchor",http(path="/llms.txt")[1])
        self.send.assert_not_called()

    def test_real_manifest_removal_and_cache_expiration(self):
        with TemporaryDirectory() as folder, patch.object(anchor,"MANIFEST",Path(folder)/"anchor.json"):
            self.assertEqual(http(path="/api/anchor")[0],404)
            anchor.MANIFEST.write_text(json.dumps(META))
            meta = anchor.config()
            self.assertEqual(meta,META)
            for tick, status, cached in [(1,"verified",False),(60,"verified",True),
                                         (61,"unknown",False),(70,"unknown",True),(71,"verified",False)]:
                self.send.side_effect = TimeoutError() if tick==61 else None
                response = anchor.lookup(meta,clock=lambda:tick)
                self.assertEqual((response["status"],response["cached"]),(status,cached))
                if status=="unknown":
                    self.assertNotIn("sha256",response)
            anchor.MANIFEST.unlink()
            self.assertEqual(http(path="/api/anchor")[0],404)
            self.assertNotIn("proof.js",http(path="/")[1])
            self.assertEqual(self.send.call_count,3)

    def test_readback_cache_and_ui_discovery(self):
        self.assertIn("proof.js",http(path="/")[1])
        self.assertIn("/api/anchor",http(path="/api/openapi.json")[1]["paths"])
        self.assertIn("/api/anchor",http(path="/llms.txt")[1])
        self.assertIn("cluster=devnet",http(path="/static/proof.js")[1])
        for cached in (False, True):
            code, data=http(path="/api/anchor")
            self.assertEqual((code,data["status"],data["slot"],data["cached"]),(200,"verified",66,cached))
            self.assertEqual(data["event"]["mint"],BONK)
            self.assertEqual(data["sha256"],anchor.EXPECTED)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.args[1]["params"],[BONK,{"commitment":"finalized","encoding":"base64"}])

    def test_hash_signer_layout_time_wrong_owner_and_timeout_never_verify(self):
        for offset in (0,8,39,40,72,80):
            raw=account()
            data=raw["result"]["value"]["data"]
            b=bytearray(base64.b64decode(data[0]))
            b[offset]^=1
            data[0]=base64.b64encode(b).decode()
            with patch.object(anchor,"CACHE",{}):
                self.send.return_value=(200,raw)
                self.assertEqual(http(path="/api/anchor")[1]["status"],"unknown")
        for key,val in (("owner",WALLET),("executable",True),("data",None)):
            raw=account()
            raw["result"]["value"][key]=val
            with patch.object(anchor,"CACHE",{}):
                self.send.return_value=(200,raw)
                self.assertEqual(http(path="/api/anchor")[1]["status"],"unknown")
        self.send.side_effect=TimeoutError()
        self.assertEqual(http(path="/api/anchor")[1]["status"],"unknown")

    def test_canonical_digest_in_two_runtimes(self):
        raw=anchor.SOURCE.read_bytes()
        self.assertEqual(json.dumps(json.loads(raw),ensure_ascii=False,sort_keys=True,separators=(",",":")).encode(),raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(),anchor.EXPECTED)
        out=subprocess.check_output(["node","chain/anchor.cjs","hash"],text=True,cwd=anchor.ROOT)
        self.assertEqual(out.strip(),anchor.EXPECTED)
        subprocess.run(["node","chain/layout.test.cjs"],check=True,cwd=anchor.ROOT)
