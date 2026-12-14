"""Optional read-only corroboration. Never supply CoinGecko credentials to RPC."""
import json
import os
import re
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
    conn = HTTPSConnection(endpoint.hostname, endpoint.port, timeout=2)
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


def _parse(payload, gecko):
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
    confirmed = {"active": "yes", "revoked": "no"}
    conflicts = [field for field, state in authorities.items()
                 if state in confirmed and flag(gecko.get(field)) not in (None, confirmed[state])]
    return {"status": "ok", "slot": slot, "program": program[1],
            "owner": value["owner"], **authorities, "conflicts": conflicts,
            "extensions": [] if program[0] == "spl-token" else _extensions(info)}


def cross_check(mint, gecko):
    """An unscored observation. Return no endpoint, raw response or error strings."""
    url = os.environ.get("SOLANA_RPC_URL", "").strip()
    base = {"method": METHOD, "mint": mint, "fetched_at": None}
    if not url:
        return {**base, "status": "disabled"}
    if not is_mint(mint):
        return {**base, "status": "unavailable"}
    try:
        data = _parse(_request(url, mint), gecko)
    except (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError,
            OverflowError, RecursionError):
        data = {"status": "unavailable"}
    return {**base, **data, "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")}
