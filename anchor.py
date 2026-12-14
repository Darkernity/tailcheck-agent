"""A pinned BONK event, checked against the finalized devnet account."""
import base64
import hashlib
import json
from pathlib import Path
import threading
import time

from coingecko import is_mint, _B58
from outbound import bounded_call, request

ROOT = Path(__file__).parent
MANIFEST = ROOT / "anchor.json"
SOURCE = ROOT / "chain/bonk-change.json"
EXPECTED = "81e4f6d6262e53de22881a4ab9e1592f674987f6225e949fa293d5b90f022f0d"
RPC = "https://api.devnet.solana.com"
SLOTS = threading.BoundedSemaphore(1)
CACHE_LOCK = threading.Lock()
CACHE = {}
SPEC = {"get": {"summary": "Verify a recorded BONK change against a finalized Solana devnet account",
        "responses": {"200": {"description": "verified or unknown. Hash and record slot only on verified."},
                      "404": {"description": "No configured receipt"}}}}
GUIDE = """GET /api/anchor
  Solana devnet only. Compare the canonical BONK change SHA-256 with a finalized account.
  verified confirms the digest and account layout. unknown supplies no proof.
"""


def decode(value, width):
    if not isinstance(value, str) or not 1 <= len(value) <= width*2:
        raise ValueError()
    n = 0
    for ch in value:
        n = n*58 + _B58.index(ch)
    raw = bytes(len(value)-len(value.lstrip('1'))) + n.to_bytes((n.bit_length()+7)//8, "big")
    if len(raw) != width:
        raise ValueError()
    return raw


def config():
    try:
        if MANIFEST.stat().st_size > 2048:
            return None
        meta = json.loads(MANIFEST.read_bytes())
        if (not isinstance(meta, dict) or meta.get("sha256") != EXPECTED
                or not all(is_mint(meta.get(k)) for k in ("program","account","publisher"))
                or len({meta["program"], meta["account"], meta["publisher"]}) != 3
                or not all(type(meta.get(k)) is int and 0 < meta[k] <= 2**53-1 for k in ("slot","unixTime"))
                or not any(decode(meta.get("signature"), 64))):
            return None
        return {k:meta[k] for k in ("program","account","publisher","slot","unixTime","sha256","signature")}
    except (ValueError, TypeError, OSError, RecursionError):
        return None


def check(meta, transport):
    source = SOURCE.read_bytes()
    if hashlib.sha256(source).hexdigest() != EXPECTED:
        raise ValueError()
    payload = {"jsonrpc":"2.0","id":1,"method":"getAccountInfo",
               "params":[meta["account"], {"commitment":"finalized","encoding":"base64"}]}
    code, raw = transport(RPC,payload)
    if (code != 200 or raw.get("jsonrpc") != "2.0" or type(raw["id"]) is not int
            or raw["id"] != 1 or "error" in raw):
        raise ValueError()
    slot = raw["result"]["context"]["slot"]
    value = raw["result"]["value"]
    blob, enc = value["data"]
    if (type(slot) is not int or slot < meta["slot"] or value["owner"] != meta["program"]
            or value["executable"] is not False or enc != "base64"):
        raise ValueError()
    expected = (b"TAILCHK1" + bytes.fromhex(EXPECTED) + decode(meta["publisher"], 32)
                + meta["slot"].to_bytes(8,"little") + meta["unixTime"].to_bytes(8,"little",signed=True))
    if base64.b64decode(blob, validate=True) != expected:
        raise ValueError()
    return {**meta, "status":"verified","network":"devnet","read_slot":slot,"event":json.loads(source)}


def lookup(meta, transport=None, clock=time.monotonic):
    key = tuple(sorted(meta.items()))
    with CACHE_LOCK:
        if CACHE.get("key")==key and CACHE["until"] > clock():
            return {**CACHE["value"], "cached":True}
        try:
            data = bounded_call(SLOTS, 3, lambda: check(meta, transport or request))
        except Exception:
            data = {"status":"unknown", "network":"devnet"}
        CACHE.update(key=key, value=data, until=clock()+(60 if data["status"]=="verified" else 10))
        return {**data, "cached":False}
