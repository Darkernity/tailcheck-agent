"""Independent, unscored read. Never supply CoinGecko credentials to RPC."""
import json
import os
import re
import threading
from datetime import datetime, timezone
from http.client import HTTPSConnection, HTTPException
from urllib.parse import urlsplit

from coingecko import is_mint
from engine import flag


# https://solana.com/developers/docs/payments/how-payments-work
PROGRAMS = {
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": ("spl-token", "SPL Token"),
    "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb": ("spl-token-2022", "Token-2022"),
}
METHOD = "getAccountInfo"
MAX_BYTES = 128 * 1024
DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
DEADLINE = 2
SLOTS = threading.BoundedSemaphore(4)


def _request(url, mint):
    """One bounded HTTPS read from the operator's endpoint. No redirects or retries."""
    endpoint = urlsplit(url)
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
            or endpoint.fragment):
        raise ValueError("Invalid RPC endpoint")
    path = endpoint.path or "/"
    if endpoint.query:
        path += "?" + endpoint.query
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": METHOD,
                       "params": [mint, {"encoding": "jsonParsed", "commitment": "finalized"}]})
    conn = HTTPSConnection(endpoint.hostname, endpoint.port, timeout=DEADLINE)
    try:
        conn.request("POST", path, body, {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            if response.status != 200:
                raise HTTPException()
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("Oversized response")
            return json.loads(raw)
    finally:
        conn.close()


def _authority(info, key):
    if key in info and info[key] is None:
        return "revoked"
    return "active" if is_mint(info.get(key)) else "unknown"


def _extensions(info):
    rows = info.get("extensions")
    if not isinstance(rows, list):
        return None
    names = []
    for item in rows:
        name = item.get("extension") if isinstance(item, dict) else None
        if not isinstance(name, str) or not re.fullmatch("[a-zA-Z0-9]{1,80}", name):
            return None
        names.append(name)
    return names


def _supply(raw, *, gecko=False):
    # Exact base units only. In particular, never round a float or scale normalized_total_supply.
    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}(?:\.0{1,20})?" if gecko else r"[0-9]{1,20}", raw):
        raw = int(raw.partition(".")[0])
    return raw if type(raw) is int and 0 <= raw < 2**64 else None


def _decimals(raw):
    return raw if type(raw) is int and 0 <= raw <= 255 else None


def _compare(rpc, gecko, token):
    # Program ownership has no equivalent in the CoinGecko records we consume.
    states = {"yes": "active", "no": "revoked"}
    other = {key: states.get(flag(gecko.get(key))) for key in ("mint_authority", "freeze_authority")}
    other.update(supply=_supply(token.get("total_supply"), gecko=True),
                 decimals=_decimals(token.get("decimals")), program=None)
    rows = {}
    for key, reference in other.items():
        measured = rpc.get(key)
        if measured == "unknown":
            measured = None
        status = ("unknown" if reference is None or measured is None else
                  "match" if measured == reference else "mismatch")
        # Base units exceed Number.MAX_SAFE_INTEGER. Only serialize their decimal digits.
        if key == "supply":
            measured = str(measured) if measured is not None else None
            reference = str(reference) if reference is not None else None
            if "supply" in rpc:
                rpc["supply"] = measured
        rows[key] = {"rpc": measured, "coingecko": reference, "status": status}
    rpc["comparisons"] = rows
    rpc["conflicts"] = [k for k, row in rows.items() if row["status"] == "mismatch"]
    return rpc


def _parse(payload, gecko, token=None):
    # https://solana.com/developers/docs/rpc/http/getaccountinfo
    # jsonParsed may return a binary fallback. Missing fields never imply revocation.
    if (not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0"
            or type(payload.get("id")) is not int or payload["id"] != 1 or "error" in payload):
        return {"status": "unavailable"}
    result = payload["result"]
    slot, value = result["context"]["slot"], result["value"]
    if type(slot) is not int or slot < 0:
        return {"status": "unavailable"}
    if value is None:
        return {"status": "not_found", "slot": slot}
    unknown = {"status": "unparsed", "slot": slot}
    program = PROGRAMS.get(value.get("owner"))
    data = value.get("data")
    if not program or not isinstance(data, dict) or data.get("program") != program[0]:
        return unknown
    parsed = data.get("parsed")
    if not isinstance(parsed, dict) or parsed.get("type") != "mint":
        return unknown
    info = parsed.get("info")
    if not isinstance(info, dict) or info.get("isInitialized") is not True:
        return unknown
    authorities = {"mint_authority": _authority(info, "mintAuthority"),
                   "freeze_authority": _authority(info, "freezeAuthority")}
    rpc = {"status": "ok", "slot": slot, "program": program[1],
           "owner": value["owner"], **authorities,
           "supply": _supply(info.get("supply")), "decimals": _decimals(info.get("decimals")),
           "extensions": [] if program[0] == "spl-token" else _extensions(info)}
    return _compare(rpc, gecko, token or {})


def cross_check(mint, gecko, token=None):
    """An unscored observation. Return no endpoint, raw response or error strings."""
    url = os.environ.get("SOLANA_RPC_URL", DEFAULT_RPC).strip()
    base = {"method": METHOD, "mint": mint, "fetched_at": None}
    if not url:
        return {**base, "status": "disabled"}
    data = {"status": "unavailable"}
    # A socket timeout alone does not bound DNS resolution or a trickling response.
    # Late workers cannot modify a returned report. Cap the total number in flight.
    done = threading.Event()
    result = []

    def read():
        try:
            result.append(_parse(_request(url, mint), gecko, token))
        except (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError,
                OverflowError, RecursionError):
            pass
        finally:
            SLOTS.release()
            done.set()

    if is_mint(mint) and SLOTS.acquire(blocking=False):
        try:
            threading.Thread(target=read, daemon=True).start()
        except RuntimeError:
            SLOTS.release()
        else:
            if done.wait(DEADLINE) and result:
                data = result[0]
    if data["status"] != "ok":
        data = _compare(data, gecko, token or {})
    return {**base, **data, "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
