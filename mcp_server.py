#!/usr/bin/env python3
"""Read-only TailCheck MCP adapter over newline-delimited JSON-RPC stdio."""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.client import HTTPException

from coingecko import is_mint
from market import MAX_USD, amount_usd

PROTOCOL_VERSION = "2024-11-05"
DEFAULT_API_BASE = "https://longtail.162-35-56-112.sslip.io"
ROUTES = {
    "tailcheck_verdict": ("/api/verdict", "q", "Investigate a Solana mint, ticker, or CoinGecko ID."),
    "tailcheck_wallet": ("/api/wallet", "address", "Review a Solana wallet's balances and largest priced non-major holdings."),
    "tailcheck_health": ("/api/health", None, "Check TailCheck API status."),
    "tailcheck_watchlist": ("/api/watchlist", None, "Read the shared mint list and latest patrol heartbeat."),
    "tailcheck_alerts": ("/api/alerts", None, "Read recent patrol changes and errors. Optional full mint filter."),
    "tailcheck_preflight": ("/api/preflight", "mint", "Estimate constant-product impact for a USD size. "
                           "Includes the draft pause decision and unscored spread warning. No quote or execution."),
    "tailcheck_changes": ("/api/changes", "mint", "Read recent observations, changes and errors for one full mint."),
}
RULES_DESCRIPTION = (" Read-only. Verdicts use deterministic rules and refuse to score with "
                     "INSUFFICIENT_EVIDENCE when mandatory evidence is missing.")
TOOLS = []
for name, (_, field, description) in ROUTES.items():
    props = {field: {"type": "string"}} if field else {}
    required = list(props)
    if name == "tailcheck_preflight":
        props["amount_usd"] = {"type": "number", "exclusiveMinimum": 0, "maximum": MAX_USD}
        required.append("amount_usd")
    elif name == "tailcheck_alerts":
        props["mint"] = {"type": "string"}
    TOOLS.append({"name": name, "description": description + RULES_DESCRIPTION,
                  "inputSchema": {"type": "object", "properties": props,
                                  "required": required, "additionalProperties": False}})
SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in TOOLS}
# The original public deployment only has three routes. An explicit base selects the upgraded API.
PUBLIC_TOOLS = [tool for tool in TOOLS if tool["name"] in
                {"tailcheck_verdict", "tailcheck_wallet", "tailcheck_health"}]


def rpc_error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def content(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def invalid_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def call_api(path, arguments, base):
    try:
        url = base.rstrip("/") + path
        if arguments:
            url += "?" + urllib.parse.urlencode(arguments)
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        with e:
            try:
                body = e.read().decode("utf-8", errors="replace")
            except (OSError, HTTPException) as err:
                body = f"Response body unavailable ({type(err).__name__})."
        return content(f"HTTP {e.code}\n{body}", True)
    except (OSError, ValueError, HTTPException) as e:
        return content(f"TailCheck API request failed: {e}", True)
    try:
        body = raw.decode("utf-8")
        json.loads(body, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        return content(f"HTTP {status} returned invalid JSON\n{raw.decode('utf-8', errors='replace')}", True)
    return content(body)


def handle_request(request, base=None):
    if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
            or not isinstance(request.get("method"), str)):
        return rpc_error(None, -32600, "Invalid Request")
    method = request["method"]
    if "id" not in request or method == "notifications/initialized":
        return None
    request_id = request["id"]
    if type(request_id) not in (int, str):
        return rpc_error(None, -32600, "Invalid Request: id must be a string or integer")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return rpc_error(request_id, -32602, "Invalid params: expected an object")

    if method == "initialize":
        client = params.get("clientInfo")
        if (not isinstance(params.get("protocolVersion"), str) or not isinstance(params.get("capabilities"), dict)
                or not isinstance(client, dict) or any(not isinstance(client.get(k), str) for k in ("name", "version"))):
            return rpc_error(request_id, -32602, "Invalid initialize params")
        result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "tailcheck-agent", "version": "1.0.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        if "cursor" in params:
            return rpc_error(request_id, -32602, "Invalid cursor: the tools list is a single page")
        result = {"tools": TOOLS if base or os.environ.get("TAILCHECK_API_BASE") else PUBLIC_TOOLS}
    elif method == "tools/call":
        name, args = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(args, dict):
            return rpc_error(request_id, -32602, "Invalid params: expected a tool name and an arguments object")
        if name not in ROUTES:
            return rpc_error(request_id, -32602, f"Unknown tool: {name}")
        path = ROUTES[name][0]
        schema = SCHEMAS[name]
        if not set(schema["required"]) <= set(args) <= set(schema["properties"]):
            return rpc_error(request_id, -32602, "Invalid tool arguments")
        for field, value in args.items():
            if field == "amount_usd":
                try:
                    if type(value) not in (int, float):
                        raise ValueError()
                    amount_usd(value)
                except ValueError:
                    return rpc_error(request_id, -32602, "Expected a positive USD amount up to 1 trillion.")
            elif not isinstance(value, str) or not value.strip() or (field == "mint" and not is_mint(value)):
                return rpc_error(request_id, -32602, f"Invalid {field}")
        result = call_api(path, args, base if base is not None else os.environ.get("TAILCHECK_API_BASE", DEFAULT_API_BASE))
    else:
        return rpc_error(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def handle_line(line):
    try:
        request = json.loads(line, parse_constant=invalid_constant)
    except (ValueError, RecursionError):
        return rpc_error(None, -32700, "Parse error")
    return handle_request(request)


if __name__ == "__main__":
    for line in sys.stdin.buffer:
        reply = handle_line(line)
        if reply is not None:
            print(json.dumps(reply), flush=True)
