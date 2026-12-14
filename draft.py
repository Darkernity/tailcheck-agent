"""Uncached evidence gate -> unsigned Jupiter V2 order -> RPC simulation only."""
import base64
import os
import re
import threading
import time
from urllib.parse import urlencode

from coingecko import is_mint, _B58
from decision import decide, decision
from outbound import bounded_call, request
from solana_rpc import DEFAULT_RPC

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
ORDER = "https://api.jup.ag/swap/v2/order"
DEMO_MINT = "1" * 32
SIM_SLOTS = threading.BoundedSemaphore(3)


def endpoints():
    order = os.getenv("JUPITER_ORDER_URL", ORDER)
    rpc = os.getenv("DRAFT_RPC_URL", DEFAULT_RPC)
    if (not re.fullmatch(r"https://api\.jup\.ag(?::443)?/swap/v2/order", order)
            or not re.fullmatch(r"https://api\.mainnet(?:-beta)?\.solana\.com(?::443)?/?", rpc)):
        return None
    return order, rpc


def atoms(x):
    return isinstance(x, str) and bool(re.fullmatch("[1-9][0-9]{0,19}", x)) and int(x) < 2**64


def valid(body):
    return (isinstance(body, dict) and set(body) == {"mint", "wallet", "amount_atomic"}
            and is_mint(body["mint"]) and body["mint"] != USDC
            and is_mint(body["wallet"]) and atoms(body["amount_atomic"]))


class OrderGate:
    """One keyless budget across all wallets and requests in this server process."""
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.resume = 0
        self.slot = threading.BoundedSemaphore(1)

    def get(self, transport, url):
        def once():
            if self.clock() < self.resume:
                return None, None
            status = None
            try:
                status, data = transport(url, None)
                return status, data
            finally:
                # Start spacing at completion, even if our caller has timed out.
                delay = 300 if status in (403, 429) else 2 if status == 200 else 30
                self.resume = self.clock() + delay
        return bounded_call(self.slot, 6, once)


GATE = OrderGate()


def unsigned(encoded, wallet):
    # Legacy / v0: a packet fits at most 18 signatures and <128 static keys.
    # Bind the public taker to an empty signer slot. This is not an instruction audit.
    if not isinstance(encoded, str) or not 0 < len(encoded) <= 1644:
        return False
    raw = base64.b64decode(encoded, validate=True)
    if not raw or len(raw) > 1232 or not 1 <= raw[0] <= 18:
        return False
    n = raw[0]
    message = raw[1 + 64*n:]
    if message[:1] == b"\x80":
        message = message[1:]
    if (len(message) < 4 or message[0] != n or not n <= message[3] < 128
            or len(message) < 4 + 32 * message[3] + 33):
        return False
    address = 0
    for c in wallet:
        address = address * 58 + _B58.index(c)
    return any(message[4+32*i:36+32*i] == address.to_bytes(32, "big")
               and raw[1+64*i:65+64*i] == bytes(64) for i in range(n))


def verified(data, params):
    if not isinstance(data, dict):
        return False
    route = data.get("routePlan")
    return (not data.get("error") and not data.get("errorCode")
            and data.get("inputMint") == params["inputMint"] and data.get("outputMint") == USDC
            and data.get("inAmount") == params["amount"] and atoms(data.get("outAmount"))
            and data.get("swapMode", "ExactIn") == "ExactIn"
            and data.get("taker", params["taker"]) == params["taker"]
            and isinstance(route, list) and route and all(isinstance(x, dict) and x for x in route)
            and isinstance(data.get("requestId"), str) and 0 < len(data["requestId"].strip()) <= 256
            and unsigned(data.get("transaction"), params["taker"]))


def simulate(tx, url, transport):
    config = {"encoding": "base64", "sigVerify": False, "commitment": "confirmed",
              "replaceRecentBlockhash": False}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "simulateTransaction", "params": [tx, config]}
    unknown = {"status": "unknown", "sigVerify": False, "reason": "Simulation unavailable or malformed."}
    try:
        code, raw = bounded_call(SIM_SLOTS, 6, lambda: transport(url, payload))
        if code != 200:
            return {**unknown, "reason": f"Simulation RPC returned HTTP {code}."}
        if raw.get("jsonrpc") != "2.0" or type(raw["id"]) is not int or raw["id"] != 1 or "error" in raw:
            return unknown
        value = raw["result"]["value"]
        slot = raw["result"]["context"]["slot"]
        err, logs, units = value["err"], value.get("logs"), value.get("unitsConsumed")
        if (type(slot) is not int or slot < 0
                or err is not None and (not isinstance(err, (dict, str)) or not err)
                or logs is not None and (not isinstance(logs, list) or not all(isinstance(x, str) for x in logs))
                or units is not None and (type(units) is not int or units < 0)):
            return unknown
        return {"status": "failed" if err is not None else "ok", "sigVerify": False,
                "slot": slot, "err": err, "unitsConsumed": units,
                "logs": [s[:240] for s in logs[-6:]] if logs is not None else None}
    except Exception:
        return unknown


def prepare(body, investigate, transport=None, gate=None):
    mint = body["mint"]
    if mint == DEMO_MINT:
        return {"status": "paused", "decision": decision("RETRY_REQUIRED", "synthetic_demo")}
    report = investigate(mint)
    policy = decide(report)
    if report.get("mint") != mint or report.get("demo") or report.get("synthetic") or report.get("replay"):
        policy = decision("RETRY_REQUIRED", "unverified_or_synthetic_report")
    elif report.get("decision") != policy:
        policy = decision("RETRY_REQUIRED", "inconsistent_decision")
    base = {"decision": policy, "cached": False, "mint": mint,
            **{k: report.get(k) for k in ("as_of", "verdict", "risk_score", "score_interval",
               "source_updates", "solana_rpc", "snapshot_sha256", "gaps", "missing_mandatory")}}
    if policy["pause"] or policy["state"] != "RESEARCH_READY" or not policy["allow_research_draft"]:
        return {**base, "status": "paused"}
    urls = endpoints()
    if not urls:
        return {**base, "status": "unknown", "reason": "Draft service disabled."}
    order, rpc = urls
    transport = transport or request
    params = {"inputMint": mint, "outputMint": USDC, "amount": body["amount_atomic"], "taker": body["wallet"]}
    try:
        code, data = (gate or GATE).get(transport, order + "?" + urlencode(params))
        if code is None:
            return {**base, "status": "unknown", "reason": "Jupiter is cooling down. Try later."}
        if code != 200:
            return {**base, "status": "unknown", "reason": f"Jupiter returned HTTP {code}. No retry."}
        if not verified(data, params):
            return {**base, "status": "unknown", "reason": "No verifiable unsigned Jupiter order."}
    except Exception:
        return {**base, "status": "unknown", "reason": "Order busy, unreadable or unavailable."}
    sim = simulate(data["transaction"], rpc, transport)
    quote = {k: data.get(k) for k in ("inputMint", "outputMint", "inAmount", "outAmount",
                                      "feeBps", "router", "slippageBps", "lastValidBlockHeight")}
    return {**base, "status": {"ok": "simulated", "failed": "simulation_failed",
                               "unknown": "unknown"}[sim["status"]],
            "quote": {**quote, "route_steps": len(data["routePlan"])}, "simulation": sim,
            "requestId": data["requestId"], "transaction": data["transaction"]}
